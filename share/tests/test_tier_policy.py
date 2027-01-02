#!/usr/bin/env python3
"""Tests for free/paid user tiering, tier-policy.json isolation, and owner-only guards."""

from __future__ import annotations

import argparse
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import yaml

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent
sys.path.insert(0, str(TESTS_DIR))
sys.path.insert(0, str(ROOT / "src"))

import format_converters  # noqa: E402
import pool_feed  # noqa: E402
import render_public as rp  # noqa: E402
import render_rules  # noqa: E402
import share_state  # noqa: E402
import tokens as token_store  # noqa: E402
import users  # noqa: E402
import users_cli  # noqa: E402
from web.admin import AdminRoutesMixin  # noqa: E402


REAL_POLICY = {
    "owner_only_nodes": [
        "[自建] 🏠home-win-mesh",
    ],
    "owner_only_groups": [
        "🏠家宽",
    ],
    "limited_nodes": [
        "[自建] 🇹🇼VLESS-GCP-Taiwan-Reality",
        "[自建] 🇹🇼VLESS-GCP-Taiwan-Reality·mesh",
        "[自建] 🇺🇸VLESS-GCP-Oregon-Reality",
        "[自建] 🇺🇸VLESS-GCP-Oregon-Reality·mesh",
        "[自建] 🇺🇸PIGEONW-家宽-10",
        "[自建] 🇺🇸PIGEONW-家宽-12",
        "[自建] 🇺🇸PIGEONW-家宽-10-HK",
        "[自建] 🇺🇸PIGEONW-家宽-12-HK",
        "[自建] 🇮🇳VLESS-India-Reality",
        "[自建] 🇮🇳VLESS-India-Reality·mesh",
        "[自建] 🇨🇳VLESS-Huawei-SH-Reality",
        "[自建] 🇨🇳VLESS-Huawei-SH-Reality·mesh",
        "[自建] 🇨🇳VLESS-Tencent-SH-Reality",
        "[自建] 🇨🇳VLESS-Tencent-SH-Reality·mesh",
        "[自建] 🇺🇸Muse-VM-Reality",
        "[自建] 🇺🇸Muse-VM-Reality-mesh",
    ],
    "limited_prefixes": [],
    "limited_name_patterns": ["x10", "2x"],
    "free_specialty_groups": ["🎯Google", "gpt", "claude", "muse", "grok"],
    "free_pool_feed_mode": "non_residential",
    "free_split_youtube_to_proxy": True,
}


def _vless(name: str, server: str, port: int = 443, *, dialer: str | None = None) -> dict:
    p = {
        "name": name,
        "type": "vless",
        "server": server,
        "port": port,
        "uuid": "00000000-0000-4000-8000-000000000001",
        "tls": True,
    }
    if dialer:
        p["dialer-proxy"] = dialer
    return p


def _http_proxy(name: str, server: str, port: int = 8080, *, dialer: str | None = None,
                password: str = "exp_scoped_pw_123456") -> dict:
    p = {
        "name": name,
        "type": "http",
        "server": server,
        "port": port,
        "username": "exp_user",
        "password": password,
    }
    if dialer:
        p["dialer-proxy"] = dialer
    return p


