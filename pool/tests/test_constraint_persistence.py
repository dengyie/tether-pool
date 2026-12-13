"""
tests/test_constraint_persistence.py - 2026-11-12 requirements:

R-A: auto_rehome must respect the constraint set a credential pinned at bind time
     (region is a hard boundary for rehome; no candidate inside the promise ->
     rehome_blocked, binding stays, /metrics counter +1).
R-B: `bind_persist_true` lets a constrained credential persist its binding
     (constraint_rebind) instead of the ephemeral no-write path.
R-C: `region_strict_true` hardens the region filter at acquire time (no cross-region
     relaxation -> empty candidate set -> gateway 503 pool_exhausted).

Unconstrained leases keep the availability-first behaviour byte-for-byte.
"""

import base64
import os
import tempfile
import pytest
from core.models import ProxyNode, EgressType, HealthStatus
from core.storage import Storage
from core.router import Router
from gateway.server import parse_proxy_credentials, RoutingContext, ForwardProxyGateway


@pytest.fixture
def temp_pool():
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        db_path = f.name
    storage = Storage(db_path=db_path)
    router = Router(storage)

    nodes = [
        # US pool (2 nodes) — the pinned region in these tests
        ProxyNode(name="gcp-uswest-native-v4", host="10.0.0.1", port=9001, region="us-west", egress_type=EgressType.NATIVE_IPV4.value, status=HealthStatus.HEALTHY.value),
        ProxyNode(name="pigeonw-20", host="10.0.0.2", port=11053, region="us-west", egress_type=EgressType.CLASH_PROXY.value, tags=["residential"], status=HealthStatus.HEALTHY.value),
        # Other regions — must NEVER receive a region-pinned account via rehome
        ProxyNode(name="huawei-sg-native-v4", host="10.0.0.3", port=9001, region="singapore", egress_type=EgressType.NATIVE_IPV4.value, status=HealthStatus.HEALTHY.value),
        ProxyNode(name="azure-india-native-v4", host="10.0.0.4", port=9001, region="india", egress_type=EgressType.NATIVE_IPV4.value, status=HealthStatus.HEALTHY.value),
        ProxyNode(name="aws-tokyo-native-v4", host="10.0.0.5", port=9001, region="tokyo", egress_type=EgressType.NATIVE_IPV4.value, status=HealthStatus.HEALTHY.value),
    ]
    for n in nodes:
        storage.upsert_node(n)

    yield router, storage

    if os.path.exists(db_path):
        from tests.conftest import cleanup_sqlite_artifacts
        cleanup_sqlite_artifacts(db_path)


@pytest.fixture
def temp_gateway():
    """Local mirror of tests/test_gateway.py::temp_gateway (F1 tests live here)."""
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        db_path = f.name
    storage = Storage(db_path=db_path)
    router = Router(storage)
    gateway = ForwardProxyGateway(storage, router, host="127.0.0.1", port=0)
    yield gateway, storage, router
    if os.path.exists(db_path):
        from tests.conftest import cleanup_sqlite_artifacts
        cleanup_sqlite_artifacts(db_path)


def _bind_pinned(router, storage, account_id="ag_vrf1", service="default"):
    """Binds an account with a region constraint (the way a pinned credential does)."""
    lease = router.acquire_for_account(account_id, region="us-west", service=service)
    assert lease is not None
    alloc = storage.find_allocation_by_account(account_id, service=service)
    assert alloc["bound_region"] == "us-west"
    return lease, alloc


# ---------------------------------------------------------------- R-A: rehome respects constraints

def test_rehome_keeps_pinned_account_in_region(temp_pool):
    """Acceptance R-A: to_node region of a region-pinned lease is never outside the promise."""
    router, storage = temp_pool
    lease, _ = _bind_pinned(router, storage, "live_grok_0001")

    # The bound node dies
    storage.update_node_status(lease.node_name, HealthStatus.DEAD.value)
    result = router.rehome_leases_for_node(lease.node_name)

    assert result["rehomed_count"] == 1
    alloc = storage.find_allocation_by_account("live_grok_0001")
    assert alloc["node_name"] != lease.node_name
    assert alloc["region"] == "us-west", f"rehome broke the region promise: {alloc['region']}"


def test_rehome_blocked_when_no_healthy_candidate_in_region(temp_pool):
    """No healthy us-west node -> no migration, binding preserved, metric +1."""
    router, storage = temp_pool
    lease, _ = _bind_pinned(router, storage, "ag_health")

    # Kill BOTH us-west nodes -> the region promise has no candidate
    for name in ("gcp-uswest-native-v4", "pigeonw-20"):
        storage.update_node_status(name, HealthStatus.DEAD.value)

    result = router.rehome_leases_for_node(lease.node_name)

    assert result["rehome_blocked_count"] == 1
    alloc = storage.find_allocation_by_account("ag_health")
    assert alloc["node_name"] == lease.node_name, "blocked rehome must keep the original binding"

    # No binding_changes row for this account (no auto_rehome happened)
    changes = storage.list_binding_changes_since("default", 0)
    moves = [c for c in changes if c.account_id == "ag_health" and c.reason == "auto_rehome"]
    assert moves == []

    # /metrics counter was incremented
    metrics = {m["name"]: m for m in storage.get_runtime_metrics()}
    blocked = metrics.get("ip_pool_rehome_blocked_total")
    assert blocked is not None and blocked["value"] >= 1
    assert blocked["labels"].get("region") == "us-west"


