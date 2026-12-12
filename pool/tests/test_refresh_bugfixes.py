"""Offline regression tests for refresh script bugfixes."""

import os
import subprocess
import sys
import time
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parent.parent
SCRIPTS = REPO / "scripts"
for p in (str(REPO), str(SCRIPTS)):
    if p not in sys.path:
        sys.path.insert(0, p)

import pigeonw_pool_refresh as pigeonw  # noqa: E402
import refresh_common as rc  # noqa: E402
import skyward_pool_refresh as sky  # noqa: E402
import sub15_snapshot_refresh as sub15  # noqa: E402


# ---------------------------------------------------------------------------
# 1. backup_with_rotation timestamp sorting + current-invocation preservation
# ---------------------------------------------------------------------------

def test_backup_with_rotation_preserves_dynamic_sub_bridge_when_older_huawei_exists(tmp_path):
    bdir = tmp_path / "backups"
    bdir.mkdir()
    # Older huawei-bridge + nodes backups with -pigeonw suffix (alphabetically 'd' < 'h' < 'n')
    old_files = []
    for day in range(1, 8):
        p1 = bdir / f"huawei-bridge.yaml.2026112{day}-000000-pigeonw"
        p2 = bdir / f"nodes.yaml.2026112{day}-000000-pigeonw"
        p1.write_bytes(b"old-huawei")
        p2.write_bytes(b"old-nodes")
        old_files.extend([p1, p2])

    cfg = tmp_path / "dynamic-sub-bridge.yaml"
    nodes = tmp_path / "nodes.yaml"
    cfg.write_bytes(b"new-dynamic-cfg")
    nodes.write_bytes(b"new-nodes-cfg")

    rc.backup_with_rotation(bdir, [cfg, nodes], 7, suffix="-pigeonw")

    made_cfg = list(bdir.glob("dynamic-sub-bridge.yaml.*-pigeonw"))
    made_nodes = list(bdir.glob("nodes.yaml.2026*-pigeonw"))
    assert len(made_cfg) == 1
    assert made_cfg[0].read_bytes() == b"new-dynamic-cfg"
    assert any(p.read_bytes() == b"new-nodes-cfg" for p in made_nodes)
    # Oldest pair (20261121) rotated out, newer old files remain
    assert not old_files[0].exists()
    assert not old_files[1].exists()
    assert all(p.exists() for p in old_files[2:])


def test_backup_with_rotation_mtime_fallback_and_never_deletes_written(tmp_path, monkeypatch):
    bdir = tmp_path / "backups"
    bdir.mkdir()
    # File without YYYYMMDD-HHMMSS timestamp (falls back to mtime) + future-dated stale file
    no_ts = bdir / "legacy-bridge.yaml.bak-pigeonw"
    no_ts.write_bytes(b"legacy")
    os.utime(no_ts, (1000.0, 1000.0))

    future = bdir / "zz-bridge.yaml.20991231-235959-pigeonw"
    future.write_bytes(b"future")

    cfg = tmp_path / "dynamic-sub-bridge.yaml"
    nodes = tmp_path / "nodes.yaml"
    cfg.write_bytes(b"cur-cfg")
    nodes.write_bytes(b"cur-nodes")

    # Even with keep=1 and older stamp than future file, newly written files must never be deleted
    monkeypatch.setattr(rc.time, "strftime", lambda _fmt: "20261207-120000")
    rc.backup_with_rotation(bdir, [cfg, nodes], 1, suffix="-pigeonw")

    assert (bdir / "dynamic-sub-bridge.yaml.20261207-120000-pigeonw").exists()
    assert (bdir / "nodes.yaml.20261207-120000-pigeonw").exists()
    assert not no_ts.exists()


# ---------------------------------------------------------------------------
# 2. wait_for_listeners
# ---------------------------------------------------------------------------

def test_wait_for_listeners_returns_early_when_min_up_met(monkeypatch):
    counts = iter([1, 2, 5, 6])
    sleeps = []
    monkeypatch.setattr(rc, "count_listeners", lambda ports: next(counts))
    monkeypatch.setattr(rc.time, "sleep", lambda s: sleeps.append(s))

    got = rc.wait_for_listeners([25001, 25002, 25003, 25004, 25005], min_up=4, timeout_s=30.0, poll_s=2.0)
    assert got == 5
    assert len(sleeps) == 2