def _build_source_doc() -> dict:
    proxies = [
        _vless("[owner] 🇭🇰VLESS-Azure-Reality", "104.208.65.233"),
        _vless("[自建] 🏠home-win-mesh", "10.144.144.10"),
        {"name": "[自建] EasyTier-mesh-socks", "type": "socks5", "server": "127.0.0.1", "port": 11080},
        _vless("[自建] 🇹🇼VLESS-GCP-Taiwan-Reality", "34.81.171.226"),
        _vless("[自建] 🇹🇼VLESS-GCP-Taiwan-Reality·mesh", "10.144.144.20", dialer="[自建] EasyTier-mesh-socks"),
        _vless("[自建] 🇺🇸VLESS-GCP-Oregon-Reality", "34.4.222.203"),
        _vless("[自建] 🇺🇸VLESS-GCP-Oregon-Reality·mesh", "10.144.144.19", dialer="[自建] EasyTier-mesh-socks"),
        _http_proxy("[自建] 🇺🇸PIGEONW-家宽-10", "23.230.200.136", dialer="[自建] 🇺🇸VLESS-GCP-Oregon-Reality"),
        _http_proxy("[自建] 🇺🇸PIGEONW-家宽-12", "23.132.180.154", dialer="[自建] 🇺🇸VLESS-GCP-Oregon-Reality"),
        _http_proxy("[自建] 🇺🇸PIGEONW-家宽-10-HK", "23.230.200.136", dialer="[自建] 🇹🇼VLESS-GCP-Taiwan-Reality"),
        _http_proxy("[自建] 🇺🇸PIGEONW-家宽-12-HK", "23.132.180.154", dialer="[自建] 🇹🇼VLESS-GCP-Taiwan-Reality"),
        _vless("[自建] 🇮🇳VLESS-India-Reality", "20.198.2.112"),
        _vless("[自建] 🇮🇳VLESS-India-Reality·mesh", "10.144.144.5", dialer="[自建] EasyTier-mesh-socks"),
        _vless("[自建] 🇨🇳VLESS-Huawei-SH-Reality", "121.36.222.101"),
        _vless("[自建] 🇨🇳VLESS-Huawei-SH-Reality·mesh", "10.144.144.9", dialer="[自建] EasyTier-mesh-socks"),
        _vless("[自建] 🇨🇳VLESS-Tencent-SH-Reality", "212.64.10.215"),
        _vless("[自建] 🇨🇳VLESS-Tencent-SH-Reality·mesh", "10.144.144.1", dialer="[自建] EasyTier-mesh-socks"),
        _vless("[share] 🇺🇸US-Vmess1(Bwh)", "64.64.234.60"),
        _vless("[share] 🇯🇵JP-Vmess1(Xtom)", "45.8.114.17"),
        _vless("[pokemon] 🇭🇰【亚洲】香港01丨V6【1x】", "ptxlv601.131497.xyz"),
        _vless("[pokemon] 🇰🇷【亚洲】韩国01三网优化 2x", "aws-kr01v4.52pokemon66.cc"),
        _vless("[x052131] 日本·东京·路线一", "tokyo1.example.com"),
        _vless("[x052131] 日本·东京·路线一 x10", "tokyo-x10.example.com"),
    ]
    groups = [
        {
            "name": "PROXY",
            "type": "select",
            "proxies": [
                "AUTO",
                "[owner] 🇭🇰VLESS-Azure-Reality",
                "[自建] 🏠home-win-mesh",
                "[自建] 🇹🇼GCP-Taiwan-梯度",
                "[自建] 🇺🇸GCP-Oregon-梯度",
                "[自建] 🇮🇳India-梯度",
                "[自建] 🇨🇳Huawei-SH-梯度",
                "[自建] 🇨🇳Tencent-SH-梯度",
                "[自建] 🇺🇸PIGEONW-家宽-10",
                "[自建] 🇺🇸PIGEONW-家宽-12",
                "[自建] 🇺🇸PIGEONW-家宽-10-HK",
                "[自建] 🇺🇸PIGEONW-家宽-12-HK",
                "[share] 🇺🇸US-Vmess1(Bwh)",
                "[share] 🇯🇵JP-Vmess1(Xtom)",
                "[pokemon] 🇭🇰【亚洲】香港01丨V6【1x】",
                "[pokemon] 🇰🇷【亚洲】韩国01三网优化 2x",
                "[x052131] 日本·东京·路线一",
                "[x052131] 日本·东京·路线一 x10",
                "DIRECT",
            ],
        },
        {
            "name": "AUTO",
            "type": "url-test",
            "url": "https://www.gstatic.com/generate_204",
            "interval": 300,
            "proxies": [
                "[自建] 🏠home-win-mesh",
                "[自建] 🇹🇼GCP-Taiwan-梯度",
                "[自建] 🇺🇸GCP-Oregon-梯度",
                "[自建] 🇮🇳India-梯度",
                "[自建] 🇺🇸PIGEONW-家宽-10",
                "[自建] 🇺🇸PIGEONW-家宽-10-HK",
                "[share] 🇺🇸US-Vmess1(Bwh)",
                "[share] 🇯🇵JP-Vmess1(Xtom)",
                "[pokemon] 🇭🇰【亚洲】香港01丨V6【1x】",
                "[pokemon] 🇰🇷【亚洲】韩国01三网优化 2x",
                "[x052131] 日本·东京·路线一",
                "[x052131] 日本·东京·路线一 x10",
            ],
        },
        {
            "name": "🎯Google",
            "type": "fallback",
            "url": "https://www.gstatic.com/generate_204",
            "interval": 300,
            "proxies": [
                "PROXY",
                "[自建] 🇹🇼GCP-Taiwan-梯度",
                "[自建] 🇺🇸GCP-Oregon-梯度",
                "[自建] 🇺🇸PIGEONW-家宽-10",
                "[自建] 🇺🇸PIGEONW-家宽-12",
                "[share] 🇺🇸US-Vmess1(Bwh)",
            ],
        },
        {
            "name": "gpt",
            "type": "fallback",
            "url": "https://www.gstatic.com/generate_204",
            "interval": 300,
            "proxies": ["PROXY", "[自建] 🇺🇸GCP-Oregon-梯度", "[share] 🇺🇸US-Vmess1(Bwh)", "[自建] 🇹🇼GCP-Taiwan-梯度"],
        },
        {
            "name": "claude",
            "type": "fallback",
            "url": "https://www.gstatic.com/generate_204",
            "interval": 300,
            "proxies": ["PROXY", "[自建] 🇺🇸GCP-Oregon-梯度", "[share] 🇺🇸US-Vmess1(Bwh)", "[自建] 🇹🇼GCP-Taiwan-梯度"],
        },
        {
            "name": "muse",
            "type": "fallback",
            "url": "https://www.gstatic.com/generate_204",
            "interval": 300,
            "proxies": ["PROXY", "[自建] 🇺🇸GCP-Oregon-梯度", "[share] 🇺🇸US-Vmess1(Bwh)", "[自建] 🇹🇼GCP-Taiwan-梯度"],
        },
        {
            "name": "grok",
            "type": "fallback",
            "url": "https://www.gstatic.com/generate_204",
            "interval": 300,
            "proxies": ["PROXY", "[自建] 🇺🇸GCP-Oregon-梯度", "[share] 🇺🇸US-Vmess1(Bwh)", "[自建] 🇹🇼GCP-Taiwan-梯度"],
        },
        {"name": "🏠家宽", "type": "select", "proxies": ["[自建] 🏠home-win-mesh", "DIRECT"]},
        {"name": "[自建] 🇹🇼GCP-Taiwan-梯度", "type": "fallback", "proxies": ["[自建] 🇹🇼VLESS-GCP-Taiwan-Reality", "[自建] 🇹🇼VLESS-GCP-Taiwan-Reality·mesh"]},
        {"name": "[自建] 🇺🇸GCP-Oregon-梯度", "type": "fallback", "proxies": ["[自建] 🇺🇸VLESS-GCP-Oregon-Reality", "[自建] 🇺🇸VLESS-GCP-Oregon-Reality·mesh"]},
        {"name": "[自建] 🇮🇳India-梯度", "type": "fallback", "proxies": ["[自建] 🇮🇳VLESS-India-Reality", "[自建] 🇮🇳VLESS-India-Reality·mesh"]},
        {"name": "[自建] 🇨🇳Huawei-SH-梯度", "type": "fallback", "proxies": ["[自建] 🇨🇳VLESS-Huawei-SH-Reality", "[自建] 🇨🇳VLESS-Huawei-SH-Reality·mesh"]},
        {"name": "[自建] 🇨🇳Tencent-SH-梯度", "type": "fallback", "proxies": ["[自建] 🇨🇳VLESS-Tencent-SH-Reality", "[自建] 🇨🇳VLESS-Tencent-SH-Reality·mesh"]},
    ]
    rules = [
        "DOMAIN,accounts.youtube.com,🎯Google",
        "DOMAIN-SUFFIX,youtube.com,🎯Google",
        "DOMAIN-SUFFIX,googlevideo.com,🎯Google",
        "DOMAIN-SUFFIX,youtu.be,🎯Google",
        "DOMAIN-SUFFIX,ggpht.com,🎯Google",
        "DOMAIN-SUFFIX,gvt1.com,🎯Google",
        "DOMAIN,ai.google.dev,🎯Google",
        "DOMAIN-SUFFIX,openai.com,gpt",
        "DOMAIN-SUFFIX,claude.ai,claude",
        "DOMAIN-SUFFIX,meta.ai,muse",
        "DOMAIN-SUFFIX,x.ai,grok",
        "DOMAIN-SUFFIX,hybgzs.com,🏠家宽",
        "GEOIP,LAN,DIRECT,no-resolve",
        "GEOIP,CN,DIRECT",
        "MATCH,PROXY",
    ]
    return {"proxies": proxies, "proxy-groups": groups, "rules": rules}