def test_unconstrained_account_rehome_behaviour_unchanged(temp_pool):
    """No bound region -> availability first (may cross regions), like before."""
    router, storage = temp_pool
    lease = router.acquire_for_account("free_user")
    assert lease is not None

    storage.update_node_status(lease.node_name, HealthStatus.DEAD.value)
    result = router.rehome_leases_for_node(lease.node_name)
    assert result["rehomed_count"] == 1

    alloc = storage.find_allocation_by_account("free_user")
    assert alloc["node_name"] != lease.node_name  # moved somewhere healthy (any region is fine)


def test_domain_rehome_respects_pinned_region(temp_pool):
    """Domain isolation (R3) must not push a pinned account abroad either."""
    router, storage = temp_pool
    lease, _ = _bind_pinned(router, storage, "ag_domain")
    storage.update_node_status(lease.node_name, HealthStatus.DEAD.value)

    affected = [n for n in storage.list_nodes() if n.name == lease.node_name]
    result = router.rehome_leases_for_domain("us-west-host", affected)
    assert result["rehomed_count"] == 1
    assert result["rehome_blocked_count"] == 0

    alloc = storage.find_allocation_by_account("ag_domain")
    assert alloc["region"] == "us-west"


def test_rehome_account_binding_blocked_for_pinned_account(temp_pool):
    """R2 retry-exhausted path: pinned account with an empty region -> rehome_blocked."""
    router, storage = temp_pool
    lease, _ = _bind_pinned(router, storage, "ag_rt1")

    for name in ("gcp-uswest-native-v4", "pigeonw-20"):
        storage.update_node_status(name, HealthStatus.DEAD.value)

    result = router.rehome_account_binding("ag_rt1", lease.node_name, trigger="retry_exhausted")
    assert result["rehomed"] is False
    assert result["reason"] == "rehome_blocked"
    assert result["blocked_region"] == "us-west"

    alloc = storage.find_allocation_by_account("ag_rt1")
    assert alloc["node_name"] == lease.node_name


def test_rehome_account_binding_respects_region_for_pinned_account(temp_pool):
    """R2 retry-exhausted path with a healthy in-region candidate stays in-region."""
    router, storage = temp_pool
    lease, _ = _bind_pinned(router, storage, "ag_rt2")
    storage.update_node_status(lease.node_name, HealthStatus.DEAD.value)

    result = router.rehome_account_binding("ag_rt2", lease.node_name)
    assert result["rehomed"] is True
    assert storage.get_node(result["to_node"]).region == "us-west"


def test_policy_only_survives_rehome(temp_pool):
    """A standard_only pinned account must not be parked on premium nodes by rehome."""
    router, storage = temp_pool
    # Bind explicitly onto the clash node
    lease = router.acquire_for_account("pol_acc", region="us-west",
                                       egress_type=EgressType.CLASH_PROXY.value,
                                       tier_policy="standard_only")
    assert lease.node_name == "pigeonw-20"

    # The only other us-west node becomes premium; the bound node dies.
    storage.update_node("gcp-uswest-native-v4", {"tier": "premium", "configured_tier": "premium"})
    storage.update_node_status("pigeonw-20", HealthStatus.DEAD.value)

    result = router.rehome_leases_for_node("pigeonw-20")
    assert result["rehome_blocked_count"] == 1
    alloc = storage.find_allocation_by_account("pol_acc")
    assert alloc["node_name"] == "pigeonw-20"  # untouched


def test_constraint_columns_preserved_across_rehome(temp_pool):
    """Rehome rewrites node but must preserve the bound_* set."""
    router, storage = temp_pool
    lease, _ = _bind_pinned(router, storage, "c_preserve")
    storage.update_node_status(lease.node_name, HealthStatus.DEAD.value)
    router.rehome_leases_for_node(lease.node_name)

    alloc = storage.find_allocation_by_account("c_preserve")
    assert alloc["bound_region"] == "us-west"


# ---------------------------------------------------------------- R-B: bind_persist_true

def test_bind_persist_persists_constraint_rebind(temp_pool):
    """bind_persist=True on a binding-conflict call re-points and logs the binding."""
    router, storage = temp_pool

    # Healthy binding abroad (the "stale" allocation)
    stale = router.acquire_for_account("acc_conflict")
    assert stale.region == "us-west"
    # Simulate a legacy foreign allocation: HK healthy node
    hk = ProxyNode(name="azure-hk-native-v4", host="10.0.0.9", port=9001, region="hongkong",
                   egress_type=EgressType.NATIVE_IPV4.value, status=HealthStatus.HEALTHY.value)
    storage.upsert_node(hk)
    storage.batch_save_allocations([("default", "acc_conflict", "azure-hk-native-v4", "2026-11-12T00:00:00")])

    # Constrained call WITHOUT bind_persist: ephemeral, DB untouched
    l1 = router.acquire_for_account("acc_conflict", region="us-west")
    assert l1.region == "us-west"
    assert storage.find_allocation_by_account("acc_conflict")["node_name"] == "azure-hk-native-v4"
    baseline_changes = storage.list_binding_changes_since("default", 0)
    assert all(c.reason == "bind" for c in baseline_changes)

    # Constrained call WITH bind_persist: persists constraint_rebind
    l2 = router.acquire_for_account("acc_conflict", region="us-west", bind_persist=True)
    assert l2.region == "us-west"

    alloc = storage.find_allocation_by_account("acc_conflict")
    assert alloc["node_name"] == l2.node_name
    assert alloc["bound_region"] == "us-west"
    changes = storage.list_binding_changes_since("default", 0)
    rebinding = [c for c in changes if c.reason == "constraint_rebind"]
    assert len(rebinding) == 1
    assert rebinding[0].from_node == "azure-hk-native-v4"
    # rebind_count bumped (allocation table itself)
    row = storage.find_allocation_by_account("acc_conflict")
    import sqlite3 as _sq
    conn = _sq.connect(str(storage.db_path))
    rc = conn.execute(
        "SELECT rebind_count FROM account_allocations WHERE service='default' AND account_id='acc_conflict'"
    ).fetchone()[0]
    conn.close()
    assert rc >= 1


