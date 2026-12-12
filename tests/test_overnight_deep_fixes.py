"""tests/test_overnight_deep_fixes.py - Regression suite for 5 overnight deep fixes."""

import asyncio
import base64
import importlib.util
import json
import logging
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import api.server as api_srv
import core.prober as prober_mod
from core.backbone_models import EntryCreate
from core.models import HealthStatus, ProxyNode
from core.router import Router
from core.storage import Storage
from core.target_health import TARGET_CLASS_CANARIES, TargetHealthTracker
from gateway.metrics_collector import GatewayMetricsCollector, resolve_gateway_entry_id
from gateway.server import ForwardProxyGateway
from gateway.target_health_probe import (
    SYSTEMATIC_TIMEOUT_FAIL_RATIO,
    TargetHealthProbeLoop,
    _is_timeout_signature,
)
from tests.conftest import cleanup_sqlite_artifacts

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import refresh_common as rc  # noqa: E402


def _load_health_reporter():
    spec = importlib.util.spec_from_file_location(
        "backbone_health_test", SCRIPTS_DIR / "backbone" / "health_reporter.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------------------
# Fix 1: Gateway traffic attribution & accurate /v1/backbone/reconcile
# ---------------------------------------------------------------------------


def test_resolve_gateway_entry_id_variants():
    assert resolve_gateway_entry_id("backbone-huawei-sh-1") == "gateway:huawei-sh-1"
    assert resolve_gateway_entry_id("  backbone-hk-azure-1 ", "backbone") == "gateway:hk-azure-1"
    assert resolve_gateway_entry_id("custom-ingress-1", "backbone") == "gateway:custom-ingress-1"
    assert resolve_gateway_entry_id("backbone-", "") == "gateway:api"
    assert resolve_gateway_entry_id("grok-acct-01", "grok2api") == "gateway:api"
    assert resolve_gateway_entry_id("", "") == "gateway:api"


def test_metrics_collector_attributed_vs_legacy_flush_and_requeue():
    class _FlushStorage:
        def __init__(self, fail_times=0):
            self.exit_calls = []
            self.fail_times = fail_times

        def incr_metrics(self, entries):
            return None

        def record_gateway_exit_usage(self, rows, date_utc=None):
            if self.fail_times > 0:
                self.fail_times -= 1
                raise RuntimeError("transient error")
            self.exit_calls.append(list(rows))
            return len(rows)

    # 1. Legacy default entry_id="gateway" emits 4-tuples only
    st_legacy = _FlushStorage()
    gw_legacy = SimpleNamespace(storage=st_legacy, _metrics_buffer=[])
    c_legacy = GatewayMetricsCollector(gw_legacy)
    c_legacy.record_exit_usage("ex-1", 10, 20, 1)
    asyncio.run(c_legacy.flush())
    assert st_legacy.exit_calls == [[("ex-1", 10, 20, 1)]]

    # 2. Attributed entries emit 5-tuples; mixed emits both; failure requeues both
    st_mix = _FlushStorage(fail_times=1)
    gw_mix = SimpleNamespace(storage=st_mix, _metrics_buffer=[])
    c_mix = GatewayMetricsCollector(gw_mix)
    c_mix.record_exit_usage("ex-1", 100, 200, 2)  # legacy
    c_mix.record_exit_usage("ex-1", 300, 400, 3, entry_id="gateway:huawei-sh-1")
    c_mix.record_exit_usage("ex-2", 500, 600, 1, entry_id="gateway:api")

    asyncio.run(c_mix.flush())
    assert st_mix.exit_calls == []
    assert gw_mix._exit_usage_buffer == {"ex-1": [100, 200, 2]}
    assert gw_mix._attributed_exit_usage_buffer == {
        ("ex-1", "gateway:huawei-sh-1"): [300, 400, 3],
        ("ex-2", "gateway:api"): [500, 600, 1],
    }

    asyncio.run(c_mix.flush())
    assert gw_mix._exit_usage_buffer == {}
    assert gw_mix._attributed_exit_usage_buffer == {}
    assert len(st_mix.exit_calls) == 1
    assert sorted(st_mix.exit_calls[0], key=lambda r: (len(r), str(r))) == [
        ("ex-1", 100, 200, 2),
        ("ex-1", 300, 400, 3, "gateway:huawei-sh-1"),
        ("ex-2", 500, 600, 1, "gateway:api"),
    ]


def test_gateway_handle_client_attributes_backbone_and_api_traffic(tmp_path, monkeypatch):
    db_path = str(tmp_path / "gw_attr.db")
    st = Storage(db_path=db_path)
    try:
        node = ProxyNode(
            name="ex-attr-1",
            host="203.0.113.10",
            port=1080,
            region="us-west",
            egress_type="native_ipv4",
            status=HealthStatus.HEALTHY.value,
        )
        st.upsert_node(node)
        gw = ForwardProxyGateway(st, Router(st), host="127.0.0.1", port=0)

        async def _run():
            async def handle_remote(reader, writer):
                req = await reader.readuntil(b"\r\n\r\n")
                assert b"GET /ping HTTP/1.1" in req
                body = b"pong-payload"
                writer.write(
                    b"HTTP/1.1 200 OK\r\nContent-Length: "
                    + str(len(body)).encode()
                    + b"\r\nConnection: close\r\n\r\n"
                    + body
                )
                await writer.drain()
                writer.close()
                await writer.wait_closed()

            remote_srv = await asyncio.start_server(handle_remote, "127.0.0.1", 0)
            r_port = remote_srv.sockets[0].getsockname()[1]

            async def fake_open_upstream(**kwargs):
                rr, rw = await asyncio.open_connection("127.0.0.1", r_port)
                return node, rr, rw

            monkeypatch.setattr(gw, "_open_upstream", fake_open_upstream)
            gw_srv = await asyncio.start_server(gw.handle_client, "127.0.0.1", 0)
            g_port = gw_srv.sockets[0].getsockname()[1]

            async def handle_connect_remote(reader, writer):
                got = await reader.readexactly(5)
                assert got == b"hello"
                writer.write(b"world-connect")
                await writer.drain()
                writer.close()
                await writer.wait_closed()

            connect_srv = await asyncio.start_server(handle_connect_remote, "127.0.0.1", 0)
            c_port = connect_srv.sockets[0].getsockname()[1]

            async def fake_open_upstream_both(**kwargs):
                port = c_port if kwargs.get("target_port") == 443 else r_port
                rr, rw = await asyncio.open_connection("127.0.0.1", port)
                return node, rr, rw

            monkeypatch.setattr(gw, "_open_upstream", fake_open_upstream_both)

            try:
                for user in ("backbone-huawei-sh-1", "regular-client"):
                    auth_b64 = base64.b64encode(f"{user}:pw".encode()).decode()
                    cr, cw = await asyncio.open_connection("127.0.0.1", g_port)
                    cw.write(
                        (
                            f"GET http://example.com/ping HTTP/1.1\r\n"
                            f"Host: example.com\r\n"
                            f"Proxy-Authorization: Basic {auth_b64}\r\n"
                            f"Connection: close\r\n\r\n"
                        ).encode()
                    )
                    await cw.drain()
                    resp = await cr.read()
                    assert b"pong-payload" in resp
                    cw.close()
                    await cw.wait_closed()

                # Also exercise CONNECT branch with service="backbone"
                auth_b64 = base64.b64encode(b"hk-edge-1__service_backbone:pw").decode()
                cr, cw = await asyncio.open_connection("127.0.0.1", g_port)
                cw.write(
                    (
                        f"CONNECT example.com:443 HTTP/1.1\r\n"
                        f"Host: example.com:443\r\n"
                        f"Proxy-Authorization: Basic {auth_b64}\r\n\r\n"
                    ).encode()
                )
                await cw.drain()
                head = await cr.readuntil(b"\r\n\r\n")
                assert b"200 Connection Established" in head
                cw.write(b"hello")
                await cw.drain()
                if cw.can_write_eof():
                    cw.write_eof()
                body = await cr.read()
                assert body == b"world-connect"
                cw.close()
                await cw.wait_closed()
            finally:
                connect_srv.close()
                await connect_srv.wait_closed()
                gw_srv.close()
                await gw_srv.wait_closed()
                remote_srv.close()
                await remote_srv.wait_closed()

        asyncio.run(_run())
        assert gw._exit_usage_buffer == {}
        assert ("ex-attr-1", "gateway:huawei-sh-1") in gw._attributed_exit_usage_buffer
        assert ("ex-attr-1", "gateway:hk-edge-1") in gw._attributed_exit_usage_buffer
        assert ("ex-attr-1", "gateway:api") in gw._attributed_exit_usage_buffer
        asyncio.run(gw._flush_metrics())
        summary = st.get_exit_usage_summary()
        by_eid = {row.entry_id: row for row in summary.rows}
        assert "gateway:huawei-sh-1" in by_eid
        assert "gateway:hk-edge-1" in by_eid
        assert "gateway:api" in by_eid
        assert by_eid["gateway:huawei-sh-1"].bytes_in > 0
        assert by_eid["gateway:api"].bytes_in > 0
    finally:
        st.close()
        cleanup_sqlite_artifacts(db_path)


def test_backbone_reconcile_scope_backbone_vs_all_and_alerts(monkeypatch, storage):
    monkeypatch.setattr(api_srv, "API_TOKEN", "api-tok")
    monkeypatch.setattr(api_srv, "ADMIN_TOKEN", "")
    monkeypatch.setattr(api_srv, "SERVICE_TOKENS", {})
    client = TestClient(api_srv.app)
    headers = {"Authorization": "Bearer api-tok"}

    with pytest.raises(ValueError):
        storage.record_gateway_exit_usage([("ex-1", 10, 20, 1, "   ")], date_utc="2026-12-09")

    # Paired ingress + gateway:huawei-sh-1, plus direct hk-azure-1 and non-backbone gateway:api
    storage.ingest_exit_usage(
        "ing-batch-1",
        [
            {"exit_node": "ingress:huawei-sh-1", "bytes_in": 2500, "bytes_out": 2500, "connections": 4, "entry_id": "huawei-sh-1"},
            {"exit_node": "ingress:hk-azure-1", "bytes_in": 15000, "bytes_out": 15000, "connections": 12, "entry_id": "hk-azure-1"},
        ],
        date_utc="2026-12-09",
    )
    storage.record_gateway_exit_usage(
        [
            ("ex-paired", 2450, 2450, 4, "gateway:huawei-sh-1"),
            ("ex-api-only", 25000, 25000, 30, "gateway:api"),
        ],
        date_utc="2026-12-09",
    )

    r_backbone = client.get(
        "/v1/backbone/reconcile?date_utc=2026-12-09&drift_threshold=0.05",
        headers=headers,
    )
    assert r_backbone.status_code == 200
    d_bb = r_backbone.json()
    assert d_bb["reconcile_scope"] == "backbone"
    assert d_bb["ingress_total_bytes"] == 5000
    assert d_bb["exit_total_bytes"] == 4900
    assert d_bb["non_backbone_gateway_bytes"] == 50000
    assert d_bb["direct_exit_ingress_bytes"] == 30000
    assert d_bb["drift_bytes"] == 100
    assert d_bb["drift_ratio"] == 0.02
    assert d_bb["alert"] is False
    assert {x["exit_node"] for x in d_bb["by_exit"]} == {"ex-paired", "ingress:huawei-sh-1"}
    assert {e["entry_id"] for e in d_bb["by_entry"]} == {
        "huawei-sh-1",
        "hk-azure-1",
        "gateway:huawei-sh-1",
        "gateway:api",
    }

    r_all = client.get(
        "/v1/backbone/reconcile?date_utc=2026-12-09&drift_threshold=0.05&scope=all",
        headers=headers,
    )
    assert r_all.status_code == 200
    d_all = r_all.json()
    assert d_all["reconcile_scope"] == "all"
    assert d_all["ingress_total_bytes"] == 35000
    assert d_all["exit_total_bytes"] == 54900
    assert d_all["non_backbone_gateway_bytes"] == 50000
    assert d_all["direct_exit_ingress_bytes"] == 30000
    assert d_all["alert"] is True

    assert client.get("/v1/backbone/reconcile?scope=invalid", headers=headers).status_code == 422

    # Real paired drift must still alert under scope="backbone"
    storage.ingest_exit_usage(
        "ing-batch-2",
        [{"exit_node": "ingress:huawei-sh-1", "bytes_in": 2500, "bytes_out": 2500, "connections": 2, "entry_id": "huawei-sh-1"}],
        date_utc="2026-12-09",
    )
    r_drift = client.get(
        "/v1/backbone/reconcile?date_utc=2026-12-09&drift_threshold=0.05",
        headers=headers,
    )
    assert r_drift.status_code == 200
    assert r_drift.json()["ingress_total_bytes"] == 10000
    assert r_drift.json()["exit_total_bytes"] == 4900
    assert r_drift.json()["alert"] is True

    # Day with only gateway:api + direct hk-azure-1 does NOT false-alert
    storage.ingest_exit_usage(
        "ing-batch-3",
        [{"exit_node": "ingress:hk-azure-1", "bytes_in": 4000, "bytes_out": 4000, "connections": 3, "entry_id": "hk-azure-1"}],
        date_utc="2026-12-10",
    )
    storage.record_gateway_exit_usage(
        [("ex-api-only", 12000, 12000, 10, "gateway:api")],
        date_utc="2026-12-10",
    )
    r_unpaired = client.get("/v1/backbone/reconcile?date_utc=2026-12-10", headers=headers)
    assert r_unpaired.status_code == 200
    du = r_unpaired.json()
    assert du["ingress_total_bytes"] == 0
    assert du["exit_total_bytes"] == 0
    assert du["non_backbone_gateway_bytes"] == 24000
    assert du["direct_exit_ingress_bytes"] == 8000
    assert du["alert"] is False


# ---------------------------------------------------------------------------
# Fix 2: Refresh hot-reload & sequential overnight orchestrator
# ---------------------------------------------------------------------------


def test_reload_core_config_and_apply_dynamic_refresh(monkeypatch):
    import urllib.request

    # 1. Missing token -> False (no HTTP call)
    monkeypatch.delenv("IP_POOL_API_TOKEN", raising=False)
    monkeypatch.delenv("IP_POOL_ADMIN_TOKEN", raising=False)
    assert rc.reload_core_config() is False

    # 2. Valid token & HTTP 200 reloaded=True -> True
    seen_req = {}

    class _Resp:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return json.dumps({"reloaded": True, "nodes_loaded": 42}).encode()

    def fake_urlopen(req, timeout=15.0):
        seen_req["url"] = req.full_url
        seen_req["method"] = req.get_method()
        seen_req["auth"] = req.get_header("Authorization")
        seen_req["timeout"] = timeout
        return _Resp()

    monkeypatch.setenv("IP_POOL_API_BASE", "http://127.0.0.1:9199/")
    monkeypatch.setenv("IP_POOL_ADMIN_TOKEN", "adm-tok")
    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    assert rc.reload_core_config() is True
    assert seen_req == {
        "url": "http://127.0.0.1:9199/v1/config/reload",
        "method": "POST",
        "auth": "Bearer adm-tok",
        "timeout": 15.0,
    }

    # 3. apply_dynamic_refresh hot-reloads without restarting ip-pool-core
    cmds = []
    monkeypatch.setattr(os.path, "isdir", lambda p: False)
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: cmds.append(list(cmd)) or SimpleNamespace(returncode=0))
    monkeypatch.setattr(rc, "reload_core_config", lambda: True)
    assert rc.apply_dynamic_refresh() == "hot_reload"
    assert cmds == [["supervisorctl", "restart", "ip-pool-dynamic-sub-bridge"]]

    # 4. apply_dynamic_refresh falls back to restarting core only when hot-reload fails
    cmds.clear()
    monkeypatch.setattr(rc, "reload_core_config", lambda: False)
    assert rc.apply_dynamic_refresh() == "core_restarted"
    assert cmds == [
        ["supervisorctl", "restart", "ip-pool-dynamic-sub-bridge"],
        ["supervisorctl", "restart", "ip-pool-core"],
    ]

    # 5. All 4 refresh scripts reference apply_dynamic_refresh rather than restart_services
    for fname in (
        "sub_pool_refresh.py",
        "pigeonw_pool_refresh.py",
        "skyward_pool_refresh.py",
        "teleapi_pool_refresh.py",
    ):
        src = (SCRIPTS_DIR / fname).read_text(encoding="utf-8")
        assert "apply_dynamic_refresh" in src
        assert "from refresh_common import restart_services" not in src