def _pool_feed_sample(*, only_residential: bool = False) -> list[dict]:
    res = [
        _http_proxy("[ip-pool] 🇺🇸 美国-美西 · 🏠家宽 · clash-6024-teleapisub-024", "10.144.144.32", 11401),
        _http_proxy("[ip-pool] 🇯🇵 日本 · 🏠家宽 · clash-6022-teleapisub-022", "10.144.144.32", 11402),
    ]
    if only_residential:
        return res
    return res + [
        _http_proxy("[ip-pool] 🇭🇰 香港 · clash-6004-teleapisub-004", "10.144.144.32", 11403),
        _http_proxy("[ip-pool] 🇹🇭 泰国 · clash-6017-teleapisub-017", "10.144.144.32", 11404),
    ]


class _FakeAdminHandler(AdminRoutesMixin):
    def __init__(self, admin_user: dict, csrf: str = "tok-csrf"):
        self._admin = admin_user
        self._csrf = csrf
        self.redirects: list[str] = []
        self.audits: list[tuple] = []
        self.sent: list[tuple] = []
        self._ctx = type("Ctx", (), {
            "pages": type("Pages", (), {
                "public_host": lambda _s: "https://example.test",
                "reveal_page": lambda _s, url, **_kw: f"<html>{url}</html>",
            })(),
        })()

    def _require_admin(self):
        return self._admin

    def _csrf_ok(self, form: dict) -> bool:
        return self._field(form, "csrf") == self._csrf

    @staticmethod
    def _field(form: dict, key: str) -> str:
        vals = form.get(key) or [""]
        return vals[0] if isinstance(vals, list) else str(vals)

    @staticmethod
    def _num(raw: str, lo: float, hi: float) -> float:
        val = float(raw) if str(raw).strip() else 0.0
        if val < lo or val > hi:
            raise ValueError("out of range")
        return val

    def _redirect(self, loc: str) -> None:
        self.redirects.append(loc)

    def _send(self, code: int, body: bytes, **_kw) -> None:
        self.sent.append((code, body))

    def _audit(self, actor: str, action: str, target: str = "", **detail) -> None:
        self.audits.append((actor, action, target, detail))