def test_bind_persist_false_keeps_db_untouched(temp_pool):
    """Byte-for-byte regression: no token -> zero writes on a binding-conflict call."""
    router, storage = temp_pool
    hk = ProxyNode(name="azure-hk-native-v4", host="10.0.0.9", port=9001, region="hongkong",
                   egress_type=EgressType.NATIVE_IPV4.value, status=HealthStatus.HEALTHY.value)
    storage.upsert_node(hk)
    storage.batch_save_allocations([("default", "acc_plain", "azure-hk-native-v4", "2026-11-12T00:00:00")])

    before_alloc = storage.find_allocation_by_account("acc_plain")
    before_lease = storage.get_allocation("default", "acc_plain")
    before_changes = [c for c in storage.list_binding_changes_since("default", 0) if c.account_id == "acc_plain"]

    router.acquire_for_account("acc_plain", region="us-west")

    after_alloc = storage.find_allocation_by_account("acc_plain")
    after_lease = storage.get_allocation("default", "acc_plain")
    after_changes = [c for c in storage.list_binding_changes_since("default", 0) if c.account_id == "acc_plain"]
    assert after_alloc["node_name"] == before_alloc["node_name"]
    import sqlite3 as _sq
    conn = _sq.connect(str(storage.db_path))
    rc_before, rc_after = conn.execute(
        "SELECT rebind_count, rebind_count FROM account_allocations WHERE service='default' AND account_id='acc_plain'"
    ).fetchone()
    conn.close()
    assert rc_after == 0  # never rebound; the call was fully ephemeral
    assert (after_lease["node_name"] if after_lease else None) == (before_lease["node_name"] if before_lease else None)
    assert after_changes == before_changes


def test_bind_persist_failure_does_not_fail_request(temp_pool):
    """Storage failure during constraint_rebind persistence still returns the egress."""
    router, storage = temp_pool
    hk = ProxyNode(name="azure-hk-native-v4", host="10.0.0.9", port=9001, region="hongkong",
                   egress_type=EgressType.NATIVE_IPV4.value, status=HealthStatus.HEALTHY.value)
    storage.upsert_node(hk)
    storage.batch_save_allocations([("default", "acc_fail", "azure-hk-native-v4", "2026-11-12T00:00:00")])

    orig = storage.batch_save_allocations
    def _boom(*a, **kw):
        raise RuntimeError("disk full")
    storage.batch_save_allocations = _boom  # type: ignore[method-assign]

    lease = router.acquire_for_account("acc_fail", region="us-west", bind_persist=True)
    assert lease is not None and lease.region == "us-west"

    storage.batch_save_allocations = orig  # type: ignore[method-assign]


# ---------------------------------------------------------------- R-C: region_strict

def test_region_strict_never_relaxes_region(temp_pool):
    """strict + region with mixed-egress candidates: relax egress, never region."""
    router, storage = temp_pool
    # Pigeonw is clash_proxy; the native pool is healthy, so request a missing egress type.
    lease = router.acquire_for_account("strict_acc", region="us-west",
                                       egress_type=EgressType.WARP_IPV6.value, region_strict=True)
    # (region+warp) empty -> (region) level: still us-west, egress relaxed
    assert lease is not None and lease.region == "us-west"


def test_region_strict_unknown_region_returns_none(temp_pool):
    """Acceptance: strict + nonexistent region -> None (gateway answers 503 pool_exhausted)."""
    router, storage = temp_pool
    lease = router.acquire_for_account("strict_missing", region="us-east", region_strict=True)
    assert lease is None


def test_region_strict_false_still_falls_back_cross_region(temp_pool):
    """Non-strict keeps the old ladder: cross-region fallback (availability first)."""
    router, storage = temp_pool
    lease = router.acquire_for_account("relaxed_acc", region="us-east")
    assert lease is not None
    assert lease.region != "us-east"  # fell back to whatever is healthy


def test_region_strict_all_region_nodes_dead(temp_pool):
    router, storage = temp_pool
    router.acquire_for_account("strict_dead", region="us-west")
    for name in ("gcp-uswest-native-v4", "pigeonw-20"):
        storage.update_node_status(name, HealthStatus.DEAD.value)
    assert router.acquire_for_account("strict_dead", region="us-west", region_strict=True) is None


# ---------------------------------------------------------------- Credential parsing & wiring