def test_run_overnight_refresh_sh_syntax_order_and_failure_continuation(tmp_path):
    sh_path = SCRIPTS_DIR / "run_overnight_refresh.sh"
    assert os.access(sh_path, os.X_OK), "run_overnight_refresh.sh must be executable"
    assert "\r" not in sh_path.read_text(encoding="utf-8")
    syntax = subprocess.run(["bash", "-n", str(sh_path)], capture_output=True, text=True)
    assert syntax.returncode == 0, syntax.stderr

    # Build a mock /opt/ip-pool tree under tmp_path including real secrets_env.py
    import shutil
    repo = tmp_path / "repo"
    scripts = repo / "scripts"
    logs = tmp_path / "logs"
    scripts.mkdir(parents=True)
    logs.mkdir(parents=True)
    shutil.copy2(SCRIPTS_DIR / "secrets_env.py", scripts / "secrets_env.py")

    order_log = tmp_path / "order.txt"
    secrets = tmp_path / "secrets.env"
    secrets.write_text(
        "SUB1_URL=https://example.com/sub?a=1&b=2\n"
        "GATEWAY_PASSWORD=should-not-leak\n"
        "IP_POOL_SERVICE_TOKENS=svcA=secret\n",
        encoding="utf-8",
    )

    for name, rc_val in (
        ("sub_pool_refresh.py", 0),
        ("pigeonw_pool_refresh.py", 0),
        ("skyward_pool_refresh.py", 0),
        ("teleapi_pool_refresh.py", 0),
    ):
        (scripts / name).write_text(
            f"import os, sys\n"
            f"val = '|'.join([\n"
            f"    os.environ.get('SUB1_URL', ''),\n"
            f"    os.environ.get('GATEWAY_PASSWORD', 'MISSING'),\n"
            f"    os.environ.get('IP_POOL_SERVICE_TOKENS', 'MISSING'),\n"
            f"])\n"
            f"with open({str(order_log)!r}, 'a') as f:\n"
            f"    f.write('{name}:' + val + '\\n')\n"
            f"print('ran {name}')\n"
            f"sys.exit(int(os.environ.get('FAIL_{name.split('_')[0].upper()}', '{rc_val}')))\n",
            encoding="utf-8",
        )

    env = {
        k: v for k, v in os.environ.items()
        if k not in ("SUB1_URL", "GATEWAY_PASSWORD", "IP_POOL_SERVICE_TOKENS")
    }
    env.update(
        {
            "IP_POOL_SECRETS_FILE": str(secrets),
            "IP_POOL_DIR": str(repo),
            "IP_POOL_PYTHON": sys.executable,
            "IP_POOL_REFRESH_LOG_DIR": str(logs),
        }
    )

    res_ok = subprocess.run(["bash", str(sh_path)], env=env, capture_output=True, text=True)
    assert res_ok.returncode == 0, res_ok.stdout + res_ok.stderr
    assert "summary: sub=0 pigeonw=0 skyward=0 teleapi=0" in res_ok.stdout
    assert order_log.read_text(encoding="utf-8").splitlines() == [
        "sub_pool_refresh.py:https://example.com/sub?a=1&b=2|MISSING|MISSING",
        "pigeonw_pool_refresh.py:https://example.com/sub?a=1&b=2|MISSING|MISSING",
        "skyward_pool_refresh.py:https://example.com/sub?a=1&b=2|MISSING|MISSING",
        "teleapi_pool_refresh.py:https://example.com/sub?a=1&b=2|MISSING|MISSING",
    ]
    for lf in (
        "sub_pool_refresh.log",
        "pigeonw_pool_refresh.log",
        "skyward_pool_refresh.log",
        "teleapisub_pool_refresh.log",
    ):
        assert (logs / lf).exists()

    # Step 2 fails -> steps 3 & 4 still execute and script exits 1
    order_log.unlink()
    env_fail = dict(env)
    env_fail["FAIL_PIGEONW"] = "2"
    res_fail = subprocess.run(["bash", str(sh_path)], env=env_fail, capture_output=True, text=True)
    assert res_fail.returncode == 1
    assert "summary: sub=0 pigeonw=2 skyward=0 teleapi=0" in res_fail.stdout
    assert len(order_log.read_text(encoding="utf-8").splitlines()) == 4


