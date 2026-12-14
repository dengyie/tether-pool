#!/usr/bin/env python3
"""Tests for pool_feed direct export integration, whitelist/full dual-layer rendering,
and usage_outbox + traffic_ingest backbone filtering & quarantine fixes."""

from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
import time
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError

import yaml

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent
sys.path.insert(0, str(TESTS_DIR))
sys.path.insert(0, str(ROOT / "src"))

import pool_feed  # noqa: E402
import render_public as rp  # noqa: E402
import traffic_ingest  # noqa: E402
import usage_outbox  # noqa: E402
from test_owner_feed import _make_urlopen  # noqa: E402


class _FakeHeaders:
    def __init__(self, headers):
        self._h = dict(headers)

    def get(self, key, default=""):
        return self._h.get(key, default)


class _FakeJsonResponse:
    def __init__(self, payload, headers=None):
        self._payload = json.dumps(payload).encode("utf-8")
        self.headers = _FakeHeaders(headers or {"X-Contract-Version": "clash-export.v1"})

    def read(self, n=-1):
        return self._payload if n is None or n < 0 else self._payload[:n]

    def close(self):
        return None


def _sample_export_payload():
    return {
        "count": 3,
        "generation": 12,
        "membership_hash": "abc123",
        "proxies": [
            {
                "name": "skyward-hk-01",
                "display_name": "🇭🇰 HK · skyward-hk-01",
                "type": "http",
                "server": "10.144.144.32",
                "port": 9101,
                "udp": False,
                "username": "clash-export__node_skyward-hk-01",
                "password": "exp_0123456789abcdef01234567",
                "auth_scope": "pinned_export",
                "region": "hk",
            },
            {
                "name": "bad-master-leak",
                "display_name": "🇯🇵 JP · bad-master-leak",
                "type": "http",
                "server": "10.144.144.32",
                "port": 9101,
                "udp": False,
                "username": "clash-export__node_bad-master-leak",
                "password": "raw-master-password-not-scoped",
                "region": "jp",
            },
            {
                "name": "sub-sg-01",
                "display_name": "🇸🇬 SG · sub-sg-01",
                "type": "http",
                "server": "10.144.144.32",
                "port": 9101,
                "udp": False,
                "username": "clash-export__node_sub-sg-01",
                "password": "exp_fedcba9876543210fedcba98",
                "auth_scope": "pinned_export",
                "region": "sg",
            },
        ],
    }


