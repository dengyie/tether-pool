"""Regression tests for production code-review root-cause fixes."""

import argparse
import asyncio
import json
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from fastapi.testclient import TestClient

REPO = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = str(REPO / "scripts")
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

from core.circuit import CircuitBreaker  # noqa: E402
from core.models import HealthStatus, ProbeResult, ProxyNode  # noqa: E402
from core.prober import Prober  # noqa: E402
from core.storage import Storage  # noqa: E402
import api.server as api_server  # noqa: E402
import gateway.mesh_chain_proxy as mcp  # noqa: E402
import gateway.server as gw_server  # noqa: E402
import gateway.transport as gw_transport  # noqa: E402


def _socks5_client_stream() -> asyncio.StreamReader:
    r = asyncio.StreamReader()
    r.feed_data(b"\x05\x01\x02")          # greeting: 1 method = user/pass
    r.feed_data(b"\x01\x04node\x00")     # auth: ver=1, ulen=4, 'node', plen=0
    r.feed_data(b"\x05\x01\x00\x01")    # CONNECT IPv4
    r.feed_data(b"\x01\x01\x01\x01")    # 1.1.1.1
    r.feed_data(b"\x01\xbb")              # 443
    r.feed_eof()
    return r

# ---------------------------------------------------------------------------
# P1-1: mesh_chain_proxy upstream socket ownership + transport bound timeout
# ---------------------------------------------------------------------------

def test_mesh_chain_closes_upstream_when_hop_times_out_and_client_closed(monkeypatch):
    """If hop1/hop2 times out after client already closed, up_writer MUST still close."""

    async def _run():
        closed_flags = {"opened": False, "up": False}

        client_reader = _socks5_client_stream()

        class _BrokenClientWriter:
            def write(self, data):
                pass

            async def drain(self):
                if closed_flags["opened"]:
                    raise ConnectionResetError("client closed while hop timed out")

            def is_closing(self):
                return True

            def close(self):
                pass

            async def wait_closed(self):
                pass

        class _FakeUpstreamWriter:
            def close(self):
                closed_flags["up"] = True

            async def wait_closed(self):
                pass

            def is_closing(self):
                return closed_flags["up"]

        async def _fake_open_connection(host, port, limit=None):
            closed_flags["opened"] = True
            return object(), _FakeUpstreamWriter()

        async def _timeout_handshake(*a, **k):
            raise asyncio.TimeoutError()

        async def _fake_node_map():
            return {"node": ("10.144.144.14", 10881)}

        monkeypatch.setattr(mcp, "get_node_map_async", _fake_node_map)
        monkeypatch.setattr(asyncio, "open_connection", _fake_open_connection)
        monkeypatch.setattr(mcp, "socks5_handshake_on_stream", _timeout_handshake)

        await mcp.handle_client(client_reader, _BrokenClientWriter())
        assert closed_flags["opened"] is True
        assert closed_flags["up"] is True, "up_writer leaked on timeout + client reset"

    asyncio.run(_run())


def test_mesh_chain_closes_upstream_on_incomplete_read(monkeypatch):
    """IncompleteReadError during upstream SOCKS5 handshake must close up_writer."""

    async def _run():
        closed_flags = {"up": False, "reply": b""}

        client_reader = _socks5_client_stream()

        class _ClientWriter:
            def write(self, data):
                closed_flags["reply"] += data

            async def drain(self):
                pass

            def close(self):
                pass

            async def wait_closed(self):
                pass

        class _FakeUpstreamWriter:
            def close(self):
                closed_flags["up"] = True

            async def wait_closed(self):
                pass

        async def _fake_open_connection(host, port, limit=None):
            return object(), _FakeUpstreamWriter()

        async def _eof_handshake(*a, **k):
            raise asyncio.IncompleteReadError(b"\x05", 2)

        async def _fake_node_map():
            return {"node": ("10.144.144.14", 10881)}

        monkeypatch.setattr(mcp, "get_node_map_async", _fake_node_map)
        monkeypatch.setattr(asyncio, "open_connection", _fake_open_connection)
        monkeypatch.setattr(mcp, "socks5_handshake_on_stream", _eof_handshake)

        await mcp.handle_client(client_reader, _ClientWriter())
        assert closed_flags["up"] is True
        assert closed_flags["reply"][-10:][:2] == bytes([0x05, mcp.REP_CONNECTION_REFUSED])

    asyncio.run(_run())


