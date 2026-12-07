"""Phase 0 P0 regression tests:
1. CN export redline across Router fast-path 1a/1b, steer fallback, and rehome + Allocator fast-path
2. host_dampen_cooldown skips loopback (127.0.0.1 / ::1 / localhost) and still dampens physical hosts
3. POST /v1/allocation/acquire honors exclude_node, type alias, and CapacityExhaustedError 503 headers
4. standby_snapshot_sync.sh verifies .tmp integrity BEFORE mv -f and uses single gzip pass
"""

from pathlib import Path
import re
import tempfile

import pytest
from fastapi.testclient import TestClient

from core.allocator import AllocationEngine
from core.circuit import CircuitBreaker, HOST_DEAD_CAP_FOR_SHORT_BACKOFF
from core.models import EgressType, HealthStatus, ProbeResult, ProxyNode
from core.router import Router
from core.storage import Storage


@pytest.fixture
def storage():
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        db_path = f.name
    st = Storage(db_path=db_path)
    yield st
    from tests.conftest import cleanup_sqlite_artifacts
    cleanup_sqlite_artifacts(db_path)


def _mk(storage: Storage, name: str, *, host: str = "10.9.9.9", port: int = 10000,
        region: str = "us-west", egress: str = EgressType.NATIVE_IPV4.value,
        status: str = HealthStatus.HEALTHY.value, exit_ip: str = "23.230.200.10") -> ProxyNode:
    node = ProxyNode(
        name=name, host=host, port=port, region=region,
        egress_type=egress, status=status, exit_ip=exit_ip,
    )
    storage.upsert_node(node)
    return node


def test_router_fast_path_1a_evicts_cn_binding_for_muse2api(storage):
    _mk(storage, "cn-sticky", region="cn", port=10001)
    _mk(storage, "us-safe", region="us-west", port=10002, exit_ip="23.230.200.11")
    storage.batch_save_allocations([("muse2api", "acc-cn-1a", "cn-sticky", "2026-12-01T00:00:00")])

    router = Router(storage)
    lease = router.acquire_for_account("acc-cn-1a", service="muse2api", egress_type=None, region=None)
    assert lease is not None
    assert lease.node_name == "us-safe"
    persisted = storage.find_allocation_by_account("acc-cn-1a", service="muse2api")
    assert persisted is not None and persisted["node_name"] == "us-safe"


def test_router_fast_path_1b_legacy_lease_evicts_cn_for_muse2api(storage):
    _mk(storage, "cn-legacy", region="cn", port=10001)
    _mk(storage, "sg-safe", region="singapore", port=10002, exit_ip="45.1.1.2")
    storage.batch_save_allocations([("default", "acc-cn-1b", "cn-legacy", "2026-11-12T00:00:00")])

    router = Router(storage)
    lease = router.acquire_for_account("acc-cn-1b", service="muse2api", egress_type=None, region=None)
    assert lease is not None
    assert lease.node_name == "sg-safe"
    persisted = storage.find_allocation_by_account("acc-cn-1b", service="muse2api")
    assert persisted is not None and persisted["node_name"] == "sg-safe"


def test_router_steer_fallback_never_returns_cn_for_muse2api(storage):
    _mk(storage, "cn-bound", region="cn", port=10001)
    storage.batch_save_allocations([("muse2api", "acc-steer", "cn-bound", "2026-12-01T00:00:00")])

    router = Router(storage)
    lease = router.acquire_for_account(
        "acc-steer",
        service="muse2api",
        egress_type=None,
        region=None,
        exclude_nodes={"cn-bound"},
        exclude_transient=True,
    )
    assert lease is None


def test_rehome_single_and_constrained_fallback_exclude_cn(storage):
    _mk(storage, "us-dead", host="10.9.9.1", region="us-west", port=10001, exit_ip="23.230.200.1")
    _mk(storage, "cn-trap", host="10.9.9.2", region="cn", port=10002, exit_ip="223.5.5.5")
    _mk(storage, "de-safe", host="10.9.9.3", region="de", port=10003, exit_ip="49.12.1.2")
    storage.batch_save_allocations([("muse2api", "acc-r2", "us-dead", "2026-12-01T00:00:00")])
    storage.update_node("us-dead", {"status": HealthStatus.DEAD.value, "circuit_state": HealthStatus.DEAD.value})

    router = Router(storage)
    res = router.rehome_account_binding("acc-r2", "us-dead", service="muse2api")
    assert res["rehomed"] is True
    assert storage.find_allocation_by_account("acc-r2", service="muse2api")["node_name"] == "de-safe"