class PoolFeedTests(unittest.TestCase):
    def test_fetch_feed_enforces_scoped_exp_password_and_stale_cache(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = pool_feed.PoolFeedConfig(
                enabled=True,
                api_base="http://127.0.0.1:9100",
                token="tok-backbone",
                ttl=300,
                stale_max=3600,
                state_dir=Path(td) / "pool-feed",
            )
            url = "http://127.0.0.1:9100/v1/export/clash?mode=share&limit=30&min_score=65&service=backbone"

            def _open_ok(req_url, headers=None, timeout=None):
                self.assertEqual(req_url, url)
                self.assertEqual(headers.get("Authorization"), "Bearer tok-backbone")
                return _FakeJsonResponse(_sample_export_payload())

            proxies, status, reason = pool_feed.fetch_feed(cfg, now=1000.0, urlopen=_open_ok)
            self.assertEqual((status, reason), ("fresh", "fetched"))
            self.assertEqual(cfg.last_contract_version, "clash-export.v1")
            # bad-master-leak lacks exp_ prefix so it must be rejected fail-closed
            self.assertEqual([p["name"] for p in proxies], [
                "[ip-pool] 🇭🇰 HK · skyward-hk-01",
                "[ip-pool] 🇸🇬 SG · sub-sg-01",
            ])
            cache_file = cfg.state_dir / "pool-feed.json"
            self.assertTrue(cache_file.is_file())
            if os.name != "nt":
                self.assertEqual(stat.S_IMODE(cache_file.stat().st_mode), 0o600)

            # On outage after TTL, serve bounded stale cache
            proxies_stale, st2, rsn2 = pool_feed.fetch_feed(
                cfg,
                now=1500.0,
                urlopen=_make_urlopen({url: URLError("down")}, []),
            )
            self.assertEqual(st2, "stale")
            self.assertIn("URLError", rsn2)
            self.assertEqual(len(proxies_stale), 2)

            # Past stale_max -> unavailable
            proxies_exp, st3, _ = pool_feed.fetch_feed(
                cfg,
                now=5000.0,
                urlopen=_make_urlopen({url: URLError("down")}, []),
            )
            self.assertEqual((proxies_exp, st3), ([], "unavailable"))

    def test_render_user_whitelist_and_full_merge_pool_feed_without_master_leak(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "mango-clash.yaml"
            wl = root / "share-nodes.json"
            excl = root / "exclude.json"
            out = root / "user.yaml"

            src_doc = {
                "proxies": [
                    {
                        "name": "[自建] 🇯🇵 Tokyo-VLESS",
                        "type": "vless",
                        "server": "198.51.100.10",
                        "port": 443,
                        "uuid": "master-uuid-to-replace",
                    },
                    {
                        "name": "[ip-pool] legacy-node",
                        "type": "http",
                        "server": "10.144.144.32",
                        "port": 9101,
                        "username": "clash-export__node_legacy-node",
                        "password": "LEAKED-MASTER-PASSWORD-SHOULD-BE-REMOVED",
                    },
                    {
                        "name": "[hutao] airport-hk",
                        "type": "trojan",
                        "server": "198.51.100.20",
                        "port": 443,
                        "password": "air-pw",
                    },
                ],
                "proxy-groups": [
                    {"name": "PROXY", "type": "select", "proxies": ["AUTO", "IP-Pool", "[自建] 🇯🇵 Tokyo-VLESS", "[hutao] airport-hk", "DIRECT"]},
                    {"name": "AUTO", "type": "url-test", "proxies": ["[自建] 🇯🇵 Tokyo-VLESS", "[hutao] airport-hk"]},
                    {"name": "IP-Pool", "type": "fallback", "proxies": ["[ip-pool] legacy-node"]},
                ],
                "rules": ["MATCH,PROXY"],
            }
            src.write_text(yaml.safe_dump(src_doc, allow_unicode=True), encoding="utf-8")
            wl.write_text(json.dumps(["[自建] 🇯🇵 Tokyo-VLESS"]), encoding="utf-8")
            excl.write_text(json.dumps([]), encoding="utf-8")

            pool_cfg = pool_feed.PoolFeedConfig(enabled=True)
            pool_proxies = [
                {
                    "name": "[ip-pool] 🇭🇰 HK · skyward-hk-01",
                    "type": "http",
                    "server": "10.144.144.32",
                    "port": 9101,
                    "udp": False,
                    "username": "clash-export__node_skyward-hk-01",
                    "password": "exp_0123456789abcdef01234567",
                },
            ]
            cfg_wl = rp.RenderConfig(
                scope="whitelist",
                subscriber_relay=True,
                owner_only_prefixes=("[owner]",),
                relay_host="relay.example.com",
                relay_port=20540,
            )
            user = {"id": "u1", "username": "alice", "role": "member", "credentials": {"MANGO-RELAY": {"uuid": "relay-uuid-1"}}}
            rp.render_user(
                src, wl, excl, out, None,
                user=user, cred_map=[], other_secrets=[],
                pool_feed_proxies=pool_proxies, pool_feed_config=pool_cfg,
                config=cfg_wl,
            )
            rendered_wl = yaml.safe_load(out.read_text(encoding="utf-8"))
            wl_names = [p["name"] for p in rendered_wl["proxies"]]
            self.assertIn("[MS] [自建] 🇯🇵 Tokyo-VLESS", wl_names)
            self.assertIn("[ip-pool] 🇭🇰 HK · skyward-hk-01", wl_names)
            self.assertNotIn("[hutao] airport-hk", wl_names)
            ip_proxy = next(p for p in rendered_wl["proxies"] if p["name"] == "[ip-pool] 🇭🇰 HK · skyward-hk-01")
            self.assertEqual(ip_proxy["dialer-proxy"], "mango-relay")
            self.assertEqual(ip_proxy["password"], "exp_0123456789abcdef01234567")

            groups_wl = {g["name"]: g["proxies"] for g in rendered_wl["proxy-groups"]}
            self.assertEqual(groups_wl["IP-Pool"], ["[ip-pool] 🇭🇰 HK · skyward-hk-01"])
            self.assertIn("IP-Pool", groups_wl["PROXY"])
            self.assertIn("[ip-pool] 🇭🇰 HK · skyward-hk-01", groups_wl["AUTO"])

            # Full scope replaces legacy gateway [ip-pool] nodes and drops master secret
            out_full = root / "user-full.yaml"
            cfg_full = rp.RenderConfig(
                scope="full",
                subscriber_relay=True,
                owner_only_prefixes=("[owner]",),
                relay_host="relay.example.com",
                relay_port=20540,
            )
            rp.render_user(
                src, wl, excl, out_full, None,
                user=user, cred_map=[], other_secrets=[],
                pool_feed_proxies=pool_proxies, pool_feed_config=pool_cfg,
                config=cfg_full,
            )
            full_text = out_full.read_text(encoding="utf-8")
            self.assertNotIn("LEAKED-MASTER-PASSWORD-SHOULD-BE-REMOVED", full_text)
            rendered_full = yaml.safe_load(full_text)
            full_names = [p["name"] for p in rendered_full["proxies"]]
            self.assertIn("[ip-pool] 🇭🇰 HK · skyward-hk-01", full_names)
            self.assertNotIn("[ip-pool] legacy-node", full_names)
            groups_full = {g["name"]: g["proxies"] for g in rendered_full["proxy-groups"]}
            self.assertEqual(groups_full["IP-Pool"], ["[ip-pool] 🇭🇰 HK · skyward-hk-01"])


class UsageOutboxFilteringAndQuarantineTests(unittest.TestCase):
    def test_non_backbone_tebi_relay_skipped_and_batch_id_consistent(self):
        with tempfile.TemporaryDirectory() as td, patch.dict(
            os.environ, {"SHARE_USAGE_OUTBOX": "1", "SHARE_BACKBONE_INGRESS": "1"}, clear=True
        ):
            state = Path(td)
            (state / "backbone").mkdir(parents=True, exist_ok=True)
            (state / "backbone" / "backbone-ingress.json").write_text(
                json.dumps({"entries": [{"entry_id": "hk-azure-1"}]}),
                encoding="utf-8",
            )
            users_path = state / "users.json"
            users_path.write_text(
                json.dumps([{"username": "mango", "used_bytes": 0, "reset_day": 1, "cycle_start": int(time.time()) + 86400}]),
                encoding="utf-8",
            )
            guard = type("Guard", (), {"skip": False})()
            kwargs = dict(
                now=1765584000,
                load_fn=lambda p: json.loads(p.read_text(encoding="utf-8")),
                save_fn=lambda p, rows: p.write_text(json.dumps(rows), encoding="utf-8"),
                locked_fn=lambda _p: nullcontext(),
                monthly_reset_fn=lambda _r, _n: False,
                snapshot_guard=guard,
            )

            # 1. tebi-relay must update user quota locally but MUST NOT enqueue outbox
            traffic_ingest.add_usage(
                users_path,
                [{"user": "mango", "up": 50, "down": 100}],
                "tebi-relay",
                batch_id="relay-batch-1",
                **kwargs,
            )
            self.assertEqual(usage_outbox.pending_files(state / "usage-outbox"), [])
            log_lines = (state / "traffic-ingest.log").read_text(encoding="utf-8").splitlines()
            self.assertNotIn("batch_id", json.loads(log_lines[0]))

            # 2. Registered backbone entry with mixed invalid line keeps identical batch_id
            traffic_ingest.add_usage(
                users_path,
                [
                    {"user": "mango", "up": "invalid", "down": 5},
                    {"user": "mango", "up": True, "down": 5},
                    {"user": "mango", "up": 10, "down": 20},
                ],
                "hk-azure-1",
                batch_id="bb-batch-1",
                **kwargs,
            )
            queued = usage_outbox.pending_files(state / "usage-outbox")
            self.assertEqual(len(queued), 1)
            outbox_doc = json.loads(queued[0].read_text(encoding="utf-8"))
            self.assertEqual(outbox_doc["date_utc"], "2025-12-13")
            last_log = json.loads((state / "traffic-ingest.log").read_text(encoding="utf-8").splitlines()[-1])
            self.assertEqual(last_log["batch_id"], outbox_doc["batch_id"])

    def test_quarantine_permanent_4xx_and_corrupt_outbox_files(self):
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td)
            corrupt = out_dir / "share-corrupt.json"
            corrupt.write_text("{not-json", encoding="utf-8")
            usage_outbox.enqueue(out_dir, "hk-azure-1", [{"user": "mango", "up": 1, "down": 2}], source_batch_id="b1")
            cfg = usage_outbox.OutboxConfig(True, out_dir, "http://127.0.0.1:9100", "tok")

            def _perm_422(_cfg, _payload):
                raise HTTPError("http://127.0.0.1:9100/v1/backbone/usage/ingest", 422, "Unprocessable", None, None)

            res = usage_outbox.flush(cfg, post=_perm_422)
            self.assertEqual((res.delivered, res.pending, res.skipped), (0, 0, 2))
            self.assertEqual(usage_outbox.pending_files(out_dir), [])
            self.assertEqual(len(list((out_dir / "quarantine").glob("share-*.json"))), 2)


if __name__ == "__main__":
    unittest.main()