def test_wait_for_listeners_returns_last_count_on_timeout(monkeypatch):
    clock = {"t": 100.0}
    counts = iter([1, 2, 3])
    sleeps = []

    def _monotonic():
        return clock["t"]

    def _sleep(s):
        sleeps.append(s)
        clock["t"] += s

    monkeypatch.setattr(rc.time, "monotonic", _monotonic)
    monkeypatch.setattr(rc.time, "sleep", _sleep)
    monkeypatch.setattr(rc, "count_listeners", lambda ports: next(counts))

    got = rc.wait_for_listeners([25001, 25002, 25003, 25004], min_up=4, timeout_s=4.0, poll_s=2.0)
    assert got == 3
    assert sleeps == [2.0, 2.0]


# ---------------------------------------------------------------------------
# 3. skyward geo loop (no UnboundLocalError / no cc bleed across nodes)
# ---------------------------------------------------------------------------

def test_skyward_geo_loop_handles_none_first_and_after_jp():
    assign = {
        1: {"p": {"name": "新加坡-01"}, "geo": None},
        2: {"p": {"name": "日本-02"}, "geo": ("1.2.3.4", "JP")},
        3: {"p": {"name": "新加坡-03"}, "geo": None},
    }
    nl = [
        {"name": sky.slot_key(3)["node"], "host": "127.0.0.1", "port": 25503,
         "protocol": "socks5h", "region": "sg", "provider_region": "sg",
         "egress_type": "clash_proxy", "tags": ["clash", "bridge", "http", "skyward"],
         "exit_ip": "9.9.9.9"},
    ]
    nodes = sky.build_skyward_nodes(assign, nl, old_node_names={sky.slot_key(3)["node"]}, changed={3})
    by_name = {n["name"]: n for n in nodes}

    n1 = by_name[sky.slot_key(1)["node"]]
    assert n1["region"] == "sg"
    assert "exit_ip" not in n1

    n2 = by_name[sky.slot_key(2)["node"]]
    assert n2["region"] == "jp"
    assert n2["exit_ip"] == "1.2.3.4"

    # Node 3 had geo=None after JP: must NOT bleed 'jp', and changed slot drops stale exit_ip
    n3 = by_name[sky.slot_key(3)["node"]]
    assert n3["region"] == "sg"
    assert n3["provider_region"] == "sg"
    assert "exit_ip" not in n3


# ---------------------------------------------------------------------------
# 4. pigeonw region & us-residential tag handling
# ---------------------------------------------------------------------------