# ---------------------------------------------------------------------------
# Fix 3: Target-health backoff jitter & calibrated systematic failure warning
# ---------------------------------------------------------------------------


def test_target_health_backoff_jitter_bounds_and_floor():
    assert TargetHealthTracker.RECHECK_JITTER_RATIO == 0.20

    # Clamping
    assert TargetHealthTracker(recheck_jitter=-1.0).recheck_jitter == 0.0
    assert TargetHealthTracker(recheck_jitter=0.9).recheck_jitter == 0.5

    # Default +-20% jitter stays within [720, 1080] and varies across samples
    t = TargetHealthTracker(bad_streak=2, bad_ttl_seconds=300.0)
    backoffs = []
    base_now = 1_700_000_000.0
    for idx in range(40):
        node = f"node-{idx}"
        t.record(node, "google", False, "timeout", now=base_now)
        t.record(node, "google", False, "timeout", now=base_now + 1.0)
        entry = t._state[(node, "google")]
        backoff = entry["next_probe_at"] - (base_now + 1.0)
        assert 900.0 * 0.8 <= backoff <= 900.0 * 1.2
        assert backoff >= 60.0
        backoffs.append(round(backoff, 3))
    assert len(set(backoffs)) > 5

    # Minimum backoff floor 60.0s holds even if RECHECK_BASE_SECONDS is smaller
    t_small = TargetHealthTracker(bad_streak=1, recheck_jitter=0.5)
    t_small.RECHECK_BASE_SECONDS = 80.0
    for idx in range(20):
        t_small.record(f"s-{idx}", "google", False, "err", now=base_now)
        assert t_small._state[(f"s-{idx}", "google")]["next_probe_at"] - base_now >= 60.0

    # Zero jitter stays exact
    t_exact = TargetHealthTracker(bad_streak=2, bad_ttl_seconds=300.0, recheck_jitter=0.0)
    t_exact.record("exact-1", "google", False, "err", now=base_now)
    t_exact.record("exact-1", "google", False, "err", now=base_now)
    assert t_exact.is_bad("exact-1", "google", now=base_now + 899.9)
    assert not t_exact.is_bad("exact-1", "google", now=base_now + 900.1)