def test_socks5_send_connect_request_times_out_on_bound_addr_stall():
    """Bound-address tail reads must obey timeout instead of stalling indefinitely."""

    async def _run():
        reader = asyncio.StreamReader()
        reader.feed_data(b"\x05\x00\x00\x01")  # success header, then stall before 4+2 bytes

        class _NullWriter:
            def write(self, data):
                pass

            async def drain(self):
                pass

        with pytest.raises(asyncio.TimeoutError):
            await gw_transport._socks5_send_connect_request(
                reader, _NullWriter(), "1.1.1.1", 443, timeout=0.05
            )

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# P1-2: update_probe_result hot commit isolated from telemetry DB errors
# ---------------------------------------------------------------------------

def test_update_probe_result_isolates_telemetry_failure(tmp_path, monkeypatch):
    """Cold telemetry DB failure must NOT suppress transition_event or snapshot patch."""
    db_path = tmp_path / "hot.db"
    st = Storage(str(db_path))
    try:
        st.upsert_node(ProxyNode(
            name="tebi-tele-fail",
            host="127.0.0.1",
            port=21001,
            region="jp",
            egress_type="clash_proxy",
            status=HealthStatus.DEGRADED.value,
            consecutive_failures=1,
        ))
        _ = st.list_nodes_snapshot()  # prime snapshot cache

        class _BrokenTeleCtx:
            def __enter__(self):
                raise sqlite3.OperationalError("database is locked")

            def __exit__(self, *args):
                return False

        monkeypatch.setattr(st, "_get_telemetry_conn", lambda: _BrokenTeleCtx())

        res, event = st.update_probe_result(
            ProbeResult(node_name="tebi-tele-fail", success=False, error="timeout")
        )
        assert res.success is False
        assert event is not None and event.to_state == HealthStatus.DEAD.value
        assert event.from_state == HealthStatus.DEGRADED.value
        assert st.get_node("tebi-tele-fail").status == HealthStatus.DEAD.value
        snap_node = next(n for n in st.list_nodes_snapshot() if n.name == "tebi-tele-fail")
        assert snap_node.status == HealthStatus.DEAD.value
    finally:
        st.close()


# ---------------------------------------------------------------------------
# P1-3: failover_to_aws.sh health gate rejects partial failure
# ---------------------------------------------------------------------------

def test_failover_to_aws_health_gate_rejects_partial_unit_failure():
    script_text = (REPO / "scripts" / "failover_to_aws.sh").read_text(encoding="utf-8")
    assert "systemctl is-active --quiet $UNITS" in script_text
    assert "grep -qvE" not in script_text


# ---------------------------------------------------------------------------
# P1-4: auth middleware does not buffer chunked body without Content-Length
# ---------------------------------------------------------------------------

def test_auth_middleware_does_not_read_chunked_body_without_content_length(monkeypatch):
    monkeypatch.setattr(api_server, "SERVICE_TOKENS", {"grok2api": "tok-grok"})
    monkeypatch.setattr(api_server, "API_TOKEN", "")
    monkeypatch.setattr(api_server, "ADMIN_TOKEN", "")

    body_reads = {"count": 0}

    async def _bomb_json(self):
        body_reads["count"] += 1
        raise AssertionError("pre-auth middleware must not parse JSON body when Content-Length is absent")

    from starlette.requests import Request as StarletteRequest
    monkeypatch.setattr(StarletteRequest, "json", _bomb_json)

    client = TestClient(api_server.app)

    def _chunked():
        yield b'{"service":"grok2api"}'

    resp = client.post(
        "/v1/acquire",
        content=_chunked(),
        headers={"Content-Type": "application/json"},
    )
    assert resp.status_code == 401
    assert body_reads["count"] == 0