def test_pigeonw_region_and_us_residential_tags():
    assign = {
        1: {"p": {"name": "P1"}, "geo": ("1.1.1.1", "US")},
        2: {"p": {"name": "P2"}, "geo": ("2.2.2.2", "MX")},
        3: {"p": {"name": "P3"}, "geo": ("3.3.3.3", "VN")},
        4: {"p": {"name": "P4"}, "geo": None},
        5: {"p": {"name": "P5"}, "geo": ("5.5.5.5", None)},
        6: {"p": {"name": "P6"}, "geo": ("6.6.6.6", "US")},
    }
    nl = [
        # Existing slot 3 used to be US with us-residential, now probe says VN
        {"name": pigeonw.slot_key(3)["node"], "host": "127.0.0.1", "port": 12055,
         "protocol": "socks5h", "region": "us-west", "provider_region": "us-west",
         "egress_type": "clash_proxy",
         "tags": ["clash", "bridge", "http", "pigeonw", "residential", "us-residential"]},
        # Existing slot 5 used to be MX without us-residential, now cc is missing
        {"name": pigeonw.slot_key(5)["node"], "host": "127.0.0.1", "port": 12057,
         "protocol": "socks5h", "region": "mx", "provider_region": "mx",
         "egress_type": "clash_proxy",
         "tags": ["clash", "bridge", "http", "pigeonw", "residential"]},
        # Existing slot 6 used to be VN without us-residential, now probe says US
        {"name": pigeonw.slot_key(6)["node"], "host": "127.0.0.1", "port": 12058,
         "protocol": "socks5h", "region": "vn", "provider_region": "vn",
         "egress_type": "clash_proxy",
         "tags": ["clash", "bridge", "http", "pigeonw", "residential"]},
    ]
    old_names = {n["name"] for n in nl}
    nodes = pigeonw.build_pigeonw_nodes(assign, nl, old_node_names=old_names, changed=set())
    by_name = {n["name"]: n for n in nodes}

    # New US slot -> us-west + residential + us-residential
    n1 = by_name[pigeonw.slot_key(1)["node"]]
    assert n1["region"] == "us-west" and n1["provider_region"] == "us-west"
    assert "residential" in n1["tags"] and "us-residential" in n1["tags"]

    # New MX slot -> mx + residential, NO us-residential
    n2 = by_name[pigeonw.slot_key(2)["node"]]
    assert n2["region"] == "mx" and n2["provider_region"] == "mx"
    assert "residential" in n2["tags"] and "us-residential" not in n2["tags"]

    # Existing slot changed from US to VN -> drops us-residential, keeps residential
    n3 = by_name[pigeonw.slot_key(3)["node"]]
    assert n3["region"] == "vn" and n3["provider_region"] == "vn"
    assert "residential" in n3["tags"] and "us-residential" not in n3["tags"]

    # New slot with missing geo -> defaults to us-west + us-residential
    n4 = by_name[pigeonw.slot_key(4)["node"]]
    assert n4["region"] == "us-west" and n4["provider_region"] == "us-west"
    assert "residential" in n4["tags"] and "us-residential" in n4["tags"]

    # Existing MX slot with missing cc -> preserves mx and keeps us-residential absent
    n5 = by_name[pigeonw.slot_key(5)["node"]]
    assert n5["region"] == "mx" and n5["provider_region"] == "mx"
    assert n5["exit_ip"] == "5.5.5.5"
    assert "residential" in n5["tags"] and "us-residential" not in n5["tags"]

    # Existing VN slot flipped to US -> gains us-residential
    n6 = by_name[pigeonw.slot_key(6)["node"]]
    assert n6["region"] == "us-west" and n6["provider_region"] == "us-west"
    assert "residential" in n6["tags"] and "us-residential" in n6["tags"]


# ---------------------------------------------------------------------------
# 5. Rollback fallback to in-memory (cfg_before, nodes_before) when glob empty
# ---------------------------------------------------------------------------

def _setup_rollback_env(tmp_path, mod, prefix, listener_prefix, base_port, monkeypatch):
    cfg = tmp_path / "dynamic-sub-bridge.yaml"
    cfg_dir = tmp_path / "dynamic-sub-bridge"
    cfg_dir.mkdir()
    nodes = tmp_path / "nodes.yaml"
    db = tmp_path / "ip_pool.db"
    lock = tmp_path / "refresh.lock"
    bdir = tmp_path / "backups"
    bdir.mkdir()
    dstate = tmp_path / "death.json"
    skip_dir = tmp_path / "skip"

    orig_cfg = yaml.safe_dump({"proxies": [{"name": "OTHER-01", "type": "http", "server": "1.1.1.1", "port": 80}],
                               "listeners": []})
    orig_nodes = yaml.safe_dump({"nodes": [{"name": "other-01", "host": "127.0.0.1", "port": 11001, "region": "jp"}]})
    cfg.write_text(orig_cfg, encoding="utf-8")
    nodes.write_text(orig_nodes, encoding="utf-8")

    monkeypatch.setattr(mod, "CFG", cfg)
    monkeypatch.setattr(mod, "CFG_DIR", cfg_dir)
    monkeypatch.setattr(mod, "NODES", nodes)
    monkeypatch.setattr(mod, "DB", db)
    monkeypatch.setattr(mod, "LOCK", lock)
    monkeypatch.setattr(mod, "BACKUP_DIR", bdir)
    monkeypatch.setattr(mod, "DEATH_STATE", str(dstate))
    monkeypatch.setattr(rc, "SKIP_STATE_DIR", str(skip_dir))

    fetched = [
        {"name": f"{prefix}-A{i}", "type": "anytls", "server": f"2.2.2.{i}", "port": 443 + i,
         "username": "u", "password": "p"}
        for i in range(1, 5)
    ]
    monkeypatch.setattr(mod, "fetch_and_parse", lambda: [dict(x) for x in fetched])
    monkeypatch.setattr(mod, "probe_via_listeners",
                        lambda xs: [(i, x, f"9.9.9.{i+1}", "US") for i, x in enumerate(xs)])
    # Ensure backup_with_rotation writes nothing so backup glob stays empty
    monkeypatch.setattr(mod, "backup_with_rotation", lambda: None)

    import atomic_yaml
    monkeypatch.setattr(atomic_yaml, "acquire_bridge_writer_lock", lambda *a, **k: object())
    monkeypatch.setattr(atomic_yaml, "release_bridge_writer_lock", lambda fd: None)
    monkeypatch.setattr(mod.subprocess, "run",
                        lambda *a, **k: subprocess.CompletedProcess([], 0, "successful", ""))
    monkeypatch.setattr(rc, "restart_services", lambda: None)
    monkeypatch.setattr(rc, "apply_dynamic_refresh", lambda: "core_restarted")
    monkeypatch.setattr(rc, "wait_for_listeners", lambda *a, **k: 0)
    return cfg, nodes, orig_cfg, orig_nodes


