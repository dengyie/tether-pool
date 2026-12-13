"""Phase 3 tests: retire legacy leases table, auto-backfill on startup, WAL checkpoint tuning."""

import sqlite3
from datetime import datetime

from core.models import EgressType, HealthStatus, ProxyNode
from core.storage import Storage


def _node(name: str, exit_ip: str = "198.51.100.1", port: int = 10001) -> ProxyNode:
    return ProxyNode(
        name=name,
        host="127.0.0.1",
        port=port,
        region="us-west",
        egress_type=EgressType.NATIVE_IPV4.value,
        status=HealthStatus.HEALTHY.value,
        exit_ip=exit_ip,
    )


def test_fresh_storage_has_no_leases_table_and_wal_tuned(tmp_path):
    db_path = tmp_path / "fresh.db"
    st = Storage(str(db_path))
    try:
        with st._get_conn() as conn:
            row = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='leases'"
            ).fetchone()
            assert row is None
            hot_ckpt = conn.execute("PRAGMA wal_autocheckpoint").fetchone()[0]
            assert hot_ckpt == 1000
        with st._get_telemetry_conn() as tconn:
            tel_ckpt = tconn.execute("PRAGMA wal_autocheckpoint").fetchone()[0]
            assert tel_ckpt == 1000
    finally:
        st.close()


def test_startup_retires_legacy_leases_and_migrates_orphans(tmp_path):
    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript("""
        CREATE TABLE nodes (
            name TEXT PRIMARY KEY,
            host TEXT NOT NULL,
            port INTEGER NOT NULL,
            protocol TEXT NOT NULL DEFAULT 'socks5h',
            region TEXT NOT NULL,
            egress_type TEXT NOT NULL,
            tags TEXT NOT NULL DEFAULT '[]',
            weight INTEGER NOT NULL DEFAULT 100,
            exit_ip TEXT,
            latency_ms REAL,
            status TEXT NOT NULL DEFAULT 'unprobed',
            fail_count INTEGER NOT NULL DEFAULT 0,
            last_probed_at TEXT
        );
        CREATE TABLE account_allocations (
            service TEXT NOT NULL,
            account_id TEXT NOT NULL,
            node_name TEXT NOT NULL,
            allocated_at TEXT NOT NULL,
            PRIMARY KEY (service, account_id),
            FOREIGN KEY (node_name) REFERENCES nodes(name)
        );
        CREATE TABLE leases (
            account_id TEXT PRIMARY KEY,
            node_name TEXT NOT NULL,
            assigned_at TEXT NOT NULL
        );
        CREATE TABLE binding_changes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            service TEXT NOT NULL,
            epoch INTEGER NOT NULL,
            account_id TEXT NOT NULL,
            from_node TEXT,
            to_node TEXT,
            reason TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE binding_epoch_state (
            service TEXT PRIMARY KEY,
            epoch INTEGER NOT NULL DEFAULT 0,
            changed_at TEXT
        );
        INSERT INTO nodes (name, host, port, region, egress_type, status) VALUES
            ('n1', '127.0.0.1', 10001, 'us-west', 'native_ipv4', 'healthy'),
            ('n2', '127.0.0.1', 10002, 'us-west', 'native_ipv4', 'healthy');
        INSERT INTO account_allocations (service, account_id, node_name, allocated_at)
            VALUES ('default', 'acc-existing', 'n2', '2026-12-01T00:00:00');
        INSERT INTO leases (account_id, node_name, assigned_at) VALUES
            ('acc-orphan', 'n1', '2026-11-15T00:00:00'),
            ('acc-existing', 'n1', '2026-11-10T00:00:00');
    """)
    conn.commit()
    conn.close()

    st = Storage(str(db_path))
    try:
        with st._get_conn() as c:
            assert c.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='leases'"
            ).fetchone() is None
        orphan = st.get_allocation("default", "acc-orphan")
        assert orphan is not None and orphan["node_name"] == "n1"
        existing = st.get_allocation("default", "acc-existing")
        assert existing is not None and existing["node_name"] == "n2"
        assert st.migrate_legacy_leases() == 0
    finally:
        st.close()


def test_binding_lifecycle_without_leases_table(storage):
    assert not hasattr(storage, "set_lease")
    assert not hasattr(storage, "get_lease")
    assert not hasattr(storage, "get_leases_for_node")

    n1 = _node("n1", port=10001)
    n2 = _node("n2", exit_ip="198.51.100.2", port=10002)
    storage.upsert_nodes([n1, n2])

    now = datetime.now().isoformat()
    storage.batch_save_allocations([("default", "acct-1", "n1", now)], reason="bind")
    assert storage.get_allocation("default", "acct-1")["node_name"] == "n1"
    assert [x["account_id"] for x in storage.get_allocations_for_node("n1")] == ["acct-1"]

    res = storage.move_account_binding("default", "acct-1", "n2", reason="test_rehome")
    assert res["moved"] is True
    assert storage.get_allocation("default", "acct-1")["node_name"] == "n2"

    storage.batch_save_allocations([("svc-a", "acct-2", "n1", now)], reason="bind")
    assert storage.delete_allocation("default", "acct-1") is True
    assert storage.get_allocation("default", "acct-1") is None
    assert storage.delete_node("n1", prune_bindings=True) is True
    assert storage.prune_nodes_except([]) == ["n2"]
