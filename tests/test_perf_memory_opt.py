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


def test_mesh_chain_shared_idle_timeout_keeps_active_unidirectional_stream_alive(monkeypatch):
    """P1 regression: active unidirectional stream (>IDLE_TIMEOUT) must NOT be killed prematurely."""
    async def _run():
        monkeypatch.setattr(mesh_chain_proxy, "IDLE_TIMEOUT", 0.08)
        monkeypatch.setattr(mesh_chain_proxy, "HALF_CLOSE_GRACE", 0.05)

        class QuietClientReader:
            async def read(self, n):
                await asyncio.sleep(0.35)
                return b""

        class StreamingUpstreamReader:
            def __init__(self):
                self._i = 0
            async def read(self, n):
                if self._i < 5:
                    self._i += 1
                    await asyncio.sleep(0.04)  # total 0.20s > 2.5 * IDLE_TIMEOUT
                    return f"chunk-{self._i}\n".encode()
                return b""

        class CaptureWriter:
            def __init__(self):
                self.buf = bytearray()
                self.eof_written = False
            def can_write_eof(self):
                return True
            def write_eof(self):
                self.eof_written = True
            def write(self, data):
                self.buf.extend(data)
            async def drain(self):
                pass
            def close(self):
                pass
            async def wait_closed(self):
                pass

        up_w, cli_w = CaptureWriter(), CaptureWriter()
        await asyncio.wait_for(
            mesh_chain_proxy._pump_pair(QuietClientReader(), cli_w, StreamingUpstreamReader(), up_w),
            timeout=1.0,
        )
        assert cli_w.buf.decode() == "chunk-1\nchunk-2\nchunk-3\nchunk-4\nchunk-5\n"

    asyncio.run(_run())


def test_sub_pool_refresh_carry_over_supports_two_digit_sources():
    """P1 regression: SUB10+ and SUB30+ must match is_sub_proxy_name during carry-over."""
    import sys
    scripts_dir = str(Path(__file__).resolve().parent.parent / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import sub_pool_refresh as spr

    assert spr.is_sub_proxy_name("s1-hk-01")
    assert spr.is_sub_proxy_name("s10-us-02")
    assert spr.is_sub_proxy_name("s29-jp-03")
    assert spr.is_sub_proxy_name("s30-sg-01")
    assert not spr.is_sub_proxy_name("SKYWARD-01")
    assert not spr.is_sub_proxy_name("TELEAPI-009")

    all_proxies = [
        {"name": "s10-node-1", "type": "vless", "server": "1.1.1.1", "port": 443},
        {"name": "s30-node-1", "type": "hy2", "server": "2.2.2.2", "port": 443},
        {"name": "SKYWARD-01", "type": "anytls", "server": "3.3.3.3", "port": 443},
    ]
    old_sub = [p for p in all_proxies if spr.is_sub_proxy_name(p.get("name"))]
    assert [p["name"] for p in old_sub] == ["s10-node-1", "s30-node-1"]
    carried_s30 = [dict(p) for p in old_sub if str(p.get("name", "")).startswith("s30-")]
    assert len(carried_s30) == 1


def test_import_standalone_merges_into_static_bridge_and_scopes_relay(tmp_path, monkeypatch):
    """P2 regression: import_standalone defaults to merging into static-standalone-bridge.yaml."""
    import argparse
    import subprocess as sp
    import sys
    scripts_dir = str(Path(__file__).resolve().parent.parent / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import import_standalone as isa

    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir(exist_ok=True)
    merged_yaml = cfg_dir / "static-standalone-bridge.yaml"
    merged_yaml.write_text(yaml_safe_dump({
        "mode": "global",
        "log-level": "warning",
        "proxies": [{"name": "ANCIENT-01", "type": "vless", "server": "9.9.9.9", "port": 443}],
        "listeners": [{"name": "ancient-bridge-001", "type": "socks", "port": 11246, "listen": "127.0.0.1", "proxy": "ANCIENT-01", "udp": False}],
    }, allow_unicode=True, sort_keys=False), encoding="utf-8")
    (cfg_dir / "nodes.yaml").write_text(yaml_safe_dump({"nodes": []}), encoding="utf-8")
    relay_file = cfg_dir / "relay-nodes.local.yaml"
    relay_file.write_text(yaml_safe_dump({"relay_nodes": [
        {"name": "oregon-v6-relay", "type": "socks5", "server": "127.0.0.1", "port": 11082}
    ]}), encoding="utf-8")

    saved_manifest = {"groups": {}, "updated": ""}
    monkeypatch.setattr(isa, "REPO", tmp_path)
    monkeypatch.setattr(isa, "RELAY_LOCAL_YAML", relay_file)
    monkeypatch.setattr(isa.np, "NODES_YAML", cfg_dir / "nodes.yaml")
    monkeypatch.setattr(isa.np, "load_manifest", lambda: saved_manifest)
    monkeypatch.setattr(isa.np, "save_manifest", lambda m: saved_manifest.update(m))
    monkeypatch.setattr(isa.np, "next_free_ports", lambda *a, **k: [11452])
    monkeypatch.setattr(isa.np, "next_free_seq", lambda *a, **k: 4100)
    monkeypatch.setattr(isa, "load_source", lambda s: {"proxies": [
        {"name": "NEW-JP", "type": "socks5", "server": "8.8.8.8", "port": 1080}
    ]})
    monkeypatch.setattr(isa.subprocess, "run", lambda *a, **k: sp.CompletedProcess([], 0, "", ""))

    rc = isa.cmd_import(argparse.Namespace(
        source="x", group="newgrp", region="jp", tier="standard", prefix=None,
        filter_type="", filter_server="", tags="datacenter", port_base=None,
        fault_domain="tebi-standalone", replace=False, dry_run=False,
    ))
    assert rc == 0
    assert not (cfg_dir / "newgrp-bridge.yaml").exists()
    assert saved_manifest["groups"]["newgrp"]["bridge_core"]["config"] == "config/static-standalone-bridge.yaml"
    doc = yaml_safe_load(merged_yaml.read_text(encoding="utf-8"))
    assert [p["name"] for p in doc["proxies"]] == ["ANCIENT-01", "NEWGRP-01"]
    assert len(doc["listeners"]) == 2
    assert all(l.get("udp") is False for l in doc["listeners"])

    # Scoped relay must mutate NEWGRP-01 only, leaving ANCIENT-01 untouched
    rc2 = isa.cmd_relay(argparse.Namespace(group="newgrp", mode="on", relay_node="oregon-v6-relay"))
    assert rc2 == 0
    doc2 = yaml_safe_load(merged_yaml.read_text(encoding="utf-8"))
    by_name = {p["name"]: p for p in doc2["proxies"]}
    assert "dialer-proxy" not in by_name["ANCIENT-01"]
    assert by_name["NEWGRP-01"]["dialer-proxy"] == "oregon-v6-relay"