def _run_probe_rounds(
    tmp_path, monkeypatch, caplog, total_nodes, fail_count, err_text, *, rounds=1
):
    monkeypatch.setenv("IP_POOL_TARGET_HEALTH_STATE", str(tmp_path / "th.json"))
    db_path = str(tmp_path / "probe_warn.db")
    st = Storage(db_path=db_path)
    try:
        for i in range(total_nodes):
            st.upsert_node(
                ProxyNode(
                    name=f"n-{i:04d}",
                    host="203.0.113.20",
                    port=11000 + i,
                    region="us-west",
                    egress_type="native_ipv4",
                    status=HealthStatus.HEALTHY.value,
                )
            )
        gw = ForwardProxyGateway(st, Router(st), host="127.0.0.1", port=0)
        gw.target_probe_scope = "all"
        gw.target_probe_interval = 0.0
        gw.target_probe_concurrency = 50
        gw.target_probe_timeout = 1.0

        fail_names = {f"n-{i:04d}" for i in range(fail_count)}
        done = asyncio.Event()
        completed_rounds = 0
        round_splits = [0]

        orig_list_nodes = st.list_nodes

        def _tracked_list_nodes():
            if completed_rounds > 0 and len(round_splits) <= completed_rounds:
                round_splits.append(len(caplog.records))
            return orig_list_nodes()

        monkeypatch.setattr(st, "list_nodes", _tracked_list_nodes)

        class _StubProber:
            def __init__(self, *a, **kw):
                pass

            async def probe_target_service(self, node, url):
                if url == TARGET_CLASS_CANARIES["google"] and node.name in fail_names:
                    return SimpleNamespace(success=False, error=err_text)
                return SimpleNamespace(success=True, error="")

            async def close_clients(self):
                return None

        import gateway.target_health_probe as thp_mod

        monkeypatch.setattr(thp_mod, "Prober", _StubProber)
        orig_refresh = gw.target_health.refresh_bad_cache

        def _after_refresh(persist=True):
            nonlocal completed_rounds
            orig_refresh(persist=persist)
            completed_rounds += 1
            if completed_rounds >= rounds:
                gw.target_probe_interval = 60.0
                done.set()

        monkeypatch.setattr(gw.target_health, "refresh_bad_cache", _after_refresh)

        async def _drive():
            runner = TargetHealthProbeLoop(gw)
            task = asyncio.create_task(runner.run())
            try:
                await asyncio.wait_for(done.wait(), timeout=10.0)
                await asyncio.sleep(0.02)
            finally:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

        caplog.clear()
        with caplog.at_level(logging.INFO, logger="tetherpool.gateway"):
            asyncio.run(_drive())

        round_splits.append(len(caplog.records))
        per_round = []
        for idx in range(rounds):
            start = round_splits[idx]
            end = round_splits[idx + 1]
            per_round.append(
                [rec for rec in caplog.records[start:end] if rec.name == "tetherpool.gateway"]
            )
        return per_round
    finally:
        st.close()
        cleanup_sqlite_artifacts(db_path)


