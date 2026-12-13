"""Regression & performance tests for Wave-1 reliability, CPU, and memory fixes."""

import asyncio
import json
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import api.server
from api import lifecycle
from core.circuit import CircuitBreaker
from core.models import EgressType, HealthStatus, ProbeResult, ProxyNode
import core.prober as prober_mod
from core.router import Router
from core.storage import Storage
from core.target_health import TARGET_CLASS_CANARIES
from core.yaml_util import yaml_safe_load
from gateway import mesh_chain_proxy
from gateway.server import ForwardProxyGateway
from gateway.target_health_probe import TargetHealthProbeLoop
from tests.conftest import cleanup_sqlite_artifacts

REPO_ROOT = Path(__file__).resolve().parent.parent


def _mk_node(
    name: str,
    host: str = "10.0.0.1",
    port: int = 10000,
    fault_domain: str = "",
    status: str = HealthStatus.HEALTHY.value,
    tags=None,
    dead_since: str | None = None,
) -> ProxyNode:
    return ProxyNode(
        name=name,
        host=host,
        port=port,
        region="us-west",
        egress_type=EgressType.NATIVE_IPV4.value,
        fault_domain=fault_domain,
        status=status,
        tags=tags or [],
        dead_since=dead_since,
    )


# ---------------------------------------------------------------------------
# 1. CircuitBreaker.allow_trip single-node domain vs multi-node vs 30% global
# ---------------------------------------------------------------------------


def test_allow_trip_single_node_domain_permitted_and_two_node_domain_capped(tmp_path):
    db_path = str(tmp_path / "cb_domain.db")
    st = Storage(db_path=db_path)
    try:
        assert CircuitBreaker.MIN_DOMAIN_SIZE_FOR_GUARD == 2

        # Single-node domain (total=1, dead=0) + 2-node domain (total=2, dead=1)
        # + 22 healthy padding nodes -> total pool >= MIN_POOL_FOR_GUARD (20).
        st.upsert_node(_mk_node("single-0", port=10001, fault_domain="dom-single", status=HealthStatus.DEGRADED.value))
        st.upsert_node(_mk_node("two-0", port=10002, fault_domain="dom-two", status=HealthStatus.DEAD.value))
        st.upsert_node(_mk_node("two-1", port=10003, fault_domain="dom-two", status=HealthStatus.DEGRADED.value))
        for i in range(22):
            st.upsert_node(_mk_node(f"pad-{i}", port=11000 + i, fault_domain=f"dom-pad-{i}"))

        conn = sqlite3.connect(db_path)
        try:
            allowed_single, reason_single = CircuitBreaker.allow_trip(st.get_node("single-0"), conn)
            assert allowed_single is True
            assert reason_single == "allowed"

            allowed_two, reason_two = CircuitBreaker.allow_trip(st.get_node("two-1"), conn)
            assert allowed_two is False
            assert reason_two == "ejection_capped_domain_over_50pct"
        finally:
            conn.close()

        # End-to-end through update_probe_result: single-node domain transitions to DEAD
        st.update_probe_result(ProbeResult(node_name="single-0", success=False, error="timeout"))
        assert st.get_node("single-0").status == HealthStatus.DEAD.value
    finally:
        st.close()
        cleanup_sqlite_artifacts(db_path)


def test_allow_trip_single_node_domain_still_enforces_global_panic_cap(tmp_path):
    db_path = str(tmp_path / "cb_global.db")
    st = Storage(db_path=db_path)
    try:
        # 20 distinct single-node domains; 6 dead (30%), 7th would be 7/20 = 35% > 30%.
        for i in range(20):
            status = HealthStatus.DEAD.value if i < 6 else (
                HealthStatus.DEGRADED.value if i == 6 else HealthStatus.HEALTHY.value
            )
            st.upsert_node(_mk_node(f"sd-{i}", port=12000 + i, fault_domain=f"dom-{i}", status=status))

        conn = sqlite3.connect(db_path)
        try:
            allowed, reason = CircuitBreaker.allow_trip(st.get_node("sd-6"), conn)
            assert allowed is False
            assert reason == "panic_mode_global_dead_over_30pct"
        finally:
            conn.close()
    finally:
        st.close()
        cleanup_sqlite_artifacts(db_path)


