"""Tests for M2.1 targeted slot refresh (--slots), port-collision guard, and meta tracking."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("fcntl")

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import sub_pool_refresh as spr  # noqa: E402
from core.models import EgressType, HealthStatus, ProxyNode  # noqa: E402
from core.storage import Storage  # noqa: E402


def test_parse_slots_arg_deduplicates_sorts_and_rejects_invalid():
    assert spr.parse_slots_arg(None) is None
    assert spr.parse_slots_arg("44, 43, 44") == [43, 44]
    assert spr.parse_slots_arg("7") == [7]
    for bad in ("", "   ", "0", "-1", "43,,44", "abc", "43,xyz"):
        with pytest.raises(ValueError):
            spr.parse_slots_arg(bad)


def test_assign_slots_respects_occupied_ports_guard():
    # Preserved slot occupies 25947 and 25948; target prev slot mistakenly held 25947.
    # Occupied guard must prevent collision and allocate 25949.
    assign, next_seq, stats = spr.assign_slots(
        ["s43-node-1", "s43-node-2"],
        {"s43-node-1": {"port": 25947, "seq": 5}},
        next_seq=10,
        base_port=25947,
        max_port=25952,
        occupied_ports={25947, 25948},
    )
    ports = {v["port"] for v in assign.values()}
    assert ports.isdisjoint({25947, 25948})
    assert assign["s43-node-1"]["port"] == 25949
    assert assign["s43-node-2"]["port"] == 25950
    assert next_seq == 12
    assert stats["new"] == 2


def test_update_meta_after_refresh_preserves_user_fields_and_tracks_streak(tmp_path):
    meta_path = tmp_path / "sub_sources_meta.json"
    meta_path.write_text(
        json.dumps({
            "version": 1,
            "sources": {
                "12": {
                    "label": "AlphaVendor",
                    "notes": "Keep this note",
                    "region_override": "jp",
                    "last_probe": {"ok": True, "valid_count": 10},
                    "created_at": "2026-12-01T00:00:00Z",
                    "zero_healthy_streak": 2,
                },
                "43": {
                    "label": "ZeroVendor",
                    "notes": "Zero notes",
                    "created_at": "2026-12-02T00:00:00Z",
                    "zero_healthy_streak": 1,
                    "last_healthy_at": "2026-12-10T00:00:00Z",
                },
            },
        }),
        encoding="utf-8",
    )

    out = spr.update_meta_after_refresh(
        {12: 6, 43: 0, 44: 3},
        meta_path=meta_path,
        now_iso="2026-12-16T10:00:00Z",
    )
    if os.name != "nt":
        assert oct(meta_path.stat().st_mode & 0o777) == "0o600"
    s12 = out["sources"]["12"]
    assert s12["label"] == "AlphaVendor"
    assert s12["notes"] == "Keep this note"
    assert s12["region_override"] == "jp"
    assert s12["last_probe"] == {"ok": True, "valid_count": 10}
    assert s12["created_at"] == "2026-12-01T00:00:00Z"
    assert s12["last_alive_count"] == 6
    assert s12["zero_healthy_streak"] == 0
    assert s12["last_healthy_at"] == "2026-12-16T10:00:00Z"

    s43 = out["sources"]["43"]
    assert s43["label"] == "ZeroVendor"
    assert s43["last_alive_count"] == 0
    assert s43["zero_healthy_streak"] == 2
    assert s43["last_healthy_at"] == "2026-12-10T00:00:00Z"

    s44 = out["sources"]["44"]
    assert s44["label"] == "SUB44"
    assert s44["last_alive_count"] == 3
    assert s44["zero_healthy_streak"] == 0
    assert s44["last_healthy_at"] == "2026-12-16T10:00:00Z"


def _setup_refresh_env(tmp_path: Path, monkeypatch):
    for key in list(__import__("os").environ):
        if key.startswith("SUB") and (key.endswith("_URL") or key.endswith("_RELAY")):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("SUB12_URL", "https://s12.example.test/sub?token=tok12")
    monkeypatch.setenv("SUB43_URL", "https://s43.example.test/sub?token=tok43")

    cfg = tmp_path / "dynamic-sub-bridge.yaml"
    cfg_dir = tmp_path / "dynamic-sub-bridge"
    cfg_dir.mkdir(exist_ok=True)
    nodes = tmp_path / "nodes.yaml"
    db_path = tmp_path / "ip_pool.db"
    lock_path = tmp_path / "sub_pool_refresh.lock"
    backup_dir = tmp_path / "backups"
    meta_path = tmp_path / "sub_sources_meta.json"
    slots_path = tmp_path / "sub_slots.json"
    fails_path = tmp_path / "sub_source_fails.json"

    cfg.write_text(
        "proxies:\n"
        "  - {name: SKYWARD-01, type: http, server: 1.1.1.1, port: 443}\n"
        "  - {name: s12-HK-01, type: vless, server: 2.2.2.2, port: 443, uuid: u12}\n"
        "  - {name: s43-US-old, type: vless, server: 3.3.3.3, port: 443, uuid: u43old}\n"
        "listeners:\n"
        "  - {name: skyward-bridge-000, type: socks, port: 25501, listen: 127.0.0.1, proxy: SKYWARD-01, udp: false}\n"
        "  - {name: sub-bridge-000, type: socks, port: 25947, listen: 127.0.0.1, proxy: s12-HK-01, udp: false}\n"
        "  - {name: sub-bridge-001, type: socks, port: 25948, listen: 127.0.0.1, proxy: s43-US-old, udp: false}\n",
        encoding="utf-8",
    )
    nodes.write_text(
        "nodes:\n"
        "  - {name: skyward-000, host: 127.0.0.1, port: 25501, protocol: socks5h, region: jp, egress_type: clash_proxy, tags: [skyward]}\n"
        "  - {name: clash-25947-sub-000, host: 127.0.0.1, port: 25947, protocol: socks5h, region: hk, egress_type: clash_proxy, tags: [clash, bridge, sub, s12, vless], vendor_name: s12-HK-01}\n"
        "  - {name: clash-25948-sub-001, host: 127.0.0.1, port: 25948, protocol: socks5h, region: us-west, egress_type: clash_proxy, tags: [clash, bridge, sub, s43, vless], vendor_name: s43-US-old}\n",
        encoding="utf-8",
    )
    slots_path.write_text(
        json.dumps({
            "version": 1,
            "next_seq": 2,
            "slots": {
                "s12-HK-01": {"port": 25947, "seq": 0},
                "s43-US-old": {"port": 25948, "seq": 1},
            },
        }),
        encoding="utf-8",
    )
    meta_path.write_text(
        json.dumps({
            "version": 1,
            "sources": {
                "12": {"label": "Sub12", "zero_healthy_streak": 0, "created_at": "2026-12-01T00:00:00Z"},
                "43": {"label": "Sub43", "notes": "keep me", "zero_healthy_streak": 3, "created_at": "2026-12-01T00:00:00Z"},
            },
        }),
        encoding="utf-8",
    )

    st = Storage(str(db_path))
    st.upsert_node(ProxyNode(
        name="clash-25947-sub-000", host="127.0.0.1", port=25947, region="hk",
        egress_type=EgressType.CLASH_PROXY.value, status=HealthStatus.HEALTHY.value,
    ))
    st.upsert_node(ProxyNode(
        name="clash-25948-sub-001", host="127.0.0.1", port=25948, region="us-west",
        egress_type=EgressType.CLASH_PROXY.value, status=HealthStatus.HEALTHY.value,
    ))
    st.batch_save_allocations([
        ("svc-a", "acc-keep", "clash-25947-sub-000", "2026-12-10T00:00:00"),
        ("svc-a", "acc-retire", "clash-25948-sub-001", "2026-12-10T00:00:00"),
    ])
    st.close()

    monkeypatch.setattr(spr, "CFG", cfg)
    monkeypatch.setattr(spr, "CFG_DIR", cfg_dir)
    monkeypatch.setattr(spr, "NODES", nodes)
    monkeypatch.setattr(spr, "DB", db_path)
    monkeypatch.setattr(spr, "LOCK", lock_path)
    monkeypatch.setattr(spr, "BACKUP_DIR", backup_dir)
    monkeypatch.setattr(spr, "SUB_META_STATE", meta_path)
    monkeypatch.setattr(spr, "SLOTS_STATE", slots_path)
    monkeypatch.setattr(spr, "FAILS_STATE", fails_path)

    import atomic_yaml
    monkeypatch.setattr(atomic_yaml, "BRIDGE_WRITER_LOCK", str(tmp_path / "bridge-writer.lock"))

    import refresh_common
    monkeypatch.setattr(spr, "_restart_services", lambda: None)
    monkeypatch.setattr(
        spr,
        "validate_mihomo_staged",
        lambda *a, **k: SimpleNamespace(returncode=0, stdout="configuration test is successful", stderr=""),
    )
    monkeypatch.setattr(refresh_common, "wait_for_listeners", lambda ports, min_up, timeout_s=30.0: len(ports))

    return {
        "cfg": cfg,
        "nodes": nodes,
        "db_path": db_path,
        "meta_path": meta_path,
        "slots_path": slots_path,
        "fails_path": fails_path,
    }


def test_targeted_slots_refresh_preserves_other_slots_and_updates_meta(tmp_path, monkeypatch, capsys):
    ctx = _setup_refresh_env(tmp_path, monkeypatch)

    fetched_urls = []

    def fake_fetch(url):
        fetched_urls.append(url)
        return [{"name": "JP-new-01", "type": "vless", "server": "4.4.4.4", "port": 443, "uuid": "u43new"}]

    def fake_probe(proxies, extra_proxies=None):
        assert len(proxies) == 1
        assert proxies[0]["name"] == "s43-JP-new-01"
        return [(0, dict(proxies[0]), "198.51.100.43", "JP")]

    monkeypatch.setattr(spr, "fetch_and_parse", fake_fetch)
    monkeypatch.setattr(spr, "probe_via_listeners", fake_probe)

    rc = spr.main(["--slots", "43,999"])
    assert rc == 0
    captured = capsys.readouterr()
    assert "999" in captured.err  # missing slot notice
    assert fetched_urls == ["https://s43.example.test/sub?token=tok43"]

    cfg_doc = spr.yaml_safe_load(ctx["cfg"].read_text(encoding="utf-8"))
    proxy_names = {p["name"] for p in cfg_doc["proxies"]}
    assert proxy_names == {"SKYWARD-01", "s12-HK-01", "s43-JP-new-01"}

    sub_listeners = [l for l in cfg_doc["listeners"] if l["name"].startswith("sub-bridge-")]
    assert [l["name"] for l in sub_listeners] == ["sub-bridge-000", "sub-bridge-001"]
    ports = [l["port"] for l in sub_listeners]
    assert len(set(ports)) == 2
    assert 25947 in ports  # preserved s12 port
    assert 25948 in ports  # reused freed port for s43 without colliding with 25947

    nodes_doc = spr.yaml_safe_load(ctx["nodes"].read_text(encoding="utf-8"))
    node_map = {n["name"]: n for n in nodes_doc["nodes"]}
    assert "skyward-000" in node_map
    assert "clash-25947-sub-000" in node_map
    assert "clash-25948-sub-001" not in node_map
    assert "clash-25948-sub-002" in node_map
    assert node_map["clash-25948-sub-002"]["vendor_name"] == "s43-JP-new-01"

    slots_doc = json.loads(ctx["slots_path"].read_text(encoding="utf-8"))
    assert slots_doc["slots"]["s12-HK-01"] == {"port": 25947, "seq": 0}
    assert slots_doc["slots"]["s43-JP-new-01"] == {"port": 25948, "seq": 2}
    assert "s43-US-old" not in slots_doc["slots"]

    # Preserved binding acc-keep stays; retired s43 binding acc-retire cleaned
    st = Storage(str(ctx["db_path"]))
    try:
        assert st.get_allocation("svc-a", "acc-keep")["node_name"] == "clash-25947-sub-000"
        assert st.get_allocation("svc-a", "acc-retire") is None
    finally:
        st.close()

    meta_doc = json.loads(ctx["meta_path"].read_text(encoding="utf-8"))
    assert meta_doc["sources"]["12"]["zero_healthy_streak"] == 0
    assert meta_doc["sources"]["43"]["notes"] == "keep me"
    assert meta_doc["sources"]["43"]["last_alive_count"] == 1
    assert meta_doc["sources"]["43"]["zero_healthy_streak"] == 0
    assert meta_doc["sources"]["43"]["last_healthy_at"]


def test_targeted_slots_missing_all_exits_nonzero(tmp_path, monkeypatch, capsys):
    _setup_refresh_env(tmp_path, monkeypatch)
    rc = spr.main(["--slots", "888,999"])
    assert rc == 1
    err = capsys.readouterr().err
    assert "[SUB_REFRESH_FAIL]" in err


def test_full_refresh_preserves_min_alive_5_guard(tmp_path, monkeypatch, capsys):
    _setup_refresh_env(tmp_path, monkeypatch)
    monkeypatch.setattr(
        spr,
        "fetch_and_parse",
        lambda url: [{"name": "Node-1", "type": "vless", "server": "4.4.4.4", "port": 443, "uuid": "u1"}],
    )
    monkeypatch.setattr(
        spr,
        "probe_via_listeners",
        lambda proxies, extra_proxies=None: [(0, dict(proxies[0]), "198.51.100.1", "HK")],
    )
    rc = spr.main([])
    assert rc == 1
    assert "alive too few" in capsys.readouterr().err


def test_update_meta_after_refresh_env_path_resolution(tmp_path, monkeypatch):
    meta_env = tmp_path / "env_meta.json"
    monkeypatch.setenv("IP_POOL_SUB_META_FILE", str(meta_env))
    spr.update_meta_after_refresh({5: 0}, now_iso="2026-12-16T11:00:00Z")
    assert meta_env.is_file()
    data = json.loads(meta_env.read_text(encoding="utf-8"))
    assert data["sources"]["5"]["zero_healthy_streak"] == 1
    assert data["sources"]["5"]["last_alive_count"] == 0

    monkeypatch.delenv("IP_POOL_SUB_META_FILE", raising=False)
    data_dir = tmp_path / "data_dir"
    monkeypatch.setenv("IP_POOL_DATA_DIR", str(data_dir))
    spr.update_meta_after_refresh({6: 2}, now_iso="2026-12-16T11:05:00Z")
    data2 = json.loads((data_dir / "sub_sources_meta.json").read_text(encoding="utf-8"))
    assert data2["sources"]["6"]["zero_healthy_streak"] == 0
    assert data2["sources"]["6"]["last_healthy_at"] == "2026-12-16T11:05:00Z"


def test_full_refresh_updates_zero_healthy_streak_when_source_has_zero_alive(tmp_path, monkeypatch):
    ctx = _setup_refresh_env(tmp_path, monkeypatch)

    def fake_fetch(url):
        if "s12" in url:
            return [
                {"name": f"HK-{i}", "type": "vless", "server": f"4.4.4.{i}", "port": 443, "uuid": f"u{i}"}
                for i in range(1, 7)
            ]
        return []  # SUB43 fetches 0 proxies

    def fake_probe(proxies, extra_proxies=None):
        return [(i, dict(p), f"198.51.100.{i+1}", "HK") for i, p in enumerate(proxies)]

    monkeypatch.setattr(spr, "fetch_and_parse", fake_fetch)
    monkeypatch.setattr(spr, "probe_via_listeners", fake_probe)

    rc = spr.main([])
    assert rc == 0
    meta_doc = json.loads(ctx["meta_path"].read_text(encoding="utf-8"))
    assert meta_doc["sources"]["12"]["last_alive_count"] == 6
    assert meta_doc["sources"]["12"]["zero_healthy_streak"] == 0
    assert meta_doc["sources"]["43"]["last_alive_count"] == 0
    assert meta_doc["sources"]["43"]["zero_healthy_streak"] == 4


def test_assign_slots_empty_deploy_fails_closed_before_writes(tmp_path, monkeypatch, capsys):
    ctx = _setup_refresh_env(tmp_path, monkeypatch)
    cfg_before = ctx["cfg"].read_bytes()
    nodes_before = ctx["nodes"].read_bytes()
    slots_before = ctx["slots_path"].read_bytes()

    monkeypatch.setattr(
        spr,
        "fetch_and_parse",
        lambda url: [{"name": "JP-01", "type": "vless", "server": "4.4.4.4", "port": 443, "uuid": "u43"}],
    )
    monkeypatch.setattr(
        spr,
        "probe_via_listeners",
        lambda proxies, extra_proxies=None: [(0, dict(proxies[0]), "198.51.100.43", "JP")],
    )
    monkeypatch.setattr(
        spr,
        "assign_slots",
        lambda *a, **kw: ({}, 10, {"reused": 0, "new": 0, "dropped": 1, "released": 1}),
    )

    rc = spr.main(["--slots", "43"])
    assert rc == 1
    assert "[SUB_REFRESH_FAIL] zero slots assigned after assign_slots; keep current state" in capsys.readouterr().err
    assert ctx["cfg"].read_bytes() == cfg_before
    assert ctx["nodes"].read_bytes() == nodes_before
    assert ctx["slots_path"].read_bytes() == slots_before


@pytest.mark.parametrize("use_custom_restart", [True, False])
def test_targeted_slots_listener_failure_rolls_back_both_deploy_paths(
    tmp_path, monkeypatch, capsys, use_custom_restart
):
    ctx = _setup_refresh_env(tmp_path, monkeypatch)
    # Add two more preserved s12 listeners so len(all_sub_listeners) == 4 (or 5) -> overall min_up tolerates -2!
    ctx["cfg"].write_text(
        "proxies:\n"
        "  - {name: SKYWARD-01, type: http, server: 1.1.1.1, port: 443}\n"
        "  - {name: s12-HK-01, type: vless, server: 2.2.2.1, port: 443, uuid: u12a}\n"
        "  - {name: s12-HK-02, type: vless, server: 2.2.2.2, port: 443, uuid: u12b}\n"
        "  - {name: s12-HK-03, type: vless, server: 2.2.2.3, port: 443, uuid: u12c}\n"
        "  - {name: s43-US-old, type: vless, server: 3.3.3.3, port: 443, uuid: u43old}\n"
        "listeners:\n"
        "  - {name: skyward-bridge-000, type: socks, port: 25501, listen: 127.0.0.1, proxy: SKYWARD-01, udp: false}\n"
        "  - {name: sub-bridge-000, type: socks, port: 25947, listen: 127.0.0.1, proxy: s12-HK-01, udp: false}\n"
        "  - {name: sub-bridge-001, type: socks, port: 25948, listen: 127.0.0.1, proxy: s12-HK-02, udp: false}\n"
        "  - {name: sub-bridge-002, type: socks, port: 25949, listen: 127.0.0.1, proxy: s12-HK-03, udp: false}\n"
        "  - {name: sub-bridge-003, type: socks, port: 25950, listen: 127.0.0.1, proxy: s43-US-old, udp: false}\n",
        encoding="utf-8",
    )
    ctx["nodes"].write_text(
        "nodes:\n"
        "  - {name: clash-25947-sub-000, host: 127.0.0.1, port: 25947, protocol: socks5h, region: hk, egress_type: clash_proxy, tags: [clash, bridge, sub, s12], vendor_name: s12-HK-01}\n"
        "  - {name: clash-25948-sub-001, host: 127.0.0.1, port: 25948, protocol: socks5h, region: hk, egress_type: clash_proxy, tags: [clash, bridge, sub, s12], vendor_name: s12-HK-02}\n"
        "  - {name: clash-25949-sub-002, host: 127.0.0.1, port: 25949, protocol: socks5h, region: hk, egress_type: clash_proxy, tags: [clash, bridge, sub, s12], vendor_name: s12-HK-03}\n"
        "  - {name: clash-25950-sub-003, host: 127.0.0.1, port: 25950, protocol: socks5h, region: us-west, egress_type: clash_proxy, tags: [clash, bridge, sub, s43], vendor_name: s43-US-old}\n",
        encoding="utf-8",
    )
    ctx["slots_path"].write_text(
        json.dumps({
            "version": 1,
            "next_seq": 4,
            "slots": {
                "s12-HK-01": {"port": 25947, "seq": 0},
                "s12-HK-02": {"port": 25948, "seq": 1},
                "s12-HK-03": {"port": 25949, "seq": 2},
                "s43-US-old": {"port": 25950, "seq": 3},
            },
        }),
        encoding="utf-8",
    )
    cfg_before = ctx["cfg"].read_bytes()
    nodes_before = ctx["nodes"].read_bytes()
    slots_before = ctx["slots_path"].read_bytes()

    # 2 target listeners for s43 -> _target_min_up == 2; only 1 comes up while preserved 3 are up (4 >= 5-2=3)
    monkeypatch.setattr(
        spr,
        "fetch_and_parse",
        lambda url: [
            {"name": "JP-new-1", "type": "vless", "server": "4.4.4.1", "port": 443, "uuid": "u43a"},
            {"name": "JP-new-2", "type": "vless", "server": "4.4.4.2", "port": 443, "uuid": "u43b"},
        ],
    )
    monkeypatch.setattr(
        spr,
        "probe_via_listeners",
        lambda proxies, extra_proxies=None: [
            (i, dict(p), f"198.51.100.{40 + i}", "JP") for i, p in enumerate(proxies)
        ],
    )

    import refresh_common
    wait_calls = []

    def fake_wait(ports, min_up, timeout_s=30.0):
        port_list = list(ports)
        wait_calls.append((port_list, min_up, timeout_s))
        if len(port_list) == 2:
            return 1  # Target ports only 1/2 up (< _target_min_up == 2)
        return len(port_list) - 1  # Overall ports pass >= len - 2, rollback old_ports passes too

    monkeypatch.setattr(refresh_common, "wait_for_listeners", fake_wait)
    if not use_custom_restart:
        monkeypatch.setattr(spr, "_restart_services", spr._DEFAULT_RESTART_SERVICES)
        monkeypatch.setattr(refresh_common, "apply_dynamic_refresh", lambda: "mocked")

    rc = spr.main(["--slots", "43"])
    assert rc == 1
    assert any(len(p) == 2 and m == 2 and t == 15.0 for p, m, t in wait_calls)
    assert ctx["cfg"].read_bytes() == cfg_before
    assert ctx["nodes"].read_bytes() == nodes_before
    assert ctx["slots_path"].read_bytes() == slots_before
    assert "[SUB_REFRESH_FAIL]" in capsys.readouterr().err


@pytest.mark.parametrize("mode", ["fetch_error", "empty_proxies", "probe_empty"])
def test_targeted_slots_early_exit_tracks_zero_healthy_and_leaves_legacy_created_at_unset(
    tmp_path, monkeypatch, mode
):
    ctx = _setup_refresh_env(tmp_path, monkeypatch)
    # Remove slot 43 from meta_path so it acts as a legacy slot without created_at
    ctx["meta_path"].write_text(
        json.dumps({"version": 1, "sources": {"12": {"label": "Sub12", "zero_healthy_streak": 0}}}),
        encoding="utf-8",
    )

    if mode == "fetch_error":
        def fake_fetch(_url):
            raise RuntimeError("transient network failure")
    elif mode == "empty_proxies":
        def fake_fetch(_url):
            return []
    else:
        def fake_fetch(_url):
            return [{"name": "JP-1", "type": "vless", "server": "4.4.4.4", "port": 443, "uuid": "u43"}]

    monkeypatch.setattr(spr, "fetch_and_parse", fake_fetch)
    monkeypatch.setattr(spr, "probe_via_listeners", lambda proxies, extra_proxies=None: [])

    rc = spr.main(["--slots", "43"])
    assert rc == 1
    meta_doc = json.loads(ctx["meta_path"].read_text(encoding="utf-8"))
    s43 = meta_doc["sources"]["43"]
    assert s43["last_alive_count"] == 0
    assert s43["zero_healthy_streak"] == 1
    assert s43.get("created_at") is None


def test_targeted_slot_death_threshold_retires_stale_nodes_and_bindings(tmp_path, monkeypatch, capsys):
    ctx = _setup_refresh_env(tmp_path, monkeypatch)
    ctx["fails_path"].write_text(json.dumps({"43": 2}), encoding="utf-8")
    monkeypatch.setenv("SUB_SOURCE_DEATH_AFTER", "3")

    def fake_fetch(_url):
        raise spr.PermanentSubError("HTTP 410 Gone")

    monkeypatch.setattr(spr, "fetch_and_parse", fake_fetch)
    rc = spr.main(["--slots", "43"])
    assert rc == 0

    cfg_doc = spr.yaml_safe_load(ctx["cfg"].read_text(encoding="utf-8"))
    proxy_names = {p["name"] for p in cfg_doc["proxies"]}
    assert proxy_names == {"SKYWARD-01", "s12-HK-01"}
    sub_listeners = [l for l in cfg_doc["listeners"] if l["name"].startswith("sub-bridge-")]
    assert [l["proxy"] for l in sub_listeners] == ["s12-HK-01"]

    nodes_doc = spr.yaml_safe_load(ctx["nodes"].read_text(encoding="utf-8"))
    node_names = {n["name"] for n in nodes_doc["nodes"]}
    assert "clash-25947-sub-000" in node_names
    assert "clash-25948-sub-001" not in node_names

    slots_doc = json.loads(ctx["slots_path"].read_text(encoding="utf-8"))
    assert list(slots_doc["slots"].keys()) == ["s12-HK-01"]

    st = Storage(str(ctx["db_path"]))
    try:
        assert st.get_allocation("svc-a", "acc-keep")["node_name"] == "clash-25947-sub-000"
        assert st.get_allocation("svc-a", "acc-retire") is None
    finally:
        st.close()

    fails_doc = json.loads(ctx["fails_path"].read_text(encoding="utf-8"))
    assert fails_doc["43"] == 3
    meta_doc = json.loads(ctx["meta_path"].read_text(encoding="utf-8"))
    assert meta_doc["sources"]["43"]["last_alive_count"] == 0
    assert meta_doc["sources"]["43"]["zero_healthy_streak"] == 4


def test_fails_state_guards_against_midrun_url_rotation(tmp_path, monkeypatch):
    ctx = _setup_refresh_env(tmp_path, monkeypatch)
    secrets_file = tmp_path / "ip-pool-secrets.env"
    secrets_file.write_text(
        "SUB12_URL=https://s12.example.test/sub?token=tok12\n"
        "SUB43_URL=https://s43.example.test/sub?token=tok43\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(spr, "SECRETS_FILE", secrets_file)
    ctx["fails_path"].write_text(json.dumps({"12": 2, "43": 1}), encoding="utf-8")

    from core.subscription_registry import SubscriptionRegistry
    reg = SubscriptionRegistry(
        secrets_file=secrets_file,
        meta_file=ctx["meta_path"],
        slots_file=ctx["slots_path"],
        fails_file=ctx["fails_path"],
        bridge_cfg=ctx["cfg"],
        backup_dir=tmp_path / "backups",
    )

    def fake_fetch(_url):
        # Mid-run URL rotation happens for BOTH sibling slot 12 and targeted slot 43!
        reg.update_source(None, 12, url="https://s12-new.example.test/sub?token=new12")
        reg.update_source(None, 43, url="https://s43-new.example.test/sub?token=new43")
        raise spr.PermanentSubError("HTTP 410 Gone")

    monkeypatch.setattr(spr, "fetch_and_parse", fake_fetch)

    rc = spr.main(["--slots", "43"])
    assert rc == 1
    fails_after = json.loads(ctx["fails_path"].read_text(encoding="utf-8"))
    # Neither cleared slot may be resurrected with stale fail counts
    assert "12" not in fails_after
    assert "43" not in fails_after
