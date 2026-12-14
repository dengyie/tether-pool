"""Tests for the isolated admin-only /ippool console and /ippool/api/* BFF."""

from __future__ import annotations

import importlib
import json
import os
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
        import server as srv_mod
        import users
        import yaml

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

    def test_strict_anon_and_member_isolation(self):
        # Anonymous GET /ippool & /admin/pool -> 303 /login
        for p in ("/ippool", "/admin/pool"):
            st, hdrs, _ = self._req(p)
            self.assertEqual(st, 303)
            self.assertEqual(hdrs.get("Location"), "/login")

        # Member GET /ippool & /admin/pool -> 303 /dashboard
        for p in ("/ippool", "/admin/pool"):
            st, hdrs, _ = self._req(p, cookie=self._member_cookie())
            self.assertEqual(st, 303)
            self.assertIn("/dashboard?err=", hdrs.get("Location") or "")

        # API routes: 401 for anon, 403 for member
        for p in ("/ippool/api/overview", "/ippool/api/nodes", "/ippool/api/jobs"):
            st_anon, _, _ = self._req(p)
            self.assertEqual(st_anon, 401)
            st_mem, _, _ = self._req(p, cookie=self._member_cookie())
            self.assertEqual(st_mem, 403)

        st_post_mem, _, _ = self._req(
            "/ippool/api/subscriptions/refresh",
            cookie=self._member_cookie(),
            csrf=self.csrf_tok,
            json_body={"target": "sub"},
        )
        self.assertEqual(st_post_mem, 403)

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

            st_page, _, raw_html = self._req("/ippool", cookie=self._admin_cookie())
            self.assertEqual(st_page, 200)
            html_str = raw_html.decode("utf-8")
            self.assertIn('"page":"ippool"', html_str)
            self.assertIn('"can_manage":true', html_str)

            # /admin/pool redirects to /ippool for admin
            st_redir, hdrs_redir, _ = self._req("/admin/pool", cookie=self._admin_cookie())
            self.assertEqual(st_redir, 303)
            self.assertEqual(hdrs_redir.get("Location"), "/ippool")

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


if __name__ == "__main__":
    unittest.main()