def test_target_health_probe_warning_calibration(tmp_path, monkeypatch, caplog):
    assert SYSTEMATIC_TIMEOUT_FAIL_RATIO == 0.15
    assert _is_timeout_signature("Timeout (>8.0s)") is True
    assert _is_timeout_signature("AttributeError: foo") is False

    # 300 nodes * 3 classes = 900 probes; 50 Timeout failures (5.56% < 15%) -> NO warning in round 1 or 2
    recs_low_r1, recs_low_r2 = _run_probe_rounds(
        tmp_path / "c1",
        monkeypatch,
        caplog,
        total_nodes=300,
        fail_count=50,
        err_text="Timeout (>8.0s)",
        rounds=2,
    )
    for recs in (recs_low_r1, recs_low_r2):
        assert not any("systematic failure suspected" in r.message for r in recs)
        assert not any(r.levelno >= logging.WARNING for r in recs)

    # 300 nodes * 3 classes = 900 probes; 140 Timeout failures (15.56% >= 15%):
    # - Round 1 cold-start timeout burst is suppressed (no WARNING)
    # - Round 2+ steady-state timeout failure still emits WARNING
    recs_high_r1, recs_high_r2 = _run_probe_rounds(
        tmp_path / "c2",
        monkeypatch,
        caplog,
        total_nodes=300,
        fail_count=140,
        err_text="Timeout (>8.0s)",
        rounds=2,
    )
    assert not any("systematic failure suspected" in r.message for r in recs_high_r1)
    assert not any(r.levelno >= logging.WARNING for r in recs_high_r1)
    assert any(
        r.levelno == logging.WARNING and "systematic failure suspected" in r.message
        for r in recs_high_r2
    )

    # 300 nodes * 3 classes = 900 probes; 25 non-timeout code/TLS errors (2.78%) -> WARNING immediately in round 1
    (recs_code,) = _run_probe_rounds(
        tmp_path / "c3",
        monkeypatch,
        caplog,
        total_nodes=300,
        fail_count=25,
        err_text="AttributeError: missing attr",
        rounds=1,
    )
    assert any(
        r.levelno == logging.WARNING and "systematic failure suspected" in r.message
        for r in recs_code
    )


