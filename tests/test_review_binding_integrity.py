"""Focused regressions for binding transaction, migration scope, and delta retention."""

import sqlite3

from core.models import HealthStatus, ProxyNode
from core.storage import Storage


def _node(storage, name):
    storage.upsert_node(ProxyNode(
        name=name, host=f"10.0.0.{len(name)}", port=1080, region="test",
        egress_type="warp_ipv6", status=HealthStatus.HEALTHY.value,
    ))


def test_batch_save_allocations_rolls_back_all_chunks_on_late_failure(storage):
    _node(storage, "chunk-node")
    records = [
        ("svc", f"chunk-{i:04d}", "chunk-node", "2026-12-01T00:00:00")
        for i in range(500)
    ]
    records.append(("svc", "late-invalid", "missing-node", "2026-12-01T00:00:01"))

    try:
        storage.batch_save_allocations(records)
    except sqlite3.IntegrityError:
        pass
    else:
        raise AssertionError("expected the invalid second chunk to fail")

    with storage._get_conn() as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM account_allocations WHERE service = 'svc'"
        ).fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM binding_epoch_state WHERE service = 'svc'"
        ).fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM binding_changes WHERE service = 'svc'"
        ).fetchone()[0] == 0


def test_batch_save_keeps_per_chunk_epochs_and_pagination(storage):
    _node(storage, "chunk-node")
    storage.batch_save_allocations([
        ("svc", f"chunk-{i:04d}", "chunk-node", "2026-12-01T00:00:00")
        for i in range(1001)
    ])

    epoch = storage.get_binding_epoch("svc")["epoch"]
    assert epoch == 3
    snap = storage.get_binding_delta_snapshot("svc", 0, 500)
    assert snap["truncated"] is True
    assert snap["has_more"] is True
    assert snap["epoch"] == 1
    assert len(snap["changes"]) == 500
    next_snap = storage.get_binding_delta_snapshot("svc", snap["epoch"], 500)
    assert next_snap["epoch"] == 2
    assert len(next_snap["changes"]) == 500


def test_legacy_migration_scopes_existing_allocation_to_requested_service(storage):
    _node(storage, "legacy-node")
    storage.batch_save_allocations([
        ("other-service", "shared-account", "legacy-node", "2026-12-01T00:00:00"),
    ])
    with storage._get_conn() as conn:
        conn.execute("""
            CREATE TABLE leases (
                account_id TEXT PRIMARY KEY,
                node_name TEXT NOT NULL,
                assigned_at TEXT NOT NULL
            )
        """)
        conn.execute(
            "INSERT INTO leases VALUES (?, ?, ?)",
            ("shared-account", "legacy-node", "2026-11-01T00:00:00"),
        )

    assert storage.migrate_legacy_leases(service="requested-service") == 1
    assert storage.get_allocation("requested-service", "shared-account") is not None
    assert storage.migrate_legacy_leases(service="requested-service") == 0


def test_delta_snapshot_flags_gap_before_retained_later_epoch(storage):
    _node(storage, "gap-node")
    storage.batch_save_allocations([("svc", "first", "gap-node", "2026-12-01T00:00:00")])
    storage.batch_save_allocations([("svc", "second", "gap-node", "2026-12-01T00:00:01")])
    storage.batch_save_allocations([("svc", "third", "gap-node", "2026-12-01T00:00:02")])
    with storage._get_conn() as conn:
        conn.execute("DELETE FROM binding_changes WHERE service = 'svc' AND epoch = 1")

    snap = storage.get_binding_delta_snapshot("svc", 0, 100)
    assert [change.epoch for change in snap["changes"]] == [2, 3]
    assert snap["gap"] is True


def test_startup_legacy_migration_only_checks_default_namespace(tmp_path):
    db_path = tmp_path / "legacy-default-scope.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript("""
        CREATE TABLE nodes (
            name TEXT PRIMARY KEY, host TEXT NOT NULL, port INTEGER NOT NULL,
            protocol TEXT NOT NULL DEFAULT 'socks5h', region TEXT NOT NULL,
            egress_type TEXT NOT NULL, tags TEXT NOT NULL DEFAULT '[]',
            weight INTEGER NOT NULL DEFAULT 100, exit_ip TEXT, latency_ms REAL,
            status TEXT NOT NULL DEFAULT 'unprobed', fail_count INTEGER NOT NULL DEFAULT 0,
            last_probed_at TEXT
        );
        CREATE TABLE account_allocations (
            service TEXT NOT NULL, account_id TEXT NOT NULL, node_name TEXT NOT NULL,
            allocated_at TEXT NOT NULL, PRIMARY KEY (service, account_id),
            FOREIGN KEY (node_name) REFERENCES nodes(name)
        );
        CREATE TABLE leases (
            account_id TEXT PRIMARY KEY, node_name TEXT NOT NULL, assigned_at TEXT NOT NULL
        );
        INSERT INTO nodes (name, host, port, region, egress_type, status)
            VALUES ('legacy-node', '10.0.0.1', 1080, 'test', 'warp_ipv6', 'healthy');
        INSERT INTO account_allocations (service, account_id, node_name, allocated_at)
            VALUES ('other-service', 'legacy-account', 'legacy-node', '2026-12-01T00:00:00');
        INSERT INTO leases (account_id, node_name, assigned_at)
            VALUES ('legacy-account', 'legacy-node', '2026-11-01T00:00:00');
    """)
    conn.commit()
    conn.close()

    storage = Storage(str(db_path))
    try:
        allocation = storage.get_allocation("default", "legacy-account")
        assert allocation is not None
        assert allocation["node_name"] == "legacy-node"
    finally:
        storage.close()
