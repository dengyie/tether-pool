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

import format_converters  # noqa: E402
import pool_feed  # noqa: E402
import render_public as rp  # noqa: E402
import render_rules  # noqa: E402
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

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()
        return False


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
            url = "http://127.0.0.1:9100/v1/export/clash?mode=share&limit=0&min_score=65&service=backbone"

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
            ip_pool_grp_full = next(g for g in rendered_full["proxy-groups"] if g["name"] == "IP-Pool")
            self.assertEqual(ip_pool_grp_full["type"], "url-test")
            self.assertEqual(ip_pool_grp_full["interval"], 300)
            self.assertEqual(ip_pool_grp_full["tolerance"], 80)
            self.assertTrue(ip_pool_grp_full["lazy"])

    def test_pool_feed_defaults_regional_groups_and_relay_pruning(self):
        # 1. load_config defaults limit=0 (all qualified), _MAX_PROXIES=2000, _MAX_FEED_BYTES=8MiB
        self.assertEqual(pool_feed._MAX_PROXIES, 2000)
        self.assertEqual(pool_feed._MAX_FEED_BYTES, 8 * 1024 * 1024)
        cfg = pool_feed.load_config({})
        self.assertEqual(cfg.limit, 0)
        self.assertEqual(cfg.min_score, 65)
        snap = pool_feed.status_snapshot(cfg)
        self.assertEqual(snap["limit"], 0)
        self.assertEqual(snap["min_score"], 65)

        cfg_zero = pool_feed.load_config({"SHARE_POOL_FEED": "1", "SHARE_POOL_LIMIT": "0"})
        self.assertEqual(cfg_zero.limit, 0)
        cfg_neg = pool_feed.load_config({"SHARE_POOL_FEED": "1", "SHARE_POOL_LIMIT": "-5"})
        self.assertEqual(cfg_neg.limit, 0)
        cfg_over = pool_feed.load_config({"SHARE_POOL_FEED": "1", "SHARE_POOL_LIMIT": "2500"})
        self.assertEqual(cfg_over.limit, 2000)
        snap_on = pool_feed.status_snapshot(cfg_over)
        self.assertEqual(snap_on["limit"], 2000)
        self.assertEqual(snap_on["min_score"], 65)

        # 2. build_overlay has lazy=True & build_regional_groups defaults to min_nodes=1 (and respects min_nodes=2)
        proxies = [
            {"name": "[ip-pool] 🇯🇵 JP · tokyo-1", "type": "socks5", "server": "jp1.example.com", "port": 1080},
            {"name": "[ip-pool] 🇭🇰 HK · hk-1", "type": "socks5", "server": "hk1.example.com", "port": 1080},
            {"name": "[ip-pool] 🌐 PL · warsaw-1", "type": "socks5", "server": "pl1.example.com", "port": 1080},
            {"name": "[ip-pool] 🇩🇪 DE · fra-1", "type": "socks5", "server": "de1.example.com", "port": 1080},
            {"name": "[ip-pool] 🇭🇰 HK · hk-2", "type": "socks5", "server": "hk2.example.com", "port": 1080},
            {"name": "[ip-pool] 🇯🇵 JP · tokyo-2", "type": "socks5", "server": "jp2.example.com", "port": 1080},
            {"name": "[ip-pool] 🇸🇬 SG · sg-singleton", "type": "socks5", "server": "sg1.example.com", "port": 1080},
        ]
        added, main_grp = pool_feed.build_overlay(proxies, cfg)
        self.assertIsNotNone(main_grp)
        self.assertTrue(main_grp["lazy"])
        reg_groups_default = pool_feed.build_regional_groups(added, cfg)
        self.assertEqual(
            [g["name"] for g in reg_groups_default],
            ["IP-Pool · 🇭🇰 香港", "IP-Pool · 🇯🇵 日本", "IP-Pool · 🇸🇬 新加坡", "IP-Pool · 🇪🇺 欧洲"],
        )
        self.assertEqual(reg_groups_default[2]["proxies"], ["[ip-pool] 🇸🇬 SG · sg-singleton"])

        reg_groups = pool_feed.build_regional_groups(added, cfg, min_nodes=2)
        self.assertEqual(
            [g["name"] for g in reg_groups],
            ["IP-Pool · 🇭🇰 香港", "IP-Pool · 🇯🇵 日本", "IP-Pool · 🇪🇺 欧洲"],
        )
        for rg in reg_groups:
            self.assertEqual(rg["type"], "url-test")
            self.assertEqual(rg["interval"], 300)
            self.assertEqual(rg["tolerance"], 80)
            self.assertTrue(rg["lazy"])
        self.assertEqual(reg_groups[0]["proxies"], ["[ip-pool] 🇭🇰 HK · hk-1", "[ip-pool] 🇭🇰 HK · hk-2"])
        self.assertEqual(reg_groups[1]["proxies"], ["[ip-pool] 🇯🇵 JP · tokyo-1", "[ip-pool] 🇯🇵 JP · tokyo-2"])
        self.assertEqual(reg_groups[2]["proxies"], ["[ip-pool] 🌐 PL · warsaw-1", "[ip-pool] 🇩🇪 DE · fra-1"])

        # All 11 groups emit deterministically with min_nodes=1 across global/macro regions
        all_11_proxies = [
            {"name": "[ip-pool] 🇭🇰 香港 · 🏠家宽 · hk-res", "type": "socks5", "server": "r1.example.com", "port": 1080},
            {"name": "[ip-pool] 🇯🇵 日本 · jp-1", "type": "socks5", "server": "r2.example.com", "port": 1080},
            {"name": "[ip-pool] 🇸🇬 新加坡 · sg-1", "type": "socks5", "server": "r3.example.com", "port": 1080},
            {"name": "[ip-pool] 🇺🇸 美国 · us-1", "type": "socks5", "server": "r4.example.com", "port": 1080},
            {"name": "[ip-pool] 🇹🇼 台湾 · tw-1", "type": "socks5", "server": "r5.example.com", "port": 1080},
            {"name": "[ip-pool] 🇰🇷 韩国 · kr-1", "type": "socks5", "server": "r6.example.com", "port": 1080},
            {"name": "[ip-pool] 🇱🇹 立陶宛 · lt-1", "type": "socks5", "server": "r7.example.com", "port": 1080},
            {"name": "[ip-pool] 🇧🇩 孟加拉 · bd-1", "type": "socks5", "server": "r8.example.com", "port": 1080},
            {"name": "[ip-pool] 🇬🇹 危地马拉 · gt-1", "type": "socks5", "server": "r9.example.com", "port": 1080},
            {"name": "[ip-pool] 🇰🇿 哈萨克斯坦 · kz-1", "type": "socks5", "server": "r10.example.com", "port": 1080},
        ]
        groups_11 = pool_feed.build_regional_groups(all_11_proxies, cfg)
        self.assertEqual(
            [g["name"] for g in groups_11],
            [
                "IP-Pool · 🏠 家宽",
                "IP-Pool · 🇭🇰 香港",
                "IP-Pool · 🇯🇵 日本",
                "IP-Pool · 🇸🇬 新加坡",
                "IP-Pool · 🇺🇸 美国",
                "IP-Pool · 🇹🇼 台湾",
                "IP-Pool · 🇰🇷 韩国",
                "IP-Pool · 🇪🇺 欧洲",
                "IP-Pool · 🌏 东南亚/南亚",
                "IP-Pool · 🌎 美洲",
                "IP-Pool · 🌍 其他地区",
            ],
        )

        # 3. render_user places [IP-Pool, IP-Pool · ...] right after AUTO at top of PROXY,
        # and drops regional groups when relay-pruned below min_nodes
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "mango-clash.yaml"
            wl = root / "share-nodes.json"
            excl = root / "exclude.json"
            src_doc = {
                "proxies": [
                    {"name": "[自建] 🇺🇸 US-Base", "type": "vless", "server": "us-base.example.com", "port": 443, "uuid": "u1"},
                    {"name": "[ip-pool] legacy-tw", "type": "http", "server": "10.144.144.32", "port": 9101, "username": "clash-export__node_legacy-tw", "password": "BAD"},
                ],
                "proxy-groups": [
                    {"name": "PROXY", "type": "select", "proxies": ["AUTO", "IP-Pool", "IP-Pool · 🇹🇼 台湾", "[自建] 🇺🇸 US-Base", "DIRECT"]},
                    {"name": "AUTO", "type": "url-test", "proxies": ["[自建] 🇺🇸 US-Base"]},
                    {"name": "IP-Pool", "type": "fallback", "proxies": ["[ip-pool] legacy-tw"]},
                    {"name": "IP-Pool · 🇹🇼 台湾", "type": "url-test", "proxies": ["[ip-pool] legacy-tw"]},
                ],
                "rules": ["MATCH,PROXY"],
            }
            src.write_text(yaml.safe_dump(src_doc, allow_unicode=True), encoding="utf-8")
            wl.write_text(json.dumps(["[自建] 🇺🇸 US-Base"]), encoding="utf-8")
            excl.write_text(json.dumps([]), encoding="utf-8")

            mixed_pool_proxies = [
                # 2 HK nodes on mesh -> dropped when user has no relay creds!
                {
                    "name": "[ip-pool] 🇭🇰 HK · mesh-hk-1",
                    "type": "http",
                    "server": "10.144.144.32",
                    "port": 9101,
                    "username": "clash-export__node_mesh-hk-1",
                    "password": "exp_1111111111111111",
                },
                {
                    "name": "[ip-pool] 🇭🇰 HK · mesh-hk-2",
                    "type": "http",
                    "server": "10.144.144.32",
                    "port": 9101,
                    "username": "clash-export__node_mesh-hk-2",
                    "password": "exp_2222222222222222",
                },
                # 2 JP public socks5 nodes -> survive without relay!
                {"name": "[ip-pool] 🇯🇵 JP · pub-jp-1", "type": "socks5", "server": "jp1.example.com", "port": 1080},
                {"name": "[ip-pool] 🇯🇵 JP · pub-jp-2", "type": "socks5", "server": "jp2.example.com", "port": 1080},
            ]

            # User WITH relay creds in whitelist scope gets both HK & JP regional groups after AUTO
            out_wl = root / "wl-relay.yaml"
            rp.render_user(
                src, wl, excl, out_wl, None,
                user={"id": "u1", "username": "alice", "role": "member", "credentials": {"MANGO-RELAY": {"uuid": "r1"}}},
                cred_map=[], other_secrets=[],
                pool_feed_proxies=mixed_pool_proxies, pool_feed_config=cfg,
                config=rp.RenderConfig(scope="whitelist", subscriber_relay=True, owner_only_prefixes=("[owner]",), relay_host="relay.example.com", relay_port=20540),
            )
            doc_wl = yaml.safe_load(out_wl.read_text(encoding="utf-8"))
            grps_wl = {g["name"]: g for g in doc_wl["proxy-groups"]}
            self.assertEqual(
                grps_wl["PROXY"]["proxies"][:4],
                ["AUTO", "IP-Pool", "IP-Pool · 🇭🇰 香港", "IP-Pool · 🇯🇵 日本"],
            )
            self.assertIn("[ip-pool] 🇭🇰 HK · mesh-hk-1", grps_wl["AUTO"]["proxies"])
            self.assertIn("[ip-pool] 🇯🇵 JP · pub-jp-1", grps_wl["AUTO"]["proxies"])

            # User WITHOUT relay creds in full scope loses HK mesh nodes -> stale 🇹🇼 & pruned 🇭🇰 are absent, 🇯🇵 stays after AUTO
            out_full_norelay = root / "full-norelay.yaml"
            rp.render_user(
                src, wl, excl, out_full_norelay, None,
                user={"id": "u2", "username": "bob", "role": "member", "credentials": {}},
                cred_map=[], other_secrets=[],
                pool_feed_proxies=mixed_pool_proxies, pool_feed_config=cfg,
                config=rp.RenderConfig(scope="full", subscriber_relay=True, owner_only_prefixes=("[owner]",), relay_host="relay.example.com", relay_port=20540),
            )
            doc_nr = yaml.safe_load(out_full_norelay.read_text(encoding="utf-8"))
            grps_nr = {g["name"]: g for g in doc_nr["proxy-groups"]}
            self.assertNotIn("IP-Pool · 🇭🇰 香港", grps_nr)
            self.assertNotIn("IP-Pool · 🇹🇼 台湾", grps_nr)
            self.assertIn("IP-Pool · 🇯🇵 日本", grps_nr)
            self.assertEqual(grps_nr["PROXY"]["proxies"][:3], ["AUTO", "IP-Pool", "IP-Pool · 🇯🇵 日本"])
            self.assertNotIn("IP-Pool · 🇹🇼 台湾", grps_nr["PROXY"]["proxies"])

    def test_fetch_feed_force_bypasses_ttl_and_full_render_fail_closes_legacy(self):
        # 1. fetch_feed(..., force=True) bypasses fresh disk cache (< ttl) while retaining stale_max fallback
        with tempfile.TemporaryDirectory() as td:
            cfg = pool_feed.PoolFeedConfig(
                enabled=True,
                api_base="http://127.0.0.1:9100",
                token="tok-bb",
                ttl=300,
                stale_max=3600,
                state_dir=Path(td) / "pool-feed",
            )
            calls = []

            def _open_seq(req_url, headers=None, timeout=None):
                calls.append(req_url)
                if len(calls) == 1:
                    return _FakeJsonResponse(_sample_export_payload())
                updated = _sample_export_payload()
                updated["proxies"][0]["name"] = "skyward-hk-02"
                updated["proxies"][0]["display_name"] = "🇭🇰 HK · skyward-hk-02"
                return _FakeJsonResponse(updated)

            p1, st1, _ = pool_feed.fetch_feed(cfg, now=1000.0, urlopen=_open_seq)
            self.assertEqual(st1, "fresh")
            self.assertEqual(len(calls), 1)

            # Within TTL without force -> cache_hit, no upstream call
            p2, st2, rsn2 = pool_feed.fetch_feed(cfg, now=1050.0, urlopen=_open_seq)
            self.assertEqual((st2, rsn2), ("fresh", "cache_hit"))
            self.assertEqual(len(calls), 1)
            self.assertEqual(p2[0]["name"], p1[0]["name"])

            # Within TTL WITH force=True -> hits upstream immediately
            p3, st3, rsn3 = pool_feed.fetch_feed(cfg, now=1050.0, urlopen=_open_seq, force=True)
            self.assertEqual((st3, rsn3), ("fresh", "fetched"))
            self.assertEqual(len(calls), 2)
            self.assertEqual(p3[0]["name"], "[ip-pool] 🇭🇰 HK · skyward-hk-02")

            # On HTTP outage during force=True, still serves bounded stale cache
            p4, st4, _ = pool_feed.fetch_feed(
                cfg,
                now=1100.0,
                urlopen=lambda *_a, **_kw: (_ for _ in ()).throw(URLError("down")),
                force=True,
            )
            self.assertEqual(st4, "stale")
            self.assertEqual(p4[0]["name"], "[ip-pool] 🇭🇰 HK · skyward-hk-02")

        # 2. render_user(..., scope="full") fail-closes legacy [ip-pool] nodes & empty groups even when feed is None or all excluded
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "mango-clash.yaml"
            wl = root / "share-nodes.json"
            excl = root / "exclude.json"
            src_doc = {
                "proxies": [
                    {"name": "[自建] 🇯🇵 Tokyo-VLESS", "type": "vless", "server": "jp.example.com", "port": 443, "uuid": "u1"},
                    {
                        "name": "[ip-pool] legacy-node",
                        "type": "http",
                        "server": "10.144.144.32",
                        "port": 9101,
                        "username": "clash-export__node_legacy-node",
                        "password": "LEAKED-MASTER-PASSWORD",
                    },
                ],
                "proxy-groups": [
                    {"name": "PROXY", "type": "select", "proxies": ["AUTO", "IP-Pool", "IP-Pool · 🇭🇰 香港", "[自建] 🇯🇵 Tokyo-VLESS", "DIRECT"]},
                    {"name": "AUTO", "type": "url-test", "proxies": ["[自建] 🇯🇵 Tokyo-VLESS"]},
                    {"name": "IP-Pool", "type": "fallback", "proxies": ["[ip-pool] legacy-node"]},
                    {"name": "IP-Pool · 🇭🇰 香港", "type": "url-test", "proxies": ["[ip-pool] legacy-node"]},
                ],
                "rules": ["MATCH,PROXY"],
            }
            src.write_text(yaml.safe_dump(src_doc, allow_unicode=True), encoding="utf-8")
            wl.write_text(json.dumps(["[自建] 🇯🇵 Tokyo-VLESS"]), encoding="utf-8")
            excl.write_text(json.dumps([]), encoding="utf-8")

            user = {"id": "u1", "username": "alice", "role": "member", "credentials": {"MANGO-RELAY": {"uuid": "r1"}}}
            cfg_full = rp.RenderConfig(
                scope="full",
                subscriber_relay=True,
                owner_only_prefixes=("[owner]",),
                relay_host="relay.example.com",
                relay_port=20540,
            )

            # Case A: pool_feed_proxies=None with PoolFeedConfig(enabled=True) -> legacy stripped, empty IP-Pool collapsed
            out_none = root / "full-none.yaml"
            rp.render_user(
                src, wl, excl, out_none, None,
                user=user, cred_map=[], other_secrets=[],
                pool_feed_proxies=None, pool_feed_config=pool_feed.PoolFeedConfig(enabled=True),
                config=cfg_full,
            )
            txt_none = out_none.read_text(encoding="utf-8")
            self.assertNotIn("LEAKED-MASTER-PASSWORD", txt_none)
            self.assertNotIn("[ip-pool] legacy-node", txt_none)
            doc_none = yaml.safe_load(txt_none)
            grps_none = {g["name"]: g["proxies"] for g in doc_none["proxy-groups"]}
            self.assertNotIn("IP-Pool", grps_none)
            self.assertNotIn("IP-Pool · 🇭🇰 香港", grps_none)
            self.assertNotIn("IP-Pool", grps_none["PROXY"])
            self.assertNotIn("IP-Pool · 🇭🇰 香港", grps_none["PROXY"])

            # Case B: all feed nodes excluded by exclude.json (even when source IP-Pool was type: select) -> no ['DIRECT'] IP-Pool left
            src_sel = dict(src_doc)
            src_sel["proxy-groups"] = [
                {"name": "PROXY", "type": "select", "proxies": ["AUTO", "IP-Pool", "[自建] 🇯🇵 Tokyo-VLESS", "DIRECT"]},
                {"name": "AUTO", "type": "url-test", "proxies": ["[自建] 🇯🇵 Tokyo-VLESS"]},
                {"name": "IP-Pool", "type": "select", "proxies": ["[ip-pool] legacy-node"]},
            ]
            src.write_text(yaml.safe_dump(src_sel, allow_unicode=True), encoding="utf-8")
            excl.write_text(json.dumps(["[ip-pool] 🇭🇰 HK · only-feed-node"]), encoding="utf-8")
            out_excl = root / "full-excl.yaml"
            rp.render_user(
                src, wl, excl, out_excl, None,
                user=user, cred_map=[], other_secrets=[],
                pool_feed_proxies=[
                    {
                        "name": "[ip-pool] 🇭🇰 HK · only-feed-node",
                        "type": "socks5",
                        "server": "hk1.example.com",
                        "port": 1080,
                    },
                ],
                pool_feed_config=pool_feed.PoolFeedConfig(enabled=True),
                config=cfg_full,
            )
            txt_excl = out_excl.read_text(encoding="utf-8")
            self.assertNotIn("LEAKED-MASTER-PASSWORD", txt_excl)
            doc_excl = yaml.safe_load(txt_excl)
            grps_excl = {g["name"]: g["proxies"] for g in doc_excl["proxy-groups"]}
            self.assertNotIn("IP-Pool", grps_excl)
            self.assertNotIn("IP-Pool", grps_excl["PROXY"])

    def test_extended_eu_region_flags_and_classification(self):
        expected_region_flags = {
            "lt": "🇱🇹 立陶宛",
            "ro": "🇷🇴 罗马尼亚",
            "cz": "🇨🇿 捷克",
            "hu": "🇭🇺 匈牙利",
            "at": "🇦🇹 奥地利",
            "be": "🇧🇪 比利时",
            "dk": "🇩🇰 丹麦",
            "ie": "🇮🇪 爱尔兰",
            "pt": "🇵🇹 葡萄牙",
            "gr": "🇬🇷 希腊",
            "ua": "🇺🇦 乌克兰",
            "kz": "🇰🇿 哈萨克斯坦",
            "bd": "🇧🇩 孟加拉",
            "gt": "🇬🇹 危地马拉",
        }
        for code, tag in expected_region_flags.items():
            self.assertEqual(pool_feed._REGION_FLAGS.get(code), tag)
            formatted = pool_feed._format_proxy_name(
                {"name": "node-01", "region": code},
                pool_feed.POOL_PREFIX,
            )
            self.assertEqual(formatted, f"[ip-pool] {tag} · node-01")

        self.assertEqual(len(pool_feed._EU_FLAGS), len(pool_feed._EU_ISOS))
        expected_eu_pairs = (
            ("🇱🇹", "LT"), ("🇦🇹", "AT"), ("🇧🇪", "BE"), ("🇩🇰", "DK"),
            ("🇮🇪", "IE"), ("🇵🇹", "PT"), ("🇬🇷", "GR"), ("🇭🇺", "HU"),
            ("🇧🇬", "BG"), ("🇸🇰", "SK"), ("🇸🇮", "SI"), ("🇭🇷", "HR"),
            ("🇪🇪", "EE"),
        )
        for flag, iso in expected_eu_pairs:
            self.assertIn(flag, pool_feed._EU_FLAGS)
            self.assertIn(iso, pool_feed._EU_ISOS)
            self.assertEqual(pool_feed._FLAG_TO_REGIONAL_LABEL.get(flag), "🇪🇺 欧洲")
            self.assertEqual(pool_feed._ISO_TO_REGIONAL_LABEL.get(iso), "🇪🇺 欧洲")
            self.assertEqual(
                pool_feed._classify_proxy_region(f"[ip-pool] {flag} {iso} · edge-1"),
                "🇪🇺 欧洲",
            )
            self.assertEqual(
                pool_feed._classify_proxy_region(f"[ip-pool] 🌐 {iso} · edge-1"),
                "🇪🇺 欧洲",
            )
            self.assertEqual(
                pool_feed._classify_proxy_region(f"[ip-pool] brd-{iso}-edge-1"),
                "🇪🇺 欧洲",
            )

        # All 10 coarse Clash groups via flag emoji, ISO code, Chinese name, and fallback
        group_cases = (
            ("[ip-pool] 🇭🇰 香港 · n1", "🇭🇰 香港"),
            ("[ip-pool] 🇯🇵 日本 · n1", "🇯🇵 日本"),
            ("[ip-pool] 🇸🇬 新加坡 · n1", "🇸🇬 新加坡"),
            ("[ip-pool] 🇺🇸 美国-美西 · n1", "🇺🇸 美国"),
            ("[ip-pool] US-W · n1", "🇺🇸 美国"),
            ("[ip-pool] US-E · n1", "🇺🇸 美国"),
            ("[ip-pool] US-C · n1", "🇺🇸 美国"),
            ("[ip-pool] 🇹🇼 台湾 · n1", "🇹🇼 台湾"),
            ("[ip-pool] 🇰🇷 韩国 · n1", "🇰🇷 韩国"),
            ("[ip-pool] 🇪🇺 欧洲 · n1", "🇪🇺 欧洲"),
            ("[ip-pool] 🇷🇺 俄罗斯 · n1", "🇪🇺 欧洲"),
            ("[ip-pool] 🇹🇭 泰国 · n1", "🌏 东南亚/南亚"),
            ("[ip-pool] 🇧🇩 孟加拉 · n1", "🌏 东南亚/南亚"),
            ("[ip-pool] brd-PK-edge-1", "🌏 东南亚/南亚"),
            ("[ip-pool] 印度尼西亚 · n1", "🌏 东南亚/南亚"),
            ("[ip-pool] 🇨🇦 加拿大 · n1", "🌎 美洲"),
            ("[ip-pool] 🇬🇹 危地马拉 · n1", "🌎 美洲"),
            ("[ip-pool] brd-BR-edge-1", "🌎 美洲"),
            ("[ip-pool] 🇦🇺 澳大利亚 · n1", "🌍 其他地区"),
            ("[ip-pool] 🇰🇿 哈萨克斯坦 · n1", "🌍 其他地区"),
            ("[ip-pool] 🌐 全球 · mystery-01", "🌍 其他地区"),
            ("[ip-pool] 🌐 其他 · mystery-02", "🌍 其他地区"),
            ("[ip-pool] unrecognized-node", "🌍 其他地区"),
        )
        for sample, expected_group in group_cases:
            self.assertEqual(pool_feed._classify_proxy_region(sample), expected_group, sample)
        self.assertIsNone(pool_feed._classify_proxy_region(""))
        self.assertIsNone(pool_feed._classify_proxy_region("   "))
        self.assertIsNone(pool_feed._classify_proxy_region("[owner] 🇺🇸 US · secret"))

    def test_residential_group_dual_routing_owner_exclusion_and_display_meta(self):
        cfg = pool_feed.PoolFeedConfig(enabled=True)

        # 1. Helper accepts both [ip-pool]-prefixed and stripped names, rejects [owner]
        self.assertTrue(
            pool_feed._is_residential_proxy_name(
                "[ip-pool] 🇱🇹 LT · 🏠家宽 · brd-static-202612-lt-cancun-01"
            )
        )
        self.assertTrue(
            pool_feed._is_residential_proxy_name(
                "🇱🇹 LT · 🏠家宽 · brd-static-202612-lt-cancun-01"
            )
        )
        self.assertFalse(pool_feed._is_residential_proxy_name("[owner] 🏠家宽 · secret-01"))
        self.assertFalse(pool_feed._is_residential_proxy_name("[ip-pool] [OWNER] 🇺🇸 US · 🏠家宽 · secret-02"))
        self.assertFalse(pool_feed._is_residential_proxy_name("[ip-pool] 🇭🇰 HK · skyward-hk-01"))
        self.assertFalse(pool_feed._is_residential_proxy_name(""))

        # 2. Single residential node emits IP-Pool · 🏠 家宽 even when min_nodes=2
        single_res = [
            {
                "name": "[ip-pool] 🇱🇹 LT · 🏠家宽 · brd-static-202612-lt-cancun-01",
                "type": "socks5",
                "server": "lt1.example.com",
                "port": 1080,
            }
        ]
        single_groups = pool_feed.build_regional_groups(single_res, cfg, min_nodes=2)
        self.assertEqual([g["name"] for g in single_groups], ["IP-Pool · 🏠 家宽"])
        self.assertEqual(single_groups[0]["type"], "url-test")
        self.assertEqual(single_groups[0]["url"], "http://www.gstatic.com/generate_204")
        self.assertEqual(single_groups[0]["interval"], 300)
        self.assertEqual(single_groups[0]["tolerance"], 80)
        self.assertTrue(single_groups[0]["lazy"])
        self.assertEqual(
            single_groups[0]["proxies"],
            ["[ip-pool] 🇱🇹 LT · 🏠家宽 · brd-static-202612-lt-cancun-01"],
        )

        # 3. Dual routing + ordering + [owner] exclusion
        mixed = [
            {"name": "[ip-pool] 🇺🇸 US · 🏠家宽 · brd-us-01", "type": "socks5", "server": "us1.example.com", "port": 1080},
            {"name": "[ip-pool] 🇭🇰 HK · dc-hk-01", "type": "socks5", "server": "hk1.example.com", "port": 1080},
            {"name": "[ip-pool] 🇱🇹 LT · 🏠家宽 · brd-static-202612-lt-cancun-01", "type": "socks5", "server": "lt1.example.com", "port": 1080},
            {"name": "[ip-pool] 🇯🇵 JP · 🏠家宽 · brd-jp-01", "type": "socks5", "server": "jp1.example.com", "port": 1080},
            {"name": "[ip-pool] 🇺🇸 US · dc-us-02", "type": "socks5", "server": "us2.example.com", "port": 1080},
            {"name": "[ip-pool] 🇯🇵 JP · dc-jp-02", "type": "socks5", "server": "jp2.example.com", "port": 1080},
            {"name": "[ip-pool] 🇩🇪 DE · dc-de-01", "type": "socks5", "server": "de1.example.com", "port": 1080},
            {"name": "[ip-pool] 🇭🇰 HK · dc-hk-02", "type": "socks5", "server": "hk2.example.com", "port": 1080},
            {"name": "[owner] 🇺🇸 US · 🏠家宽 · owner-secret", "type": "socks5", "server": "own.example.com", "port": 1080},
        ]
        groups = pool_feed.build_regional_groups(mixed, cfg, min_nodes=2)
        self.assertEqual(
            [g["name"] for g in groups],
            [
                "IP-Pool · 🏠 家宽",
                "IP-Pool · 🇭🇰 香港",
                "IP-Pool · 🇯🇵 日本",
                "IP-Pool · 🇺🇸 美国",
                "IP-Pool · 🇪🇺 欧洲",
            ],
        )
        by_group = {g["name"]: g for g in groups}
        self.assertEqual(
            by_group["IP-Pool · 🏠 家宽"]["proxies"],
            [
                "[ip-pool] 🇺🇸 US · 🏠家宽 · brd-us-01",
                "[ip-pool] 🇱🇹 LT · 🏠家宽 · brd-static-202612-lt-cancun-01",
                "[ip-pool] 🇯🇵 JP · 🏠家宽 · brd-jp-01",
            ],
        )
        self.assertEqual(
            by_group["IP-Pool · 🇺🇸 美国"]["proxies"],
            [
                "[ip-pool] 🇺🇸 US · 🏠家宽 · brd-us-01",
                "[ip-pool] 🇺🇸 US · dc-us-02",
            ],
        )
        self.assertEqual(
            by_group["IP-Pool · 🇯🇵 日本"]["proxies"],
            [
                "[ip-pool] 🇯🇵 JP · 🏠家宽 · brd-jp-01",
                "[ip-pool] 🇯🇵 JP · dc-jp-02",
            ],
        )
        self.assertEqual(
            by_group["IP-Pool · 🇪🇺 欧洲"]["proxies"],
            [
                "[ip-pool] 🇱🇹 LT · 🏠家宽 · brd-static-202612-lt-cancun-01",
                "[ip-pool] 🇩🇪 DE · dc-de-01",
            ],
        )
        for g in groups:
            self.assertNotIn("[owner] 🇺🇸 US · 🏠家宽 · owner-secret", g["proxies"])

        # 4. _extract_display_meta preserves residential True/False and round-trips via fetch_feed
        meta_by_flag = pool_feed._extract_display_meta(
            {"name": "plain-node", "residential": True, "region": "us"},
            {"name": "[ip-pool] 🇺🇸 US · plain-node", "type": "socks5", "server": "1.2.3.4", "udp": True},
            "2026-12-17T00:00:00Z",
        )
        self.assertTrue(meta_by_flag["residential"])

        meta_by_name = pool_feed._extract_display_meta(
            {"name": "brd-static-202612-lt-cancun-01", "region": "lt"},
            {"name": "[ip-pool] 🇱🇹 LT · 🏠家宽 · brd-static-202612-lt-cancun-01", "type": "http", "server": "10.144.144.32", "udp": False},
            "2026-12-17T00:00:00Z",
        )
        self.assertTrue(meta_by_name["residential"])

        meta_dc = pool_feed._extract_display_meta(
            {"name": "dc-hk-01", "residential": False, "region": "hk"},
            {"name": "[ip-pool] 🇭🇰 HK · dc-hk-01", "type": "http", "server": "10.144.144.32", "udp": False},
            "2026-12-17T00:00:00Z",
        )
        self.assertFalse(meta_dc["residential"])

        with tempfile.TemporaryDirectory() as td:
            fcfg = pool_feed.PoolFeedConfig(
                enabled=True,
                api_base="http://127.0.0.1:9100",
                token="tok-res",
                state_dir=Path(td) / "pool-feed",
            )
            payload = {
                "count": 2,
                "proxies": [
                    {
                        "name": "🏠家宽 · brd-static-202612-lt-cancun-01",
                        "type": "http",
                        "server": "10.144.144.32",
                        "port": 9101,
                        "udp": False,
                        "username": "clash-export__node_lt-res-01",
                        "password": "exp_0123456789abcdef01234567",
                        "auth_scope": "pinned_export",
                        "region": "lt",
                    },
                    {
                        "name": "dc-at-01",
                        "type": "socks5",
                        "server": "at1.example.com",
                        "port": 1080,
                        "udp": True,
                        "region": "at",
                    },
                    {
                        "name": "brd-kz-01",
                        "type": "socks5",
                        "server": "kz1.example.com",
                        "port": 1080,
                        "udp": True,
                        "region": "kz",
                        "residential": True,
                    },
                ],
            }
            proxies, st, _ = pool_feed.fetch_feed(
                fcfg,
                now=1000.0,
                urlopen=lambda *_a, **_kw: _FakeJsonResponse(payload),
            )
            self.assertEqual(st, "fresh")
            self.assertEqual(
                [p["name"] for p in proxies],
                [
                    "[ip-pool] 🇱🇹 立陶宛 · 🏠家宽 · brd-static-202612-lt-cancun-01",
                    "[ip-pool] 🇦🇹 奥地利 · dc-at-01",
                    "[ip-pool] 🇰🇿 哈萨克斯坦 · 🏠家宽 · brd-kz-01",
                ],
            )
            dmeta, _, _ = pool_feed.load_display_meta(fcfg)
            self.assertTrue(
                dmeta["[ip-pool] 🇱🇹 立陶宛 · 🏠家宽 · brd-static-202612-lt-cancun-01"]["residential"]
            )
            self.assertFalse(dmeta["[ip-pool] 🇦🇹 奥地利 · dc-at-01"]["residential"])
            self.assertTrue(dmeta["[ip-pool] 🇰🇿 哈萨克斯坦 · 🏠家宽 · brd-kz-01"]["residential"])

    def test_render_user_integration_places_residential_group_first_without_dangling_refs(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "mango-clash.yaml"
            wl = root / "share-nodes.json"
            excl = root / "exclude.json"
            src_doc = {
                "proxies": [
                    {"name": "[自建] 🇭🇰 HK-Base", "type": "vless", "server": "hk-base.example.com", "port": 443, "uuid": "u1"},
                    {
                        "name": "[ip-pool] legacy-res",
                        "type": "http",
                        "server": "10.144.144.32",
                        "port": 9101,
                        "username": "clash-export__node_legacy-res",
                        "password": "LEAKED-MASTER-PASSWORD",
                    },
                ],
                "proxy-groups": [
                    {"name": "PROXY", "type": "select", "proxies": ["AUTO", "IP-Pool", "IP-Pool · 🏠 家宽", "[自建] 🇭🇰 HK-Base", "DIRECT"]},
                    {"name": "AUTO", "type": "url-test", "proxies": ["[自建] 🇭🇰 HK-Base"]},
                    {"name": "IP-Pool", "type": "fallback", "proxies": ["[ip-pool] legacy-res"]},
                    {"name": "IP-Pool · 🏠 家宽", "type": "url-test", "proxies": ["[ip-pool] legacy-res"]},
                ],
                "rules": ["MATCH,PROXY"],
            }
            src.write_text(yaml.safe_dump(src_doc, allow_unicode=True), encoding="utf-8")
            wl.write_text(json.dumps(["[自建] 🇭🇰 HK-Base"]), encoding="utf-8")
            excl.write_text(json.dumps([]), encoding="utf-8")

            pool_cfg = pool_feed.PoolFeedConfig(enabled=True)
            feed_proxies = [
                {
                    "name": "[ip-pool] 🇱🇹 LT · 🏠家宽 · brd-static-202612-lt-cancun-01",
                    "type": "http",
                    "server": "10.144.144.32",
                    "port": 9101,
                    "username": "clash-export__node_lt-res-01",
                    "password": "exp_1111111111111111",
                    "auth_scope": "pinned_export",
                },
                {
                    "name": "[ip-pool] 🇦🇹 AT · dc-at-01",
                    "type": "socks5",
                    "server": "at1.example.com",
                    "port": 1080,
                },
                {
                    "name": "[ip-pool] 🇯🇵 JP · dc-jp-01",
                    "type": "socks5",
                    "server": "jp1.example.com",
                    "port": 1080,
                },
                {
                    "name": "[ip-pool] 🇯🇵 JP · 🏠家宽 · brd-jp-02",
                    "type": "socks5",
                    "server": "jp2.example.com",
                    "port": 1080,
                },
            ]
            owner_proxies = [
                {
                    "name": "[owner] 🏠UR-家宽",
                    "type": "socks5",
                    "server": "edge1.res.example.net",
                    "port": 1080,
                },
            ]

            def _assert_valid_clash_doc(doc: dict):
                proxy_names = {p["name"] for p in doc["proxies"]}
                group_names = {g["name"] for g in doc["proxy-groups"]}
                valid_targets = proxy_names | group_names | {"DIRECT", "REJECT"}
                for g in doc["proxy-groups"]:
                    for member in g.get("proxies") or []:
                        self.assertIn(member, valid_targets, f"dangling ref {member!r} in group {g['name']!r}")
                by_name = {g["name"]: g for g in doc["proxy-groups"]}
                return proxy_names, by_name

            # Admin full scope: pool residential + owner feed stay strictly separated
            out_admin = root / "admin-full.yaml"
            admin_user = {
                "id": "u-admin",
                "username": "owner",
                "role": "admin",
                "credentials": {"MANGO-RELAY": {"uuid": "relay-uuid-admin"}},
            }
            rp.render_user(
                src, wl, excl, out_admin, None,
                user=admin_user, cred_map=[], other_secrets=[],
                owner_feed_proxies=owner_proxies,
                pool_feed_proxies=feed_proxies,
                pool_feed_config=pool_cfg,
                config=rp.RenderConfig(
                    scope="full",
                    subscriber_relay=True,
                    owner_only_prefixes=("[owner]",),
                    relay_host="relay.example.com",
                    relay_port=20540,
                ),
            )
            doc_admin = yaml.safe_load(out_admin.read_text(encoding="utf-8"))
            _, by_grp_admin = _assert_valid_clash_doc(doc_admin)
            self.assertEqual(
                by_grp_admin["PROXY"]["proxies"][:5],
                [
                    "AUTO",
                    "IP-Pool",
                    "IP-Pool · 🏠 家宽",
                    "IP-Pool · 🇯🇵 日本",
                    "IP-Pool · 🇪🇺 欧洲",
                ],
            )
            self.assertEqual(
                by_grp_admin["IP-Pool · 🏠 家宽"]["proxies"],
                [
                    "[ip-pool] 🇱🇹 LT · 🏠家宽 · brd-static-202612-lt-cancun-01",
                    "[ip-pool] 🇯🇵 JP · 🏠家宽 · brd-jp-02",
                ],
            )
            self.assertEqual(
                by_grp_admin["IP-Pool · 🇪🇺 欧洲"]["proxies"],
                [
                    "[ip-pool] 🇱🇹 LT · 🏠家宽 · brd-static-202612-lt-cancun-01",
                    "[ip-pool] 🇦🇹 AT · dc-at-01",
                ],
            )
            self.assertEqual(
                by_grp_admin["IP-Pool · 🇯🇵 日本"]["proxies"],
                [
                    "[ip-pool] 🇯🇵 JP · dc-jp-01",
                    "[ip-pool] 🇯🇵 JP · 🏠家宽 · brd-jp-02",
                ],
            )
            self.assertNotIn("[owner] 🏠UR-家宽", by_grp_admin["IP-Pool · 🏠 家宽"]["proxies"])

            # Whitelist member without relay: LT relay-pinned residential node pruned, JP public residential remains!
            out_wl = root / "member-wl.yaml"
            member_user = {
                "id": "u-mem",
                "username": "bob",
                "role": "member",
                "credentials": {},
            }
            rp.render_user(
                src, wl, excl, out_wl, None,
                user=member_user, cred_map=[], other_secrets=[],
                pool_feed_proxies=feed_proxies,
                pool_feed_config=pool_cfg,
                config=rp.RenderConfig(
                    scope="whitelist",
                    subscriber_relay=True,
                    owner_only_prefixes=("[owner]",),
                    relay_host="relay.example.com",
                    relay_port=20540,
                ),
            )
            doc_wl = yaml.safe_load(out_wl.read_text(encoding="utf-8"))
            proxy_names_wl, by_grp_wl = _assert_valid_clash_doc(doc_wl)
            self.assertNotIn("[ip-pool] 🇱🇹 LT · 🏠家宽 · brd-static-202612-lt-cancun-01", proxy_names_wl)
            self.assertEqual(
                by_grp_wl["PROXY"]["proxies"][:5],
                ["AUTO", "IP-Pool", "IP-Pool · 🏠 家宽", "IP-Pool · 🇯🇵 日本", "IP-Pool · 🇪🇺 欧洲"],
            )
            self.assertEqual(
                by_grp_wl["IP-Pool · 🏠 家宽"]["proxies"],
                ["[ip-pool] 🇯🇵 JP · 🏠家宽 · brd-jp-02"],
            )
            self.assertEqual(
                by_grp_wl["IP-Pool · 🇪🇺 欧洲"]["proxies"],
                ["[ip-pool] 🇦🇹 AT · dc-at-01"],
            )

    def test_fetch_feed_limit_zero_all_250_plus_11_groups_and_all_converters(self):
        regions_cycle = [
            "hk", "jp", "sg", "us-west", "us-east", "tw", "kr",
            "de", "lt", "ru", "th", "in", "bd", "ca", "br", "gt",
            "au", "kz", "global", "misc",
        ]
        raw_proxies = []
        for idx in range(260):
            reg = regions_cycle[idx % len(regions_cycle)]
            is_res = idx < 20
            raw_proxies.append({
                "name": f"edge-{reg}-{idx:03d}",
                "type": "socks5" if idx % 2 == 0 else "http",
                "server": f"node-{idx:03d}.example.com",
                "port": 1080 if idx % 2 == 0 else 8080,
                "udp": (idx % 2 == 0),
                "username": f"u{idx}",
                "password": f"p{idx}",
                "region": reg,
                "residential": is_res,
                "status": "healthy",
                "latency_ms": 40.0 + (idx % 50),
                "score": 90,
            })

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg = pool_feed.load_config({
                "SHARE_POOL_FEED": "1",
                "SHARE_POOL_API_BASE": "http://127.0.0.1:9100",
                "SHARE_POOL_TOKEN": "tok-all",
                "SHARE_POOL_STATE_DIR": str(root / "pool-feed"),
            })
            self.assertEqual(cfg.limit, 0)
            seen_urls = []

            def _open_260(req_url, headers=None, timeout=None):
                seen_urls.append(req_url)
                return _FakeJsonResponse({"count": len(raw_proxies), "proxies": raw_proxies})

            proxies, st, reason = pool_feed.fetch_feed(cfg, now=1000.0, urlopen=_open_260)
            self.assertEqual((st, reason), ("fresh", "fetched"))
            self.assertEqual(len(seen_urls), 1)
            self.assertIn("limit=0", seen_urls[0])
            self.assertEqual(len(proxies), 260)

            names = [p["name"] for p in proxies]
            self.assertIn("[ip-pool] 🇰🇿 哈萨克斯坦 · 🏠家宽 · edge-kz-017", names)
            self.assertIn("[ip-pool] 🇱🇹 立陶宛 · 🏠家宽 · edge-lt-008", names)
            self.assertIn("[ip-pool] 🇧🇩 孟加拉 · 🏠家宽 · edge-bd-012", names)
            self.assertIn("[ip-pool] 🇬🇹 危地马拉 · 🏠家宽 · edge-gt-015", names)
            self.assertIn("[ip-pool] 🇺🇸 美国-美西 · edge-us-west-023", names)
            self.assertIn("[ip-pool] 🌐 全球 · edge-global-038", names)
            self.assertIn("[ip-pool] 🌐 其他 · edge-misc-039", names)

            # node_regions recognizes cold Chinese regions instead of collapsing into 其他
            region_counts = {item["region"]: item["count"] for item in render_rules.node_regions(names)}
            self.assertEqual(region_counts.get("哈萨克斯坦"), 13)
            self.assertEqual(region_counts.get("立陶宛"), 13)
            self.assertEqual(region_counts.get("孟加拉"), 13)
            self.assertEqual(region_counts.get("危地马拉"), 13)

            expected_11_groups = [
                "IP-Pool · 🏠 家宽",
                "IP-Pool · 🇭🇰 香港",
                "IP-Pool · 🇯🇵 日本",
                "IP-Pool · 🇸🇬 新加坡",
                "IP-Pool · 🇺🇸 美国",
                "IP-Pool · 🇹🇼 台湾",
                "IP-Pool · 🇰🇷 韩国",
                "IP-Pool · 🇪🇺 欧洲",
                "IP-Pool · 🌏 东南亚/南亚",
                "IP-Pool · 🌎 美洲",
                "IP-Pool · 🌍 其他地区",
            ]
            reg_groups = pool_feed.build_regional_groups(proxies, cfg)
            self.assertEqual([g["name"] for g in reg_groups], expected_11_groups)

            src = root / "mango-clash.yaml"
            wl = root / "share-nodes.json"
            excl = root / "exclude.json"
            out_yaml = root / "user-260.yaml"
            src.write_text(
                yaml.safe_dump({
                    "proxies": [
                        {
                            "name": "[自建] 🇺🇸 US-Base",
                            "type": "trojan",
                            "server": "us-base.example.com",
                            "port": 443,
                            "password": "base-trojan-password",
                            "sni": "us-base.example.com",
                        },
                    ],
                    "proxy-groups": [
                        {"name": "PROXY", "type": "select", "proxies": ["AUTO", "[自建] 🇺🇸 US-Base", "DIRECT"]},
                        {"name": "AUTO", "type": "url-test", "proxies": ["[自建] 🇺🇸 US-Base"]},
                    ],
                    "rules": ["MATCH,PROXY"],
                }, allow_unicode=True),
                encoding="utf-8",
            )
            wl.write_text(json.dumps(["[自建] 🇺🇸 US-Base"]), encoding="utf-8")
            excl.write_text(json.dumps([]), encoding="utf-8")

            user = {"id": "u-all", "username": "alice", "role": "member", "credentials": {}}
            meta = rp.render_user(
                src, wl, excl, out_yaml, None,
                user=user, cred_map=[], other_secrets=[],
                pool_feed_proxies=proxies, pool_feed_config=cfg,
                config=rp.RenderConfig(scope="whitelist", subscriber_relay=False),
            )
            self.assertEqual(meta["node_count"], 261)
            doc = yaml.safe_load(out_yaml.read_text(encoding="utf-8"))
            self.assertEqual(len(doc["proxies"]), 261)
            grp_by_name = {g["name"]: g for g in doc["proxy-groups"]}
            self.assertTrue(grp_by_name["AUTO"]["lazy"])
            self.assertEqual(
                grp_by_name["PROXY"]["proxies"][:13],
                ["AUTO", "IP-Pool", *expected_11_groups],
            )
            for gname in expected_11_groups:
                self.assertIn(gname, grp_by_name)
                self.assertTrue(grp_by_name[gname]["lazy"])

            # Verify all 4 format_converters handle the 260+ proxy, 11-group Clash doc cleanly
            sb_json, sb_skipped = format_converters.to_singbox_json(doc)
            self.assertEqual(sb_skipped, [])
            sb_doc = json.loads(sb_json)
            sb_tags = {o["tag"] for o in sb_doc["outbounds"]}
            for gname in expected_11_groups:
                self.assertIn(gname, sb_tags)
            self.assertIn("[ip-pool] 🇰🇿 哈萨克斯坦 · 🏠家宽 · edge-kz-017", sb_tags)

            surge_txt, surge_skipped = format_converters.to_surge(doc)
            self.assertEqual(surge_skipped, [])
            self.assertIn("[Proxy Group]", surge_txt)
            for gname in expected_11_groups:
                self.assertIn(f"{gname} = url-test,", surge_txt)

            qx_txt, qx_skipped = format_converters.to_qx(doc)
            self.assertEqual(qx_skipped, [])
            self.assertIn("[server_local]", qx_txt)
            self.assertIn("[policy]", qx_txt)
            for gname in expected_11_groups:
                self.assertIn(f"url-latency-benchmark={gname},", qx_txt)

            uri_b64, uri_skipped = format_converters.to_uri_list(doc)
            self.assertTrue(uri_b64)
            import base64
            decoded_uris = base64.b64decode(uri_b64).decode("utf-8")
            self.assertIn("trojan://base-trojan-password@us-base.example.com:443", decoded_uris)
            self.assertEqual(len(uri_skipped), 260)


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


class UsageOutboxAndUnifiedStateTests(unittest.TestCase):
    def test_usage_outbox_api_base_fallback_and_stats(self):
        with tempfile.TemporaryDirectory() as td, patch.dict(
            os.environ,
            {
                "SHARE_USAGE_OUTBOX": "1",
                "SHARE_BACKBONE_API_BASE": "http://10.0.0.5:9100/",
                "SHARE_BACKBONE_TOKEN": "tok-bb",
            },
            clear=True,
        ):
            state = Path(td)
            cfg = usage_outbox.config(state)
            self.assertTrue(cfg.enabled)
            self.assertEqual(cfg.api_base, "http://10.0.0.5:9100")
            self.assertEqual(cfg.token, "tok-bb")
            usage_outbox.enqueue(cfg.directory, "hk-azure-1", [{"user": "mango", "up": 5, "down": 6}], source_batch_id="s1")
            qdir = cfg.directory / "quarantine"
            qdir.mkdir(parents=True, exist_ok=True)
            (qdir / "share-dead.json").write_text("{}", encoding="utf-8")
            st = usage_outbox.stats(state)
            self.assertEqual(st, {"enabled": True, "pending": 1, "quarantined": 1})

    def test_share_state_gateway_nodes_regions_and_health_unification(self):
        import share_state
        import server as srv_mod

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            clash_dir = root / "clash" / "airports"
            state_dir = root / "share"
            (state_dir / "public").mkdir(parents=True, exist_ok=True)
            (state_dir / "pool-feed").mkdir(parents=True, exist_ok=True)
            clash_dir.mkdir(parents=True, exist_ok=True)

            src_yaml = clash_dir / "mango-clash.yaml"
            src_yaml.write_text(
                yaml.safe_dump({
                    "proxies": [{"name": "[自建] 🇺🇸 US-Node", "type": "vless", "server": "198.51.100.1", "port": 443, "uuid": "u-1"}],
                    "proxy-groups": [{"name": "PROXY", "type": "select", "proxies": ["[自建] 🇺🇸 US-Node", "DIRECT"]}],
                    "rules": ["MATCH,PROXY"],
                }, allow_unicode=True),
                encoding="utf-8",
            )
            (state_dir / "share-nodes.json").write_text(json.dumps(["[自建] 🇺🇸 US-Node"]), encoding="utf-8")
            (state_dir / "exclude.json").write_text(json.dumps(["[ip-pool] 🇸🇬 SG · excluded-node"]), encoding="utf-8")
            (state_dir / "node-pool.json").write_text(json.dumps({"nodes": {}}), encoding="utf-8")
            (state_dir / "pool-dead.json").write_text(json.dumps([]), encoding="utf-8")

            pf_cfg = pool_feed.PoolFeedConfig(
                enabled=True,
                api_base="http://127.0.0.1:9100",
                token="tok-bb",
                state_dir=state_dir / "pool-feed",
            )
            export_doc = {
                "count": 3,
                "proxies": [
                    {
                        "name": "skyward-jp-01",
                        "display_name": "🇯🇵 JP · skyward-jp-01",
                        "type": "http",
                        "server": "10.144.144.32",
                        "port": 9101,
                        "udp": False,
                        "username": "clash-export__node_skyward-jp-01",
                        "password": "exp_0123456789abcdef01234567",
                        "auth_scope": "pinned_export",
                        "status": "degraded",
                        "latency_ms": 182.4,
                        "region": "jp",
                        "score": 83,
                    },
                    {
                        "name": "excluded-node",
                        "display_name": "🇸🇬 SG · excluded-node",
                        "type": "http",
                        "server": "10.144.144.32",
                        "port": 9101,
                        "udp": False,
                        "username": "clash-export__node_excluded-node",
                        "password": "exp_fedcba9876543210fedcba98",
                        "auth_scope": "pinned_export",
                        "status": "healthy",
                        "latency_ms": 95.0,
                        "region": "sg",
                        "score": 90,
                    },
                    {
                        "name": "public-socks-kr",
                        "display_name": "🇰🇷 KR · public-socks-kr",
                        "type": "socks5",
                        "server": "kr.example.com",
                        "port": 1080,
                        "udp": True,
                        "status": "healthy",
                        "latency_ms": 74.0,
                        "region": "kr",
                        "score": 92,
                    },
                ],
            }
            with patch.dict(
                os.environ,
                {
                    "SHARE_STATE_DIR": str(state_dir),
                    "SHARE_CLASH_DIR": str(root / "clash"),
                    "SHARE_SCOPE": "whitelist",
                    "SHARE_POOL_FEED": "1",
                    "SHARE_BACKBONE_TOKEN": "tok-bb",
                },
                clear=True,
            ):
                proxies, st_flag, _ = pool_feed.fetch_feed(
                    pf_cfg,
                    urlopen=lambda *_a, **_kw: _FakeJsonResponse(export_doc),
                )
                self.assertEqual(st_flag, "fresh")
                self.assertEqual(len(proxies), 3)

                st = share_state.ShareState()
                st.ensure_fresh()
                # Member with relay=True sees private relay + public socks (except exclude.json)
                rows_relay, err = st.gateway_nodes(include_owner_only=False, relay=True)
                self.assertEqual(err, "")
                by_name = {r["name"]: r for r in rows_relay}
                self.assertIn("[ip-pool] 🇯🇵 JP · skyward-jp-01", by_name)
                self.assertIn("[ip-pool] 🇰🇷 KR · public-socks-kr", by_name)
                self.assertNotIn("[ip-pool] 🇸🇬 SG · excluded-node", by_name)
                jp_row = by_name["[ip-pool] 🇯🇵 JP · skyward-jp-01"]
                self.assertEqual(jp_row["status"], "suspect")  # mapped from pool degraded
                self.assertEqual(jp_row["delay"], 182)
                self.assertEqual(jp_row["source"], "ip-pool")
                for secret_key in ("password", "username", "server", "port", "exit_ip"):
                    self.assertNotIn(secret_key, jp_row)

                # Member without relay loses private relay node
                rows_no_relay, _ = st.gateway_nodes(include_owner_only=False, relay=False)
                no_relay_names = {r["name"] for r in rows_no_relay}
                self.assertNotIn("[ip-pool] 🇯🇵 JP · skyward-jp-01", no_relay_names)
                self.assertIn("[ip-pool] 🇰🇷 KR · public-socks-kr", no_relay_names)

                # Landing regions & effective count reflect merged pool_feed
                regions = {r["region"] for r in st.landing_regions()}
                self.assertIn("日本", regions)
                self.assertIn("韩国", regions)
                self.assertEqual(st.effective_node_count(), 1 + 3)

                # Startup warm-up logs contract without error
                with patch.object(srv_mod, "STATE", st):
                    srv_mod.probe_pool_feed_at_startup()
                pf_stat = st.pool_feed_status()
                self.assertTrue(pf_stat["enabled"])
                self.assertEqual(pf_stat["contract"], "clash-export.v1")

                # invalidate_pool_feed_cache(refresh=True) bypasses BOTH in-memory memo AND < TTL disk cache
                updated_doc = {
                    "count": 1,
                    "proxies": [
                        {
                            "name": "refreshed-sg-01",
                            "display_name": "🇸🇬 SG · refreshed-sg-01",
                            "type": "socks5",
                            "server": "sg-new.example.com",
                            "port": 1080,
                            "udp": True,
                            "status": "healthy",
                            "latency_ms": 38.0,
                            "region": "sg",
                            "score": 96,
                        },
                    ],
                }
                with patch("urllib.request.urlopen", return_value=_FakeJsonResponse(updated_doc)) as m_open:
                    refreshed_stat = st.invalidate_pool_feed_cache(refresh=True)
                self.assertEqual(m_open.call_count, 1)
                self.assertEqual(refreshed_stat["status"], "fresh")
                self.assertEqual(refreshed_stat["count"], 1)
                new_proxies, _ = st._pool_feed_proxies()
                self.assertEqual([p["name"] for p in new_proxies], ["[ip-pool] 🇸🇬 SG · refreshed-sg-01"])


class PoolFeedRegressionGuardTests(unittest.TestCase):
    def test_global_misc_guards_do_not_misclassify_trailing_iso_or_commercial_global(self):
        self.assertEqual(pool_feed._classify_proxy_region("[ip-pool] 🌐 全球 · edge-IT-01"), "🌍 其他地区")
        self.assertEqual(pool_feed._classify_proxy_region("[ip-pool] 🌐 其他 · VIP-IN-2"), "🌍 其他地区")
        self.assertEqual(pool_feed._classify_proxy_region("[ip-pool] 🇪🇺 欧洲 · eu-edge-01"), "🇪🇺 欧洲")
        self.assertEqual(pool_feed._classify_proxy_region("全球加速-HK-01"), "🇭🇰 香港")

        badges = render_rules.node_regions([
            "[ip-pool] 🌐 全球 · edge-IN-01",
            "[ip-pool] 🌐 其他 · VIP-IT-2",
            "[ip-pool] 🇪🇺 欧洲 · eu-edge-01",
            "[ip-pool] brd-AT-01",
            "全球加速-HK-01",
        ])
        counts = {item["region"]: item["count"] for item in badges}
        self.assertEqual(counts, {"其他": 2, "欧洲": 1, "奥地利": 1, "香港": 1})

    def test_unique_name_collision_uses_middle_dot_and_passes_surge_and_qx(self):
        seen: set[str] = set()
        first = pool_feed._unique_name("[ip-pool] 🇭🇰 香港 · edge-01", seen)
        second = pool_feed._unique_name("[ip-pool] 🇭🇰 香港 · edge-01", seen)
        self.assertEqual(first, "[ip-pool] 🇭🇰 香港 · edge-01")
        self.assertEqual(second, "[ip-pool] 🇭🇰 香港 · edge-01 ·2")
        self.assertNotIn("#", second)

        doc = {
            "proxies": [
                {"name": first, "type": "http", "server": "198.51.100.10", "port": 8080},
                {"name": second, "type": "http", "server": "198.51.100.11", "port": 8080},
            ],
            "proxy-groups": [
                {"name": "PROXY", "type": "select", "proxies": [first, second, "DIRECT"]},
            ],
            "rules": ["MATCH,PROXY"],
        }
        surge_txt, surge_skipped = format_converters.to_surge(doc)
        qx_txt, qx_skipped = format_converters.to_qx(doc)
        self.assertEqual(surge_skipped, [])
        self.assertEqual(qx_skipped, [])
        self.assertIn(second, surge_txt)
        self.assertIn(second, qx_txt)

    def test_full_scope_defaults_auto_url_test_lazy_true_preserving_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "mango-clash.yaml"
            wl = root / "share-nodes.json"
            excl = root / "exclude.json"
            out_yaml = root / "user-full.yaml"
            src.write_text(
                yaml.safe_dump({
                    "proxies": [
                        {
                            "name": "[自建] 🇭🇰 HK-Base",
                            "type": "trojan",
                            "server": "hk-base.example.com",
                            "port": 443,
                            "password": "base-trojan-password",
                            "sni": "hk-base.example.com",
                        },
                    ],
                    "proxy-groups": [
                        {"name": "PROXY", "type": "select", "proxies": ["AUTO", "🎯Google", "[自建] 🇭🇰 HK-Base", "DIRECT"]},
                        {"name": "AUTO", "type": "url-test", "proxies": ["[自建] 🇭🇰 HK-Base"]},
                        {"name": "🎯Google", "type": "fallback", "lazy": False, "proxies": ["[自建] 🇭🇰 HK-Base"]},
                    ],
                    "rules": ["MATCH,PROXY"],
                }, allow_unicode=True),
                encoding="utf-8",
            )
            wl.write_text(json.dumps([]), encoding="utf-8")
            excl.write_text(json.dumps([]), encoding="utf-8")

            user = {"id": "u-full", "username": "bob", "role": "member", "credentials": {}}
            rp.render_user(
                src, wl, excl, out_yaml, None,
                user=user, cred_map=[], other_secrets=[],
                config=rp.RenderConfig(scope="full", subscriber_relay=False),
            )
            doc = yaml.safe_load(out_yaml.read_text(encoding="utf-8"))
            grps = {g["name"]: g for g in doc["proxy-groups"]}
            self.assertIs(grps["AUTO"]["lazy"], True)
            self.assertIs(grps["🎯Google"]["lazy"], False)


if __name__ == "__main__":
    unittest.main()