def test_skyward_rollback_falls_back_to_in_memory_before_bytes(tmp_path, monkeypatch):
    cfg, nodes, orig_cfg, orig_nodes = _setup_rollback_env(
        tmp_path, sky, "新加坡", "skyward-bridge-", 25501, monkeypatch
    )
    assert sky.main() == 1
    assert cfg.read_text(encoding="utf-8") == orig_cfg
    assert nodes.read_text(encoding="utf-8") == orig_nodes


def test_pigeonw_rollback_falls_back_to_in_memory_before_bytes(tmp_path, monkeypatch):
    cfg, nodes, orig_cfg, orig_nodes = _setup_rollback_env(
        tmp_path, pigeonw, "PIGEONW", "pigeonw-bridge-", 12053, monkeypatch
    )
    assert pigeonw.main() == 1
    assert cfg.read_text(encoding="utf-8") == orig_cfg
    assert nodes.read_text(encoding="utf-8") == orig_nodes


# ---------------------------------------------------------------------------
# 6. sub15_snapshot_refresh unset SUB15_SOURCE_URL returns 0 & keeps snapshot
# ---------------------------------------------------------------------------

def test_sub15_unset_source_url_returns_zero_and_keeps_snapshot(tmp_path, monkeypatch, capsys):
    sec_sub = tmp_path / "sub15.env"
    sec_sub.write_text("# SUB15_SOURCE_URL=\n", encoding="utf-8")
    snap = tmp_path / "clash-latest.yaml"
    snap.write_text("proxies: []\n", encoding="utf-8")

    monkeypatch.setattr(sub15, "SECRETS", sec_sub)
    monkeypatch.setattr(sub15, "SNAPSHOT", snap)

    rc_code = sub15.main()
    err = capsys.readouterr().err
    assert rc_code == 0
    assert "[SUB15_SKIP]" in err
    assert snap.read_text(encoding="utf-8") == "proxies: []\n"


def test_sub15_missing_gateway_password_still_returns_one(tmp_path, monkeypatch):
    sec_sub = tmp_path / "sub15.env"
    sec_sub.write_text("SUB15_SOURCE_URL=https://example.com/sub\n", encoding="utf-8")
    sec_main = tmp_path / "main.env"
    sec_main.write_text("", encoding="utf-8")
    snap = tmp_path / "clash-latest.yaml"

    monkeypatch.setattr(sub15, "SECRETS", sec_sub)
    monkeypatch.setattr(sub15, "SECRETS_MAIN", sec_main)
    monkeypatch.setattr(sub15, "SNAPSHOT", snap)

    assert sub15.main() == 1