# ---------------------------------------------------------------------------
# Fix 4: backbone/health_reporter.py probe cache
# ---------------------------------------------------------------------------


def test_health_reporter_probe_cache_hit_expiry_endpoint_and_dead(tmp_path, monkeypatch, capsys):
    hr = _load_health_reporter()
    state_file = tmp_path / "health_cache.json"
    monkeypatch.setenv("IP_POOL_API_TOKEN", "tok")
    monkeypatch.setenv("IP_POOL_BACKBONE_HEALTH_STATE_FILE", str(state_file))

    entry = {"entry_id": "hk-1", "server": "1.2.3.4", "port": 443, "enabled": True}
    probe_calls = []
    posted = []
    probe_result = {"up": True}
    clock = {"now": 1000.0}

    monkeypatch.setattr(hr.time, "time", lambda: clock["now"])
    monkeypatch.setattr(
        hr,
        "probe",
        lambda host, port, timeout: probe_calls.append((host, port)) or probe_result["up"],
    )

    def fake_req(url, token, timeout, payload=None):
        if payload is None:
            return [dict(entry)]
        posted.append((url, payload))
        return {}

    monkeypatch.setattr(hr, "_request", fake_req)

    # 1. Default cache=0 always probes and writes no cache file
    monkeypatch.delenv("IP_POOL_BACKBONE_PROBE_CACHE_SECONDS", raising=False)
    assert hr.main() == 0
    assert hr.main() == 0
    assert len(probe_calls) == 2
    assert not state_file.exists()

    # 2. With TTL=180: first run probes & populates cache
    probe_calls.clear()
    posted.clear()
    monkeypatch.setenv("IP_POOL_BACKBONE_PROBE_CACHE_SECONDS", "180")
    assert hr.main() == 0
    assert probe_calls == [("1.2.3.4", 443)]
    assert state_file.exists()
    cached = json.loads(state_file.read_text(encoding="utf-8"))
    assert cached["hk-1"] == {"endpoint": "1.2.3.4:443", "health": "healthy", "probed_at": 1000.0}

    # 3. Within TTL: skips probe(), still posts healthy, prints "(cached)"
    capsys.readouterr()
    clock["now"] = 1120.0
    assert hr.main() == 0
    out = capsys.readouterr().out
    assert probe_calls == [("1.2.3.4", 443)]
    assert len(posted) == 2 and posted[-1] == ("http://127.0.0.1:9100/v1/entries/hk-1/health", {"health": "healthy"})
    assert "hk-1 -> healthy (cached)" in out

    # 4. Endpoint change within TTL invalidates cache -> active probe
    entry["port"] = 8443
    assert hr.main() == 0
    assert probe_calls == [("1.2.3.4", 443), ("1.2.3.4", 8443)]

    # 5. TTL expired -> active probe again
    clock["now"] = 1400.0
    assert hr.main() == 0
    assert len(probe_calls) == 3

    # 6. Dead result is NEVER cached and evicts prior cache entry atomically
    probe_result["up"] = False
    clock["now"] = 1600.0
    assert hr.main() == 0
    assert len(probe_calls) == 4
    cached_after_dead = json.loads(state_file.read_text(encoding="utf-8"))
    assert "hk-1" not in cached_after_dead
    # Next run even immediately after still probes actively
    assert hr.main() == 0
    assert len(probe_calls) == 5

    # 7. Corrupt cache file recovers cleanly and actively probes
    probe_result["up"] = True
    state_file.write_text("{corrupt-json", encoding="utf-8")
    clock["now"] = 1620.0
    assert hr.main() == 0
    assert len(probe_calls) == 6
    recovered = json.loads(state_file.read_text(encoding="utf-8"))
    assert recovered["hk-1"]["health"] == "healthy"


