"""tests/test_final_review_root_fixes.py - Regression tests for final adversarial review fixes."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import api.clash_export_cache as export_cache
import api.server as api_server
import gateway.server as gw_server
from core.allocator import AllocationEngine
from core.models import HealthStatus, ProxyNode
from core.router import Router
from core.storage import Storage
from core.storage_base import regions_match

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


def _load_script(name: str, rel_path: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


secrets_env = _load_script("secrets_env_final", "scripts/secrets_env.py")
hourly_check = _load_script("hourly_conn_check_final", "scripts/hourly_conn_check.py")
teleapi_refresh = _load_script("teleapi_pool_refresh_final", "scripts/teleapi_pool_refresh.py")


# ---------------------------------------------------------------------------
# P0: SERVICE_TOKENS GET/HEAD malformed or oversized JSON must not bypass auth
# ---------------------------------------------------------------------------


def test_service_tokens_get_with_malformed_or_oversized_json_cannot_bypass_auth(monkeypatch, tmp_path):
    storage = Storage(str(tmp_path / "auth.db"))
    storage.upsert_nodes([
        ProxyNode(
            name="us-1",
            host="198.51.100.1",
            port=1080,
            region="us-west",
            egress_type="clash_proxy",
            status="healthy",
        )
    ])
    storage.batch_save_allocations([("grok2api", "secret-acct@example.com", "us-1", "2026-12-13T00:00:00")])

    monkeypatch.setattr(api_server, "storage", storage)
    monkeypatch.setattr(api_server, "SERVICE_TOKENS", {"grok2api": "tok-grok"})
    monkeypatch.setattr(api_server, "API_TOKEN", "")
    monkeypatch.setattr(api_server, "ADMIN_TOKEN", "")
    client = TestClient(api_server.app)

    assert client.get("/v1/allocation/accounts?service=grok2api").status_code == 401

    resp_bad_json = client.request(
        "GET",
        "/v1/allocation/accounts?service=grok2api",
        content=b"{",
        headers={"Content-Type": "application/json"},
    )
    assert resp_bad_json.status_code == 401

    resp_oversized = client.request(
        "GET",
        "/v1/allocation/accounts?service=grok2api",
        content=b"x" * (300 * 1024),
        headers={"Content-Type": "application/json"},
    )
    assert resp_oversized.status_code == 401

    resp_conflict = client.get(
        "/v1/allocation/accounts?service=grok2api&target_service=other",
        headers={"Authorization": "Bearer tok-grok"},
    )
    assert resp_conflict.status_code == 401

    resp_ok = client.get(
        "/v1/allocation/accounts?service=grok2api",
        headers={"Authorization": "Bearer tok-grok"},
    )
    assert resp_ok.status_code == 200
    assert len(resp_ok.json()) == 1


# ---------------------------------------------------------------------------
# P1: Mesh dial semaphore queue saturation raises backpressure, not node blame
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_mesh_dial_semaphore_queue_timeout_does_not_penalize_healthy_node(monkeypatch, tmp_path):
    storage = Storage(str(tmp_path / "gw.db"))
    dead_mesh = ProxyNode(
        name="mesh-dead-1",
        host="10.144.144.81",
        port=1081,
        region="us-west",
        egress_type="warp_ipv6",
        status="healthy",
    )
    good_mesh = ProxyNode(
        name="mesh-good-1",
        host="10.144.144.94",
        port=1082,
        region="sg",
        egress_type="warp_ipv6",
        status="healthy",
    )
    storage.upsert_nodes([dead_mesh, good_mesh])

    gw = gw_server.ForwardProxyGateway(
        router=Router(storage),
        storage=storage,
        host="127.0.0.1",
        port=0,
    )
    gw.attempt_timeout = 0.4
    gw._mesh_dial_concurrency = 1
    gw._mesh_dial_queue_timeout = 0.08

    monkeypatch.setattr(gw_server, "MESH_CHAIN_TIMEOUT", 0.4)

    dialed_nodes = []
    release_dead = asyncio.Event()
    dead_entered = asyncio.Event()

    async def fake_socks5_connect_auth(host, port, target_host, target_port, username="", timeout=2.0):
        dialed_nodes.append(username)
        if username == "mesh-dead-1":
            dead_entered.set()
            await release_dead.wait()
            raise TimeoutError("dead host")
        return object(), object()

    monkeypatch.setattr(gw_server, "socks5_connect_auth", fake_socks5_connect_auth)

    async def stall_dead():
        with pytest.raises(gw_server.UpstreamFailoverError):
            await gw._open_pinned_upstream("mesh-dead-1", "example.com", 443, "default")

    dead_task = asyncio.create_task(stall_dead())
    await asyncio.wait_for(dead_entered.wait(), timeout=2.0)

    # Concurrent pinned dial to innocent healthy mesh node must fail fast with backpressure
    # without dialing or penalizing mesh-good-1.
    with pytest.raises(gw_server.UpstreamFailoverError):
        await gw._open_pinned_upstream("mesh-good-1", "example.com", 443, "default")

    # Non-pinned _open_upstream path must likewise skip node feedback on backpressure.
    with pytest.raises(gw_server.UpstreamFailoverError):
        await gw._open_upstream(
            account_id="acct",
            region="sg",
            egress_type=None,
            service="default",
            target_host="example.com",
            target_port=443,
            region_strict=True,
        )

    release_dead.set()
    await asyncio.wait_for(dead_task, timeout=2.0)

    assert dialed_nodes == ["mesh-dead-1"]
    good_after = storage.get_node("mesh-good-1")
    assert good_after is not None
    assert good_after.status == HealthStatus.HEALTHY.value
    assert good_after.fail_count == 0
    assert (
        "ip_pool_gateway_pinned_unavailable_total",
        {"reason": "mesh_chain_backpressure"},
        1.0,
    ) in gw._metrics_buffer


# ---------------------------------------------------------------------------
# P2: US sub-region matching, hourly HK alias order, export cache LRU, secrets
# ---------------------------------------------------------------------------


def test_regions_match_us_aliases_and_allocator_promise_preservation(tmp_path):
    assert regions_match("usa", "us-west")
    assert regions_match("united-states", "us-east")
    assert regions_match("us", "us-central")
    assert not regions_match("us-east", "us-west")
    assert not regions_match("us-west", "us")

    storage = Storage(str(tmp_path / "reg.db"))
    storage.upsert_nodes([
        ProxyNode(
            name="n-us",
            host="198.51.100.1",
            port=1080,
            region="us-west",
            egress_type="clash_proxy",
            status="healthy",
        )
    ])
    alloc = AllocationEngine(storage)
    assert [n.name for n in alloc._get_eligible_nodes(region="usa", region_strict=True)] == ["n-us"]
    assert [n.name for n in alloc._get_eligible_nodes(region="united-states", region_strict=True)] == ["n-us"]

    storage.batch_save_allocations(
        [("svc", "acct-us", "n-us", "2026-12-13T00:00:00")],
        constraints_by_account={("svc", "acct-us"): {"region": "united-states", "region_strict": False}},
    )
    assert storage.release_stale_region_promises() == []


def test_hourly_conn_check_hongkong_alias_exempted_on_cn():
    assert hourly_check.region_matches("hongkong", "CN") is True
    assert hourly_check.region_matches("hong-kong", "CN") is True
    assert hourly_check.region_matches("norway", "NO") is True
    assert hourly_check.region_matches("norway", "DE") is False


def test_clash_export_cache_sweep_preserves_lru_order_and_expires_idle(monkeypatch, tmp_path):
    storage = Storage(str(tmp_path / "lru.db"))
    storage.upsert_nodes([
        ProxyNode(name="jp-1", host="10.0.0.1", port=1001, region="jp", egress_type="clash_proxy", status="healthy", latency_ewma=100.0, exit_ip="203.0.113.1"),
        ProxyNode(name="sg-1", host="10.0.0.2", port=1002, region="sg", egress_type="clash_proxy", status="healthy", latency_ewma=100.0, exit_ip="203.0.113.2"),
        ProxyNode(name="us-1", host="10.0.0.3", port=1003, region="us-west", egress_type="clash_proxy", status="healthy", latency_ewma=100.0, exit_ip="203.0.113.3"),
    ])
    monkeypatch.setattr(export_cache, "_MAX_CACHED_KEYS", 3)
    state = SimpleNamespace(storage=storage, PROBE_INTERVAL_SECONDS=300)

    export_cache.get_export(state, 30, 65, None)
    export_cache.get_export(state, 10, 65, "jp")   # A (earlier insert)
    export_cache.get_export(state, 10, 65, "sg")   # B (later insert, idle)
    export_cache.get_export(state, 10, 65, "jp")   # poll A again -> A newer than B

    cache = state._clash_export_cache
    assert cache[(10, 65, "jp")].last_used_mono > cache[(10, 65, "sg")].last_used_mono

    # Sweep rebuilds active keys without rewriting last_used_mono
    export_cache.refresh_generation(state, "sweep")
    assert cache[(10, 65, "jp")].last_used_mono > cache[(10, 65, "sg")].last_used_mono

    # Inserting a new key must evict idle B=('sg'), NOT active A=('jp')
    export_cache.get_export(state, 10, 65, "us-west")
    assert (10, 65, "jp") in cache
    assert (10, 65, "sg") not in cache

    # Idle key older than TTL is dropped on sweep
    cache[(10, 65, "us-west")].last_used_mono -= 1000.0
    export_cache.refresh_generation(state, "sweep")
    assert (10, 65, "us-west") not in cache


def test_secrets_env_optional_config_keys_and_service_token_isolation():
    secrets = {
        "SUB_SOURCE_DEATH_AFTER": "5",
        "PIGEONW_DEATH_AFTER": "4",
        "SKYWARD_DEATH_AFTER": "4",
        "TELEAPISUB_DEATH_AFTER": "4",
        "INGRESS_TRAFFIC_LOG": "/var/log/custom.log",
        "INGRESS_BRIDGE_STATE_FILE": "/tmp/custom.json",
        "IP_POOL_SERVICE_TOKENS": "grok2api=tok1,backbone=tok-bb,cpa=tok2",
    }
    ref = secrets_env.build_scoped_env({}, secrets, "refresh")
    for k in ("SUB_SOURCE_DEATH_AFTER", "PIGEONW_DEATH_AFTER", "SKYWARD_DEATH_AFTER", "TELEAPISUB_DEATH_AFTER"):
        assert ref[k] == secrets[k]
    assert "IP_POOL_SERVICE_TOKENS" not in ref

    bb = secrets_env.build_scoped_env({}, secrets, "backbone")
    assert bb["INGRESS_TRAFFIC_LOG"] == "/var/log/custom.log"
    assert bb["INGRESS_BRIDGE_STATE_FILE"] == "/tmp/custom.json"
    assert bb["IP_POOL_SERVICE_TOKENS"] == "backbone=tok-bb"

    bb_no_match = secrets_env.build_scoped_env(
        {}, {"IP_POOL_SERVICE_TOKENS": "grok2api=tok1"}, "backbone"
    )
    assert "IP_POOL_SERVICE_TOKENS" not in bb_no_match


def test_teleapi_refresh_rollback_raises_when_listeners_missing(monkeypatch, tmp_path, capsys):
    cfg = tmp_path / "dyn.yaml"
    cfg_dir = tmp_path / "dyn"
    cfg_dir.mkdir()
    nodes = tmp_path / "nodes.yaml"
    db = tmp_path / "pool.db"
    lock = tmp_path / "lock"
    bdir = tmp_path / "backups"
    bdir.mkdir()

    import atomic_yaml
    import refresh_common

    cfg.write_text(
        "proxies: []\nlisteners:\n"
        + "".join(f"  - {{name: teleapisub-bridge-{i:03d}, port: {29701 + i}}}\n" for i in range(6)),
        encoding="utf-8",
    )
    nodes.write_text("nodes: []\n", encoding="utf-8")

    monkeypatch.setattr(teleapi_refresh, "CFG", cfg)
    monkeypatch.setattr(teleapi_refresh, "CFG_DIR", cfg_dir)
    monkeypatch.setattr(teleapi_refresh, "NODES", nodes)
    monkeypatch.setattr(teleapi_refresh, "DB", db)
    monkeypatch.setattr(teleapi_refresh, "LOCK", lock)
    monkeypatch.setattr(teleapi_refresh, "BACKUP_DIR", bdir)
    monkeypatch.setattr(teleapi_refresh, "DEATH_STATE", str(tmp_path / "death.json"))
    proxies = [
        {"name": f"Node-{i:03d}", "type": "socks5", "server": f"198.51.100.{(i % 200) + 1}", "port": 1080}
        for i in range(32)
    ]
    monkeypatch.setattr(teleapi_refresh, "fetch_and_parse", lambda: proxies)
    monkeypatch.setattr(
        teleapi_refresh,
        "probe_via_listeners",
        lambda ps: [(i, p, p["server"], "JP") for i, p in enumerate(ps)],
    )
    monkeypatch.setattr(teleapi_refresh, "backup_with_rotation", lambda: None)
    monkeypatch.setattr(teleapi_refresh, "cleanup_retired_bindings", lambda *a, **kw: 0)
    monkeypatch.setattr(teleapi_refresh, "clear_failure", lambda *a, **kw: None)

    monkeypatch.setattr(atomic_yaml, "acquire_bridge_writer_lock", lambda *a, **kw: open(lock, "w"))
    monkeypatch.setattr(atomic_yaml, "release_bridge_writer_lock", lambda fd: fd.close())
    monkeypatch.setattr(refresh_common, "SKIP_STATE_DIR", str(tmp_path / "skip"))
    monkeypatch.setattr(refresh_common, "clear_skip_state", lambda *a, **kw: None)
    monkeypatch.setattr(refresh_common, "note_skip_and_maybe_escalate", lambda *a, **kw: False)
    monkeypatch.setattr(
        refresh_common,
        "validate_mihomo_staged",
        lambda *a, **kw: teleapi_refresh.subprocess.CompletedProcess([], 0, stdout="successful", stderr=""),
    )
    monkeypatch.setattr(refresh_common, "apply_dynamic_refresh", lambda: None)

    def fail_deploy(*a, **kw):
        raise refresh_common.ListenerVerificationError(0, 1)

    monkeypatch.setattr(refresh_common, "deploy_bridge_then_core", fail_deploy)
    monkeypatch.setattr(refresh_common, "wait_for_listeners", lambda *a, **kw: 0)

    rc = teleapi_refresh.main()
    assert rc == 1

    err = capsys.readouterr().err
    assert "[TELEAPISUB_REFRESH_ROLLBACK_FAIL]" in err
    assert "rollback listeners missing: 0/1" in err