# ---------------------------------------------------------------------------
# 2. TargetHealthProbeLoop mesh concurrency cap & node-outer client reuse
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_target_health_probe_loop_mesh_concurrency_and_node_outer_reuse(tmp_path, monkeypatch):
    monkeypatch.setenv("IP_POOL_TARGET_HEALTH_STATE", str(tmp_path / "th.json"))
    monkeypatch.setenv("IP_POOL_MESH_PROBE_CONCURRENCY", "2")
    monkeypatch.setattr(prober_mod.Prober, "_CLIENT_POOL_MAX", 3)

    db_path = str(tmp_path / "target_probe.db")
    st = Storage(db_path=db_path)
    try:
        # 5 mesh nodes + 1 non-mesh node -> total 6 nodes (> _CLIENT_POOL_MAX=3)
        for i in range(5):
            st.upsert_node(_mk_node(
                f"mesh-{i}", host=f"10.144.144.{10 + i}", port=10801 + i,
                status=HealthStatus.HEALTHY.value,
            ))
        st.upsert_node(_mk_node(
            "direct-0", host="203.0.113.10", port=10900,
            status=HealthStatus.HEALTHY.value,
        ))
        # Mark mesh-0 bad on "openai" with active hold_until so should_probe skips openai
        gw = ForwardProxyGateway(st, Router(st), host="127.0.0.1", port=0)
        gw.target_probe_scope = "all"
        gw.target_probe_interval = 0.0
        gw.target_probe_concurrency = 3
        gw.target_probe_timeout = 1.0
        gw.target_health.record("mesh-0", "openai", False, "timeout")
        gw.target_health.record("mesh-0", "openai", False, "timeout")

        in_flight_mesh = 0
        max_mesh_in_flight = 0
        created_clients = []
        closed_clients = 0
        probe_calls = []

        class _FakeClient:
            def __init__(self, proxy_url: str):
                self.proxy_url = proxy_url
                self.is_closed = False

            async def get(self, url, headers=None):
                nonlocal in_flight_mesh, max_mesh_in_flight
                is_mesh = "127.0.0.1:11081" in self.proxy_url
                probe_calls.append((self.proxy_url, url))
                if is_mesh:
                    in_flight_mesh += 1
                    max_mesh_in_flight = max(max_mesh_in_flight, in_flight_mesh)
                try:
                    await asyncio.sleep(0.02)
                    return SimpleNamespace(status_code=200, is_redirect=False, text="ok", headers={})
                finally:
                    if is_mesh:
                        in_flight_mesh -= 1

            async def aclose(self):
                nonlocal closed_clients
                if not self.is_closed:
                    self.is_closed = True
                    closed_clients += 1

        def _fake_async_client(**kwargs):
            client = _FakeClient(kwargs["proxy"])
            created_clients.append(client)
            return client

        monkeypatch.setattr(prober_mod.httpx, "AsyncClient", _fake_async_client)

        round_done = asyncio.Event()
        orig_refresh = gw.target_health.refresh_bad_cache

        def _on_refresh(persist=True):
            orig_refresh(persist=persist)
            gw.target_probe_interval = 60.0
            round_done.set()

        monkeypatch.setattr(gw.target_health, "refresh_bad_cache", _on_refresh)

        runner = TargetHealthProbeLoop(gw)
        task = asyncio.create_task(runner.run())
        try:
            await asyncio.wait_for(round_done.wait(), timeout=5.0)
        finally:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            if prober_mod._EVICT_CLOSE_TASKS:
                await asyncio.gather(*list(prober_mod._EVICT_CLOSE_TASKS), return_exceptions=True)

        # Mesh concurrency strictly capped at IP_POOL_MESH_PROBE_CONCURRENCY=2
        assert 1 <= max_mesh_in_flight <= 2
        assert max_mesh_in_flight == 2

        # Node-outer reuse: even with _CLIENT_POOL_MAX=3 and 6 nodes * 3 classes,
        # each node creates at most ONE AsyncClient (mesh-0 skips openai -> 2 classes,
        # other 5 nodes probe 3 classes -> total 17 probe calls across 6 clients).
        assert len(probe_calls) == 5 * len(TARGET_CLASS_CANARIES) + (len(TARGET_CLASS_CANARIES) - 1)
        assert len(created_clients) == 6
        assert closed_clients == 6

        # Verify mesh-0 only probed google & claude (openai skipped via should_probe)
        mesh0_urls = [u for p, u in probe_calls if p.startswith("socks5h://mesh-0@")]
        assert len(mesh0_urls) == len(TARGET_CLASS_CANARIES) - 1
        assert TARGET_CLASS_CANARIES["openai"] not in mesh0_urls
    finally:
        st.close()
        cleanup_sqlite_artifacts(db_path)