def test_allocator_fast_path_replaces_cn_binding_for_muse2api(storage):
    _mk(storage, "cn-pinned", region="cn", port=10001, egress=EgressType.WARP_IPV6.value)
    _mk(storage, "us-warp", region="us-west", port=10002, egress=EgressType.WARP_IPV6.value, exit_ip="2a09:bac5::99")
    storage.batch_save_allocations([("muse2api", "acc-alloc-cn", "cn-pinned", "2026-12-01T00:00:00")])

    eng = AllocationEngine(storage)
    item = eng.acquire_single(service="muse2api", account_id="acc-alloc-cn", egress_preference=None)
    assert item.node_name == "us-warp"
    assert storage.get_allocation("muse2api", "acc-alloc-cn")["node_name"] == "us-warp"


def test_host_dampen_ignores_loopback_addresses(storage):
    for lp in ("127.0.0.1", "localhost", "::1"):
        for i in range(HOST_DEAD_CAP_FOR_SHORT_BACKOFF + 5):
            name = f"lp-{lp}-{i}"
            _mk(storage, name, host=lp, port=12000 + i)
            storage.update_probe_result(ProbeResult(node_name=name, success=False, error="timeout"))
        with storage._get_conn() as conn:
            full = CircuitBreaker.compute_cooldown(10)
            assert CircuitBreaker.host_dampen_cooldown(full, conn, lp) == full


def test_allocation_acquire_endpoint_honors_exclude_node_and_type_alias(storage, monkeypatch):
    import api.server as srv

    _mk(storage, "warp-a", host="127.0.0.1", port=13001, egress=EgressType.WARP_IPV6.value, exit_ip="2a09:bac5::1")
    _mk(storage, "warp-b", host="127.0.0.1", port=13002, egress=EgressType.WARP_IPV6.value, exit_ip="2a09:bac5::2")
    _mk(storage, "clash-a", host="127.0.0.1", port=13003, egress=EgressType.CLASH_PROXY.value, exit_ip="1.1.1.2")

    monkeypatch.setattr(srv, "storage", storage)
    monkeypatch.setattr(srv, "allocator", AllocationEngine(storage))
    monkeypatch.setattr(srv, "API_TOKEN", "")
    monkeypatch.setattr(srv, "ADMIN_TOKEN", "")
    monkeypatch.setattr(srv, "SERVICE_TOKENS", {})

    client = TestClient(srv.app)

    # First acquire selects one of warp-a / warp-b; exclude it on the second call
    r1 = client.post("/v1/allocation/acquire?service=zcode-hub&account_id=acc1&exclusive=true")
    assert r1.status_code == 200
    first_node = r1.json()["node_name"]
    other_warp = "warp-b" if first_node == "warp-a" else "warp-a"

    r2 = client.post(
        f"/v1/allocation/acquire?service=zcode-hub&account_id=acc2&exclusive=true&exclude_node={other_warp}"
    )
    # Only warp-a/warp-b exist for default warp_ipv6, and first_node is occupied while other_warp is excluded -> 503 mutex/capacity exhausted
    assert r2.status_code == 503
    assert r2.headers.get("X-Exhausted-Reason") == "mutex_exhausted"

    # Passing `type=clash_proxy` without `egress_preference` honors `type`
    r3 = client.post("/v1/allocation/acquire?service=zcode-hub&account_id=acc2&type=clash_proxy")
    assert r3.status_code == 200
    assert r3.json()["node_name"] == "clash-a"

    # Excluding sticky node on existing account avoids it while keeping binding intact
    r4 = client.post(
        f"/v1/allocation/acquire?service=zcode-hub&account_id=acc1&exclude_node={first_node}"
    )
    assert r4.status_code == 200
    assert r4.json()["node_name"] == other_warp
    assert storage.get_allocation("zcode-hub", "acc1")["node_name"] == first_node


def test_standby_snapshot_sync_integrity_before_mv_and_single_gzip():
    script = (Path(__file__).resolve().parent.parent / "scripts" / "standby_snapshot_sync.sh").read_text(encoding="utf-8")
    check_pos = script.index("PRAGMA integrity_check")
    mv_pos = script.index("mv -f ${REMOTE_PATH}.tmp ${REMOTE_PATH}")
    assert check_pos < mv_pos, "integrity_check must run on .tmp BEFORE mv -f"
    assert "${REMOTE_PATH}.tmp" in script[check_pos - 120:check_pos]
    gzip_compress_calls = re.findall(r"gzip\s+-1\s+-c", script)
    assert len(gzip_compress_calls) == 1, f"expected single gzip compression, got {len(gzip_compress_calls)}"
