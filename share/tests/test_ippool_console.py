"""Tests for the isolated admin-only /ippool console and /ippool/api/* BFF."""

from __future__ import annotations

import importlib
import json
import os
import re
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent
SRC = ROOT / "src"


def _ensure_paths() -> None:
    for p in (str(SRC), str(TESTS_DIR)):
        if p not in sys.path:
            sys.path.insert(0, p)


class _NoRedir(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, hdrs, newurl):
        return None


class IpPoolConsoleTests(unittest.TestCase):
    def setUp(self) -> None:
        _ensure_paths()
        import pool_admin
        import server as srv_mod
        import users
        import yaml

        pool_admin.clear_public_showcase_cache()

        self._old_env = {
            k: os.environ.get(k)
            for k in (
                "SHARE_STATE_DIR",
                "SHARE_CLASH_DIR",
                "SHARE_PUBLIC_HOST",
                "SHARE_POOL_ADMIN_TOKEN",
                "SHARE_BACKBONE_TOKEN",
            )
        }
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        os.environ["SHARE_STATE_DIR"] = str(self.root)
        os.environ["SHARE_CLASH_DIR"] = str(self.root)
        os.environ["SHARE_PUBLIC_HOST"] = "http://127.0.0.1.local"
        os.environ["SHARE_POOL_ADMIN_TOKEN"] = "pool-admin-secret"
        os.environ["SHARE_BACKBONE_TOKEN"] = "pool-bb-secret"

        clash = self.root / "airports"
        clash.mkdir(parents=True)
        (clash / "mango-clash.yaml").write_text(
            yaml.safe_dump({"proxies": [], "proxy-groups": [], "rules": []}),
            encoding="utf-8",
        )
        (self.root / "share-nodes.json").write_text("[]", encoding="utf-8")
        (self.root / "exclude.json").write_text("[]", encoding="utf-8")

        importlib.reload(srv_mod)
        srv_mod.constant_delay = lambda: None
        self.srv_mod = srv_mod
        self.users_mod = users

        self.admin = users.create_user(users.users_file(), "admin1", "adminpass123", role="admin")
        self.member = users.create_user(users.users_file(), "member1", "memberpass123", role="user")
        secret = users.load_secret()
        self.admin_tok = users.issue_session(secret, self.admin["id"], ttl=3600, epoch=0)
        self.member_tok = users.issue_session(secret, self.member["id"], ttl=3600, epoch=0)
        self.csrf_tok = users.new_csrf_token()

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv_mod.Handler)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tearDown(self) -> None:
        import pool_admin

        pool_admin.clear_public_showcase_cache()
        self.httpd.shutdown()
        self.httpd.server_close()
        for k, v in self._old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        importlib.reload(self.srv_mod)
        self.tmp.cleanup()

    def _req(
        self,
        path: str,
        *,
        cookie: str = "",
        json_body: dict | None = None,
        csrf: str = "",
    ):
        opener = urllib.request.build_opener(_NoRedir())
        hdrs = {}
        if cookie:
            hdrs["Cookie"] = cookie
        if csrf:
            hdrs["X-CSRF-Token"] = csrf
        data = None
        if json_body is not None:
            data = json.dumps(json_body).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=data,
            headers=hdrs,
            method="POST" if data is not None else "GET",
        )
        try:
            with opener.open(req, timeout=5) as resp:
                return resp.status, resp.headers, resp.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read()

    def _admin_cookie(self, with_csrf: bool = True) -> str:
        c = f"{self.users_mod.SESSION_COOKIE}={self.admin_tok}"
        if with_csrf:
            c += f"; {self.users_mod.CSRF_COOKIE}={self.csrf_tok}"
        return c

    def _member_cookie(self) -> str:
        return f"{self.users_mod.SESSION_COOKIE}={self.member_tok}; {self.users_mod.CSRF_COOKIE}={self.csrf_tok}"

    def _assert_no_admin_ippool_chunk(self, html_str: str) -> None:
        self.assertNotRegex(html_str, r"chunk-page-ippool(?:-[0-9a-f]+)?\.js")
        self.assertNotRegex(html_str, r"chunk-page-admin(?:-[0-9a-f]+)?\.js")

    def test_strict_anon_and_member_isolation(self):
        import pool_admin

        poisoned_summary = {
            "generated_at": "2026-12-16T18:00:00Z",
            "pool_health": {
                "total_nodes": 50,
                "by_status": {"healthy": 40, "degraded": 3, "half_open": 2, "dead": 5},
            },
            "regions": {
                "hk": {"total": 20, "healthy": 18, "avg_latency_ms": 38.0},
                "cn": {"total": 5, "healthy": 5, "avg_latency_ms": 10.0},
            },
            "egress_types": {"clash_proxy": 40, "secret_vendor_xyz": 10},
            "share_export": {
                "count": 18,
                "limit": 100,
                "eligible": 40,
                "qualified": 30,
                "membership_hash": "secret-hash-123",
                "regions": {"hk": 10, "cn": 2},
                "share_allow_nodes": ["clash-secret-allow-1"],
                "share_deny_nodes": ["clash-secret-deny-1"],
                "selected_nodes": [
                    {"name": "clash-secret-node", "exit_ip": "198.51.100.77"}
                ],
            },
            "bindings": {
                "total": 12,
                "by_service": {"cpa": 4, "grok2api": 5, "zcode-hub": 3},
            },
            "subscriptions": [{"slot": 48, "env_key": "SUB48_URL", "url_masked": "https://sub.secret/****"}],
            "quarantines": {"active_nodes": 1, "by_service": {"grok2api": 1}},
            "backbone": {"entries_total": 2},
            "health_events": {"recent": [{"name": "clash-secret-node"}]},
            "circuit_opens": [1, 2],
        }

        def _fake_public(cfg, method, path, **kw):
            if path.startswith("/v1/observability/summary"):
                return 200, poisoned_summary
            raise AssertionError(f"unexpected upstream path for public view: {path}")

        with mock.patch.object(pool_admin, "_pool_request", side_effect=_fake_public):
            # Anonymous GET /ippool -> 200 ippool-public (NO csrf, NO admin chunk, NO secrets)
            st_anon_page, _, raw_anon = self._req("/ippool")
            self.assertEqual(st_anon_page, 200)
            anon_html = raw_anon.decode("utf-8")
            m_anon = re.search(r'<script id="mc-bootstrap" type="application/json">(.*?)</script>', anon_html, re.S)
            self.assertIsNotNone(m_anon)
            anon_boot = json.loads(m_anon.group(1))
            self.assertEqual(anon_boot["page"], "ippool-public")
            self.assertEqual(anon_boot["role"], "anon")
            self.assertEqual(anon_boot["logoutCsrf"], "")
            self.assertNotIn("csrf", anon_boot)
            self.assertNotIn("actor", anon_boot)
            self.assertNotIn("overview", anon_boot)
            self._assert_no_admin_ippool_chunk(anon_html)
            for forbidden in (
                "cpa", "grok2api", "zcode-hub", "SUB48_URL", "share_allow_nodes",
                "selected_nodes", "exit_ip", "circuit_opens", "url_masked", "secret_vendor_xyz",
            ):
                self.assertNotIn(forbidden, anon_html)
            self.assertFalse(any(r.get("code") == "cn" for r in anon_boot["showcase"]["regions"]))

            # Member GET /ippool -> 200 ippool-public (logoutCsrf only, NO write csrf, NO admin chunk)
            st_mem_page, _, raw_mem = self._req("/ippool", cookie=self._member_cookie())
            self.assertEqual(st_mem_page, 200)
            mem_html = raw_mem.decode("utf-8")
            m_mem = re.search(r'<script id="mc-bootstrap" type="application/json">(.*?)</script>', mem_html, re.S)
            self.assertIsNotNone(m_mem)
            mem_boot = json.loads(m_mem.group(1))
            self.assertEqual(mem_boot["page"], "ippool-public")
            self.assertEqual(mem_boot["role"], "user")
            self.assertEqual(mem_boot["logoutCsrf"], self.csrf_tok)
            self.assertNotIn("csrf", mem_boot)
            self.assertNotIn("actor", mem_boot)
            self.assertNotIn("overview", mem_boot)
            self._assert_no_admin_ippool_chunk(mem_html)

        # /admin/pool remains strictly admin-only: 303 /login (anon), 303 /dashboard?err= (member)
        st_ap_anon, hdrs_ap_anon, _ = self._req("/admin/pool")
        self.assertEqual(st_ap_anon, 303)
        self.assertEqual(hdrs_ap_anon.get("Location"), "/login")

        st_ap_mem, hdrs_ap_mem, _ = self._req("/admin/pool", cookie=self._member_cookie())
        self.assertEqual(st_ap_mem, 303)
        self.assertIn("/dashboard?err=", hdrs_ap_mem.get("Location") or "")

        # Admin API routes: 401 for anon, 403 for member
        for p in (
            "/ippool/api/overview",
            "/ippool/api/nodes",
            "/ippool/api/trends",
            "/ippool/api/jobs",
            "/ippool/api/quarantines",
        ):
            st_anon, _, _ = self._req(p)
            self.assertEqual(st_anon, 401, p)
            st_mem, _, _ = self._req(p, cookie=self._member_cookie())
            self.assertEqual(st_mem, 403, p)

        for p, body in (
            ("/ippool/api/subscriptions/refresh", {"target": "sub"}),
            ("/ippool/api/subscriptions/hygiene", {"dry_run": True}),
            ("/ippool/api/nodes/share-policy", {"name": "n1", "policy": "allow"}),
            ("/ippool/api/nodes/probe", {"name": "n1"}),
            ("/ippool/api/pool-feed/sync", {}),
        ):
            st_post_anon, _, _ = self._req(p, csrf=self.csrf_tok, json_body=body)
            self.assertEqual(st_post_anon, 401, p)
            st_post_mem, _, _ = self._req(
                p,
                cookie=self._member_cookie(),
                csrf=self.csrf_tok,
                json_body=body,
            )
            self.assertEqual(st_post_mem, 403, p)

    def test_csrf_enforced_and_admin_page_renders_bootstrap(self):
        import pool_admin

        with mock.patch.object(pool_admin, "_pool_request") as m_req:
            def _fake(cfg, method, path, **kw):
                if path.startswith("/v1/observability/summary"):
                    return 200, {
                        "pool_health": {"total_nodes": 10, "by_status": {"healthy": 8, "dead": 2}, "share_mapped": {"alive": 8, "dead": 2}},
                        "regions": {"hk": {"total": 10, "healthy": 8, "avg_latency_ms": 40.0}},
                        "egress_types": {"clash_proxy": 10},
                        "tiers": {"standard": 10},
                        "share_export": {"count": 4, "eligible": 8, "qualified": 4, "generation": 5, "membership_hash": "h1", "regions": {"hk": 4}, "share_allow_nodes": [], "share_deny_nodes": []},
                        "bindings": {"total": 20, "by_region": {"hk": 20}},
                        "quarantines": {"active_nodes": 0, "by_service": {}},
                        "backbone": {"entries_total": 1, "entries_published": 1, "latency_pairs": 1, "reconcile": None},
                        "health_events": {"buffered": 0, "capacity": 500, "counts_by_source": {}, "recent": []},
                    }
                if path == "/v1/subscriptions":
                    return 200, {"contract_version": "subscriptions.v1", "summary": {"total_sources": 1}, "maintenance_policy": {}, "sources": [], "available_relays": []}
                if path == "/v1/subscriptions/jobs":
                    return 200, {"running": False, "active_job": None, "jobs": [], "cron_log_tail": []}
                return 200, {}

            m_req.side_effect = _fake

            # Admin GET /ippool and /admin/pool redirect to unified /admin tabs (safe allowlist)
            for req_path, expected_loc in (
                ("/ippool", "/admin?tab=overview"),
                ("/ippool?tab=overview", "/admin?tab=overview"),
                ("/ippool?tab=subscriptions", "/admin?tab=subscriptions"),
                ("/ippool?tab=automation", "/admin?tab=automation"),
                ("/ippool?tab=share", "/admin?tab=share"),
                ("/ippool?tab=diagnostics", "/admin?tab=diagnostics"),
                ("/ippool?tab=showcase", "/admin?tab=showcase"),
                ("/ippool?tab=ippool", "/admin?tab=overview"),
                ("/ippool?tab=users", "/admin"),
                ("/ippool?tab=https://evil.test", "/admin?tab=overview"),
                ("/ippool?tab=evil", "/admin?tab=overview"),
                ("/admin/pool", "/admin?tab=overview"),
                ("/admin/pool?tab=share", "/admin?tab=share"),
                ("/admin/pool?tab=users", "/admin"),
                ("/admin/pool?tab=https://evil.test", "/admin?tab=overview"),
            ):
                st_redir, hdrs_redir, _ = self._req(req_path, cookie=self._admin_cookie())
                self.assertEqual(st_redir, 303, req_path)
                self.assertEqual(hdrs_redir.get("Location"), expected_loc, req_path)

            # Admin GET /admin renders bootstrap with page="admin", CSRF token, and zero chunk-page-ippool preload
            st_admin, _, raw_admin = self._req("/admin", cookie=self._admin_cookie())
            self.assertEqual(st_admin, 200)
            admin_html = raw_admin.decode("utf-8")
            self.assertIn('"page":"admin"', admin_html)
            m_boot = re.search(
                r'<script id="mc-bootstrap" type="application/json">(.*?)</script>',
                admin_html,
                re.S,
            )
            self.assertIsNotNone(m_boot)
            admin_boot = json.loads(m_boot.group(1))
            self.assertEqual(admin_boot["page"], "admin")
            self.assertEqual(admin_boot["csrf"], self.csrf_tok)
            preload_hrefs = re.findall(r'<link rel="modulepreload" href="([^"]+)"', admin_html)
            self.assertFalse(
                any(re.search(r"chunk-page-ippool(?:-[0-9a-f]+)?\.js", href) for href in preload_hrefs),
                preload_hrefs,
            )

            # Admin GET /ippool/api/overview fetches summary/subscriptions/jobs and returns can_manage=true
            st_ov, _, raw_ov = self._req("/ippool/api/overview", cookie=self._admin_cookie())
            self.assertEqual(st_ov, 200)
            ov = json.loads(raw_ov.decode("utf-8"))
            self.assertTrue(ov["ok"])
            self.assertIs(ov["can_manage"], True)
            self.assertEqual(ov["subscriptions"]["contract_version"], "subscriptions.v1")
            self.assertEqual(ov["jobs"]["running"], False)
            called_paths = [c.args[2] for c in m_req.call_args_list]
            self.assertTrue(any(p.startswith("/v1/observability/summary") for p in called_paths), called_paths)
            self.assertIn("/v1/subscriptions", called_paths)
            self.assertIn("/v1/subscriptions/jobs", called_paths)

        # POST without CSRF header fails 403
        st_nocsrf, _, _ = self._req(
            "/ippool/api/pool-feed/sync",
            cookie=self._admin_cookie(),
            json_body={},
        )
        self.assertEqual(st_nocsrf, 403)

    def test_bff_subscription_create_probe_all_and_share_policy_sync(self):
        import pool_admin

        raw_secret_url = "https://vendor.example.test/sub?token=NEVER_LOG_ME_SECRET_999"
        calls = []

        def _fake(cfg, method, path, **kw):
            calls.append((method, path, kw.get("body")))
            if path == "/v1/subscriptions" and method == "POST":
                return 201, {
                    "contract_version": "subscriptions.v1",
                    "source": {
                        "slot": 43,
                        "env_key": "SUB43_URL",
                        "tag": "s43",
                        "enabled": True,
                        "url_masked": "https://vendor.example.test/••••#123456",
                        "label": "Vendor43",
                    },
                }
            if path == "/v1/subscriptions/probe-all":
                return 200, {
                    "probed": 2,
                    "ok_count": 1,
                    "failed_count": 1,
                    "auto_disabled_slots": [14],
                    "results": [],
                }
            if path == "/v1/nodes/clash-25947-sub-000/share-policy":
                return 200, {"name": "clash-25947-sub-000", "policy": "allow", "tags": ["share_allow"]}
            if path.startswith("/v1/probe"):
                return 200, {"started": True, "force": True}
            if path.startswith("/v1/nodes"):
                return 200, {
                    "items": [
                        {
                            "name": "clash-25947-sub-000",
                            "region": "hk",
                            "status": "healthy",
                            "egress_type": "clash_proxy",
                            "tier": "standard",
                            "quality_score": 88.0,
                            "latency_ms": 34.2,
                            "consecutive_failures": 0,
                            "tags": ["clash", "sub", "s12", "share_allow"],
                            "exit_ip": "1.2.3.4",
                            "vendor_name": "s12-HK-01",
                        }
                    ]
                }
            return 200, {}

        with (
            mock.patch.object(pool_admin, "_pool_request", side_effect=_fake),
            mock.patch.object(
                self.srv_mod.STATE,
                "invalidate_pool_feed_cache",
                return_value={"status": "fresh", "count": 30},
            ) as m_inv,
        ):
            # 1) Create subscription -> audit must NOT contain raw URL
            st_c, _, raw_c = self._req(
                "/ippool/api/subscriptions",
                cookie=self._admin_cookie(),
                csrf=self.csrf_tok,
                json_body={"url": raw_secret_url, "label": "Vendor43"},
            )
            self.assertEqual(st_c, 201)
            self.assertNotIn("NEVER_LOG_ME_SECRET_999", raw_c.decode("utf-8"))

            # 2) Batch probe-all auto maintenance
            st_pa, _, raw_pa = self._req(
                "/ippool/api/subscriptions/probe-all",
                cookie=self._admin_cookie(),
                csrf=self.csrf_tok,
                json_body={"auto_disable_dead": True},
            )
            self.assertEqual(st_pa, 200)
            self.assertEqual(json.loads(raw_pa)["auto_disabled_slots"], [14])

            # 3) Share policy update triggers instant pool_feed sync
            st_sp, _, raw_sp = self._req(
                "/ippool/api/nodes/share-policy",
                cookie=self._admin_cookie(),
                csrf=self.csrf_tok,
                json_body={"name": "clash-25947-sub-000", "policy": "allow"},
            )
            self.assertEqual(st_sp, 200)
            m_inv.assert_called_once_with(refresh=True)
            self.assertEqual(json.loads(raw_sp)["pool_feed"]["count"], 30)

            # 4) Trigger full pool probe
            st_pr, _, raw_pr = self._req(
                "/ippool/api/pool/probe",
                cookie=self._admin_cookie(),
                csrf=self.csrf_tok,
                json_body={"force": True},
            )
            self.assertEqual(st_pr, 200)
            self.assertTrue(json.loads(raw_pr)["started"])

            # 5) Nodes query & pagination
            st_nd, _, raw_nd = self._req(
                "/ippool/api/nodes?region=hk&policy=allow",
                cookie=self._admin_cookie(),
            )
            self.assertEqual(st_nd, 200)
            nd_data = json.loads(raw_nd)
            self.assertEqual(nd_data["total"], 1)
            self.assertEqual(nd_data["items"][0]["share_policy"], "allow")

        audit_text = self.users_mod.audit_file().read_text(encoding="utf-8")
        self.assertIn("ippool.sub.create", audit_text)
        self.assertIn("ippool.sub.probe_all", audit_text)
        self.assertIn("ippool.node.share_policy", audit_text)
        self.assertIn("ippool.pool.probe", audit_text)
        self.assertNotIn("NEVER_LOG_ME_SECRET_999", audit_text)

    def test_wave4_slots_hygiene_batch_probe_circuit_and_quarantines(self):
        import pool_admin

        calls = []

        def _fake(cfg, method, path, **kw):
            calls.append((method, path, kw.get("body")))
            if path.startswith("/v1/observability/summary"):
                return 200, {
                    "pool_health": {"total_nodes": 10, "by_status": {"healthy": 8}, "share_mapped": {"alive": 8}},
                    "regions": {},
                    "egress_types": {},
                    "tiers": {},
                    "share_export": {
                        "count": 1,
                        "eligible": 8,
                        "qualified": 4,
                        "generation": 6,
                        "membership_hash": "h2",
                        "regions": {"hk": 1},
                        "share_allow_nodes": [],
                        "share_deny_nodes": [],
                        "selected_nodes": [
                            {"name": "clash-1", "region": "hk", "status": "healthy", "quality_score": 90.0}
                        ],
                    },
                    "bindings": {"total": 0, "by_region": {}},
                    "quarantines": {"active_nodes": 1, "by_service": {"grok": 1}},
                    "backbone": {"entries_total": 0, "entries_published": 0, "latency_pairs": 0, "reconcile": None},
                    "health_events": {"buffered": 0, "capacity": 500, "counts_by_source": {}, "recent": []},
                }
            if path == "/v1/subscriptions/refresh":
                return 202, {"contract_version": "subscriptions.v1", "job": {"id": "job-43", "target": "sub", "slots": [43, 44]}}
            if path == "/v1/subscriptions/hygiene":
                dry = bool((kw.get("body") or {}).get("dry_run", True))
                return 200, {
                    "dry_run": dry,
                    "candidates": [{"slot": 17, "env_key": "SUB17_URL", "reasons": ["zero_healthy_streak"]}],
                    "disabled_slots": [] if dry else [17],
                    "disabled_count": 0 if dry else 1,
                    "skipped_too_new": [],
                    "skipped_guardrail": [],
                    "remaining_enabled": 24,
                }
            if path == "/v1/nodes/share-policy/batch":
                return 200, {"updated_count": 2, "not_found": [], "results": []}
            if path.startswith("/v1/probe/test_node"):
                return 200, {"node_name": "clash-1", "success": True, "exit_ip": "203.0.113.5", "latency_ms": 42.1}
            if path.startswith("/v1/circuit/reset"):
                return 200, {"message": "Node clash-1 circuit reset to healthy"}
            if path.startswith("/v1/feedback/bans"):
                return 200, {
                    "items": [
                        {
                            "ban_id": "ban-active-1",
                            "service": "grok",
                            "account": "SECRET_ACC_DO_NOT_ECHO",
                            "node_name": "clash-1",
                            "exit_ip": "203.0.113.5",
                            "isp": "Cloudflare",
                            "reason": "http_405",
                            "evidence": {"raw_secret": "SECRET_EVIDENCE_DO_NOT_ECHO"},
                            "quarantined_until": "2099-01-01T00:00:00Z",
                            "released_at": None,
                            "created_at": "2026-12-16T00:00:00",
                        },
                        {
                            "ban_id": "ban-released-2",
                            "service": "grok",
                            "account": "acc2",
                            "node_name": "clash-2",
                            "reason": "http_405",
                            "quarantined_until": "2099-01-01T00:00:00Z",
                            "released_at": "2026-12-16T01:00:00",
                            "created_at": "2026-12-16T00:00:00",
                        },
                        {
                            "ban_id": "ban-expired-3",
                            "service": "zcode",
                            "account": "acc3",
                            "node_name": "clash-3",
                            "reason": "http_405",
                            "quarantined_until": "2020-01-01T00:00:00",
                            "released_at": None,
                            "created_at": "2020-01-01T00:00:00",
                        },
                    ]
                }
            if path.startswith("/v1/feedback/ban/release"):
                return 200, {"success": True, "service": "grok", "node_id": "clash-1", "released": 1}
            return 200, {}

        # Non-admin isolation checks for new routes
        self.assertEqual(self._req("/ippool/api/quarantines")[0], 401)
        self.assertEqual(self._req("/ippool/api/quarantines", cookie=self._member_cookie())[0], 403)
        for p, body in (
            ("/ippool/api/subscriptions/hygiene", {"dry_run": True}),
            ("/ippool/api/nodes/share-policy/batch", {"names": ["n1"], "policy": "allow"}),
            ("/ippool/api/nodes/probe", {"name": "n1"}),
            ("/ippool/api/nodes/reset-circuit", {"name": "n1"}),
            ("/ippool/api/quarantines/release", {"service": "grok", "node_id": "n1"}),
        ):
            self.assertEqual(
                self._req(p, cookie=self._member_cookie(), csrf=self.csrf_tok, json_body=body)[0],
                403,
                p,
            )
            self.assertEqual(
                self._req(p, cookie=self._admin_cookie(), json_body=body)[0],
                403,
                f"csrf required for {p}",
            )

        with (
            mock.patch.object(pool_admin, "_pool_request", side_effect=_fake),
            mock.patch.object(
                self.srv_mod.STATE,
                "invalidate_pool_feed_cache",
                return_value={"status": "fresh", "count": 30},
            ) as m_inv,
        ):
            # Overview exposes local.uptime_s
            st_ov, _, raw_ov = self._req("/ippool/api/overview", cookie=self._admin_cookie())
            self.assertEqual(st_ov, 200)
            ov = json.loads(raw_ov)
            self.assertIn("uptime_s", ov["local"])
            self.assertIsInstance(ov["local"]["uptime_s"], int)

            # Targeted slots refresh
            st_ref, _, raw_ref = self._req(
                "/ippool/api/subscriptions/refresh",
                cookie=self._admin_cookie(),
                csrf=self.csrf_tok,
                json_body={"target": "sub", "slots": [44, 43, 43]},
            )
            self.assertEqual(st_ref, 202)
            self.assertEqual(json.loads(raw_ref)["job"]["id"], "job-43")
            ref_call = next(c for c in calls if c[1] == "/v1/subscriptions/refresh")
            self.assertEqual(ref_call[2]["slots"], [43, 44])

            # Invalid slots -> 422
            st_bad_slots, _, _ = self._req(
                "/ippool/api/subscriptions/refresh",
                cookie=self._admin_cookie(),
                csrf=self.csrf_tok,
                json_body={"target": "sub", "slots": [-1]},
            )
            self.assertEqual(st_bad_slots, 422)

            # Hygiene dry_run=true (strips csrf, no audit)
            st_hd, _, _ = self._req(
                "/ippool/api/subscriptions/hygiene",
                cookie=self._admin_cookie(),
                csrf=self.csrf_tok,
                json_body={"dry_run": True, "min_fail_streak": 5, "csrf": self.csrf_tok},
            )
            self.assertEqual(st_hd, 200)
            hyg_call = next(c for c in calls if c[1] == "/v1/subscriptions/hygiene")
            self.assertNotIn("csrf", hyg_call[2])

            # Hygiene dry_run=false -> audits ippool.sub.hygiene
            st_hx, _, raw_hx = self._req(
                "/ippool/api/subscriptions/hygiene",
                cookie=self._admin_cookie(),
                csrf=self.csrf_tok,
                json_body={"dry_run": False, "min_zero_healthy_streak": 3},
            )
            self.assertEqual(st_hx, 200)
            self.assertEqual(json.loads(raw_hx)["disabled_slots"], [17])

            # Batch share policy ({names, policy}) -> refreshes pool_feed ONCE
            st_bp, _, raw_bp = self._req(
                "/ippool/api/nodes/share-policy/batch",
                cookie=self._admin_cookie(),
                csrf=self.csrf_tok,
                json_body={"names": ["clash-1", "clash-2"], "policy": "allow"},
            )
            self.assertEqual(st_bp, 200)
            m_inv.assert_called_once_with(refresh=True)
            self.assertEqual(json.loads(raw_bp)["pool_feed"]["count"], 30)

            # Single node probe + circuit reset
            st_np, _, raw_np = self._req(
                "/ippool/api/nodes/probe",
                cookie=self._admin_cookie(),
                csrf=self.csrf_tok,
                json_body={"name": "clash-1"},
            )
            self.assertEqual(st_np, 200)
            self.assertEqual(json.loads(raw_np)["exit_ip"], "203.0.113.5")

            st_rc, _, _ = self._req(
                "/ippool/api/nodes/reset-circuit",
                cookie=self._admin_cookie(),
                csrf=self.csrf_tok,
                json_body={"name": "clash-1"},
            )
            self.assertEqual(st_rc, 200)

            # Quarantines list & release (must strip secret account/evidence)
            st_q, _, raw_q = self._req("/ippool/api/quarantines?service=grok", cookie=self._admin_cookie())
            self.assertEqual(st_q, 200)
            q_str = raw_q.decode("utf-8")
            self.assertNotIn("SECRET_ACC_DO_NOT_ECHO", q_str)
            self.assertNotIn("SECRET_EVIDENCE_DO_NOT_ECHO", q_str)
            q_data = json.loads(q_str)
            self.assertTrue(q_data["ok"])
            self.assertEqual(q_data["total_active"], 1)
            self.assertEqual(len(q_data["active"]), 1)
            self.assertEqual(q_data["active"][0]["ban_id"], "ban-active-1")
            self.assertEqual(len(q_data["history"]), 2)

            st_rel, _, raw_rel = self._req(
                "/ippool/api/quarantines/release",
                cookie=self._admin_cookie(),
                csrf=self.csrf_tok,
                json_body={"service": "grok", "node_id": "clash-1"},
            )
            self.assertEqual(st_rel, 200)
            self.assertTrue(json.loads(raw_rel)["success"])

        audit_text = self.users_mod.audit_file().read_text(encoding="utf-8")
        self.assertIn("ippool.sub.hygiene", audit_text)
        self.assertIn("ippool.node.share_policy_batch", audit_text)
        self.assertIn("ippool.node.probe", audit_text)
        self.assertIn("ippool.node.reset_circuit", audit_text)
        self.assertIn("ippool.quarantine.release", audit_text)

    def test_fetch_quarantines_requires_admin_token_or_service_on_401(self):
        import pool_admin

        read_only_cfg = pool_admin.PoolAdminConfig(
            api_base="http://127.0.0.1:9100",
            read_token="read-only-token",
            admin_token="",
        )
        with mock.patch.object(pool_admin, "_pool_request", return_value=(401, {"error": "Unauthorized"})):
            code, payload = pool_admin.fetch_quarantines(service="", cfg=read_only_cfg)
        self.assertEqual(code, 401)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"], "需配置 SHARE_POOL_ADMIN_TOKEN 或指定 service")

        # When service is specified and upstream authorizes it, returns 200 cleanly
        with mock.patch.object(pool_admin, "_pool_request", return_value=(200, {"items": []})):
            code_svc, payload_svc = pool_admin.fetch_quarantines(service="grok", cfg=read_only_cfg)
        self.assertEqual(code_svc, 200)
        self.assertTrue(payload_svc["ok"])

        # With admin_token configured, service="" works seamlessly
        admin_cfg = pool_admin.PoolAdminConfig(
            api_base="http://127.0.0.1:9100",
            read_token="admin-secret",
            admin_token="admin-secret",
        )
        with mock.patch.object(pool_admin, "_pool_request", return_value=(200, {"items": []})):
            code_adm, payload_adm = pool_admin.fetch_quarantines(service="", cfg=admin_cfg)
        self.assertEqual(code_adm, 200)
        self.assertTrue(payload_adm["ok"])

    def test_wave5_trends_observability_nodes_fallback_and_node_lifecycle(self):
        import pool_admin

        # 1) Isolation & CSRF checks on new Wave 5 routes
        self.assertEqual(self._req("/ippool/api/trends")[0], 401)
        self.assertEqual(self._req("/ippool/api/trends", cookie=self._member_cookie())[0], 403)
        for p, body in (
            ("/ippool/api/nodes/probe-target", {"name": "n1", "target_url": "https://www.google.com/generate_204"}),
            ("/ippool/api/nodes/toggle", {"name": "n1", "enabled": False}),
            ("/ippool/api/nodes/rehome", {"name": "n1"}),
            ("/ippool/api/nodes/revive", {"name": "n1"}),
        ):
            self.assertEqual(
                self._req(p, cookie=self._member_cookie(), csrf=self.csrf_tok, json_body=body)[0],
                403,
                p,
            )
            self.assertEqual(
                self._req(p, cookie=self._admin_cookie(), json_body=body)[0],
                403,
                f"csrf required for {p}",
            )

        calls = []

        def _fake_obs(cfg, method, path, **kw):
            calls.append((method, path, kw.get("body"), kw.get("timeout"), kw.get("token")))
            if path.startswith("/v1/observability/trends"):
                return 200, {
                    "hours": 168,
                    "bucket_minutes": 360,
                    "labels": ["12-15 00:00", "12-15 06:00"],
                    "probe_total": [100, 120],
                    "probe_ok": [95, 114],
                    "health_rate_pct": [95.0, 95.0],
                    "avg_latency_ms": [44.2, 41.8],
                    "circuit_transitions": [2, 1],
                    "circuit_opens": [1, 0],
                    "summary": {"total_probes": 220, "ok_probes": 209},
                }
            if path.startswith("/v1/observability/nodes"):
                return 200, {
                    "total": 1,
                    "page": 1,
                    "page_size": 20,
                    "total_pages": 1,
                    "regions": ["jp"],
                    "sources": ["home"],
                    "items": [
                        {
                            "name": "home-jp-1",
                            "region": "jp",
                            "status": "degraded",
                            "share_status": "suspect",
                            "egress_type": "residential",
                            "tier": "premium",
                            "quality_score": 84.5,
                            "latency_ms": 63.2,
                            "consecutive_failures": 1,
                            "share_policy": "allow",
                            "source": "home",
                            "exit_ip": "198.51.100.22",
                            "vendor_name": "JP-Home",
                            "tags": ["residential", "share_allow"],
                            "bindings_count": 4,
                            "relay_mode": "relay_fallback",
                            "fault_domain": "rack-jp-01",
                            "circuit_state": "degraded",
                            "last_error": "dial https://secret.vendor.example/sub?tok=SECRET_ERR_URL failed",
                            "last_probed_at": "2026-12-16T08:00:00Z",
                            "is_quarantined": True,
                            "host": "10.144.144.88",
                            "port": 10808,
                            "password": "SECRET_NODE_PASS",
                            "token": "SECRET_NODE_TOKEN",
                            "private_key": "SECRET_PRIV_KEY",
                        }
                    ],
                }
            if path.startswith("/v1/probe/target"):
                return 200, {
                    "node_name": "home-jp-1",
                    "success": True,
                    "exit_ip": "198.51.100.22",
                    "latency_ms": 112.4,
                    "country_code": "JP",
                    "error": None,
                }
            if path == "/v1/nodes/home-jp-1/disable":
                return 200, {
                    "name": "home-jp-1",
                    "host": "10.144.144.88",
                    "port": 10808,
                    "region": "jp",
                    "status": "disabled",
                    "egress_type": "residential",
                    "tier": "premium",
                    "quality_score": 84,
                    "tags": ["residential"],
                    "probe_url": "https://secret.probe.internal/token=XYZ",
                }
            if path == "/v1/nodes/home-jp-1/enable":
                return 200, {
                    "name": "home-jp-1",
                    "host": "10.144.144.88",
                    "port": 10808,
                    "region": "jp",
                    "status": "unprobed",
                    "egress_type": "residential",
                    "tier": "premium",
                    "quality_score": 84,
                    "tags": ["residential"],
                }
            if path.startswith("/v1/circuit/rehome"):
                return 200, {
                    "rehomed_count": 3,
                    "leases_rehomed_count": 2,
                    "allocations_rehomed_count": 3,
                    "rehome_blocked_count": 1,
                    "details": [
                        {
                            "account_id": "SECRET_ACC_ID_999",
                            "service": "grok",
                            "from_node": "home-jp-1",
                            "to_node": "home-jp-2",
                            "new_proxy_url": "socks5h://10.144.144.99:10808",
                        }
                    ],
                }
            if path == "/v1/nodes/evicted-node-9/revive":
                return 200, {
                    "name": "evicted-node-9",
                    "host": "10.144.144.77",
                    "port": 10808,
                    "region": "sg",
                    "status": "unprobed",
                    "egress_type": "clash_proxy",
                    "tier": "standard",
                    "quality_score": 60,
                    "tags": [],
                }
            return 200, {}

        with (
            mock.patch.object(pool_admin, "_pool_request", side_effect=_fake_obs),
            mock.patch.object(
                self.srv_mod.STATE,
                "invalidate_pool_feed_cache",
                return_value={"status": "fresh", "count": 29},
            ) as m_inv,
        ):
            # 2) Trends clamping: hours=999 -> 168, bucket_minutes=5 -> 15
            st_tr, _, raw_tr = self._req(
                "/ippool/api/trends?hours=999&bucket_minutes=5",
                cookie=self._admin_cookie(),
            )
            self.assertEqual(st_tr, 200)
            tr_data = json.loads(raw_tr)
            self.assertTrue(tr_data["ok"])
            self.assertEqual(tr_data["health_rate_pct"], [95.0, 95.0])
            tr_call = next(c for c in calls if c[1].startswith("/v1/observability/trends"))
            self.assertIn("hours=168", tr_call[1])
            self.assertIn("bucket_minutes=15", tr_call[1])

            # 3) Nodes endpoint proxies /v1/observability/nodes with sort & preset and strips secrets
            st_nd, _, raw_nd = self._req(
                "/ippool/api/nodes?preset=bound&sort=bindings&page=1&page_size=20",
                cookie=self._admin_cookie(),
            )
            self.assertEqual(st_nd, 200)
            nd_str = raw_nd.decode("utf-8")
            for secret in ("10.144.144.88", "SECRET_NODE_PASS", "SECRET_NODE_TOKEN", "SECRET_PRIV_KEY", "SECRET_ERR_URL"):
                self.assertNotIn(secret, nd_str)
            nd_data = json.loads(nd_str)
            self.assertEqual(nd_data["total"], 1)
            node_row = nd_data["items"][0]
            self.assertEqual(node_row["bindings_count"], 4)
            self.assertEqual(node_row["relay_mode"], "relay_fallback")
            self.assertEqual(node_row["fault_domain"], "rack-jp-01")
            self.assertEqual(node_row["circuit_state"], "degraded")
            self.assertTrue(node_row["is_quarantined"])
            self.assertEqual(node_row["last_probed_at"], "2026-12-16T08:00:00Z")
            self.assertIn("https://***", node_row["last_error"])
            obs_call = next(c for c in calls if c[1].startswith("/v1/observability/nodes"))
            self.assertIn("sort=bindings", obs_call[1])
            self.assertIn("preset=bound", obs_call[1])

            # Legacy sort/preset aliases map cleanly to Pool contract values
            st_alias, _, _ = self._req(
                "/ippool/api/nodes?preset=residential&sort=score_desc",
                cookie=self._admin_cookie(),
            )
            self.assertEqual(st_alias, 200)
            alias_call = [c for c in calls if c[1].startswith("/v1/observability/nodes")][-1]
            self.assertIn("sort=score", alias_call[1])
            self.assertIn("preset=residential_standalone", alias_call[1])

            # 4) Target probe validation & proxy
            st_pt_bad, _, _ = self._req(
                "/ippool/api/nodes/probe-target",
                cookie=self._admin_cookie(),
                csrf=self.csrf_tok,
                json_body={"name": "home-jp-1", "target_url": "http://insecure.example.com"},
            )
            self.assertEqual(st_pt_bad, 422)

            st_pt_qs, _, _ = self._req(
                "/ippool/api/nodes/probe-target",
                cookie=self._admin_cookie(),
                csrf=self.csrf_tok,
                json_body={"name": "home-jp-1", "target_url": "https://api.openai.com/v1/models?token=abc"},
            )
            self.assertEqual(st_pt_qs, 422)

            st_pt, _, raw_pt = self._req(
                "/ippool/api/nodes/probe-target",
                cookie=self._admin_cookie(),
                csrf=self.csrf_tok,
                json_body={"name": "home-jp-1", "target_url": "https://www.google.com/generate_204"},
            )
            self.assertEqual(st_pt, 200)
            pt_data = json.loads(raw_pt)
            self.assertTrue(pt_data["success"])
            self.assertEqual(pt_data["target_url"], "https://www.google.com/generate_204")
            pt_call = next(c for c in calls if c[1].startswith("/v1/probe/target"))
            self.assertGreaterEqual(pt_call[3], 25.0)
            self.assertIn("node_name=home-jp-1", pt_call[1])
            self.assertIn("target_url=https%3A%2F%2Fwww.google.com%2Fgenerate_204", pt_call[1])

            # 5) Toggle disable + enable refreshes pool_feed & strips ProxyNode secrets
            st_td_bad, _, _ = self._req(
                "/ippool/api/nodes/toggle",
                cookie=self._admin_cookie(),
                csrf=self.csrf_tok,
                json_body={"name": "home-jp-1", "enabled": "false"},
            )
            self.assertEqual(st_td_bad, 422)

            st_td, _, raw_td = self._req(
                "/ippool/api/nodes/toggle",
                cookie=self._admin_cookie(),
                csrf=self.csrf_tok,
                json_body={"name": "home-jp-1", "enabled": False},
            )
            self.assertEqual(st_td, 200)
            self.assertNotIn("10.144.144.88", raw_td.decode("utf-8"))
            self.assertNotIn("secret.probe.internal", raw_td.decode("utf-8"))
            self.assertEqual(json.loads(raw_td)["node"]["status"], "disabled")

            st_te, _, raw_te = self._req(
                "/ippool/api/nodes/toggle",
                cookie=self._admin_cookie(),
                csrf=self.csrf_tok,
                json_body={"name": "home-jp-1", "enabled": True},
            )
            self.assertEqual(st_te, 200)
            self.assertEqual(json.loads(raw_te)["node"]["status"], "unprobed")
            self.assertEqual(m_inv.call_count, 2)

            # 6) Rehome strips details/new_proxy_url/account_id
            st_rh, _, raw_rh = self._req(
                "/ippool/api/nodes/rehome",
                cookie=self._admin_cookie(),
                csrf=self.csrf_tok,
                json_body={"name": "home-jp-1"},
            )
            self.assertEqual(st_rh, 200)
            rh_str = raw_rh.decode("utf-8")
            self.assertNotIn("10.144.144.99", rh_str)
            self.assertNotIn("SECRET_ACC_ID_999", rh_str)
            rh_data = json.loads(rh_str)
            self.assertEqual(rh_data["rehomed_count"], 3)
            self.assertEqual(rh_data["rehome_blocked_count"], 1)

            # 7) Revive strips ProxyNode secrets
            st_rv, _, raw_rv = self._req(
                "/ippool/api/nodes/revive",
                cookie=self._admin_cookie(),
                csrf=self.csrf_tok,
                json_body={"name": "evicted-node-9"},
            )
            self.assertEqual(st_rv, 200)
            self.assertNotIn("10.144.144.77", raw_rv.decode("utf-8"))
            self.assertEqual(json.loads(raw_rv)["node"]["status"], "unprobed")

        audit_text = self.users_mod.audit_file().read_text(encoding="utf-8")
        self.assertIn("ippool.node.probe_target", audit_text)
        self.assertIn("ippool.node.disable", audit_text)
        self.assertIn("ippool.node.enable", audit_text)
        self.assertIn("ippool.node.rehome", audit_text)
        self.assertIn("ippool.node.revive", audit_text)

    def test_fetch_nodes_404_rolling_upgrade_fallback_enriches_defaults(self):
        import pool_admin

        cfg = pool_admin.PoolAdminConfig(
            api_base="http://127.0.0.1:9100",
            read_token="read-tok",
            admin_token="",
        )

        def _fake_404(c, method, path, **kw):
            if path.startswith("/v1/observability/nodes"):
                return 404, {"error": "Not Found"}
            if path.startswith("/v1/nodes"):
                return 200, {
                    "items": [
                        {
                            "name": "n-fast",
                            "region": "hk",
                            "status": "healthy",
                            "egress_type": "clash_proxy",
                            "tier": "standard",
                            "quality_score": 80,
                            "latency_ms": 25.0,
                            "consecutive_failures": 0,
                            "tags": ["s12"],
                            "host": "10.144.144.10",
                            "password": "SECRET",
                        },
                        {
                            "name": "n-disabled",
                            "region": "jp",
                            "status": "disabled",
                            "egress_type": "residential",
                            "tier": "premium",
                            "quality_score": 95,
                            "latency_ms": 90.0,
                            "consecutive_failures": 3,
                            "tags": ["home"],
                        },
                    ]
                }
            return 200, {}

        with mock.patch.object(pool_admin, "_pool_request", side_effect=_fake_404):
            code, payload = pool_admin.fetch_nodes(cfg, sort="score_desc")
        self.assertEqual(code, 200)
        self.assertEqual(payload["total"], 2)
        self.assertEqual(payload["items"][0]["name"], "n-disabled")
        self.assertEqual(payload["items"][0]["bindings_count"], 0)
        self.assertFalse(payload["items"][0]["is_quarantined"])
        self.assertNotIn("host", payload["items"][1])
        self.assertNotIn("password", payload["items"][1])

        with mock.patch.object(pool_admin, "_pool_request", side_effect=_fake_404):
            code_dis, payload_dis = pool_admin.fetch_nodes(cfg, preset="disabled")
        self.assertEqual(code_dis, 200)
        self.assertEqual([n["name"] for n in payload_dis["items"]], ["n-disabled"])

    def test_fetch_overview_forwards_pool_limit_and_finite_sanitization(self):
        import pool_admin

        seen_paths = []

        def _fake(c, method, path, **kw):
            seen_paths.append(path)
            if path.startswith("/v1/observability/summary"):
                return 200, {"pool_health": {"total_nodes": 1}}
            return 200, {}

        cfg = pool_admin.PoolAdminConfig(api_base="http://127.0.0.1:9100", read_token="rtok", admin_token="")
        dummy_state = type("State", (), {"pool_feed_status": lambda self: {"limit": 120}})()

        with (
            mock.patch.dict(os.environ, {"SHARE_POOL_LIMIT": "120", "SHARE_POOL_MIN_SCORE": "75"}, clear=False),
            mock.patch.object(pool_admin, "_pool_request", side_effect=_fake),
        ):
            ov = pool_admin.fetch_overview(dummy_state, cfg)
        self.assertTrue(ov["ok"])
        self.assertTrue(
            any("share_limit=120" in p and "share_min_score=75" in p for p in seen_paths),
            seen_paths,
        )

        # Default unset SHARE_POOL_LIMIT & explicit SHARE_POOL_LIMIT=0 forward share_limit=0
        for env_patch in ({}, {"SHARE_POOL_LIMIT": "0"}):
            seen_zero: list[str] = []

            def _fake_zero(c, method, path, **kw):
                seen_zero.append(path)
                if path.startswith("/v1/observability/summary"):
                    return 200, {"pool_health": {"total_nodes": 1, "by_status": {"healthy": 1}}}
                return 200, {}

            clean_env = {k: v for k, v in os.environ.items() if k != "SHARE_POOL_LIMIT"}
            clean_env.update(env_patch)
            pool_admin.clear_public_showcase_cache()
            with (
                mock.patch.dict(os.environ, clean_env, clear=True),
                mock.patch.object(pool_admin, "_pool_request", side_effect=_fake_zero),
            ):
                ov_zero = pool_admin.fetch_overview(type("S", (), {"pool_feed_status": lambda s: {"limit": 0}})(), cfg)
                sc_zero = pool_admin.fetch_public_pool_showcase(type("S", (), {"pool_feed_status": lambda s: {"limit": 0}})(), cfg)
            self.assertTrue(ov_zero["ok"])
            self.assertTrue(sc_zero["ok"])
            self.assertEqual(sc_zero["share_export"]["limit"], 0)
            self.assertTrue(any("share_limit=0&" in p for p in seen_zero), seen_zero)

        # Explicit SHARE_POOL_LIMIT=2000 forwards share_limit=2000 (not clamped at 200)
        seen_2000: list[str] = []
        pool_admin.clear_public_showcase_cache()
        with (
            mock.patch.dict(os.environ, {"SHARE_POOL_LIMIT": "2000"}, clear=False),
            mock.patch.object(
                pool_admin,
                "_pool_request",
                side_effect=lambda c, m, path, **kw: (seen_2000.append(path) or (200, {"pool_health": {"total_nodes": 1}})),
            ),
        ):
            ov_2k = pool_admin.fetch_overview(type("S", (), {"pool_feed_status": lambda s: {"limit": 2000}})(), cfg)
            sc_2k = pool_admin.fetch_public_pool_showcase(type("S", (), {"pool_feed_status": lambda s: {"limit": 2000}})(), cfg)
        self.assertTrue(ov_2k["ok"])
        self.assertTrue(sc_2k["ok"])
        self.assertTrue(any("share_limit=2000&" in p for p in seen_2000), seen_2000)

        # NaN/Inf/bad values never leak into normalized nodes or target probes
        norm = pool_admin._normalize_node_item({
            "name": "nan-node",
            "quality_score": float("nan"),
            "latency_ms": float("inf"),
            "consecutive_failures": float("-inf"),
            "bindings_count": "not-an-int",
        })
        self.assertEqual(norm["quality_score"], 0.0)
        self.assertIsNone(norm["latency_ms"])
        self.assertEqual(norm["consecutive_failures"], 0)
        self.assertEqual(norm["bindings_count"], 0)
        json.dumps(norm, allow_nan=False)

        neg_norm = pool_admin._normalize_node_item({
            "name": "neg-node",
            "latency_ms": -5.0,
            "ewma_latency_ms": float("nan"),
        })
        self.assertIsNone(neg_norm["latency_ms"])
        self.assertIsNone(neg_norm["ewma_latency_ms"])
        pos_norm = pool_admin._normalize_node_item({
            "name": "ok-node",
            "latency_ms": 42.36,
            "ewma_latency_ms": 51.44,
        })
        self.assertEqual(pos_norm["latency_ms"], 42.4)
        self.assertEqual(pos_norm["ewma_latency_ms"], 51.4)
        json.dumps(neg_norm, allow_nan=False)
        json.dumps(pos_norm, allow_nan=False)

        admin_cfg = pool_admin.PoolAdminConfig(api_base="http://127.0.0.1:9100", read_token="rt", admin_token="at")
        with mock.patch.object(
            pool_admin,
            "_pool_request",
            return_value=(200, {"node_name": "n1", "success": True, "latency_ms": float("nan")}),
        ):
            code, pt = pool_admin.probe_node_target("n1", "https://www.google.com/generate_204", cfg=admin_cfg)
        self.assertEqual(code, 200)
        self.assertEqual(pt["latency_ms"], 0.0)
        json.dumps(pt, allow_nan=False)

        # _node_source_tag handles case-insensitive tags plus freebatch/proxya
        self.assertEqual(pool_admin._node_source_tag(["S12"]), "s12")
        self.assertEqual(pool_admin._node_source_tag(["FreeBatch", "clash"]), "freebatch")
        self.assertEqual(pool_admin._node_source_tag(["ProxyA"]), "proxya")
        self.assertEqual(pool_admin._node_source_tag(["unknown"]), "other")

    def test_wave6_public_showcase_trends_cache_and_poison_stripping(self):
        import pool_admin

        pool_admin.clear_public_showcase_cache()
        calls = []

        many_regions = {
            f"r{i}": {"total": 10, "healthy": 20 - i, "avg_latency_ms": float(20 + i)}
            for i in range(18)
        }
        many_regions["hk"] = {"total": 25, "healthy": 20, "avg_latency_ms": 40.0}
        many_regions["jp"] = {"total": 10, "healthy": 10, "avg_latency_ms": 60.0}
        many_regions["us-w"] = {"total": 5, "healthy": 0, "avg_latency_ms": 120.0}
        many_regions["tw"] = {"total": 0, "healthy": 0, "avg_latency_ms": 0.0}
        many_regions["cn"] = {"total": 8, "healthy": 8, "avg_latency_ms": 5.0}
        many_regions["cn-east"] = {"total": 6, "healthy": 6, "avg_latency_ms": 9.0}
        many_regions["cn_south"] = {"total": 4, "healthy": 4, "avg_latency_ms": 11.0}
        many_regions["zh-cn"] = {"total": 2, "healthy": 2, "avg_latency_ms": 12.0}
        many_regions["sg"] = {"total": 4, "healthy": 2, "avg_latency_ms": float("nan")}

        export_regions = {f"r{i}": 20 - i for i in range(14)}
        export_regions["cn"] = 99
        export_regions["cn-east"] = 44
        export_regions["cn_south"] = 22

        summary_payload = {
            "generated_at": "2026-12-16T18:10:00Z",
            "pool_health": {
                "total_nodes": 100,
                "by_status": {
                    "healthy": 80,
                    "degraded": 3,
                    "half_open": 2,
                    "dead": 10,
                    "disabled": 5,
                },
            },
            "regions": many_regions,
            "egress_types": {
                "clash_proxy": 50,
                "direct": 4,
                "direct_vps": 6,
                "warp_ipv6": 15,
                "residential": 5,
                "secret_vendor_tag": 12,
                "zero_egress": 0,
            },
            "share_export": {
                "count": 42,
                "limit": 100,
                "eligible": 80,
                "qualified": 60,
                "generation": 9,
                "membership_hash": "hash-secret-999",
                "regions": export_regions,
                "share_allow_nodes": ["secret-allow-1"],
                "share_deny_nodes": ["secret-deny-1"],
                "selected_nodes": [
                    {
                        "name": "secret-node-1",
                        "exit_ip": "203.0.113.88",
                        "host": "10.144.144.1",
                        "port": 10808,
                        "vendor_name": "VendorSecret",
                        "fault_domain": "rack-secret",
                    }
                ],
            },
            "subscriptions": [{"slot": 48, "env_key": "SUB48_URL", "url_masked": "https://vendor.example/****"}],
            "jobs": [{"id": "job-1"}],
            "recent_runs": [{"id": "run-1"}],
            "usage_outbox": {"pending": 3},
            "bindings": {"total": 25, "by_service": {"cpa": 10, "grok2api": 10, "zcode-hub": 5}},
            "quarantines": {"active_nodes": 2, "by_service": {"grok2api": 2}},
            "tombstones": {"total": 4},
            "backbone": {"entries_total": 3},
            "health_events": {"recent": [{"name": "secret-node-1"}]},
        }

        def _fake(cfg, method, path, **kw):
            calls.append((method, path, kw.get("timeout")))
            if path.startswith("/v1/observability/summary"):
                return 200, summary_payload
            if path.startswith("/v1/observability/trends"):
                return 200, {
                    "generated_at": "2026-12-16T18:10:00Z",
                    "labels": ["12:00", "13:00"],
                    "probe_total": [100, 120],
                    "probe_ok": [90, 114],
                    "health_rate_pct": [90.0, float("nan")],
                    "avg_latency_ms": [44.2, float("inf")],
                    "circuit_opens": [1, 2],
                    "circuit_transitions": [3, 4],
                    "summary": {
                        "current_health_rate_pct": 95.0,
                        "delta_health_rate_pct": float("nan"),
                        "current_avg_latency_ms": 42.3,
                        "total_probes": 220,
                        "total_circuit_opens": 3,
                        "total_circuit_transitions": 7,
                    },
                    "cpa": "poison",
                    "exit_ip": "1.2.3.4",
                    "url_masked": "https://secret/***",
                }
            raise AssertionError(f"forbidden upstream call: {path}")

        with (
            mock.patch.object(pool_admin, "_pool_request", side_effect=_fake),
            mock.patch.object(
                self.srv_mod.STATE,
                "pool_feed_status",
                return_value={
                    "status": "fresh",
                    "count": 42,
                    "limit": 100,
                    "error": "SECRET_PATH=/opt/secret",
                    "contract": "c1",
                },
            ),
            mock.patch.object(self.srv_mod.STATE, "effective_node_count", return_value=58),
        ):
            # 1) Public overview (anon & member) -> 200, public cache-control, strict allowlist
            st1, hdr1, raw1 = self._req("/ippool/api/public/overview")
            self.assertEqual(st1, 200)
            self.assertEqual(hdr1.get("Cache-Control"), "public, max-age=30")
            body1 = raw1.decode("utf-8")
            data1 = json.loads(body1)
            self.assertTrue(data1["ok"])
            self.assertTrue(data1["pool_reachable"])
            self.assertEqual(data1["pool_health"], {
                "total_nodes": 100,
                "healthy_nodes": 80,
                "degraded_nodes": 5,
                "health_rate_pct": 80.0,
            })
            self.assertEqual(data1["local_sync"], {
                "status": "fresh",
                "count": 42,
                "limit": 100,
                "share_node_count": 58,
            })
            self.assertNotIn("error", data1["local_sync"])
            self.assertEqual(len(data1["regions"]), 16)
            self.assertFalse(any(r["code"] in ("cn", "cn-east", "cn_south", "zh-cn") for r in data1["regions"]))
            self.assertFalse(any(r["code"] == "tw" for r in data1["regions"]))
            self.assertEqual(len(data1["share_export"]["regions"]), 12)
            self.assertFalse(
                any(r["code"] in ("cn", "cn-east", "cn_south") for r in data1["share_export"]["regions"])
            )
            self.assertEqual(data1["share_export"]["region_count"], 14)

            # Weighted latency skips NaN (sg), zero-healthy (us-w, tw), and cn
            expected_lat = round(
                (40.0 * 20 + 60.0 * 10 + sum((20 + i) * (20 - i) for i in range(18)))
                / (20 + 10 + sum(20 - i for i in range(18)))
            )
            self.assertEqual(data1["avg_latency_ms"], expected_lat)

            # Egress mix merges direct+direct_vps and collapses secret_vendor_tag -> other
            eg_map = {item["key"]: item for item in data1["egress_mix"]}
            self.assertEqual(eg_map["clash_proxy"]["count"], 50)
            self.assertEqual(eg_map["direct"]["count"], 10)
            self.assertEqual(eg_map["direct"]["label"], "直连骨干出口")
            self.assertEqual(eg_map["other"]["count"], 12)
            self.assertEqual(eg_map["other"]["label"], "其他可用出口")

            # Poison / secret fields completely stripped
            for forbidden in (
                "subscriptions", "url_masked", "SUB48_URL", "bindings", "cpa",
                "grok2api", "zcode-hub", "quarantines", "tombstones", "backbone",
                "health_events", "share_allow_nodes", "share_deny_nodes",
                "selected_nodes", "membership_hash", "usage_outbox", "jobs",
                "recent_runs", "exit_ip", "vendor_name", "fault_domain",
                "secret_vendor_tag", "/opt/secret", "10.144.144.1",
            ):
                self.assertNotIn(forbidden, body1)

            # 2) Cache deduplicates second call (member) -> still only 1 summary upstream call
            st2, _, _ = self._req("/ippool/api/public/overview", cookie=self._member_cookie())
            self.assertEqual(st2, 200)
            summary_calls = [c for c in calls if c[1].startswith("/v1/observability/summary")]
            self.assertEqual(len(summary_calls), 1)
            self.assertIn("include_events=false", summary_calls[0][1])
            self.assertEqual(summary_calls[0][2], 2.5)

            # clear_public_showcase_cache resets it deterministically
            pool_admin.clear_public_showcase_cache()
            self._req("/ippool/api/public/overview")
            summary_calls = [c for c in calls if c[1].startswith("/v1/observability/summary")]
            self.assertEqual(len(summary_calls), 2)

            # 3) Public trends canonicalization (24, 72, 168, 9999 -> 168), bounded cache, poison stripped
            for req_h, exp_h, exp_b in (
                ("24", 24, 60),
                ("72", 72, 180),
                ("168", 168, 360),
                ("9999", 168, 360),
                ("NaN", 24, 60),
            ):
                st_t, hdr_t, raw_t = self._req(f"/ippool/api/public/trends?hours={req_h}")
                self.assertEqual(st_t, 200)
                self.assertEqual(hdr_t.get("Cache-Control"), "public, max-age=30")
                t_str = raw_t.decode("utf-8")
                t_data = json.loads(t_str)
                self.assertTrue(t_data["ok"])
                self.assertEqual(t_data["hours"], exp_h)
                self.assertEqual(t_data["bucket_minutes"], exp_b)
                self.assertEqual(t_data["health_rate_pct"], [90.0, 0.0])
                self.assertEqual(t_data["avg_latency_ms"], [44.2, None])
                self.assertEqual(t_data["p50_latency_ms"], [])
                self.assertEqual(t_data["p90_latency_ms"], [])
                self.assertEqual(t_data["summary"], {
                    "current_health_rate_pct": 95.0,
                    "delta_health_rate_pct": None,
                    "current_avg_latency_ms": 42.3,
                    "current_p50_latency_ms": None,
                    "current_p90_latency_ms": None,
                    "total_probes": 220,
                    "ok_probes": 204,
                })
                for forbidden in (
                    "circuit_opens", "circuit_transitions",
                    "total_circuit_opens", "total_circuit_transitions",
                    "cpa", "exit_ip", "url_masked",
                ):
                    self.assertNotIn(forbidden, t_str)

            # 9999 & NaN reused cached (168, 360) and (24, 60) -> only 3 upstream trend calls total!
            trend_calls = [c for c in calls if c[1].startswith("/v1/observability/trends")]
            self.assertEqual(len(trend_calls), 3)
            self.assertEqual(
                sorted(c[1] for c in trend_calls),
                [
                    "/v1/observability/trends?hours=168&bucket_minutes=360",
                    "/v1/observability/trends?hours=24&bucket_minutes=60",
                    "/v1/observability/trends?hours=72&bucket_minutes=180",
                ],
            )

        # 4) Empty trend window preserves None on nullable summary metrics (no fake 0% / -0.0%)
        pool_admin.clear_public_showcase_cache()
        with mock.patch.object(
            pool_admin,
            "_pool_request",
            return_value=(200, {
                "labels": [],
                "health_rate_pct": [],
                "avg_latency_ms": [],
                "summary": {},
            }),
        ):
            st_empty, _, raw_empty = self._req("/ippool/api/public/trends?hours=24")
            self.assertEqual(st_empty, 200)
            empty_data = json.loads(raw_empty.decode("utf-8"))
            self.assertEqual(empty_data["labels"], [])
            self.assertEqual(empty_data["health_rate_pct"], [])
            self.assertEqual(empty_data["avg_latency_ms"], [])
            self.assertEqual(empty_data["p50_latency_ms"], [])
            self.assertEqual(empty_data["p90_latency_ms"], [])
            self.assertEqual(empty_data["summary"], {
                "current_health_rate_pct": None,
                "delta_health_rate_pct": None,
                "current_avg_latency_ms": None,
                "current_p50_latency_ms": None,
                "current_p90_latency_ms": None,
                "total_probes": 0,
                "ok_probes": 0,
            })

    def test_wave6_public_unreachable_and_bootstrap_showcase(self):
        import pool_admin

        pool_admin.clear_public_showcase_cache()
        calls = []

        def _down(cfg, method, path, **kw):
            calls.append(path)
            return 502, {"error": "upstream unavailable: http://127.0.0.1:9100/secret-debug"}

        with (
            mock.patch.object(pool_admin, "_pool_request", side_effect=_down),
            mock.patch.object(
                self.srv_mod.STATE,
                "pool_feed_status",
                return_value={"status": "stale", "count": 12, "limit": 100, "error": "INTERNAL_ERR"},
            ),
            mock.patch.object(self.srv_mod.STATE, "effective_node_count", return_value=15),
        ):
            st_ov, hdr_ov, raw_ov = self._req("/ippool/api/public/overview")
            self.assertEqual(st_ov, 200)
            self.assertEqual(hdr_ov.get("Cache-Control"), "no-store")
            ov_str = raw_ov.decode("utf-8")
            ov = json.loads(ov_str)
            self.assertFalse(ov["ok"])
            self.assertFalse(ov["pool_reachable"])
            self.assertEqual(ov["local_sync"], {
                "status": "stale",
                "count": 12,
                "limit": 100,
                "share_node_count": 15,
            })
            self.assertNotIn("secret-debug", ov_str)
            self.assertNotIn("INTERNAL_ERR", ov_str)

            # Negative cache (5s) avoids hammering upstream on immediate retry
            self._req("/ippool/api/public/overview")
            self.assertEqual(len([p for p in calls if "summary" in p]), 1)

            # Trends failure returns non-200 with no-store and does NOT cache failure
            st_tr, hdr_tr, raw_tr = self._req("/ippool/api/public/trends?hours=24")
            self.assertEqual(st_tr, 502)
            self.assertEqual(hdr_tr.get("Cache-Control"), "no-store")
            self.assertNotIn("secret-debug", raw_tr.decode("utf-8"))
            self._req("/ippool/api/public/trends?hours=24")
            self.assertEqual(len([p for p in calls if "trends" in p]), 2)

        # Now upstream recovers after clearing showcase cache; landing, dashboard, admin embed poolShowcase
        pool_admin.clear_public_showcase_cache()
        with mock.patch.object(
            pool_admin,
            "_pool_request",
            return_value=(200, {
                "pool_health": {"total_nodes": 10, "by_status": {"healthy": 9}},
                "regions": {"hk": {"total": 10, "healthy": 9, "avg_latency_ms": 35.0}},
                "egress_types": {"clash_proxy": 10},
                "share_export": {"count": 5, "limit": 100, "eligible": 9, "qualified": 5, "regions": {"hk": 5}},
                "bindings": {"by_service": {"cpa": 2}},
            }),
        ):
            for path, cookie, expected_page in (
                ("/", "", "landing"),
                ("/dashboard", self._member_cookie(), "dashboard"),
                ("/admin", self._admin_cookie(), "admin"),
            ):
                st_p, _, raw_p = self._req(path, cookie=cookie)
                self.assertEqual(st_p, 200, path)
                html_p = raw_p.decode("utf-8")
                m_b = re.search(r'<script id="mc-bootstrap" type="application/json">(.*?)</script>', html_p, re.S)
                self.assertIsNotNone(m_b, path)
                boot = json.loads(m_b.group(1))
                self.assertEqual(boot["page"], expected_page)
                self.assertIsInstance(boot["poolShowcase"], dict)
                self.assertTrue(boot["poolShowcase"]["pool_reachable"])
                self.assertEqual(boot["poolShowcase"]["pool_health"]["healthy_nodes"], 9)
                showcase_json = json.dumps(boot["poolShowcase"], ensure_ascii=False)
                self.assertNotIn("cpa", showcase_json)
                self.assertNotIn("by_service", showcase_json)
                self.assertNotIn("by_service", html_p)
                if expected_page in ("landing", "dashboard"):
                    self._assert_no_admin_ippool_chunk(html_p)
                else:
                    preload_hrefs = re.findall(r'<link rel="modulepreload" href="([^"]+)"', html_p)
                    self.assertFalse(
                        any(re.search(r"chunk-page-ippool(?:-[0-9a-f]+)?\.js", href) for href in preload_hrefs),
                        preload_hrefs,
                    )

            st_login, _, raw_login = self._req("/login")
            self.assertEqual(st_login, 200)
            self._assert_no_admin_ippool_chunk(raw_login.decode("utf-8"))

    def test_wave7_canonical_region_merging_and_45_plus_labels(self):
        import pool_admin

        self.assertEqual(pool_admin.canonical_region.__module__, "mango_shared.region")
        self.assertGreaterEqual(len(pool_admin._PUBLIC_REGION_LABELS), 45)

        expected_labels = {
            "hk": "中国香港",
            "tw": "中国台湾",
            "mo": "中国澳门",
            "jp": "日本",
            "sg": "新加坡",
            "kr": "韩国",
            "us": "美国",
            "us-west": "美西",
            "us-east": "美东",
            "us-central": "美中",
            "de": "德国",
            "nl": "荷兰",
            "gb": "英国",
            "fr": "法国",
            "ca": "加拿大",
            "au": "澳大利亚",
            "in": "印度",
            "id": "印尼",
            "th": "泰国",
            "vn": "越南",
            "my": "马来西亚",
            "ph": "菲律宾",
            "pl": "波兰",
            "it": "意大利",
            "es": "西班牙",
            "pt": "葡萄牙",
            "ch": "瑞士",
            "se": "瑞典",
            "no": "挪威",
            "fi": "芬兰",
            "dk": "丹麦",
            "ie": "爱尔兰",
            "at": "奥地利",
            "be": "比利时",
            "cz": "捷克",
            "ro": "罗马尼亚",
            "hu": "匈牙利",
            "gr": "希腊",
            "tr": "土耳其",
            "ru": "俄罗斯",
            "ua": "乌克兰",
            "br": "巴西",
            "ar": "阿根廷",
            "mx": "墨西哥",
            "cl": "智利",
            "za": "南非",
            "ae": "阿联酋",
            "il": "以色列",
            "sa": "沙特",
            "nz": "新西兰",
            "cm": "喀麦隆",
            "bd": "孟加拉",
            "kz": "哈萨克斯坦",
            "gt": "危地马拉",
            "py": "巴拉圭",
            "ec": "厄瓜多尔",
            "hr": "克罗地亚",
            "ly": "利比亚",
            "pk": "巴基斯坦",
            "ke": "肯尼亚",
            "ve": "委内瑞拉",
            "lv": "拉脱维亚",
            "lt": "立陶宛",
            "sk": "斯洛伐克",
            "al": "阿尔巴尼亚",
            "bg": "保加利亚",
            "ee": "爱沙尼亚",
            "si": "斯洛文尼亚",
            "rs": "塞尔维亚",
            "ba": "波黑",
            "me": "黑山",
            "mk": "北马其顿",
            "lu": "卢森堡",
            "is": "冰岛",
            "md": "摩尔多瓦",
            "kh": "柬埔寨",
            "la": "老挝",
            "mm": "缅甸",
            "lk": "斯里兰卡",
            "np": "尼泊尔",
            "pa": "巴拿马",
            "cr": "哥斯达黎加",
            "uy": "乌拉圭",
            "eg": "埃及",
            "ng": "尼日利亚",
            "ma": "摩洛哥",
            "co": "哥伦比亚",
            "pe": "秘鲁",
            "misc": "其他地区",
        }
        for code, expected in expected_labels.items():
            self.assertEqual(pool_admin._public_region_label(code), expected, code)

        # Aliases and unknown region codes degrade safely without KeyError
        self.assertEqual(pool_admin._public_region_label("Singapore"), "新加坡")
        self.assertEqual(pool_admin._public_region_label("india"), "印度")
        self.assertEqual(pool_admin._public_region_label("uk"), "英国")
        self.assertEqual(pool_admin._public_region_label("zz"), "ZZ")
        self.assertEqual(pool_admin._public_region_label("unknown_long_region"), "其他地区")
        self.assertEqual(pool_admin._public_region_label(""), "其他地区")

        # china -> cn is excluded BEFORE aggregation
        self.assertTrue(pool_admin._is_public_excluded_region("china"))
        self.assertTrue(pool_admin._is_public_excluded_region("China"))
        self.assertTrue(pool_admin._is_public_excluded_region("cn-east"))

        pool_admin.clear_public_showcase_cache()
        alias_summary = {
            "generated_at": "2026-12-17T06:00:00Z",
            "pool_health": {"total_nodes": 50, "by_status": {"healthy": 40}},
            "regions": {
                "singapore": {"total": 10, "healthy": 8, "avg_latency_ms": 50.0},
                "sg": {"total": 6, "healthy": 4, "avg_latency_ms": 80.0},
                "india": {"total": 4, "healthy": 3, "avg_latency_ms": 90.0},
                "in": {"total": 2, "healthy": 1, "avg_latency_ms": 130.0},
                "uk": {"total": 5, "healthy": 5, "avg_latency_ms": 150.0},
                "gb": {"total": 5, "healthy": 5, "avg_latency_ms": 170.0},
                "china": {"total": 12, "healthy": 12, "avg_latency_ms": 10.0},
                "cn": {"total": 8, "healthy": 8, "avg_latency_ms": 12.0},
                "us-west": {"total": 4, "healthy": 4, "avg_latency_ms": 110.0},
                "id": {"total": 3, "healthy": 2, "avg_latency_ms": 75.0},
                "th": {"total": 2, "healthy": 2, "avg_latency_ms": 65.0},
                "it": {"total": 1, "healthy": 1, "avg_latency_ms": 180.0},
            },
            "share_export": {
                "count": 20,
                "limit": 100,
                "eligible": 40,
                "qualified": 30,
                "regions": {
                    "singapore": 3,
                    "sg": 4,
                    "india": 2,
                    "in": 1,
                    "uk": 2,
                    "gb": 3,
                    "china": 9,
                    "us-central": 2,
                    "id": 1,
                },
            },
        }
        with mock.patch.object(pool_admin, "_pool_request", return_value=(200, alias_summary)):
            showcase = pool_admin.fetch_public_pool_showcase(self.srv_mod.STATE)

        reg_map = {r["code"]: r for r in showcase["regions"]}
        self.assertNotIn("singapore", reg_map)
        self.assertNotIn("india", reg_map)
        self.assertNotIn("uk", reg_map)
        self.assertNotIn("china", reg_map)
        self.assertNotIn("cn", reg_map)
        self.assertEqual(reg_map["sg"]["label"], "新加坡")
        self.assertEqual(reg_map["sg"]["total"], 16)
        self.assertEqual(reg_map["sg"]["healthy"], 12)
        self.assertEqual(reg_map["sg"]["avg_latency_ms"], round((50.0 * 8 + 80.0 * 4) / 12, 1))
        self.assertEqual(reg_map["in"]["label"], "印度")
        self.assertEqual(reg_map["in"]["total"], 6)
        self.assertEqual(reg_map["in"]["healthy"], 4)
        self.assertEqual(reg_map["in"]["avg_latency_ms"], 100.0)
        self.assertEqual(reg_map["gb"]["label"], "英国")
        self.assertEqual(reg_map["gb"]["total"], 10)
        self.assertEqual(reg_map["gb"]["healthy"], 10)
        self.assertEqual(reg_map["gb"]["avg_latency_ms"], 160.0)
        self.assertEqual(reg_map["us-west"]["label"], "美西")
        self.assertEqual(reg_map["id"]["label"], "印尼")
        self.assertEqual(reg_map["th"]["label"], "泰国")
        self.assertEqual(reg_map["it"]["label"], "意大利")

        se_map = {r["code"]: r for r in showcase["share_export"]["regions"]}
        self.assertNotIn("china", se_map)
        self.assertNotIn("cn", se_map)
        self.assertNotIn("singapore", se_map)
        self.assertNotIn("uk", se_map)
        self.assertEqual(se_map["sg"], {"code": "sg", "label": "新加坡", "count": 7})
        self.assertEqual(se_map["in"], {"code": "in", "label": "印度", "count": 3})
        self.assertEqual(se_map["gb"], {"code": "gb", "label": "英国", "count": 5})
        self.assertEqual(se_map["us-central"], {"code": "us-central", "label": "美中", "count": 2})

        # Admin overview also canonicalizes region maps without leaking forbidden keys
        with mock.patch.object(pool_admin, "_pool_request", return_value=(200, alias_summary)):
            ov = pool_admin.fetch_overview(self.srv_mod.STATE)
        ov_regs = ov["summary"]["regions"]
        self.assertNotIn("singapore", ov_regs)
        self.assertEqual(ov_regs["sg"]["total"], 16)
        self.assertEqual(ov_regs["cn"]["total"], 20)
        self.assertEqual(ov["summary"]["share_export"]["regions"]["sg"], 7)

    def test_wave7_p50_p90_passthrough_null_preservation_and_poison_stripping(self):
        import pool_admin

        pool_admin.clear_public_showcase_cache()
        summary_with_percentiles = {
            "generated_at": "2026-12-17T06:10:00Z",
            "pool_health": {"total_nodes": 100, "by_status": {"healthy": 85}},
            "regions": {"hk": {"total": 20, "healthy": 18, "avg_latency_ms": 42.6}},
            "share_export": {
                "count": 100,
                "limit": 100,
                "eligible": 90,
                "qualified": 85,
                "regions": {"hk": 20},
                "p50_latency_ms": 64.24,
                "p90_latency_ms": 148.76,
                "avg_latency_ms": 79.11,
                "host": "10.144.144.9",
                "password": "SECRET_EXPORT_PW",
            },
            "trends_24h": {
                "current_p50_latency_ms": 68.4,
                "current_p90_latency_ms": 152.9,
                "current_avg_latency_ms": 88.2,
                "host": "10.144.144.10",
                "token": "SECRET_TREND_TOKEN",
            },
            "trends": {
                "current_p50_latency_ms": 70.1,
                "current_p90_latency_ms": 160.2,
                "current_avg_latency_ms": 92.3,
                "exit_ip": "203.0.113.55",
            },
        }
        trends_with_percentiles = {
            "generated_at": "2026-12-17T06:10:00Z",
            "labels": ["04:00", "05:00", "06:00"],
            "probe_total": [100, 100, 100],
            "probe_ok": [90, 95, 92],
            "health_rate_pct": [90.0, 95.0, 92.0],
            "avg_latency_ms": [88.4, float("nan"), 75.2],
            "p50_latency_ms": [61.2, None, ""],
            "p90_latency_ms": [140.5, float("inf"), -12.0],
            "summary": {
                "current_health_rate_pct": 92.0,
                "delta_health_rate_pct": 2.0,
                "current_avg_latency_ms": 75.2,
                "current_p50_latency_ms": 61.2,
                "current_p90_latency_ms": 140.5,
                "total_probes": 300,
                "ok_probes": 277,
                "token": "SECRET_SUMMARY_TOK",
            },
            "host": "10.144.144.12",
            "proxy_url": "http://secret:pass@10.144.144.12:8080",
        }

        def _fake(cfg, method, path, **kw):
            if path.startswith("/v1/observability/summary"):
                return 200, summary_with_percentiles
            if path.startswith("/v1/observability/trends"):
                return 200, trends_with_percentiles
            return 200, {}

        with mock.patch.object(pool_admin, "_pool_request", side_effect=_fake):
            st_ov, _, raw_ov = self._req("/ippool/api/public/overview")
            self.assertEqual(st_ov, 200)
            ov_text = raw_ov.decode("utf-8")
            ov = json.loads(ov_text)
            self.assertEqual(ov["share_export"]["p50_latency_ms"], 64.2)
            self.assertEqual(ov["share_export"]["p90_latency_ms"], 148.8)
            self.assertEqual(ov["share_export"]["avg_latency_ms"], 79.1)
            self.assertEqual(ov["trends_24h"]["current_p50_latency_ms"], 68.4)
            self.assertEqual(ov["trends_24h"]["current_p90_latency_ms"], 152.9)
            self.assertEqual(ov["trends_24h"]["current_avg_latency_ms"], 88.2)
            self.assertEqual(ov["trends"]["current_p50_latency_ms"], 70.1)
            self.assertEqual(ov["trends"]["current_p90_latency_ms"], 160.2)
            self.assertEqual(ov["trends"]["current_avg_latency_ms"], 92.3)
            for secret in ("10.144.144", "SECRET_EXPORT_PW", "SECRET_TREND_TOKEN", "203.0.113.55", "exit_ip"):
                self.assertNotIn(secret, ov_text)

            st_tr, _, raw_tr = self._req("/ippool/api/public/trends?hours=24")
            self.assertEqual(st_tr, 200)
            tr_text = raw_tr.decode("utf-8")
            tr = json.loads(tr_text)
            self.assertEqual(tr["avg_latency_ms"], [88.4, None, 75.2])
            self.assertEqual(tr["p50_latency_ms"], [61.2, None, None])
            self.assertEqual(tr["p90_latency_ms"], [140.5, None, None])
            self.assertEqual(tr["summary"]["current_p50_latency_ms"], 61.2)
            self.assertEqual(tr["summary"]["current_p90_latency_ms"], 140.5)
            self.assertEqual(tr["summary"]["current_avg_latency_ms"], 75.2)
            for secret in ("10.144.144", "SECRET_SUMMARY_TOK", "proxy_url", "host"):
                self.assertNotIn(secret, tr_text)

            # Admin trends endpoint also sanitizes NaN/Inf/empty & strips forbidden keys
            st_adm_tr, _, raw_adm_tr = self._req("/ippool/api/trends?hours=24", cookie=self._admin_cookie())
            self.assertEqual(st_adm_tr, 200)
            adm_tr_text = raw_adm_tr.decode("utf-8")
            adm_tr = json.loads(adm_tr_text)
            self.assertEqual(adm_tr["p50_latency_ms"], [61.2, None, None])
            self.assertEqual(adm_tr["p90_latency_ms"], [140.5, None, None])
            self.assertEqual(adm_tr["avg_latency_ms"], [88.4, None, 75.2])
            self.assertEqual(adm_tr["summary"]["current_p50_latency_ms"], 61.2)
            self.assertEqual(adm_tr["summary"]["current_p90_latency_ms"], 140.5)
            self.assertNotIn("SECRET_SUMMARY_TOK", adm_tr_text)
            self.assertNotIn("proxy_url", adm_tr_text)

        # Empty, None, NaN, Inf MUST become None (never fake 0!)
        pool_admin.clear_public_showcase_cache()
        non_finite_summary = {
            "pool_health": {"total_nodes": 5, "by_status": {"healthy": 5}},
            "share_export": {
                "count": 0,
                "p50_latency_ms": float("nan"),
                "p90_latency_ms": "",
                "avg_latency_ms": float("inf"),
            },
            "trends_24h": {
                "current_p50_latency_ms": None,
                "current_p90_latency_ms": float("-inf"),
                "current_avg_latency_ms": "   ",
            },
        }
        non_finite_trends = {
            "labels": ["06:00"],
            "health_rate_pct": [0.0],
            "avg_latency_ms": [float("nan")],
            "p50_latency_ms": [""],
            "p90_latency_ms": [None],
            "summary": {
                "current_p50_latency_ms": float("nan"),
                "current_p90_latency_ms": float("inf"),
                "current_avg_latency_ms": "",
            },
        }
        with mock.patch.object(
            pool_admin,
            "_pool_request",
            side_effect=lambda cfg, method, path, **kw: (
                (200, non_finite_summary) if "summary" in path else (200, non_finite_trends)
            ),
        ):
            sc_nf = pool_admin.fetch_public_pool_showcase(self.srv_mod.STATE)
            self.assertIsNone(sc_nf["share_export"]["p50_latency_ms"])
            self.assertIsNone(sc_nf["share_export"]["p90_latency_ms"])
            self.assertIsNone(sc_nf["share_export"]["avg_latency_ms"])
            self.assertIsNone(sc_nf["trends_24h"]["current_p50_latency_ms"])
            self.assertIsNone(sc_nf["trends_24h"]["current_p90_latency_ms"])
            self.assertIsNone(sc_nf["trends_24h"]["current_avg_latency_ms"])
            json.dumps(sc_nf, allow_nan=False)

            code_nf, tr_nf = pool_admin.fetch_public_trends(hours=24)
            self.assertEqual(code_nf, 200)
            self.assertEqual(tr_nf["avg_latency_ms"], [None])
            self.assertEqual(tr_nf["p50_latency_ms"], [None])
            self.assertEqual(tr_nf["p90_latency_ms"], [None])
            self.assertIsNone(tr_nf["summary"]["current_p50_latency_ms"])
            self.assertIsNone(tr_nf["summary"]["current_p90_latency_ms"])
            self.assertIsNone(tr_nf["summary"]["current_avg_latency_ms"])
            json.dumps(tr_nf, allow_nan=False)

    def test_wave7_nodes_bootstrap_source_and_pool_p50_latency_ms(self):
        import pool_admin

        pool_admin.clear_public_showcase_cache()
        fake_nodes = [
            {
                "name": "[自建] us-core-01",
                "type": "vless",
                "udp": True,
                "status": "alive",
                "alive": True,
                "delay": 140,
                "fails": 0,
                "source": "core",
            },
            {
                "name": "[ip-pool] 🇸🇬 SG · node-01",
                "type": "http",
                "udp": False,
                "status": "alive",
                "alive": True,
                "delay": 62,
                "fails": 0,
                "source": "ip-pool",
            },
        ]
        summary_ok = {
            "pool_health": {"total_nodes": 10, "by_status": {"healthy": 9}},
            "share_export": {
                "count": 5,
                "limit": 100,
                "eligible": 9,
                "qualified": 5,
                "regions": {"sg": 5},
                "p50_latency_ms": 62.4,
                "p90_latency_ms": 118.9,
                "avg_latency_ms": 70.1,
            },
        }

        with (
            mock.patch.object(pool_admin, "_pool_request", return_value=(200, summary_ok)),
            mock.patch.object(self.srv_mod.STATE, "gateway_nodes", return_value=(fake_nodes, "")),
        ):
            st_page, _, raw_page = self._req("/nodes", cookie=self._member_cookie())
            self.assertEqual(st_page, 200)
            html_str = raw_page.decode("utf-8")
            m_boot = re.search(
                r'<script id="mc-bootstrap" type="application/json">(.*?)</script>',
                html_str,
                re.S,
            )
            self.assertIsNotNone(m_boot)
            boot = json.loads(m_boot.group(1))
            self.assertEqual(boot["page"], "nodes")
            self.assertEqual(boot["pool_p50_latency_ms"], 62.4)
            self.assertEqual(boot["pool_p90_latency_ms"], 118.9)
            by_name = {n["name"]: n for n in boot["nodes"]}
            self.assertEqual(by_name["[自建] us-core-01"]["source"], "core")
            self.assertEqual(by_name["[ip-pool] 🇸🇬 SG · node-01"]["source"], "ip-pool")

            st_api, _, raw_api = self._req("/nodes/api", cookie=self._member_cookie())
            self.assertEqual(st_api, 200)
            api_data = json.loads(raw_api.decode("utf-8"))
            self.assertEqual(api_data["pool_p50_latency_ms"], 62.4)
            self.assertEqual(api_data["pool_p90_latency_ms"], 118.9)

        # When pool is unreachable or p50/p90 is NaN, pool_p50/p90_latency_ms becomes None (never 0)
        pool_admin.clear_public_showcase_cache()
        with (
            mock.patch.object(pool_admin, "_pool_request", return_value=(502, {"error": "down"})),
            mock.patch.object(self.srv_mod.STATE, "gateway_nodes", return_value=(fake_nodes, "")),
        ):
            st_down, _, raw_down = self._req("/nodes", cookie=self._member_cookie())
            self.assertEqual(st_down, 200)
            m_down = re.search(
                r'<script id="mc-bootstrap" type="application/json">(.*?)</script>',
                raw_down.decode("utf-8"),
                re.S,
            )
            self.assertIsNotNone(m_down)
            boot_down = json.loads(m_down.group(1))
            self.assertIsNone(boot_down["pool_p50_latency_ms"])
            self.assertIsNone(boot_down["pool_p90_latency_ms"])



if __name__ == "__main__":
    unittest.main()
