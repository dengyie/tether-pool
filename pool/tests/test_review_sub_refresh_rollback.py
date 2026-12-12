"""Regression tests for sub refresh post-write compensation."""

import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
scripts = ROOT / "scripts"
if str(scripts) not in sys.path:
    sys.path.insert(0, str(scripts))

import sub_pool_refresh as sub  # noqa: E402


def test_write_config_pair_restores_both_files_when_second_write_fails(tmp_path, monkeypatch):
    cfg = tmp_path / "cfg.yaml"
    nodes = tmp_path / "nodes.yaml"
    cfg.write_bytes(b"old-cfg\n")
    nodes.write_bytes(b"old-nodes\n")

    import atomic_yaml
    original = atomic_yaml.atomic_write_text
    calls = {"n": 0}

    def fail_second(path, text):
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError("simulated nodes write failure")
        return original(path, text)

    monkeypatch.setattr(atomic_yaml, "atomic_write_text", fail_second)
    with pytest.raises(OSError):
        sub.write_config_pair("new-cfg\n", "new-nodes\n", cfg, nodes)
    assert cfg.read_bytes() == b"old-cfg\n"
    assert nodes.read_bytes() == b"old-nodes\n"


def test_cleanup_dangling_bindings_rolls_back_all_mutations(tmp_path, monkeypatch):
    db = tmp_path / "pool.db"
    conn = sqlite3.connect(db)
    conn.executescript(
        """
        CREATE TABLE account_allocations (
            service TEXT, account_id TEXT, node_name TEXT, created_at TEXT
        );
        CREATE TABLE binding_epoch_state (
            service TEXT PRIMARY KEY, epoch INTEGER, changed_at TEXT
        );
        CREATE TABLE binding_changes (
            service TEXT, epoch INTEGER, account_id TEXT, from_node TEXT,
            to_node TEXT, reason TEXT, created_at TEXT
        );
        INSERT INTO account_allocations VALUES ('svc', 'acct', 'retired', 'old');
        INSERT INTO binding_epoch_state VALUES ('svc', 4, 'old');
        CREATE TRIGGER fail_binding_change BEFORE INSERT ON binding_changes
        BEGIN SELECT RAISE(ABORT, 'simulated audit insert failure'); END;
        """
    )
    conn.commit()
    conn.close()

    with pytest.raises(sqlite3.IntegrityError, match="simulated audit insert failure"):
        sub.cleanup_dangling_bindings({"retired"}, db)

    conn = sqlite3.connect(db)
    assert conn.execute("SELECT * FROM account_allocations").fetchall() == [
        ("svc", "acct", "retired", "old")
    ]
    assert conn.execute("SELECT * FROM binding_epoch_state").fetchall() == [
        ("svc", 4, "old")
    ]
    assert conn.execute("SELECT * FROM binding_changes").fetchall() == []
    conn.close()


def test_restore_refresh_state_surfaces_old_runtime_failure(tmp_path, monkeypatch):
    cfg = tmp_path / "cfg.yaml"
    nodes = tmp_path / "nodes.yaml"
    slots = tmp_path / "slots.json"
    for path, value in ((cfg, b"new-cfg\n"), (nodes, b"new-nodes\n"), (slots, b"new-slots\n")):
        path.write_bytes(value)
    monkeypatch.setattr(sub, "CFG", cfg)
    monkeypatch.setattr(sub, "NODES", nodes)
    monkeypatch.setattr(sub, "SLOTS_STATE", slots)
    monkeypatch.setattr(sub, "_restart_services", lambda: (_ for _ in ()).throw(
        RuntimeError("old runtime restart failed")))

    with pytest.raises(RuntimeError, match="old runtime restart failed"):
        sub._restore_refresh_state(
            (True, b"old-cfg\n"), (True, b"old-nodes\n"), (True, b"old-slots\n"), restart=True
        )
    assert cfg.read_bytes() == b"old-cfg\n"
    assert nodes.read_bytes() == b"old-nodes\n"
    assert slots.read_bytes() == b"old-slots\n"


def test_restore_refresh_state_restores_files_and_slots(tmp_path, monkeypatch):
    cfg = tmp_path / "cfg.yaml"
    nodes = tmp_path / "nodes.yaml"
    slots = tmp_path / "slots.json"
    cfg.write_bytes(b"old-cfg\n")
    nodes.write_bytes(b"old-nodes\n")
    slots.write_bytes(b"old-slots\n")
    cfg.write_bytes(b"new-cfg\n")
    nodes.write_bytes(b"new-nodes\n")
    slots.write_bytes(b"new-slots\n")
    monkeypatch.setattr(sub, "CFG", cfg)
    monkeypatch.setattr(sub, "NODES", nodes)
    monkeypatch.setattr(sub, "SLOTS_STATE", slots)
    monkeypatch.setattr(sub, "_restart_services", lambda: None)

    sub._restore_refresh_state(
        (True, b"old-cfg\n"), (True, b"old-nodes\n"), (True, b"old-slots\n"), restart=False
    )
    assert cfg.read_bytes() == b"old-cfg\n"
    assert nodes.read_bytes() == b"old-nodes\n"
    assert slots.read_bytes() == b"old-slots\n"
