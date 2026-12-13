"""tests/test_backbone_health.py - health reporter (publish-gate half) coverage."""

import importlib.util
import socket
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "backbone_health", ROOT / "scripts" / "backbone" / "health_reporter.py")
health = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(health)


def _closed_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def test_probe_reports_closed_port_as_down():
    assert health.probe("127.0.0.1", _closed_port(), 0.2) is False


def test_probe_reports_listening_socket_as_up():
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    try:
        assert health.probe("127.0.0.1", srv.getsockname()[1], 1.0) is True
    finally:
        srv.close()


def test_report_posts_health_with_bearer_token(monkeypatch):
    calls = []

    def fake_request(url, token, timeout, payload=None):
        calls.append((url, token, payload))
        return {}

    monkeypatch.setattr(health, "probe", lambda *a, **k: True)
    monkeypatch.setattr(health, "_request", fake_request)
    health.report({"entry_id": "hk-1", "server": "h", "port": 443},
                  "tok", "http://api", 3.0)
    assert calls == [("http://api/v1/entries/hk-1/health", "tok", {"health": "healthy"})]


def test_main_requires_a_token(monkeypatch):
    monkeypatch.delenv("IP_POOL_API_TOKEN", raising=False)
    monkeypatch.delenv("IP_POOL_ADMIN_TOKEN", raising=False)
    assert health.main() == 2


def test_main_reports_enabled_entries_only(monkeypatch, capsys):
    posted = []

    def fake_request(url, token, timeout, payload=None):
        if payload is None:
            return [
                {"entry_id": "a", "server": "h", "port": 1, "enabled": True},
                {"entry_id": "b", "server": "h", "port": 2, "enabled": False},
            ]
        posted.append((url, payload))
        return {}

    monkeypatch.setenv("IP_POOL_API_TOKEN", "tok")
    monkeypatch.setattr(health, "_request", fake_request)
    monkeypatch.setattr(health, "probe", lambda *a, **k: False)
    assert health.main() == 0
    assert posted == [("http://127.0.0.1:9100/v1/entries/a/health", {"health": "dead"})]
    assert "b" not in capsys.readouterr().out