# ---------------------------------------------------------------------------
# Fix 5: Drop redundant idx_history_time on telemetry DB
# ---------------------------------------------------------------------------


def test_telemetry_db_drops_redundant_idx_history_time_and_keeps_covering_index(tmp_path):
    db_path = str(tmp_path / "idx_drop.db")
    telemetry_path = str(tmp_path / "idx_drop.telemetry.db")

    # Simulate an existing legacy telemetry DB that still has idx_history_time
    legacy_conn = sqlite3.connect(telemetry_path)
    legacy_conn.executescript(
        """
        CREATE TABLE probe_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            node_name TEXT NOT NULL,
            success INTEGER NOT NULL,
            exit_ip TEXT,
            latency_ms REAL,
            error TEXT,
            probed_at TEXT NOT NULL
        );
        CREATE INDEX idx_history_time ON probe_history(probed_at);
        """
    )
    legacy_conn.commit()
    legacy_conn.close()

    st = Storage(db_path=db_path)
    try:
        with st._get_telemetry_conn() as tconn:
            names = {
                r[0]
                for r in tconn.execute(
                    "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='probe_history'"
                ).fetchall()
            }
            assert "idx_history_time" not in names
            assert "idx_history_probed_node_success" in names

            plan_rows = tconn.execute(
                "EXPLAIN QUERY PLAN DELETE FROM probe_history WHERE probed_at < ?",
                ("2026-01-01T00:00:00",),
            ).fetchall()
            plan_text = " | ".join(str(r[-1]) for r in plan_rows)
            assert "idx_history_probed_node_success" in plan_text, plan_text
            assert "SCAN probe_history" not in plan_text, plan_text
    finally:
        st.close()
        cleanup_sqlite_artifacts(db_path)


# ---------------------------------------------------------------------------
# Fix 6 (polish wave): backup_db telemetry WAL truncate & import_standalone fault_domain
# ---------------------------------------------------------------------------


def _seed_wal_db(db_path: Path, table: str) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA wal_autocheckpoint=0;")
    conn.execute(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY, payload TEXT NOT NULL)")
    conn.executemany(
        f"INSERT INTO {table} (payload) VALUES (?)",
        [(f"row-{i}-" + ("x" * 128),) for i in range(40)],
    )
    conn.commit()
    # Keep connection idle-open so SQLite does not auto-checkpoint/unlink -wal on close.
    return conn