def test_parse_region_strict_and_bind_persist_tokens():
    p = parse_proxy_credentials("ag_vrf1__type_clash_proxy__region_us-west__tier_standard__policy_standard_only__region_strict_true__bind_persist_true")
    assert p.account_id == "ag_vrf1"
    assert p.region == "us-west"
    assert p.egress_type == "clash_proxy"
    assert p.region_strict is True
    assert p.bind_persist is True

    # alias spellings from the production implementation
    p2 = parse_proxy_credentials("acc__strict_region_true")
    assert p2.region_strict is True
    p3 = parse_proxy_credentials("acc?region=us-west&region_strict=true&bind_persist=true")
    assert p3.region_strict is True and p3.bind_persist is True
    p4 = parse_proxy_credentials("account=acc-region=us-west-region_strict=true-bind_persist=true")
    assert p4.region_strict is True and p4.bind_persist is True

    # default off
    p5 = parse_proxy_credentials("acc__region_us-west")
    assert p5.region_strict is False and p5.bind_persist is False


def test_gateway_header_wiring():
    gw = ForwardProxyGateway.__new__(ForwardProxyGateway)  # skip __init__ (heavy deps)
    ctx = gw._extract_routing_headers({
        "proxy-authorization": "Basic " + __import__("base64").b64encode(
            b"acc__region_us-west__region_strict_true__bind_persist_true:x").decode(),
        "x-region-strict": "true",
    }, "127.0.0.1")
    assert isinstance(ctx, RoutingContext)
    assert ctx.region_strict is True
    assert ctx.bind_persist is True
    assert ctx.region == "us-west"


    # API-level flag acceptance is covered in tests/test_api.py (client fixture lives there).

# ------------------------------------------------- R3 x constraints: domain peers are never targets

def test_rehome_blocked_before_parking_on_domain_peer(temp_pool):
    """R6 regression (2026-11-12): a region-pinned account whose only in-region healthy
    candidate is a sibling listener of the node that just died stays rehome_blocked —
    constraint awareness must not weaken the R3 domain-peer exclusion (the account is
    never re-parked on another port of the same failed host)."""
    router, storage = temp_pool

    # Both us-west nodes share one fault domain (same host, two listeners).
    for name, port in (("gcp-uswest-native-v4", 9001), ("pigeonw-20", 11053)):
        n = storage.get_node(name)
        n.fault_domain = "us-west-host"
        storage.upsert_node(n)

    _bind_pinned(router, storage, account_id="ag_vrf1")

    # The sticky pick may land on either us-west node; the failed node is wherever
    # the binding actually is, and the sibling listener shares the fault domain.
    alloc = storage.find_allocation_by_account("ag_vrf1")
    result = router.rehome_account_binding(
        account_id="ag_vrf1", failed_node_name=alloc["node_name"],
        service="default", trigger="retry_exhausted",
    )
    assert result["rehomed"] is False
    assert result["reason"] == "rehome_blocked"
    assert result["blocked_region"] == "us-west"

    # Binding untouched, on the failed node.
    alloc = storage.find_allocation_by_account("ag_vrf1")
    assert alloc["node_name"] in ("gcp-uswest-native-v4", "pigeonw-20")


def test_bind_persist_wired_through_gateway_acquire(monkeypatch):
    """The gateway's parsed bind_persist flag must reach acquire_for_account
    (regression: it was parsed but silently dropped in _open_upstream)."""
    captured = {}

    class _FakeRouter:
        def acquire_for_account(self, **kw):
            captured.update(kw)
            return None

    gw = ForwardProxyGateway.__new__(ForwardProxyGateway)
    gw.storage = type("S", (), {"get_node": lambda self, n: None})()
    gw.router = _FakeRouter()
    gw.max_attempts = 1
    gw.retry_backoff = 0

    import asyncio
    from gateway.server import UpstreamFailoverError, ERR_POOL_EXHAUSTED

    with pytest.raises(UpstreamFailoverError) as exc:
        asyncio.run(gw._open_upstream(
            account_id="acc", region="us-west", egress_type="native_ipv4",
            service="svc", target_host="example.com", target_port=443,
            region_strict=True, bind_persist=True,
        ))
    assert exc.value.code == ERR_POOL_EXHAUSTED
    assert captured.get("region_strict") is True
    assert captured.get("bind_persist") is True


# ---------------------------------------------------------------- P1 regression: (service, account) units