class TestUserPlanAndAdmin(unittest.TestCase):
    def test_plan_model_legacy_cli_and_admin_routes(self):
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            upath = tdir / "users.json"
            tpath = tdir / "tokens.json"
            env = {"SHARE_STATE_DIR": str(tdir)}
            with patch.dict(os.environ, env, clear=False):
                # Legacy record without plan falls back cleanly by role
                self.assertEqual(users.effective_plan({"role": "user"}), "free")
                self.assertEqual(users.effective_plan({"role": "admin"}), "paid")
                self.assertEqual(users.effective_plan(None), "free")

                admin = users.create_user(upath, "mango", "StrongPass123", role="admin", plan="free")
                self.assertEqual(admin["plan"], "paid")
                u_free = users.create_user(upath, "alice", "StrongPass123")
                self.assertEqual(u_free["plan"], "free")
                u_paid = users.create_user(upath, "bob", "StrongPass123", plan="paid")
                self.assertEqual(u_paid["plan"], "paid")

                with self.assertRaises(ValueError):
                    users.create_user(upath, "badplan", "StrongPass123", plan="vip")
                with self.assertRaises(ValueError):
                    users.set_plan(upath, u_free["id"], "enterprise")

                users.set_plan(upath, u_free["id"], "paid")
                self.assertEqual(users.effective_plan(users.find_by_id(users.load(upath), u_free["id"])), "paid")

                buf = io.StringIO()
                with redirect_stdout(buf):
                    users_cli.cmd_set_plan(argparse.Namespace(username="alice", plan="free"))
                    users_cli.cmd_list(argparse.Namespace())
                out = buf.getvalue()
                self.assertIn("[alice] plan -> free", out)
                self.assertIn("plan=free", out)
                self.assertIn("plan=paid", out)

                handler = _FakeAdminHandler(admin)
                # Create with invalid plan rejected
                handler._post_admin_create({
                    "csrf": ["tok-csrf"], "username": ["charlie"], "password": ["StrongPass123"],
                    "quota_gb": ["10"], "expire_days": ["0"], "reset_day": ["1"], "plan": ["gold"],
                })
                self.assertTrue(handler.redirects[-1].startswith("/admin?err="))

                # Create with valid plan='paid' (must NOT auto-assign unsynced MANGO-RELAY creds)
                handler._post_admin_create({
                    "csrf": ["tok-csrf"], "username": ["charlie"], "password": ["StrongPass123"],
                    "quota_gb": ["10"], "expire_days": ["0"], "reset_day": ["1"], "plan": ["paid"],
                })
                self.assertEqual(handler.sent[-1][0], 200)
                charlie = users.find_by_username(users.load(upath), "charlie")
                self.assertIsNotNone(charlie)
                self.assertEqual(charlie["plan"], "paid")
                self.assertEqual(charlie["credentials"], {})
                self.assertTrue(any(a[1] == "user.create" and a[3].get("plan") == "paid" for a in handler.audits))
                self.assertTrue(tpath.exists())
                self.assertTrue(token_store.load_cached(tpath))

                # set-plan action valid + invalid
                handler._post_admin_action(charlie["id"], {
                    "csrf": ["tok-csrf"], "action": ["set-plan"], "value": ["free"],
                })
                self.assertTrue(handler.redirects[-1].startswith("/admin?msg="))
                self.assertEqual(users.find_by_id(users.load(upath), charlie["id"])["plan"], "free")
                self.assertTrue(any(a[1] == "user.set-plan" and a[3].get("value") == "free" for a in handler.audits))

                handler._post_admin_action(charlie["id"], {
                    "csrf": ["tok-csrf"], "action": ["set-plan"], "value": ["invalid"],
                })
                self.assertTrue(handler.redirects[-1].startswith("/admin?err="))

                # Admin accounts cannot be downgraded to free (CLI/model + HTTP handler, no audit)
                with self.assertRaises(ValueError):
                    users.set_plan(upath, admin["id"], "free")
                with self.assertRaises(ValueError):
                    users.set_plan_by_name(upath, "mango", "free")
                audits_before = len(handler.audits)
                handler._post_admin_action(admin["id"], {
                    "csrf": ["tok-csrf"], "action": ["set-plan"], "value": ["free"],
                })
                self.assertTrue(handler.redirects[-1].startswith("/admin?err="))
                self.assertEqual(len(handler.audits), audits_before)
                self.assertEqual(users.find_by_id(users.load(upath), admin["id"])["plan"], "paid")