def test_backup_db_truncates_main_and_telemetry_wal(tmp_path, monkeypatch):
    import backup_db

    root = tmp_path / "pool"
    data_dir = root / "data"
    data_dir.mkdir(parents=True)
    main_db = data_dir / "ip_pool.db"
    tel_db = data_dir / "ip_pool.telemetry.db"
    main_wal = data_dir / "ip_pool.db-wal"
    tel_wal = data_dir / "ip_pool.telemetry.db-wal"

    c_main = _seed_wal_db(main_db, "nodes")
    c_tel = _seed_wal_db(tel_db, "probe_history")
    try:
        assert main_wal.is_file() and main_wal.stat().st_size > 0
        assert tel_wal.is_file() and tel_wal.stat().st_size > 0

        rc = backup_db.main(["--root", str(root)])
        assert rc == 0

        snaps = list((data_dir / "snapshots" / "daily").glob("ip_pool-*.db"))
        assert len(snaps) == 1
        snap_conn = sqlite3.connect(str(snaps[0]))
        try:
            assert snap_conn.execute("PRAGMA quick_check;").fetchone()[0] == "ok"
        finally:
            snap_conn.close()
        assert (not main_wal.exists()) or main_wal.stat().st_size == 0
        assert (not tel_wal.exists()) or tel_wal.stat().st_size == 0

        # Busy telemetry DB on checkpoint must still exit 0 cleanly (distinct snapshot timestamp)
        c_tel.executemany(
            "INSERT INTO probe_history (payload) VALUES (?)",
            [(f"busy-{i}-" + ("y" * 64),) for i in range(10)],
        )
        c_tel.commit()
        orig_connect = backup_db.sqlite3.connect

        def _busy_tel_connect(path, *args, **kwargs):
            if Path(path) == tel_db:
                raise sqlite3.OperationalError("database is locked")
            return orig_connect(path, *args, **kwargs)

        monkeypatch.setattr(backup_db.sqlite3, "connect", _busy_tel_connect)
        monkeypatch.setattr(backup_db.time, "strftime", lambda fmt: "20990101-000001" if fmt == "%Y%m%d-%H%M%S" else "2099-01-01 00:00:01")
        assert backup_db.main(["--root", str(root)]) == 0
    finally:
        c_main.close()
        c_tel.close()
        cleanup_sqlite_artifacts(str(main_db))
        cleanup_sqlite_artifacts(str(tel_db))


def test_import_standalone_per_group_fault_domain_default_and_override(tmp_path, monkeypatch):
    import yaml
    import import_standalone as isa

    seen_domains = []

    def _capture_cmd_import(args):
        seen_domains.append((args.group, args.fault_domain))
        return 0

    monkeypatch.setattr(isa, "cmd_import", _capture_cmd_import)

    # 1. Default omitted -> tebi-<group>
    with pytest.raises(SystemExit) as exc1:
        isa.main(["import", "sub.yaml", "--group", "alpha"])
    assert exc1.value.code == 0

    # 2. Empty / whitespace override -> falls back to tebi-<group>
    with pytest.raises(SystemExit) as exc2:
        isa.main(["import", "sub.yaml", "--group", "beta", "--fault-domain", "   "])
    assert exc2.value.code == 0

    # 3. Explicit --fault-domain override is preserved
    with pytest.raises(SystemExit) as exc3:
        isa.main(["import", "sub.yaml", "--group", "gamma", "--fault-domain", "custom-dom"])
    assert exc3.value.code == 0

    assert seen_domains == [
        ("alpha", "tebi-alpha"),
        ("beta", "tebi-beta"),
        ("gamma", "custom-dom"),
    ]

    # 4. End-to-end non-dry-run persistence writes per-group fault_domain to manifest & nodes.yaml
    monkeypatch.undo()
    (tmp_path / "config").mkdir()
    nodes_yaml = tmp_path / "config" / "nodes.yaml"
    nodes_yaml.write_text(yaml.dump({"nodes": []}), encoding="utf-8")
    saved_manifest = {}

    monkeypatch.setattr(isa, "REPO", tmp_path)
    monkeypatch.setattr(isa.np, "load_manifest", lambda: {"groups": {}, "updated": ""})
    monkeypatch.setattr(isa.np, "save_manifest", lambda m: saved_manifest.update(m))
    monkeypatch.setattr(isa.np, "next_free_ports", lambda *a, **k: [11501])
    monkeypatch.setattr(isa.np, "next_free_seq", lambda *a, **k: 410)
    monkeypatch.setattr(isa.np, "NODES_YAML", nodes_yaml)
    monkeypatch.setattr(
        isa,
        "load_source",
        lambda s: {
            "proxies": [
                {"name": "US-Node-1", "type": "http", "server": "brd.superproxy.io", "port": 44445}
            ]
        },
    )
    monkeypatch.setattr(
        isa.subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess([], 0, "", ""),
    )

    with pytest.raises(SystemExit) as exc_e2e:
        isa.main(["import", "x", "--group", "delta", "--region", "us-west"])
    assert exc_e2e.value.code == 0
    assert saved_manifest["groups"]["delta"]["bridge_core"]["fault_domain"] == "tebi-delta"
    written_nodes = yaml.safe_load(nodes_yaml.read_text(encoding="utf-8"))["nodes"]
    assert len(written_nodes) == 1
    assert written_nodes[0]["fault_domain"] == "tebi-delta"
