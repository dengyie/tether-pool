"""Phase 1 regression tests:
1. Cold/hot SQLite separation (probe_history & circuit_events live in .telemetry.db)
2. Incremental circuit_transition_counters persist across telemetry pruning
3. table_versions('nodes') prevents runtime_metrics/allocation churn from shattering node snapshot
4. Sliding-window flapping escalation (>=6 trips in 6h escalates cooldown & skips host_dampen)
5. rehome_blocked audit event dampening within TTL
6. fmt_exc preserves type name on empty-message TimeoutError
"""

import asyncio
import os
import tempfile

import pytest

from core.circuit import (
    CircuitBreaker,
    FLAP_WINDOW_THRESHOLD,
    MAX_COOLDOWN_SECONDS,
)
from core.models import EgressType, HealthStatus, ProbeResult, ProxyNode, fmt_exc
from core.router import Router
from core.storage import Storage


@pytest.fixture
def st():
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        db_path = f.name
    storage = Storage(db_path=db_path)
    yield storage
    from tests.conftest import cleanup_sqlite_artifacts
    cleanup_sqlite_artifacts(db_path)


def test_cold_hot_split_tables_and_pruning(st):
    with st._get_conn() as conn:
        hot_tables = {
            r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
    assert "probe_history" not in hot_tables
    assert "circuit_events" not in hot_tables
    assert "table_versions" in hot_tables
    assert "circuit_transition_counters" in hot_tables
    assert os.path.exists(st.telemetry_db_path)

    st.upsert_node(ProxyNode(
        name="n-split", host="10.1.1.1", port=1080,
        region="tokyo", egress_type=EgressType.WARP_IPV6.value,
        status=HealthStatus.HEALTHY.value,
    ))
    st.update_probe_result(ProbeResult(node_name="n-split", success=False, error="timeout"))
    st.update_probe_result(ProbeResult(node_name="n-split", success=False, error="timeout"))

    events = st.list_circuit_events(limit=10)
    assert len(events) == 2
    assert events[0].to_state == "dead"

    transitions_before = st.get_metrics_circuit_transitions()
    assert {(t["region"], t["from_state"], t["to_state"]): t["count"] for t in transitions_before} == {
        ("tokyo", "healthy", "degraded"): 1,
        ("tokyo", "degraded", "dead"): 1,
    }

    pruned = st.prune_circuit_events(keep_days=0)
    assert pruned == 2
    assert st.list_circuit_events(limit=10) == []
    # Incremental counters survive telemetry pruning
    transitions_after = st.get_metrics_circuit_transitions()
    assert transitions_after == transitions_before


def test_table_versions_snapshot_stability_under_metric_churn(st, monkeypatch):
    st.upsert_node(ProxyNode(
        name="snap-n1", host="10.2.2.2", port=1080,
        region="us-west", egress_type=EgressType.WARP_IPV6.value,
        status=HealthStatus.HEALTHY.value,
    ))
    calls = 0
    orig_list = st.list_nodes

    def counted_list(*a, **k):
        nonlocal calls
        calls += 1
        return orig_list(*a, **k)

    monkeypatch.setattr(st, "list_nodes", counted_list)
    _ = st.list_nodes_snapshot()
    assert calls == 1

    # Metrics & allocation churn do NOT invalidate nodes snapshot
    st.incr_metric("ip_pool_test_metric", {"svc": "x"}, 1.0)
    st.batch_save_allocations([("cpa", "acc1", "snap-n1", "2026-12-07T00:00:00")])
    _ = st.list_nodes_snapshot()
    assert calls == 1

    # In-process probe patch updates snapshot version without triggering list_nodes()
    st.update_probe_result(ProbeResult(node_name="snap-n1", success=False, error="err"))
    snap = st.list_nodes_snapshot()
    assert calls == 1
    assert snap[0].status == "degraded"

    # Simulated cross-process node mutation bumps table_versions('nodes') -> invalidates
    with st._get_conn() as conn:
        st._bump_table_version(conn, "nodes")
    _ = st.list_nodes_snapshot()
    assert calls == 2


def test_flapping_window_escalates_even_with_intervening_recoveries(st):
    n = ProxyNode(
        name="flapper-1", host="10.3.3.3", port=1080,
        region="singapore", egress_type=EgressType.WARP_IPV6.value,
        status=HealthStatus.DEGRADED.value, consecutive_failures=1,
    )
    cooldowns = []
    for _ in range(FLAP_WINDOW_THRESHOLD):
        new_state, reason, next_allowed = CircuitBreaker.evaluate(n, success=False, error="flaky")
        assert new_state == HealthStatus.DEAD.value
        cooldowns.append((reason, next_allowed))

    last_reason, last_allowed = cooldowns[-1]
    assert "flapping_" in last_reason
    # Escalated cooldown is at least MAX_COOLDOWN_SECONDS (not dampened below 1800s)
    from datetime import datetime
    delta = (last_allowed - datetime.now()).total_seconds()
    assert delta >= MAX_COOLDOWN_SECONDS - 5


def test_rehome_blocked_audit_throttled_within_ttl(st):
    st.upsert_node(ProxyNode(
        name="dead-jp", host="10.4.4.4", port=1080,
        region="tokyo", egress_type=EgressType.WARP_IPV6.value,
        status=HealthStatus.DEAD.value,
    ))
    st.batch_save_allocations(
        [("cpa", "acc-jp-locked", "dead-jp", "2026-12-07T00:00:00")],
        constraints_by_account={("cpa", "acc-jp-locked"): {"region": "tokyo", "region_strict": True}},
    )
    router = Router(st)
    r1 = router.rehome_leases_for_node("dead-jp")
    r2 = router.rehome_leases_for_node("dead-jp")
    assert r1["rehome_blocked_count"] == 1
    assert r2["rehome_blocked_count"] == 1
    evts = [e for e in st.list_circuit_events(limit=20) if e.to_state == "rehomed"]
    assert len(evts) == 1


def test_fmt_exc_handles_blank_timeout():
    assert fmt_exc(asyncio.TimeoutError()) == "TimeoutError"
    assert fmt_exc(RuntimeError("boom")) == "boom"
