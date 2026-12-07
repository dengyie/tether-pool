"""Unit tests for Phase 4 memory, FD, and CPU performance optimizations."""

import asyncio
import ssl
import tempfile
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

import core.prober as prober_mod
from core.models import ProbeResult, ProxyNode
from core.prober import Prober
from core.storage import Storage
from core.store_nodes import NodeStore
from core.yaml_util import yaml_safe_dump, yaml_safe_load
from gateway import mesh_chain_proxy


def test_prober_defaults_zero_keepalive_and_128_pool_max(monkeypatch):
    captured = []

    def fake_async_client(**kwargs):
        captured.append(kwargs)
        c = SimpleNamespace(is_closed=False)
        async def _aclose():
            c.is_closed = True
        c.aclose = _aclose
        return c

    monkeypatch.setattr(prober_mod.httpx, "AsyncClient", fake_async_client)
    monkeypatch.delenv("IP_POOL_PROBER_MAX_KEEPALIVE", raising=False)

    prober = Prober(storage=SimpleNamespace())
    assert prober._CLIENT_POOL_MAX == 128

    prober._get_client("socks5h://127.0.0.1:11001", timeout=12.0, follow_redirects=True)
    assert len(captured) == 1
    limits = captured[0]["limits"]
    assert isinstance(limits, httpx.Limits)
    assert limits.max_keepalive_connections == 0
    assert isinstance(captured[0]["verify"], ssl.SSLContext)

    # Env override respected
    monkeypatch.setenv("IP_POOL_PROBER_MAX_KEEPALIVE", "4")
    prober._get_client("socks5h://127.0.0.1:11002", timeout=12.0, follow_redirects=True)
    assert captured[1]["limits"].max_keepalive_connections == 4

    asyncio.run(prober.close_clients())


def test_snapshot_ttl_and_o1_index_patch(tmp_path):
    db_file = str(tmp_path / "snap.db")
    s = Storage(db_path=db_file)
    try:
        assert s._SNAPSHOT_TTL == 60.0
        for i in range(10):
            s.upsert_node(ProxyNode(
                name=f"n-{i}", host="1.2.3.4", port=1000 + i, region="us-west",
                egress_type="clash_proxy", status="healthy", consecutive_successes=3,
            ))
        snap = s.list_nodes_snapshot()
        key = str(s.db_path)
        assert len(snap) == 10
        assert key in NodeStore._snapshot_index
        assert NodeStore._snapshot_index[key]["n-5"] == next(
            idx for idx, node in enumerate(snap) if node.name == "n-5"
        )

        # Normal O(1) patch keeps snapshot intact
        s.update_probe_result(ProbeResult(node_name="n-5", success=True, exit_ip="9.9.9.9", latency_ms=42.0))
        patched = next(n for n in s.list_nodes_snapshot() if n.name == "n-5")
        assert patched.latency_ms == 42.0
        assert patched.exit_ip == "9.9.9.9"

        # Compatibility fallback when external code clears _snapshots directly
        saved_snap = list(NodeStore._snapshots[key])
        NodeStore._snapshot_index.clear()
        NodeStore._snapshots[key] = saved_snap
        s._patch_snapshot_node("n-7", latency_ms=77.0)
        assert NodeStore._snapshots[key][NodeStore._snapshot_index[key]["n-7"]].latency_ms == 77.0
    finally:
        from tests.conftest import cleanup_sqlite_artifacts
        cleanup_sqlite_artifacts(db_file)


def test_sqlite_cache_size_pragmas(tmp_path):
    db_file = str(tmp_path / "cache.db")
    s = Storage(db_path=db_file)
    try:
        with s._get_conn() as conn:
            hot_cache = conn.execute("PRAGMA cache_size").fetchone()[0]
        with s._get_telemetry_conn() as tconn:
            tel_cache = tconn.execute("PRAGMA cache_size").fetchone()[0]
        assert hot_cache == -1024
        assert tel_cache == -512
    finally:
        from tests.conftest import cleanup_sqlite_artifacts
        cleanup_sqlite_artifacts(db_file)


def test_yaml_util_round_trip():
    payload = {"nodes": [{"name": "a-1", "tags": ["cn", "warp"], "udp": False}]}
    dumped = yaml_safe_dump(payload, allow_unicode=True, sort_keys=False)
    loaded = yaml_safe_load(dumped)
    assert loaded == payload


def test_mesh_chain_load_and_relay_idle_timeout(tmp_path, monkeypatch):
    nodes_yaml = tmp_path / "nodes.yaml"
    nodes_yaml.write_text("nodes:\n  - name: m1\n    host: 10.144.144.19\n    port: 10801\n", encoding="utf-8")
    monkeypatch.setattr(mesh_chain_proxy, "NODES_FILE", str(nodes_yaml))
    monkeypatch.setattr(mesh_chain_proxy, "_node_map", {})
    monkeypatch.setattr(mesh_chain_proxy, "_node_map_mtime", 0.0)

    loaded = asyncio.run(mesh_chain_proxy.get_node_map_async())
    assert loaded == {"m1": ("10.144.144.19", 10801)}

    async def _run_idle():
        monkeypatch.setattr(mesh_chain_proxy, "IDLE_TIMEOUT", 0.05)
        monkeypatch.setattr(mesh_chain_proxy, "HALF_CLOSE_GRACE", 0.05)

        class SilentReader:
            async def read(self, n):
                await asyncio.sleep(1.0)
                return b""

        class DummyWriter:
            def __init__(self):
                self.eof_written = False
                self.closed = False
            def can_write_eof(self):
                return True
            def write_eof(self):
                self.eof_written = True
            def write(self, data):
                pass
            async def drain(self):
                pass
            def close(self):
                self.closed = True
            async def wait_closed(self):
                pass

        w1, w2 = DummyWriter(), DummyWriter()
        await asyncio.wait_for(
            mesh_chain_proxy._pump_pair(SilentReader(), w1, SilentReader(), w2),
            timeout=0.5,
        )
        assert w1.eof_written or w2.eof_written

    asyncio.run(_run_idle())


def test_refresh_scripts_emit_udp_false_listeners():
    repo_root = Path(__file__).resolve().parent.parent
    for rel in [
        "scripts/sub_pool_refresh.py",
        "scripts/pigeonw_pool_refresh.py",
        "scripts/skyward_pool_refresh.py",
        "scripts/teleapi_pool_refresh.py",
    ]:
        text = (repo_root / rel).read_text(encoding="utf-8")
        assert '"udp": False' in text, f"{rel} missing explicit udp: False on SOCKS listeners"