# ---------------------------------------------------------------------------
# 3. mesh_chain_proxy streaming YAML parser, zero-PyYAML fast path, fallback
# ---------------------------------------------------------------------------


def test_parse_nodes_yaml_streaming_matches_yaml_safe_load(tmp_path):
    yaml_text = """\
version: '1.0'
settings:
  host: 9.9.9.9
  port: 9999
nodes:
- name: plain-node # inline comment
  host: 10.144.144.2 # mesh host
  port: 10801 # socks5
  tags:
  - residential
  - warp
- name: "quoted # hash" # trailing comment
  host: '10.144.144.3'
  port: "10802"
  tags: [a, b]
- name: 'it''s-node'
  host: "10.144.144.4"
  port: 10803
- host: 10.144.144.5
  port: 10804
  name: out-of-order
- name: unquoted#hash
  host: 10.144.144.6
  port: 10805
extra_section:
  - name: ignore-me
    host: 10.144.144.99
    port: 10899
"""
    cfg = tmp_path / "nodes.yaml"
    cfg.write_text(yaml_text, encoding="utf-8")

    expected = {
        item["name"]: (str(item["host"]), int(item["port"]))
        for item in yaml_safe_load(yaml_text)["nodes"]
    }
    parsed = mesh_chain_proxy._parse_nodes_yaml_streaming(str(cfg))
    assert parsed == expected

    # Indented list items under nodes: also match
    indented_text = "nodes:\n  - name: ind-1\n    host: 10.144.144.10\n    port: 10810\n"
    ind_cfg = tmp_path / "indented.yaml"
    ind_cfg.write_text(indented_text, encoding="utf-8")
    assert mesh_chain_proxy._parse_nodes_yaml_streaming(str(ind_cfg)) == {
        "ind-1": ("10.144.144.10", 10810)
    }