def test_rehome_sweep_respects_dual_service_constraints(temp_pool):
    """P1 regression: one account bound in TWO service namespaces with different
    region pins must be rehomed per (service, account_id) unit — never aggregating
    by account_id (the old code applied svcA's us-west pin to svcB's hongkong
    binding and parked BOTH services abroad, breaking svcA's promise)."""
    router, storage = temp_pool

    # hk node: healthy abroad — svcB's valid rehome target, svcA's forbidden zone
    hk = ProxyNode(name="azure-hk-native-v4", host="10.0.0.9", port=9001, region="hongkong",
                   egress_type=EgressType.NATIVE_IPV4.value, status=HealthStatus.HEALTHY.value)
    storage.upsert_node(hk)

    # Shared account: svcA pinned us-west on us-1; svcB pinned hongkong but its
    # allocation drifted onto us-1 too (the bug precondition: both service
    # bindings of one account live on the SAME dead node). batch_save_allocations
    # without constraints_by_account rewrites only node_name, preserving bound_*.
    lease = router.acquire_for_account("dual_svc", region="us-west", service="svcA")
    assert lease.node_name == "gcp-uswest-native-v4"
    lease_b = router.acquire_for_account("dual_svc", region="hongkong", service="svcB")
    assert lease_b.node_name == "azure-hk-native-v4"
    storage.batch_save_allocations(
        [("svcB", "dual_svc", "gcp-uswest-native-v4", "2026-01-01T00:00:00")], reason="bind")
    assert storage.find_allocation_by_account("dual_svc", service="svcB")["bound_region"] == "hongkong"

    storage.update_node_status("gcp-uswest-native-v4", HealthStatus.DEAD.value)

    result = router.rehome_leases_for_node("gcp-uswest-native-v4")

    # svcA: rehomed inside its us-west promise (pigeonw-20, the only healthy
    # us-west node) — never dragged abroad by svcB's hongkong pin.
    alloc_a = storage.find_allocation_by_account("dual_svc", service="svcA")
    assert alloc_a["node_name"] == "pigeonw-20"
    assert alloc_a["region"] == "us-west"
    assert alloc_a["bound_region"] == "us-west"
    # svcB: rehomed inside its own hongkong promise (NOT parked on pigeonw-20 via
    # account-level aggregation — the old code applied svcA's us-west pin to both).
    alloc_b = storage.find_allocation_by_account("dual_svc", service="svcB")
    assert alloc_b["node_name"] == "azure-hk-native-v4"
    assert alloc_b["region"] == "hongkong"
    assert alloc_b["bound_region"] == "hongkong"

    assert result["rehome_blocked_count"] == 0
    assert result["rehomed_count"] == 2
    details = {(d["service"], d["account_id"]): d for d in result["details"]}
    assert details[("svcA", "dual_svc")]["to_node"] == "pigeonw-20"
    assert details[("svcB", "dual_svc")]["to_node"] == "azure-hk-native-v4"


def test_domain_rehome_sweep_respects_dual_service_constraints(temp_pool):
    """Same dual-service invariant through the domain-fault sweep path."""
    router, storage = temp_pool

    hk = ProxyNode(name="azure-hk-native-v4", host="10.0.0.9", port=9001, region="hongkong",
                   egress_type=EgressType.NATIVE_IPV4.value, status=HealthStatus.HEALTHY.value)
    storage.upsert_node(hk)

    lease_a = router.acquire_for_account("dual_dom", region="us-west", service="svcA")
    lease_b = router.acquire_for_account("dual_dom", region="hongkong", service="svcB")
    # Both service bindings of one account drifted onto the SAME us-west listener.
    storage.batch_save_allocations(
        [("svcB", "dual_dom", lease_a.node_name, "2026-01-01T00:00:00")], reason="bind")

    # That listener's whole fault domain dies: svcA (us-west pin, pigeonw-20 alive)
    # must move within region; svcB (hongkong pin, NO other hk node) must block.
    affected = [n for n in storage.list_nodes() if n.name == lease_a.node_name]
    storage.update_node_status(lease_b.node_name, HealthStatus.DEAD.value)

    result = router.rehome_leases_for_domain("us-west-host", affected)

    alloc_a = storage.find_allocation_by_account("dual_dom", service="svcA")
    assert alloc_a["region"] == "us-west", "svcA must stay inside its us-west promise"
    alloc_b = storage.find_allocation_by_account("dual_dom", service="svcB")
    assert alloc_b["node_name"] == lease_a.node_name, "svcB blocked in-place (no healthy hk left)"
    assert result["rehome_blocked_count"] == 1
    assert result["rehomed_count"] == 1


def test_unconstrained_sweep_computes_candidate_ladder_once(temp_pool):
    """P2 regression: the unconstrained ladder must be computed once per sweep,
    not once per account (it used to run N list_nodes ladders under the
    BINDING_WRITE_LOCK for N accounts on a dead node)."""
    router, storage = temp_pool
    for i in range(3):
        assert router.acquire_for_account(f"free_{i}") is not None
        # Pin each account onto the doomed node (acquire is sticky; this rebinds
        # only node_name, preserving the unconstrained bound_* set).
        storage.batch_save_allocations(
            [("default", f"free_{i}", "gcp-uswest-native-v4", "2026-01-01T00:00:00")],
            reason="bind")

    from core.router import Router as _R
    orig = _R._find_rehome_candidates
    calls = []
    router._find_rehome_candidates = lambda *a, **k: calls.append(1) or orig(router, *a, **k)

    storage.update_node_status("gcp-uswest-native-v4", HealthStatus.DEAD.value)
    result = router.rehome_leases_for_node("gcp-uswest-native-v4")

    router._find_rehome_candidates = orig
    assert result["rehomed_count"] == 3
    assert len(calls) == 1, f"ladder computed {len(calls)}x for 3 unconstrained accounts"


# ------------------------------------------------------ 2026-11-16: egress-promise rehome

def _seed_egress_pool(router, storage):
    """Adds a tokyo warp_ipv6 pool plus native-v4 decoys in every region."""
    storage.upsert_node(ProxyNode(name="huawei-tokyo-warp-01", host="10.0.1.1", port=9001,
                                  region="tokyo", egress_type=EgressType.WARP_IPV6.value,
                                  status=HealthStatus.HEALTHY.value))
    storage.upsert_node(ProxyNode(name="huawei-tokyo-warp-02", host="10.0.1.2", port=9001,
                                  region="tokyo", egress_type=EgressType.WARP_IPV6.value,
                                  status=HealthStatus.HEALTHY.value))
    storage.upsert_node(ProxyNode(name="singapore-warp-01", host="10.0.1.3", port=9001,
                                  region="singapore", egress_type=EgressType.WARP_IPV6.value,
                                  status=HealthStatus.HEALTHY.value))