class TestTierPolicyRenderIsolation(unittest.TestCase):
    def _setup_files(self, tdir: Path, policy_data: dict | str | None = None):
        src = tdir / "mango-clash.yaml"
        src.write_text(yaml.safe_dump(_build_source_doc(), allow_unicode=True, sort_keys=False), encoding="utf-8")
        wl = tdir / "share-nodes.json"
        wl.write_text(json.dumps({"nodes": []}), encoding="utf-8")
        excl = tdir / "exclude.json"
        excl.write_text(json.dumps({"nodes": []}), encoding="utf-8")
        dead = tdir / "pool-dead.json"
        dead.write_text(json.dumps({"nodes": []}), encoding="utf-8")
        tp = tdir / "tier-policy.json"
        if isinstance(policy_data, str):
            tp.write_text(policy_data, encoding="utf-8")
        elif policy_data is not None:
            tp.write_text(json.dumps(policy_data, ensure_ascii=False), encoding="utf-8")
        return src, wl, excl, dead, tp

    def _render_for(self, tdir: Path, role: str, plan: str, pool_proxies: list[dict], *,
                    relay_cred: bool = True) -> dict:
        src, wl, excl, dead, tp = self._setup_files(tdir, REAL_POLICY)
        out = tdir / f"{role}-{plan}.yaml"
        creds = {"MANGO-RELAY": {"uuid": "relay-uuid-12345678"}} if relay_cred else {}
        cfg = rp.RenderConfig(
            scope="full",
            subscriber_relay=True,
            owner_only_prefixes=("[owner]",),
            relay_host="212.64.10.215",
            relay_mesh_host="10.144.144.1",
        )
        rp.render_user(
            src, wl, excl, out, None,
            user={"id": f"u-{role}-{plan}", "username": f"{role}_{plan}", "role": role, "plan": plan, "credentials": creds},
            cred_map=[], other_secrets=[],
            pool_dead_path=dead, tier_policy_path=tp,
            pool_feed_proxies=pool_proxies,
            pool_feed_config=pool_feed.PoolFeedConfig(enabled=True),
            config=cfg,
        )
        return yaml.safe_load(out.read_text(encoding="utf-8"))

    def test_admin_paid_free_isolation_and_converters(self):
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            pool_proxies = _pool_feed_sample()
            with patch.dict(os.environ, {"SHARE_POOL_FEED": "1"}, clear=False):
                admin_doc = self._render_for(tdir, "admin", "paid", pool_proxies)
                paid_doc = self._render_for(tdir, "user", "paid", pool_proxies)
                free_doc = self._render_for(tdir, "user", "free", pool_proxies)

            def _by_group(doc: dict) -> dict[str, dict]:
                return {g["name"]: g for g in doc["proxy-groups"]}

            # Admin keeps everything
            admin_names = {p["name"] for p in admin_doc["proxies"]}
            self.assertIn("[owner] 🇭🇰VLESS-Azure-Reality", admin_names)
            self.assertIn("[自建] 🏠home-win-mesh", admin_names)
            self.assertIn("🏠家宽", _by_group(admin_doc))
            self.assertIn("[ip-pool] 🇺🇸 美国-美西 · 🏠家宽 · clash-6024-teleapisub-024", admin_names)
            self.assertIn("DOMAIN-SUFFIX,youtube.com,🎯Google", admin_doc["rules"])

            # Paid drops [owner], 🏠home-win-mesh, 🏠家宽; keeps limited VPS, x10/2x, residential IP-Pool
            paid_names = {p["name"] for p in paid_doc["proxies"]}
            paid_groups = _by_group(paid_doc)
            self.assertNotIn("[owner] 🇭🇰VLESS-Azure-Reality", paid_names)
            self.assertNotIn("[自建] 🏠home-win-mesh", paid_names)
            self.assertNotIn("🏠家宽", paid_groups)
            self.assertFalse(any("hybgzs.com" in r for r in paid_doc["rules"]))
            self.assertIn("[自建] 🇮🇳VLESS-India-Reality", paid_names)
            self.assertIn("[x052131] 日本·东京·路线一 x10", paid_names)
            self.assertIn("[pokemon] 🇰🇷【亚洲】韩国01三网优化 2x", paid_names)
            self.assertIn("[ip-pool] 🇺🇸 美国-美西 · 🏠家宽 · clash-6024-teleapisub-024", paid_names)
            self.assertIn("IP-Pool · 🏠 家宽", paid_groups)
            self.assertIn("DOMAIN-SUFFIX,youtube.com,🎯Google", paid_doc["rules"])

            # Free isolates limited nodes from PROXY/AUTO while keeping specialty groups intact
            free_names = {p["name"] for p in free_doc["proxies"]}
            free_groups = _by_group(free_doc)
            policy = render_rules.load_tier_policy(tdir / "tier-policy.json")

            # No owner or home-win leaks
            self.assertNotIn("[owner] 🇭🇰VLESS-Azure-Reality", free_names)
            self.assertNotIn("[自建] 🏠home-win-mesh", free_names)
            self.assertNotIn("🏠家宽", free_groups)
            self.assertFalse(any("hybgzs.com" in r for r in free_doc["rules"]))

            # Unused limited nodes physically deleted (and their IPs must NOT leak into DIRECT rules)
            for gone in (
                "[自建] 🇮🇳VLESS-India-Reality",
                "[自建] 🇮🇳VLESS-India-Reality·mesh",
                "[自建] 🇨🇳VLESS-Huawei-SH-Reality",
                "[自建] 🇨🇳VLESS-Tencent-SH-Reality",
                "[自建] 🇺🇸PIGEONW-家宽-10-HK",
                "[自建] 🇺🇸PIGEONW-家宽-12-HK",
                "[x052131] 日本·东京·路线一 x10",
                "[pokemon] 🇰🇷【亚洲】韩国01三网优化 2x",
            ):
                self.assertNotIn(gone, free_names)
            self.assertNotIn("IP-CIDR,20.198.2.112/32,DIRECT,no-resolve", free_doc["rules"])
            self.assertNotIn("IP-CIDR,121.36.222.101/32,DIRECT,no-resolve", free_doc["rules"])
            # mango-relay host (212.64.10.215) stays DIRECT for relay transport
            self.assertIn("IP-CIDR,212.64.10.215/32,DIRECT,no-resolve", free_doc["rules"])
            self.assertIn("[share] 🇯🇵JP-Vmess1(Xtom)", free_names)
            self.assertIn("[pokemon] 🇭🇰【亚洲】香港01丨V6【1x】", free_names)
            self.assertIn("[x052131] 日本·东京·路线一", free_names)

            # PROXY & AUTO contain zero limited nodes or limited-only groups
            for gname in ("PROXY", "AUTO"):
                for m in free_groups[gname]["proxies"]:
                    self.assertFalse(policy.is_limited_node(m), f"{m} leaked into {gname}")
                    self.assertNotIn(m, (
                        "[自建] 🇹🇼GCP-Taiwan-梯度", "[自建] 🇺🇸GCP-Oregon-梯度",
                        "[自建] 🇮🇳India-梯度", "[自建] 🇨🇳Huawei-SH-梯度", "[自建] 🇨🇳Tencent-SH-梯度",
                    ))

            # Specialty groups keep GCP gradients + PIGEONW-10/12, hidden=True on limited gradients
            self.assertIn("[自建] 🇹🇼GCP-Taiwan-梯度", free_groups["🎯Google"]["proxies"])
            self.assertIn("[自建] 🇺🇸GCP-Oregon-梯度", free_groups["🎯Google"]["proxies"])
            self.assertIn("[自建] 🇺🇸PIGEONW-家宽-10", free_groups["🎯Google"]["proxies"])
            self.assertIn("[自建] 🇺🇸PIGEONW-家宽-12", free_groups["🎯Google"]["proxies"])
            self.assertTrue(free_groups["[自建] 🇹🇼GCP-Taiwan-梯度"].get("hidden"))
            self.assertTrue(free_groups["[自建] 🇺🇸GCP-Oregon-梯度"].get("hidden"))
            for grp_name in ("gpt", "claude", "muse", "grok"):
                self.assertIn("[自建] 🇺🇸GCP-Oregon-梯度", free_groups[grp_name]["proxies"])
                self.assertIn("[自建] 🇹🇼GCP-Taiwan-梯度", free_groups[grp_name]["proxies"])

            # Unused limited gradient groups removed
            for gone_grp in ("[自建] 🇮🇳India-梯度", "[自建] 🇨🇳Huawei-SH-梯度", "[自建] 🇨🇳Tencent-SH-梯度"):
                self.assertNotIn(gone_grp, free_groups)

            # YouTube / bulk CDN media split to PROXY; accounts.youtube.com stays in 🎯Google
            self.assertIn("DOMAIN-SUFFIX,youtube.com,PROXY", free_doc["rules"])
            self.assertIn("DOMAIN-SUFFIX,googlevideo.com,PROXY", free_doc["rules"])
            self.assertIn("DOMAIN-SUFFIX,youtu.be,PROXY", free_doc["rules"])
            self.assertIn("DOMAIN-SUFFIX,ggpht.com,PROXY", free_doc["rules"])
            self.assertIn("DOMAIN-SUFFIX,gvt1.com,PROXY", free_doc["rules"])
            self.assertIn("DOMAIN,accounts.youtube.com,🎯Google", free_doc["rules"])

            # IP-Pool keeps only non-residential for free
            self.assertIn("IP-Pool", free_groups)
            self.assertNotIn("IP-Pool · 🏠 家宽", free_groups)
            self.assertNotIn("[ip-pool] 🇺🇸 美国-美西 · 🏠家宽 · clash-6024-teleapisub-024", free_names)
            self.assertIn("[ip-pool] 🇭🇰 香港 · clash-6004-teleapisub-004", free_names)

            # Zero dangling references across all proxy-groups
            valid_refs = free_names | set(free_groups) | {"DIRECT", "REJECT"}
            for g in free_doc["proxy-groups"]:
                for m in g["proxies"]:
                    self.assertIn(m, valid_refs, f"dangling ref {m} in {g['name']}")

            # All 4 format converters succeed on free YAML
            self.assertTrue(format_converters.to_singbox_json(free_doc)[0])
            self.assertTrue(format_converters.to_surge(free_doc)[0])
            self.assertTrue(format_converters.to_qx(free_doc)[0])
            self.assertTrue(format_converters.to_uri_list(free_doc)[0])

    def test_free_when_all_pool_feed_nodes_are_residential(self):
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            with patch.dict(os.environ, {"SHARE_POOL_FEED": "1"}, clear=False):
                doc = self._render_for(tdir, "user", "free", _pool_feed_sample(only_residential=True))
            groups = {g["name"]: g for g in doc["proxy-groups"]}
            names = {p["name"] for p in doc["proxies"]}
            self.assertNotIn("IP-Pool", groups)
            self.assertNotIn("IP-Pool · 🏠 家宽", groups)
            self.assertFalse(any(n.startswith("[ip-pool]") for n in names))
            valid_refs = names | set(groups) | {"DIRECT", "REJECT"}
            for g in doc["proxy-groups"]:
                for m in g["proxies"]:
                    self.assertIn(m, valid_refs)

    def test_malformed_tier_policy_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            _, _, _, _, tp = self._setup_files(tdir, "{not-valid-json")
            with self.assertRaises(ValueError):
                render_rules.load_tier_policy(tp)
            tp.write_text(json.dumps({"free_pool_feed_mode": "unknown"}), encoding="utf-8")
            with self.assertRaises(ValueError):
                render_rules.load_tier_policy(tp)

    def test_full_mirror_strips_owner_only_and_check_leaks_flags_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            src, wl, excl, dead, tp = self._setup_files(tdir, REAL_POLICY)
            out = tdir / "public" / "mango-share.yaml"
            meta = tdir / "public" / "mango-share.meta.json"
            out.parent.mkdir(parents=True, exist_ok=True)
            cfg = rp.RenderConfig(scope="full", owner_only_prefixes=("[owner]",))
            rp.render(src, wl, excl, out, meta, pool_dead_path=dead, tier_policy_path=tp, config=cfg)
            rendered = out.read_text(encoding="utf-8")
            self.assertNotIn("[自建] 🏠home-win-mesh", rendered)
            self.assertNotIn("🏠家宽", rendered)
            self.assertNotIn("hybgzs.com", rendered)
            policy = render_rules.load_tier_policy(tp)
            src_doc = yaml.safe_load(src.read_text(encoding="utf-8"))
            self.assertEqual(
                rp.check_leaks(rendered, [], src_doc["proxies"], scope="full", tier_policy=policy),
                [],
            )
            bad = rp.check_leaks(
                src.read_text(encoding="utf-8"), [], src_doc["proxies"], scope="full", tier_policy=policy
            )
            self.assertIn("owner-only-node:[自建] 🏠home-win-mesh", bad)
            self.assertIn("owner-only-group:🏠家宽", bad)

    def test_full_mirror_fails_closed_if_kept_proxy_dials_owner_only_node(self):
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            src, wl, excl, dead, tp = self._setup_files(tdir, REAL_POLICY)
            doc = yaml.safe_load(src.read_text(encoding="utf-8"))
            doc["proxies"].append(_http_proxy("[自建] Chained-To-Home", "8.8.8.8", dialer="[自建] 🏠home-win-mesh"))
            src.write_text(yaml.safe_dump(doc, allow_unicode=True, sort_keys=False), encoding="utf-8")
            out = tdir / "public" / "mango-share.yaml"
            meta = tdir / "public" / "mango-share.meta.json"
            out.parent.mkdir(parents=True, exist_ok=True)
            cfg = rp.RenderConfig(scope="full", owner_only_prefixes=("[owner]",))
            with self.assertRaises(ValueError):
                rp.render(src, wl, excl, out, meta, pool_dead_path=dead, tier_policy_path=tp, config=cfg)

    def test_free_user_without_relay_creds_and_transitive_dialer_taint(self):
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            src, wl, excl, dead, tp = self._setup_files(tdir, REAL_POLICY)
            doc = yaml.safe_load(src.read_text(encoding="utf-8"))
            doc["proxies"].append(_http_proxy("[自建] Unlisted-Via-India", "198.51.100.10", dialer="[自建] 🇮🇳VLESS-India-Reality"))
            doc["proxies"].append(_http_proxy("[自建] Unlisted-Via-Oregon", "198.51.100.11", dialer="[自建] 🇺🇸VLESS-GCP-Oregon-Reality"))
            for g in doc["proxy-groups"]:
                if g["name"] in ("PROXY", "AUTO"):
                    g["proxies"].extend(["[自建] Unlisted-Via-India", "[自建] Unlisted-Via-Oregon"])
            src.write_text(yaml.safe_dump(doc, allow_unicode=True, sort_keys=False), encoding="utf-8")

            out = tdir / "free-no-relay.yaml"
            cfg = rp.RenderConfig(
                scope="full",
                subscriber_relay=True,
                owner_only_prefixes=("[owner]",),
                relay_host="212.64.10.215",
                relay_mesh_host="10.144.144.1",
            )
            with patch.dict(os.environ, {"SHARE_POOL_FEED": "1"}, clear=False):
                rp.render_user(
                    src, wl, excl, out, None,
                    user={"id": "u-new", "username": "newfree", "role": "user", "plan": "free", "credentials": {}},
                    cred_map=[], other_secrets=[],
                    pool_dead_path=dead, tier_policy_path=tp,
                    pool_feed_proxies=_pool_feed_sample(),
                    pool_feed_config=pool_feed.PoolFeedConfig(enabled=True),
                    config=cfg,
                )
            free_doc = yaml.safe_load(out.read_text(encoding="utf-8"))
            free_names = {p["name"] for p in free_doc["proxies"]}
            free_groups = {g["name"]: g for g in free_doc["proxy-groups"]}
            # Unlisted proxies chained via limited VPS are tainted & dropped cleanly
            self.assertNotIn("[自建] Unlisted-Via-India", free_names)
            self.assertNotIn("[自建] Unlisted-Via-Oregon", free_names)
            self.assertNotIn("[自建] 🇮🇳VLESS-India-Reality", free_names)
            # Zero dangling dialer-proxy or group references
            for p in free_doc["proxies"]:
                dp = p.get("dialer-proxy")
                if dp:
                    self.assertIn(dp, free_names | set(free_groups))
            valid_refs = free_names | set(free_groups) | {"DIRECT", "REJECT"}
            for g in free_doc["proxy-groups"]:
                for m in g["proxies"]:
                    self.assertIn(m, valid_refs, f"dangling ref {m} in {g['name']}")
            # Public specialty groups still intact
            self.assertIn("[自建] 🇹🇼VLESS-GCP-Taiwan-Reality", free_groups["[自建] 🇹🇼GCP-Taiwan-梯度"]["proxies"])
            self.assertIn("[自建] 🇺🇸PIGEONW-家宽-10", free_groups["🎯Google"]["proxies"])

    def test_share_state_cache_invalidation_and_gateway_nodes_filtering(self):
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            src, wl, excl, dead, tp = self._setup_files(tdir, REAL_POLICY)
            pub = tdir / "public"
            pub.mkdir(parents=True, exist_ok=True)
            (tdir / "users.json").write_text("[]", encoding="utf-8")
            env = {
                "SHARE_STATE_DIR": str(tdir),
                "SHARE_SCOPE": "full",
                "SHARE_SUBSCRIBER_RELAY": "1",
                "SHARE_RELAY_HOST": "212.64.10.215",
                "SHARE_OWNER_ONLY_PREFIXES": "[owner]",
                "SHARE_POOL_FEED": "1",
            }
            with patch.dict(os.environ, env, clear=False), \
                 patch.object(rp, "SUBSCRIBER_RELAY", True), \
                 patch.object(rp, "OWNER_ONLY_PREFIXES", ("[owner]",)):
                st = share_state.ShareState()
                st.paths = {
                    **st.paths,
                    "state": tdir,
                    "source": src,
                    "share_nodes": wl,
                    "exclude": excl,
                    "pool_dead": dead,
                    "tier_policy": tp,
                    "out": pub / "mango-share.yaml",
                    "meta": pub / "mango-share.meta.json",
                }
                pool_sample = _pool_feed_sample()
                with patch.object(st, "_pool_feed_proxies", return_value=(pool_sample, pool_feed.PoolFeedConfig(enabled=True))), \
                     patch.object(pool_feed, "load_display_meta", return_value=({}, "2027-01-02T00:00:00Z", "clash-export.v1")):
                    u = {"id": "u-test", "username": "tester", "role": "user", "plan": "free",
                         "credentials": {"MANGO-RELAY": {"uuid": "relay-uuid-12345678"}}}
                    p1, sha_free = st.ensure_user_fresh(u)
                    doc_free = yaml.safe_load(p1.read_text(encoding="utf-8"))
                    self.assertNotIn("[自建] 🇮🇳VLESS-India-Reality", {p["name"] for p in doc_free["proxies"]})

                    # Switching plan invalidates per-user cache immediately
                    u["plan"] = "paid"
                    p2, sha_paid = st.ensure_user_fresh(u)
                    self.assertNotEqual(sha_free, sha_paid)
                    doc_paid = yaml.safe_load(p2.read_text(encoding="utf-8"))
                    self.assertIn("[自建] 🇮🇳VLESS-India-Reality", {p["name"] for p in doc_paid["proxies"]})

                    # Editing tier-policy.json invalidates cache immediately
                    u["plan"] = "free"
                    _, sha_free_again = st.ensure_user_fresh(u)
                    self.assertEqual(sha_free_again, sha_free)
                    modified = dict(REAL_POLICY, free_pool_feed_mode="none")
                    tp.write_text(json.dumps(modified, ensure_ascii=False), encoding="utf-8")
                    p3, sha_policy_mod = st.ensure_user_fresh(u)
                    self.assertNotEqual(sha_policy_mod, sha_free)
                    doc_mod = yaml.safe_load(p3.read_text(encoding="utf-8"))
                    self.assertFalse(any(p["name"].startswith("[ip-pool]") for p in doc_mod["proxies"]))

                    # Restore policy for gateway_nodes test
                    tp.write_text(json.dumps(REAL_POLICY, ensure_ascii=False), encoding="utf-8")
                    fake_snap = {
                        "[owner] 🇭🇰VLESS-Azure-Reality": {"status": "alive", "delay": 50, "probed": True},
                        "[自建] 🏠home-win-mesh": {"status": "alive", "delay": 30, "probed": True},
                        "[自建] 🇮🇳VLESS-India-Reality": {"status": "alive", "delay": 80, "probed": True},
                        "[x052131] 日本·东京·路线一 x10": {"status": "alive", "delay": 60, "probed": True},
                        "[share] 🇺🇸US-Vmess1(Bwh)": {"status": "alive", "delay": 120, "probed": True},
                    }
                    with patch.object(st.pool, "snapshot", return_value=fake_snap):
                        rows_free, _ = st.gateway_nodes(include_owner_only=False, relay=True, plan="free")
                        names_free = {r["name"] for r in rows_free}
                        self.assertNotIn("[owner] 🇭🇰VLESS-Azure-Reality", names_free)
                        self.assertNotIn("[自建] 🏠home-win-mesh", names_free)
                        self.assertNotIn("[自建] 🇮🇳VLESS-India-Reality", names_free)
                        self.assertNotIn("[x052131] 日本·东京·路线一 x10", names_free)
                        self.assertNotIn("[ip-pool] 🇺🇸 美国-美西 · 🏠家宽 · clash-6024-teleapisub-024", names_free)
                        self.assertIn("[ip-pool] 🇭🇰 香港 · clash-6004-teleapisub-004", names_free)
                        self.assertIn("[share] 🇺🇸US-Vmess1(Bwh)", names_free)

                        rows_paid, _ = st.gateway_nodes(include_owner_only=False, relay=True, plan="paid")
                        names_paid = {r["name"] for r in rows_paid}
                        self.assertNotIn("[owner] 🇭🇰VLESS-Azure-Reality", names_paid)
                        self.assertNotIn("[自建] 🏠home-win-mesh", names_paid)
                        self.assertIn("[自建] 🇮🇳VLESS-India-Reality", names_paid)
                        self.assertIn("[x052131] 日本·东京·路线一 x10", names_paid)
                        self.assertIn("[ip-pool] 🇺🇸 美国-美西 · 🏠家宽 · clash-6024-teleapisub-024", names_paid)


if __name__ == "__main__":
    unittest.main()
