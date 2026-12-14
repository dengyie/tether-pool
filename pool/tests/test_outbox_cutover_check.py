"""Tests for Phase 2 outbox dual-write cutover readiness checker."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from scripts.backbone import check_outbox_cutover


def _start_mock_servers(health_payload, reconcile_by_date, expected_token="bb-tok-secret"):
    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            return

        def do_GET(self):
            parsed = urlsplit(self.path)
            if parsed.path == "/health":
                body = json.dumps(health_payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if parsed.path == "/v1/backbone/reconcile":
                auth = self.headers.get("Authorization", "")
                if expected_token and auth != f"Bearer {expected_token}":
                    self.send_response(401)
                    self.end_headers()
                    return
                qs = parse_qs(parsed.query)
                date_utc = (qs.get("date_utc") or [""])[0]
                rec = reconcile_by_date.get(
                    date_utc,
                    {"date_utc": date_utc, "ingress_total_bytes": 0, "exit_total_bytes": 0, "drift_bytes": 0, "drift_ratio": 0.0, "alert": False},
                )
                body = json.dumps(rec).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv


def test_cutover_ready_after_48h_clean_reconcile(capsys, monkeypatch):
    monkeypatch.setenv("IP_POOL_API_TOKEN", "bb-tok-secret")
    srv = _start_mock_servers(
        {
            "ok": True,
            "uptime_s": 49 * 3600,
            "usage_outbox": {"enabled": True, "pending": 0, "quarantined": 0},
        },
        {},
    )
    try:
        base = f"http://127.0.0.1:{srv.server_port}"
        rc = check_outbox_cutover.main([
            "--share-health-url", f"{base}/health",
            "--pool-api-base", base,
            "--secrets-file", "",
            "--json",
        ])
        assert rc == 0
        out = capsys.readouterr().out
        assert "bb-tok-secret" not in out
        data = json.loads(out)
        assert data["ready_to_disable_bridge"] is True
        assert data["blocking_reasons"] == []
    finally:
        srv.shutdown()
        srv.server_close()


def test_cutover_blocks_on_short_uptime_pending_or_alert(monkeypatch):
    monkeypatch.setenv("IP_POOL_API_TOKEN", "bb-tok-secret")
    srv = _start_mock_servers(
        {
            "ok": True,
            "uptime_s": 3600,
            "usage_outbox": {"enabled": True, "pending": 2, "quarantined": 1},
        },
        {},
    )
    try:
        base = f"http://127.0.0.1:{srv.server_port}"
        rc, report = check_outbox_cutover.evaluate_cutover(
            share_health_url=f"{base}/health",
            pool_api_base=base,
            token="bb-tok-secret",
            min_uptime_hours=48.0,
            days=2,
        )
        assert rc == 2
        assert report["ready_to_disable_bridge"] is False
        reasons = "\n".join(report["blocking_reasons"])
        assert "outbox_pending=2" in reasons
        assert "outbox_quarantined=1" in reasons
        assert "uptime_hours=" in reasons
    finally:
        srv.shutdown()
        srv.server_close()


def test_cutover_blocks_on_reconcile_alert_and_errors_on_401():
    srv = _start_mock_servers(
        {
            "ok": True,
            "uptime_s": 50 * 3600,
            "usage_outbox": {"enabled": True, "pending": 0, "quarantined": 0},
        },
        {
            "2026-12-15": {
                "date_utc": "2026-12-15",
                "ingress_total_bytes": 1000,
                "exit_total_bytes": 1500,
                "drift_bytes": -500,
                "drift_ratio": 0.33,
                "alert": True,
            }
        },
    )
    try:
        from datetime import datetime, timezone
        base = f"http://127.0.0.1:{srv.server_port}"
        rc, report = check_outbox_cutover.evaluate_cutover(
            share_health_url=f"{base}/health",
            pool_api_base=base,
            token="bb-tok-secret",
            now_utc=datetime(2026, 12, 15, 1, 0, tzinfo=timezone.utc),
        )
        assert rc == 2
        assert any("reconcile_alert:2026-12-15" in r for r in report["blocking_reasons"])

        rc_unauth, report_unauth = check_outbox_cutover.evaluate_cutover(
            share_health_url=f"{base}/health",
            pool_api_base=base,
            token="wrong-token",
        )
        assert rc_unauth == 1
        assert "error" in report_unauth
    finally:
        srv.shutdown()
        srv.server_close()