def test_egress_pinned_account_never_rehomed_to_other_egress(temp_pool):
    """2026-11-16 incident: a region-less warp_ipv6 account swept via the
    unconstrained ladder landed on native-v4 nodes. The egress promise is HARD
    for rehome even without a region pin."""
    router, storage = temp_pool
    _seed_egress_pool(router, storage)

    lease = router.acquire_for_account("xai_acc", egress_type=EgressType.WARP_IPV6.value)
    assert lease is not None
    alloc = storage.find_allocation_by_account("xai_acc")
    assert alloc["bound_egress_type"] == "warp_ipv6"

    storage.update_node_status(lease.node_name, HealthStatus.DEAD.value)
    result = router.rehome_leases_for_node(lease.node_name)
    assert result["rehomed_count"] == 1

    new_node = storage.get_node(storage.find_allocation_by_account("xai_acc")["node_name"])
    assert new_node.egress_type == "warp_ipv6", \
        f"rehome broke the egress promise: {new_node.egress_type}"


def test_egress_pinned_rehome_blocked_when_no_warp_node_healthy(temp_pool):
    """No healthy warp_ipv6 node anywhere -> rehome_blocked, binding preserved."""
    router, storage = temp_pool
    _seed_egress_pool(router, storage)

    lease = router.acquire_for_account("xai_block", egress_type=EgressType.WARP_IPV6.value)
    for name in ("huawei-tokyo-warp-01", "huawei-tokyo-warp-02", "singapore-warp-01"):
        storage.update_node_status(name, HealthStatus.DEAD.value)

    result = router.rehome_leases_for_node(lease.node_name)
    assert result["rehome_blocked_count"] == 1
    alloc = storage.find_allocation_by_account("xai_block")
    assert alloc["node_name"] == lease.node_name, "blocked rehome must keep the original binding"


def test_r2_egress_pinned_account_stays_on_egress_type(temp_pool):
    """R2 (retry_exhausted) must honour the egress promise too, not just region pins."""
    router, storage = temp_pool
    _seed_egress_pool(router, storage)

    lease = router.acquire_for_account("xai_r2", egress_type=EgressType.WARP_IPV6.value)
    storage.update_node_status(lease.node_name, HealthStatus.DEAD.value)

    result = router.rehome_account_binding("xai_r2", lease.node_name, trigger="retry_exhausted")
    assert result["rehomed"] is True
    new_node = storage.get_node(result["to_node"])
    assert new_node.egress_type == "warp_ipv6", \
        f"R2 broke the egress promise: {new_node.egress_type}"


def test_domain_rehome_preserves_egress_only_constraints(temp_pool):
    """Domain sweep used to DROP non-region constraints entirely (units got {}),
    sending egress-pinned accounts through the unconstrained ladder."""
    router, storage = temp_pool
    _seed_egress_pool(router, storage)

    lease = router.acquire_for_account("xai_dom", egress_type=EgressType.WARP_IPV6.value)
    broken = storage.get_node(lease.node_name)
    storage.update_node_status(lease.node_name, HealthStatus.DEAD.value)

    result = router.rehome_leases_for_domain(broken.effective_fault_domain, [broken])
    assert result["rehomed_count"] == 1

    new_node = storage.get_node(storage.find_allocation_by_account("xai_dom")["node_name"])
    assert new_node.egress_type == "warp_ipv6", \
        f"domain rehome broke the egress promise: {new_node.egress_type}"


def test_fully_unconstrained_rehome_ladder_unchanged(temp_pool):
    """Accounts with no region AND no egress promise keep availability-first behaviour."""
    router, storage = temp_pool
    _seed_egress_pool(router, storage)

    lease = router.acquire_for_account("free_acc")
    storage.update_node_status(lease.node_name, HealthStatus.DEAD.value)
    result = router.rehome_leases_for_node(lease.node_name)
    assert result["rehomed_count"] == 1
    # Any healthy node is acceptable; only assert it moved somewhere healthy.
    new_node = storage.get_node(storage.find_allocation_by_account("free_acc")["node_name"])
    assert new_node.status == "healthy" and new_node.name != lease.node_name


# ------------------------------------------------------ 2026-11-17: acquire persistence honours its own ladder

def test_relaxed_egress_not_persisted_as_phantom_promise(temp_pool):
    """Upstream root of the 2026-11-16 incident: acquire must persist only the
    constraint dimensions the selected node actually fulfils. A warp_ipv6 request
    whose ladder relaxed onto a clash node must NOT write bound_egress_type=warp_ipv6
    (rehome would then defend a phantom promise as hard)."""
    router, storage = temp_pool
    _seed_egress_pool(router, storage)
    # Make every warp_ipv6 node DEAD so the ladder must relax egress; one clash
    # node stays healthy to receive the binding.
    for name in ("huawei-tokyo-warp-01", "huawei-tokyo-warp-02", "singapore-warp-01"):
        storage.update_node_status(name, HealthStatus.DEAD.value)

    lease = router.acquire_for_account("phantom_acc", egress_type=EgressType.WARP_IPV6.value)
    assert lease is not None
    assert lease.egress_type != "warp_ipv6", "test setup: ladder must have relaxed egress"

    alloc = storage.find_allocation_by_account("phantom_acc")
    assert alloc["bound_egress_type"] == "", \
        f"phantom promise persisted: bound_egress_type={alloc['bound_egress_type']!r}"