def test_load_node_map_fast_path_no_yaml_import_and_fallback_on_flow_or_json(tmp_path, monkeypatch):
    block_cfg = tmp_path / "block.yaml"
    block_cfg.write_text(
        "nodes:\n  - name: fast-1\n    host: 10.144.144.11\n    port: 10811\n",
        encoding="utf-8",
    )

    # Fresh subprocess guarantees `yaml` is NOT imported on the streaming fast path
    probe_code = (
        "import sys; "
        "import gateway.mesh_chain_proxy as m; "
        f"m.NODES_FILE = {str(block_cfg)!r}; "
        "m._node_map = {}; m._node_map_mtime = 0.0; "
        "res = m.load_node_map(); "
        "assert res == {'fast-1': ('10.144.144.11', 10811)}, res; "
        "assert 'yaml' not in sys.modules, 'PyYAML should not be imported'; "
        "assert 'core.yaml_util' not in sys.modules"
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe_code],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout

    # Fallback on flow-style YAML
    flow_cfg = tmp_path / "flow.yaml"
    flow_cfg.write_text(
        "nodes: [{name: flow-1, host: 10.144.144.12, port: 10812}]\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(mesh_chain_proxy, "NODES_FILE", str(flow_cfg))
    monkeypatch.setattr(mesh_chain_proxy, "_node_map", {})
    monkeypatch.setattr(mesh_chain_proxy, "_node_map_mtime", 0.0)
    assert mesh_chain_proxy.load_node_map() == {"flow-1": ("10.144.144.12", 10812)}

    # Fallback on JSON
    json_cfg = tmp_path / "nodes.json"
    json_cfg.write_text(
        json.dumps({"nodes": [{"name": "json-1", "host": "10.144.144.13", "port": 10813}]}),
        encoding="utf-8",
    )
    monkeypatch.setattr(mesh_chain_proxy, "NODES_FILE", str(json_cfg))
    monkeypatch.setattr(mesh_chain_proxy, "_node_map", {})
    monkeypatch.setattr(mesh_chain_proxy, "_node_map_mtime", 0.0)
    assert mesh_chain_proxy.load_node_map() == {"json-1": ("10.144.144.13", 10813)}


# ---------------------------------------------------------------------------
# 4. api/lifecycle: janitor skips thawed nodes; probe lock & close_clients
# ---------------------------------------------------------------------------


def test_janitor_sweep_skips_thawed_nodes_in_freeze_and_chronic_loops(tmp_path):
    db_path = str(tmp_path / "janitor_thaw.db")
    st = Storage(db_path=db_path)
    try:
        now = datetime.now()
        due_thaw_past = (now - timedelta(minutes=10)).isoformat()

        # 1) Thawed node that is dead >= 24h (would hit freeze_cutoff if not skipped)
        st.upsert_node(_mk_node(
            "thaw-24h",
            port=13001,
            status=HealthStatus.DEAD.value,
            tags=["frozen"],
            dead_since=(now - timedelta(hours=48)).isoformat(),
        ))
        # 2) Thawed node that is chronic-failed (dead < 24h, last_probed > 30m ago)
        st.upsert_node(_mk_node(
            "thaw-chronic",
            port=13002,
            status=HealthStatus.DEAD.value,
            tags=["frozen"],
            dead_since=(now - timedelta(hours=2)).isoformat(),
        ))
        # 3) Unfrozen node dead >= 24h (must still be frozen normally)
        st.upsert_node(_mk_node(
            "freeze-me",
            port=13003,
            status=HealthStatus.DEAD.value,
            tags=[],
            dead_since=(now - timedelta(hours=48)).isoformat(),
        ))

        old_probed = (now - timedelta(hours=2)).isoformat()
        with st._get_conn() as conn:
            conn.execute(
                "UPDATE nodes SET next_probe_allowed_at = ? WHERE name IN ('thaw-24h', 'thaw-chronic')",
                (due_thaw_past,),
            )
            conn.execute(
                "UPDATE nodes SET last_probed_at = ? WHERE name = 'thaw-chronic'",
                (old_probed,),
            )
        with st._get_telemetry_conn() as tconn:
            for i in range(6):
                tconn.execute(
                    "INSERT INTO probe_history (node_name, success, probed_at) VALUES (?, ?, ?)",
                    ("thaw-chronic", 0, (now - timedelta(hours=3, minutes=i)).isoformat()),
                )

        state = SimpleNamespace(
            storage=st,
            CONFIG_FILE=str(tmp_path / "nodes.yaml"),
            JANITOR_EVICT_DAYS=7,
            JANITOR_RATIO_FREEZE=True,
            JANITOR_FREEZE_HOURS=24,
            JANITOR_RATIO_MIN_AGE_MIN=30,
            JANITOR_RATIO_WINDOW_DAYS=7,
            JANITOR_RATIO_MIN_PROBES=5,
            JANITOR_RATIO_MAX_OK=0.30,
            JANITOR_THAW_HOURS=6,
        )

        res = lifecycle.node_lifecycle_janitor_sweep(state)
        assert sorted(res["thawed"]) == ["thaw-24h", "thaw-chronic"]
        assert res["frozen"] == ["freeze-me"]
        assert "frozen" not in (st.get_node("thaw-24h").tags or [])
        assert "frozen" not in (st.get_node("thaw-chronic").tags or [])
        assert "frozen" in (st.get_node("freeze-me").tags or [])
    finally:
        st.close()
        cleanup_sqlite_artifacts(db_path)


@pytest.mark.asyncio
async def test_sick_probe_sweep_skips_when_probe_lock_locked_and_scheduled_closes_clients():
    probe_lock = asyncio.Lock()

    class _RecordingProber:
        def __init__(self, fail_probe: bool = False):
            self.fail_probe = fail_probe
            self.probe_calls = 0
            self.close_calls = 0
            self.close_while_locked = []

        async def probe_all(self, concurrency=50, force=False, nodes=None):
            self.probe_calls += 1
            if self.fail_probe:
                raise RuntimeError("simulated probe failure")
            return []

        async def close_clients(self):
            self.close_calls += 1
            self.close_while_locked.append(probe_lock.locked())

    class _StubStorage:
        def __init__(self):
            self.list_nodes_calls = 0
            self.prune_calls = 0

        def list_nodes(self, status=None):
            self.list_nodes_calls += 1
            return [_mk_node("deg-1", status=HealthStatus.DEGRADED.value)]

        def prune_event_tables(self, keep_days=7):
            self.prune_calls += 1
            return {}

    stub_storage = _StubStorage()
    prober_ok = _RecordingProber()
    state = SimpleNamespace(
        _probe_lock=probe_lock,
        _probe_pending=False,
        PROBE_CONCURRENCY=10,
        PROBE_HISTORY_KEEP_DAYS=7,
        PROBE_SICK_CAP=50,
        PROBE_SICK_CONCURRENCY=10,
        storage=stub_storage,
        prober=prober_ok,
    )

    # 1) When _probe_lock is locked, sick_probe_sweep returns immediately without querying/probing
    async with probe_lock:
        await lifecycle.sick_probe_sweep(state)
    assert stub_storage.list_nodes_calls == 0
    assert prober_ok.probe_calls == 0

    # 2) When unlocked, sick_probe_sweep runs normally
    await lifecycle.sick_probe_sweep(state)
    assert stub_storage.list_nodes_calls == 1
    assert prober_ok.probe_calls == 1

    # 3) scheduled_probe_sweep awaits prober.close_clients() inside _probe_lock
    await lifecycle.scheduled_probe_sweep(state)
    assert prober_ok.close_calls == 1
    assert prober_ok.close_while_locked == [True]
    assert state._probe_pending is False
    assert not probe_lock.locked()

    # 4) Even if probe_all raises, close_clients() still runs inside _probe_lock and _probe_pending resets
    prober_err = _RecordingProber(fail_probe=True)
    state.prober = prober_err
    with pytest.raises(RuntimeError, match="simulated probe failure"):
        await lifecycle.scheduled_probe_sweep(state)
    assert prober_err.close_calls == 1
    assert prober_err.close_while_locked == [True]
    assert state._probe_pending is False
    assert not probe_lock.locked()


# ---------------------------------------------------------------------------
# 5. Storage PRAGMA synchronous=NORMAL & probe_history covering index
# ---------------------------------------------------------------------------


def test_storage_pragmas_and_chronic_failed_covering_index(tmp_path):
    db_path = str(tmp_path / "storage_opt.db")
    st = Storage(db_path=db_path)
    try:
        with st._get_conn() as conn:
            assert conn.execute("PRAGMA synchronous").fetchone()[0] == 1
            assert conn.execute("PRAGMA wal_autocheckpoint").fetchone()[0] == 1000

        now = datetime.now()
        with st._get_telemetry_conn() as tconn:
            assert tconn.execute("PRAGMA synchronous").fetchone()[0] == 1
            assert tconn.execute("PRAGMA wal_autocheckpoint").fetchone()[0] == 1000
            assert tconn.execute("PRAGMA mmap_size").fetchone()[0] == 67108864

            for i in range(5):
                tconn.execute(
                    "INSERT INTO probe_history (node_name, success, probed_at) VALUES (?, ?, ?)",
                    ("bad-node", 0, (now - timedelta(minutes=i)).isoformat()),
                )
                tconn.execute(
                    "INSERT INTO probe_history (node_name, success, probed_at) VALUES (?, ?, ?)",
                    ("good-node", 1, (now - timedelta(minutes=i)).isoformat()),
                )

            cutoff = (now - timedelta(days=7)).isoformat()
            plan_rows = tconn.execute(
                "EXPLAIN QUERY PLAN "
                "SELECT node_name, COUNT(*) AS n, "
                "SUM(CASE WHEN success = 1 THEN 1 ELSE 0 END) AS ok "
                "FROM probe_history WHERE probed_at >= ? "
                "GROUP BY node_name HAVING n >= ?",
                (cutoff, 3),
            ).fetchall()
            plan_text = " | ".join(str(r[-1]) for r in plan_rows)
            assert "COVERING INDEX idx_history_probed_node_success" in plan_text, plan_text

        chronic = st.list_chronic_failed(window_days=7, min_probes=3, max_ok_ratio=0.5)
        assert chronic == ["bad-node"]
    finally:
        st.close()
        cleanup_sqlite_artifacts(db_path)


# ---------------------------------------------------------------------------
# 6. Prober in-flight client close deferral & POST /v1/probe close_clients
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_close_clients_defers_while_probes_in_flight_and_closes_on_exit(
    tmp_path, monkeypatch
):
    db_path = str(tmp_path / "prober_inflight.db")
    st = Storage(db_path=db_path)
    try:
        node = _mk_node("inflight-node-1", host="203.0.113.5", port=1080)
        st.upsert_node(node)
        prober = prober_mod.Prober(st)

        created_clients = []
        entered_count = 0
        both_entered = asyncio.Event()
        release_event = asyncio.Event()

        class _StubResponse:
            def __init__(self, text: str):
                self.status_code = 200
                self.text = text
                self.is_redirect = False
                self.headers = {}

        class _StubAsyncClient:
            def __init__(self, proxy=None, **kwargs):
                self.proxy = proxy
                self.kwargs = kwargs
                self.is_closed = False
                self.aclose_calls = 0
                created_clients.append(self)

            async def get(self, url, **kwargs):
                nonlocal entered_count
                entered_count += 1
                if entered_count >= 2:
                    both_entered.set()
                await release_event.wait()
                if self.is_closed:
                    raise RuntimeError("client closed while request in flight")
                if "ipify.org" in url:
                    return _StubResponse("198.51.100.42\n")
                return _StubResponse("ok")

            async def aclose(self):
                self.is_closed = True
                self.aclose_calls += 1

        monkeypatch.setattr(prober_mod.httpx, "AsyncClient", _StubAsyncClient)

        task_node = asyncio.create_task(prober.probe_node(node, retries=0))
        task_target = asyncio.create_task(
            prober.probe_target_service(node, "https://api.openai.com/v1/models")
        )
        await asyncio.wait_for(both_entered.wait(), timeout=5.0)

        assert len(created_clients) == 2
        assert len(prober._clients) == 2
        assert all(not c.is_closed for c in created_clients)

        # Concurrent close_clients() clears _clients immediately but defers aclose()
        await prober.close_clients()
        assert len(prober._clients) == 0
        assert len(prober._deferred_close) == 2
        assert all(not c.is_closed and c.aclose_calls == 0 for c in created_clients)

        release_event.set()
        res_node, res_target = await asyncio.gather(task_node, task_target)
        assert res_node.success is True
        assert res_node.exit_ip == "198.51.100.42"
        assert res_target.success is True

        assert all(c.is_closed and c.aclose_calls == 1 for c in created_clients)
        assert prober._deferred_close == {}
        assert prober._client_in_flight == {}
    finally:
        st.close()
        cleanup_sqlite_artifacts(db_path)


@pytest.mark.asyncio
async def test_lru_eviction_defers_aclose_until_use_client_exits(monkeypatch):
    prober = prober_mod.Prober.__new__(prober_mod.Prober)
    prober._CLIENT_POOL_MAX = 2
    created_clients = []

    class _StubAsyncClient:
        def __init__(self, proxy=None, **kwargs):
            self.proxy = proxy
            self.is_closed = False
            self.aclose_calls = 0
            created_clients.append(self)

        async def aclose(self):
            self.is_closed = True
            self.aclose_calls += 1

    monkeypatch.setattr(prober_mod.httpx, "AsyncClient", _StubAsyncClient)

    async with prober._use_client("socks5h://10.0.0.1:1080", timeout=5) as c0:
        prober._get_client("socks5h://10.0.0.2:1080", timeout=5)
        prober._get_client("socks5h://10.0.0.3:1080", timeout=5)  # evicts c0 while borrowed
        await asyncio.sleep(0)
        if prober_mod._EVICT_CLOSE_TASKS:
            await asyncio.gather(*list(prober_mod._EVICT_CLOSE_TASKS))

        assert c0 not in prober._clients.values()
        assert id(c0) in prober._deferred_close
        assert c0.is_closed is False
        assert c0.aclose_calls == 0

    assert c0.is_closed is True
    assert c0.aclose_calls == 1
    assert id(c0) not in prober._deferred_close
    assert prober._client_in_flight == {}

    await prober.close_clients()
    assert all(c.is_closed and c.aclose_calls == 1 for c in created_clients)


def test_post_probe_endpoint_closes_clients_inside_probe_lock(monkeypatch):
    fail_probe = False
    close_calls = 0
    close_while_locked = []

    async def fake_probe_all(concurrency=50, force=False):
        if fail_probe:
            raise RuntimeError("simulated endpoint probe failure")
        return []

    async def fake_close_clients():
        nonlocal close_calls
        close_calls += 1
        close_while_locked.append(api.server._probe_lock.locked())

    monkeypatch.setattr(api.server, "API_TOKEN", "")
    monkeypatch.setattr(api.server, "ADMIN_TOKEN", "")
    monkeypatch.setattr(api.server, "SERVICE_TOKENS", {})
    monkeypatch.setattr(api.server.prober, "probe_all", fake_probe_all)
    monkeypatch.setattr(api.server.prober, "close_clients", fake_close_clients)
    monkeypatch.setattr(api.server, "_probe_pending", False)
    monkeypatch.setattr(api.server, "_last_probe_trigger_at", 0.0)

    client = TestClient(api.server.app)

    # Normal path
    res = client.post("/v1/probe")
    assert res.status_code == 200
    assert res.json()["coalesced"] is False
    assert close_calls == 1
    assert close_while_locked == [True]
    assert api.server._probe_pending is False
    assert not api.server._probe_lock.locked()

    # Exception path: close_clients() still executes inside _probe_lock in finally
    fail_probe = True
    monkeypatch.setattr(api.server, "_last_probe_trigger_at", 0.0)
    with pytest.raises(RuntimeError, match="simulated endpoint probe failure"):
        client.post("/v1/probe")
    assert close_calls == 2
    assert close_while_locked == [True, True]
    assert api.server._probe_pending is False
    assert not api.server._probe_lock.locked()