# ---------------------------------------------------------------------------
# P2-1: sub15_snapshot_refresh passes secrets via stdin & tmp in target dir
# ---------------------------------------------------------------------------

def test_sub15_refresh_uses_stdin_config_and_same_dir_tmp(tmp_path, monkeypatch):
    import sub15_snapshot_refresh as sub15

    sec_sub = tmp_path / "sub15.env"
    sec_sub.write_text('SUB15_SOURCE_URL=https://secret.example/sub?token=abc\n', encoding="utf-8")
    sec_main = tmp_path / "main.env"
    sec_main.write_text('GATEWAY_PASSWORD=supersecretpw\n', encoding="utf-8")
    snap = tmp_path / "data" / "sub15" / "clash-latest.yaml"

    monkeypatch.setattr(sub15, "SECRETS", sec_sub)
    monkeypatch.setattr(sub15, "SECRETS_MAIN", sec_main)
    monkeypatch.setattr(sub15, "SNAPSHOT", snap)

    captured = {}

    def _fake_run(cmd, input=None, **kwargs):
        captured["cmd"] = cmd
        captured["input"] = input
        out_idx = cmd.index("-o") + 1
        out_path = Path(cmd[out_idx])
        assert out_path.parent == snap.parent
        out_path.write_text(
            yaml.safe_dump({"proxies": [{"name": f"n{i}", "type": "http", "server": "1.1.1.1", "port": 80} for i in range(12)]}),
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(sub15.subprocess, "run", _fake_run)
    rc = sub15.main()
    assert rc == 0
    assert snap.exists()
    joined_argv = " ".join(captured["cmd"])
    assert "supersecretpw" not in joined_argv
    assert "secret.example" not in joined_argv
    assert "-K" in captured["cmd"]
    assert "supersecretpw" in captured["input"]
    assert "https://secret.example/sub?token=abc" in captured["input"]


# ---------------------------------------------------------------------------
# P2-2: import_standalone --replace cleans nodes.yaml & cmd_relay validates
# ---------------------------------------------------------------------------

def test_import_standalone_replace_prunes_old_nodes_yaml(tmp_path, monkeypatch):
    import import_standalone as isa

    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir(exist_ok=True)
    nodes_yaml = cfg_dir / "nodes.yaml"
    nodes_yaml.write_text(yaml.safe_dump({"nodes": []}), encoding="utf-8")
    manifest = {"groups": {}, "updated": ""}

    monkeypatch.setattr(isa, "REPO", tmp_path)
    monkeypatch.setattr(isa.np, "NODES_YAML", nodes_yaml)
    monkeypatch.setattr(isa.np, "load_manifest", lambda: manifest)
    monkeypatch.setattr(isa.np, "save_manifest", lambda m: manifest.update(m))
    seq_counter = {"v": 500}
    monkeypatch.setattr(isa.np, "next_free_seq", lambda *a, **k: seq_counter.__setitem__("v", seq_counter["v"] + 10) or seq_counter["v"])
    monkeypatch.setattr(isa.np, "next_free_ports", lambda *a, **k: [11501, 11502])
    monkeypatch.setattr(isa.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess([], 0, "", ""))

    monkeypatch.setattr(isa, "load_source", lambda s: {"proxies": [
        {"name": f"A{i}", "type": "socks5", "server": "8.8.8.8", "port": 1080} for i in range(2)
    ]})
    rc1 = isa.cmd_import(argparse.Namespace(
        source="x", group="repgrp", region="jp", tier="standard", prefix=None,
        filter_type="", filter_server="", tags="datacenter", port_base=None,
        fault_domain="tebi-repgrp", replace=False, dry_run=False,
    ))
    assert rc1 == 0
    first_names = [n["name"] for n in yaml.safe_load(nodes_yaml.read_text())["nodes"]]
    assert len(first_names) == 2

    rc2 = isa.cmd_import(argparse.Namespace(
        source="x", group="repgrp", region="jp", tier="standard", prefix=None,
        filter_type="", filter_server="", tags="datacenter", port_base=None,
        fault_domain="tebi-repgrp", replace=True, dry_run=False,
    ))
    assert rc2 == 0
    second_names = [n["name"] for n in yaml.safe_load(nodes_yaml.read_text())["nodes"]]
    assert len(second_names) == 2
    assert set(first_names).isdisjoint(second_names), f"orphan nodes remained: {second_names}"


def test_import_standalone_cmd_relay_aborts_on_validation_failure(tmp_path, monkeypatch):
    import import_standalone as isa

    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir(exist_ok=True)
    merged = cfg_dir / "static-standalone-bridge.yaml"
    original = yaml.safe_dump({"proxies": [{"name": "G-01", "type": "http", "server": "s", "port": 1}], "listeners": []})
    merged.write_text(original, encoding="utf-8")
    relay_file = cfg_dir / "relay-nodes.local.yaml"
    relay_file.write_text(yaml.safe_dump({"relay_nodes": [{"name": "r1", "type": "vless", "server": "1.1.1.1", "port": 443}]}), encoding="utf-8")

    monkeypatch.setattr(isa, "REPO", tmp_path)
    monkeypatch.setattr(isa, "RELAY_LOCAL_YAML", relay_file)
    monkeypatch.setattr(isa.np, "load_manifest", lambda: {"groups": {"g": {"clash_node_prefix": "G-"}}})
    monkeypatch.setattr(isa.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess([], 1, "", "bad config"))

    rc = isa.cmd_relay(argparse.Namespace(group="g", mode="on", relay_node="r1"))
    assert rc == 2
    assert merged.read_text(encoding="utf-8") == original
    assert not merged.with_suffix(".yaml.new").exists()


# ---------------------------------------------------------------------------
# P2-3 & P2-4: off-loop probe lookup & prune cleans _node_locks + _flap_trips
# ---------------------------------------------------------------------------

def test_probe_test_node_runs_storage_lookup_off_event_loop(monkeypatch):
    called_threads = []
    main_ident = threading.get_ident()

    class _FakeStorage:
        def get_node(self, name):
            called_threads.append(threading.get_ident())
            return None

    monkeypatch.setattr(api_server, "storage", _FakeStorage())
    monkeypatch.setattr(api_server, "API_TOKEN", "")
    monkeypatch.setattr(api_server, "ADMIN_TOKEN", "")
    monkeypatch.setattr(api_server, "SERVICE_TOKENS", {})

    client = TestClient(api_server.app)
    r = client.post("/v1/probe/test_node?node_name=missing")
    assert r.status_code == 404
    assert called_threads and all(tid != main_ident for tid in called_threads)


def test_load_initial_nodes_prunes_prober_locks_and_flap_trips(tmp_path, monkeypatch):
    cfg = tmp_path / "nodes.yaml"
    cfg.write_text(yaml.safe_dump({
        "nodes": [{
            "name": "keep-1",
            "host": "127.0.0.1",
            "port": 21001,
            "region": "jp",
            "egress_type": "clash_proxy",
            "tags": [],
        }]
    }), encoding="utf-8")

    st = Storage(str(tmp_path / "pool.db"))
    pr = Prober(st)
    try:
        st.upsert_node(ProxyNode(
            name="retire-1", host="127.0.0.1", port=21002,
            region="jp", egress_type="clash_proxy", tags=[],
        ))
        async def _prime_lock():
            return pr._node_lock("retire-1")
        asyncio.run(_prime_lock())
        CircuitBreaker.record_trip_and_count("retire-1")
        assert "retire-1" in pr._node_locks
        assert "retire-1" in CircuitBreaker._flap_trips

        monkeypatch.setattr(api_server, "storage", st)
        monkeypatch.setattr(api_server, "prober", pr)
        monkeypatch.setattr(api_server, "CONFIG_FILE", str(cfg))
        monkeypatch.setattr(api_server, "PRUNE_MISSING_NODES", True)
        monkeypatch.setattr(api_server, "MIN_CONFIG_NODES_FOR_PRUNE", 1)

        api_server.load_initial_nodes()
        assert "retire-1" not in pr._node_locks
        assert "retire-1" not in CircuitBreaker._flap_trips
    finally:
        CircuitBreaker.reset_flap_tracker()
        st.close()


# ---------------------------------------------------------------------------
# P3 & Suggestion checks
# ---------------------------------------------------------------------------

def test_core_allocator_no_adapter_import_and_suppress_mesh_feedback_default(monkeypatch):
    import os
    alloc_src = (REPO / "core" / "allocator.py").read_text(encoding="utf-8")
    assert "from adapters" not in alloc_src and "import adapters" not in alloc_src
    env = {k: v for k, v in os.environ.items() if k != "GATEWAY_SUPPRESS_MESH_FEEDBACK"}
    proc = subprocess.run(
        [sys.executable, "-c", "import gateway.server as g; assert g.SUPPRESS_MESH_FEEDBACK is False"],
        cwd=str(REPO), env=env, capture_output=True, text=True, check=False,
    )
    assert proc.returncode == 0, proc.stderr


# ---------------------------------------------------------------------------
# Live-observed gateway & standby watchdog fixes
# ---------------------------------------------------------------------------

def test_gateway_zero_byte_eof_does_not_log_error(tmp_path, monkeypatch, caplog):
    """0-byte client disconnect/EOF before HTTP headers must not emit ERROR traceback."""
    import logging
    from core.router import Router

    monkeypatch.setenv("IP_POOL_TARGET_HEALTH_STATE", str(tmp_path / "th.json"))
    st = Storage(str(tmp_path / "gw.db"))
    try:
        gw = gw_server.ForwardProxyGateway(st, Router(st))
        closed = {"flag": False}

        class _Writer:
            def get_extra_info(self, key, default=None):
                return ("127.0.0.1", 12345) if key == "peername" else default

            def is_closing(self):
                return closed["flag"]

            def close(self):
                closed["flag"] = True

            async def wait_closed(self):
                pass

        async def _run():
            reader = asyncio.StreamReader()
            reader.feed_eof()
            await gw.handle_client(reader, _Writer())

        with caplog.at_level(logging.ERROR, logger="tetherpool.gateway"):
            asyncio.run(_run())

        assert closed["flag"] is True
        assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
    finally:
        st.close()


def test_gateway_pinned_upstream_logs_nonempty_timeout_reason(tmp_path, monkeypatch, caplog):
    """_open_pinned_upstream must log non-empty reason (e.g. TimeoutError) when TimeoutError fires."""
    import logging
    from core.router import Router

    monkeypatch.setenv("IP_POOL_TARGET_HEALTH_STATE", str(tmp_path / "th2.json"))
    st = Storage(str(tmp_path / "gw_pin.db"))
    try:
        st.upsert_node(ProxyNode(
            name="pin-node-1",
            host="127.0.0.1",
            port=21001,
            region="jp",
            egress_type="clash_proxy",
            status=HealthStatus.HEALTHY.value,
        ))
        gw = gw_server.ForwardProxyGateway(st, Router(st))

        async def _timeout_connect(*a, **k):
            raise asyncio.TimeoutError()

        monkeypatch.setattr(gw, "connect_upstream_adaptive", _timeout_connect)

        with caplog.at_level(logging.ERROR, logger="tetherpool.gateway"):
            with pytest.raises(gw_server.UpstreamFailoverError):
                asyncio.run(gw._open_pinned_upstream("pin-node-1", "www.cloudflare.com", 443, None))

        errs = [r.getMessage() for r in caplog.records if "pinned upstream" in r.getMessage()]
        assert errs and "TimeoutError" in errs[0]
    finally:
        st.close()


def test_standby_watchdog_probes_auth_exempt_metrics():
    script_path = REPO / "scripts" / "ip_pool_standby_watchdog.sh"
    text = script_path.read_text(encoding="utf-8")
    assert "http://${TEBI_MESH}:${TEBI_GW_PORT}/metrics" in text
    assert 'http://${TEBI_MESH}:${TEBI_GW_PORT}/"' not in text
    res = subprocess.run(["bash", "-n", str(script_path)], capture_output=True, text=True, check=False)
    assert res.returncode == 0, res.stderr