def test_unconstrained_force_rebind_preserves_existing_promise(temp_pool):
    """F2 review: a plain unconstrained call that persists a rebind must never
    strip the pinned binding's promise (acquire docstring invariant: a plain
    request must not weaken a pinned binding)."""
    router, storage = temp_pool

    lease = router.acquire_for_account("pin_acc", region="us-west")
    assert lease is not None
    alloc = storage.find_allocation_by_account("pin_acc")
    assert alloc["bound_region"] == "us-west"

    # Unconstrained force_rebind (e.g. gateway ?rebind=true without params).
    new_lease = router.acquire_for_account("pin_acc", force_rebind=True)
    assert new_lease is not None

    alloc2 = storage.find_allocation_by_account("pin_acc")
    assert alloc2["bound_region"] == "us-west", \
        f"unconstrained rebind stripped the region promise: {alloc2['bound_region']!r}"


# ---------------------------------------------------------------- 2026-11-18 review fixes (F1-F4)

def test_extract_routing_headers_non_utf8_username_not_anonymous(temp_gateway):
    """F1 root-fix: a Basic credential whose username carries non-UTF-8 bytes must
    NOT silently degrade to an anon_* account (the password gate decodes with
    errors='replace' and lets it pass; the routing extractor must stay in lockstep
    so stickiness survives instead of every request landing on a random node)."""
    gateway, storage, router = temp_gateway
    raw = base64.b64encode("acct\xff:user-pw".encode("latin-1")).decode("ascii")
    ctx = gateway._extract_routing_headers(
        {"proxy-authorization": f"Basic {raw}"}, client_ip="10.144.144.4"
    )
    assert ctx.account_id == "acct\ufffd", ctx.account_id
    assert not ctx.account_id.startswith("anon_")

    # And the same header passes the password gate (lockstep decode).
    gateway.password = "user-pw"
    assert gateway._password_ok(f"Basic {raw}")


def test_extract_routing_headers_malformed_b64_logs_warning(temp_gateway, caplog):
    """F1 observability: an undecodable credential never passes silently — the
    warning path must fire (previously `except Exception: pass`)."""
    gateway, storage, router = temp_gateway
    with caplog.at_level("WARNING", logger="tetherpool.gateway"):
        ctx = gateway._extract_routing_headers(
            {"proxy-authorization": "Basic !!!notb64!!!"}, client_ip="10.144.144.4"
        )
    assert ctx.account_id.startswith("anon_")  # degraded, but observable now
    assert any("credential parse failed" in r.message for r in caplog.records)


def test_constraint_backfill_on_parameterized_rebind(temp_pool):
    """F3: bare credential creates the binding, then a __tier_standard credential
    for the SAME account must keep the sticky node AND backfill bound_tier
    (the production-verified Mode A gradual-onboarding trajectory)."""
    router, storage = temp_pool

    # egress_type=None mirrors the gateway call shape for an unconstrained
    # credential (the API-level warp_ipv6 default is never exercised by the
    # HTTP layer; with it the ladder relaxes onto native nodes and the
    # parameterized call below would be a binding-conflict, not a backfill).
    l1 = router.acquire_for_account("alpaca4", egress_type=None)
    assert l1 is not None
    alloc1 = storage.find_allocation_by_account("alpaca4")
    assert alloc1["bound_tier"] == ""

    # Parameterized call: same account, tier=standard constraint. Node is
    # standard-tier in the fixture pool, so the fast path must hold the node.
    l2 = router.acquire_for_account("alpaca4", tier="standard", egress_type=None)
    assert l2.node_name == alloc1["node_name"]

    alloc2 = storage.find_allocation_by_account("alpaca4")
    assert alloc2["node_name"] == alloc1["node_name"], "fast path moved the node"
    assert alloc2["bound_tier"] == "standard", \
        f"constraint backfill did not run: bound_tier={alloc2['bound_tier']!r}"

    # Steady state: repeat call is stable and keeps the backfilled promise.
    l3 = router.acquire_for_account("alpaca4", tier="standard", egress_type=None)
    assert l3.node_name == alloc1["node_name"]
    assert storage.find_allocation_by_account("alpaca4")["bound_tier"] == "standard"


def test_lease_orphan_adopted_into_allocations(temp_pool):
    """Bindings materialized in account_allocations(service='default') keep sticky acquire behavior."""
    router, storage = temp_pool

    storage.batch_save_allocations([("default", "orphan_acc", "gcp-uswest-native-v4", "2026-11-12T00:00:00")])
    alloc_before = storage.find_allocation_by_account("orphan_acc", service="default")
    assert alloc_before is not None and alloc_before["node_name"] == "gcp-uswest-native-v4"

    lease = router.acquire_for_account("orphan_acc", egress_type=None)
    assert lease.node_name == "gcp-uswest-native-v4"

    alloc = storage.find_allocation_by_account("orphan_acc", service="default")
    assert alloc is not None and alloc["node_name"] == "gcp-uswest-native-v4"


# ------------------------------------------- R-D: non-strict bound_region 漂移对账 (2026-12-10)

def _drift_node_region(storage, node_name: str, new_region: str):
    """模拟探活真值修正: store_nodes 在 exit country 与标签不符时会改写 nodes.region。"""
    node = storage.get_node(node_name)
    node.region = new_region
    storage.upsert_node(node)


