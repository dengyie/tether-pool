"""Phase 2 tests: ip-pool-core embedded gateway & 2-bridge script alignment."""

import os
import socket
import sys
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

import api.server as api_srv
import gateway.server as gw_srv
from scripts import refresh_common


def test_embedded_core_lifespan_and_health(monkeypatch):
    """When IP_POOL_EMBED_GATEWAY=1, api.server starts/stops embedded gateway sharing Storage & Router."""
    monkeypatch.setenv("IP_POOL_EMBED_GATEWAY", "1")
    monkeypatch.setenv("GATEWAY_HOST", "127.0.0.1")
    monkeypatch.setenv("GATEWAY_PORT", "0")
    monkeypatch.setenv("GATEWAY_PASSWORD", "test-secret")
    monkeypatch.setenv("EASYTIER_MONITOR_ENABLED", "0")
    monkeypatch.setenv("IP_POOL_TARGET_PROBE_INTERVAL", "0")
    monkeypatch.setattr(gw_srv, "EASYTIER_MONITOR_ENABLED", False)

    with TestClient(api_srv.app) as client:
        assert api_srv.embedded_gateway is not None
        assert api_srv.embedded_gateway.storage is api_srv.storage
        assert api_srv.embedded_gateway.router is api_srv.router
        assert api_srv.app.state.gateway is api_srv.embedded_gateway

        r = client.get("/health")
        assert r.status_code == 200
        assert r.json() == {
            "status": "ok",
            "service": "ip-pool",
            "mode": "core",
            "gateway_listening": True,
        }

        gw_port = api_srv.embedded_gateway.server.sockets[0].getsockname()[1]
        assert gw_port > 0
        with socket.create_connection(("127.0.0.1", gw_port), timeout=3) as sock:
            sock.sendall(b"GET http://example.com/ HTTP/1.1\r\nHost: example.com\r\n\r\n")
            resp = sock.recv(4096).decode("latin1", errors="replace")
        assert resp.startswith("HTTP/1.1 407 ")

    assert api_srv.embedded_gateway is None
    assert api_srv.app.state.gateway is None


def test_embedded_core_health_degraded_when_gateway_down(monkeypatch):
    """If embedded mode is enabled but embedded_gateway is missing, /health returns 503."""
    monkeypatch.setenv("IP_POOL_EMBED_GATEWAY", "1")
    monkeypatch.setattr(api_srv, "embedded_gateway", None)
    client = TestClient(api_srv.app)
    r = client.get("/health")
    assert r.status_code == 503
    assert r.json() == {
        "status": "degraded",
        "service": "ip-pool",
        "mode": "core",
        "gateway_listening": False,
    }


def test_refresh_common_restart_services_supervisor_and_systemd(monkeypatch):
    """restart_services() restarts ip-pool-dynamic-sub-bridge and ip-pool-core on both init systems."""
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        return SimpleNamespace(returncode=0)

    import subprocess

    monkeypatch.setattr(subprocess, "run", fake_run)

    monkeypatch.setattr(os.path, "isdir", lambda p: False)
    refresh_common.restart_services()
    assert calls[-1] == [
        "supervisorctl",
        "restart",
        "ip-pool-dynamic-sub-bridge",
        "ip-pool-core",
    ]

    monkeypatch.setattr(os.path, "isdir", lambda p: True)
    monkeypatch.setattr(os.path, "exists", lambda p: True)
    refresh_common.restart_services()
    assert calls[-1] == [
        "systemctl",
        "restart",
        "ip-pool-dynamic-sub-bridge.service",
        "ip-pool-core.service",
    ]


def test_restart_helpers_fail_closed_on_nonzero_exit(monkeypatch):
    import subprocess
    import pytest

    monkeypatch.setattr(os.path, "isdir", lambda _p: False)
    def failed_run(cmd, **kwargs):
        if kwargs.get("check"):
            raise subprocess.CalledProcessError(1, cmd, stderr="restart failed")
        return SimpleNamespace(returncode=1, stdout="", stderr="restart failed")

    monkeypatch.setattr(subprocess, "run", failed_run)
    with pytest.raises(subprocess.CalledProcessError):
        refresh_common.restart_bridge_only()
    with pytest.raises(subprocess.CalledProcessError):
        refresh_common._restart_core_only()


def test_apply_dynamic_refresh_does_not_report_success_when_bridge_restart_fails(monkeypatch):
    import subprocess
    import pytest

    monkeypatch.setattr(refresh_common, "restart_bridge_only",
                        lambda: (_ for _ in ()).throw(subprocess.CalledProcessError(1, "restart")))
    monkeypatch.setattr(refresh_common, "reload_core_config",
                        lambda: pytest.fail("must not reload after bridge restart failure"))
    with pytest.raises(subprocess.CalledProcessError):
        refresh_common.apply_dynamic_refresh()


def test_refresh_scripts_target_dynamic_sub_bridge():
    """All 4 dynamic refresh scripts point CFG at config/dynamic-sub-bridge.yaml."""
    import pigeonw_pool_refresh
    import skyward_pool_refresh
    import sub_pool_refresh
    import teleapi_pool_refresh

    expected = Path("/opt/ip-pool/config/dynamic-sub-bridge.yaml")
    for mod in (sub_pool_refresh, skyward_pool_refresh, teleapi_pool_refresh, pigeonw_pool_refresh):
        assert mod.CFG == expected