def test_release_stale_region_promise_for_non_strict(temp_pool):
    """非 strict 承诺在节点 region 漂移后释放: 不再把 rehome 钉在错误区域。"""
    router, storage = temp_pool
    lease, alloc = _bind_pinned(router, storage, "drift_acc")
    assert alloc["bound_region"] == "us-west" and alloc["bound_region_strict"] in (0, False)

    _drift_node_region(storage, lease.node_name, "ro")

    released = storage.release_stale_region_promises()
    assert len(released) == 1
    assert released[0]["service"] == "default"
    assert released[0]["account_id"] == "drift_acc"
    assert released[0]["bound_region"] == "us-west"
    assert released[0]["node_region"] == "ro"

    after = storage.find_allocation_by_account("drift_acc")
    assert after["bound_region"] == ""
    assert after["node_name"] == lease.node_name, "释放承诺不得搬动账号(反换手)"
    # 承诺释放后 rehome 回到普通阶梯(不再 rehome_blocked)
    assert storage.release_stale_region_promises() == []  # 幂等

    metrics = {m["name"]: m for m in storage.get_runtime_metrics()}
    counter = metrics.get("ip_pool_bound_region_promise_released_total")
    assert counter is not None and counter["value"] == 1
    assert counter["labels"].get("service") == "default"


def test_release_keeps_matching_and_strict_promises(temp_pool):
    """对得上的承诺、以及 strict 承诺都不能被动。"""
    router, storage = temp_pool
    _bind_pinned(router, storage, "still_ok")            # us-west 节点未漂移
    lease, _ = _bind_pinned(router, storage, "strict_acc")
    storage.batch_save_allocations(
        [("default", "strict_acc", lease.node_name, "2026-11-12T00:00:00")],
        reason="bind",
        constraints_by_account={("default", "strict_acc"): {"region": "us-west", "region_strict": True}},
    )
    _drift_node_region(storage, lease.node_name, "ro")
    # still_ok 放到另一台未漂移的 us-west 节点, 制造"对得上"的对照
    other_uswest = ("pigeonw-20" if lease.node_name != "pigeonw-20"
                    else "gcp-uswest-native-v4")
    storage.batch_save_allocations(
        [("default", "still_ok", other_uswest, "2026-11-12T00:00:00")],
        reason="bind",
        constraints_by_account={("default", "still_ok"): {"region": "us-west"}},
    )

    released = storage.release_stale_region_promises()
    accounts = {r["account_id"] for r in released}
    assert accounts == set(), f"nothing should be released, got {accounts}"

    assert storage.find_allocation_by_account("still_ok")["bound_region"] == "us-west"
    strict_alloc = storage.find_allocation_by_account("strict_acc")
    assert strict_alloc["bound_region"] == "us-west", "strict 承诺必须保留(rehome 时硬兑现)"
    assert bool(strict_alloc["bound_region_strict"]) is True


def test_release_noop_when_no_drift(temp_pool):
    router, storage = temp_pool
    _bind_pinned(router, storage, "clean_acc")
    assert storage.release_stale_region_promises() == []
    assert storage.find_allocation_by_account("clean_acc")["bound_region"] == "us-west"


def test_janitor_sweep_releases_and_reports_region_drift(temp_pool, monkeypatch):
    """janitor 每小时 tick 负责对账, 返回值里带计数(运维可观测)。"""
    router, storage = temp_pool
    lease, _ = _bind_pinned(router, storage, "jan_acc")
    _drift_node_region(storage, lease.node_name, "ro")

    class _State:
        storage = None
        JANITOR_EVICT_DAYS = 7
        JANITOR_RATIO_FREEZE = False
        JANITOR_FREEZE_HOURS = 24
        JANITOR_RATIO_MIN_AGE_MIN = 30
        JANITOR_RATIO_WINDOW_DAYS = 7
        JANITOR_RATIO_MIN_PROBES = 0
        JANITOR_RATIO_MAX_OK = 0.0
        JANITOR_THAW_HOURS = 24

    state = _State()
    state.storage = storage
    from api.lifecycle import node_lifecycle_janitor_sweep
    summary = node_lifecycle_janitor_sweep(state)

    assert summary["region_promises_released"] == 1
    assert storage.find_allocation_by_account("jan_acc")["bound_region"] == ""


def test_release_is_alias_aware_long_name_vs_iso(temp_pool):
    """同一国家两套词表 (singapore vs sg) 不算漂移: 否则会误释放仍成立的承诺。"""
    router, storage = temp_pool
    storage.batch_save_allocations(
        [("default", "alias_acc", "gcp-uswest-native-v4", "2026-11-12T00:00:00")],
        reason="bind",
        constraints_by_account={("default", "alias_acc"): {"region": "singapore"}},
    )
    # 节点探活真值纠偏把 region 写成 ISO 写法 (store_nodes: us->us-west else ISO)
    _drift_node_region(storage, "gcp-uswest-native-v4", "sg")

    assert storage.release_stale_region_promises() == []
    assert storage.find_allocation_by_account("alias_acc")["bound_region"] == "singapore"

    # 真跨国家 (sg -> de) 才释放
    _drift_node_region(storage, "gcp-uswest-native-v4", "de")
    released = storage.release_stale_region_promises()
    assert [r["account_id"] for r in released] == ["alias_acc"]
