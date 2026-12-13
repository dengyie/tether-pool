"""tests/test_port_segment_isolation.py - 桥核 listener 端口段互不重叠回归。

2026-11-23 P1 根修回归锚: teleapisub 旧段 25701-26699 与 sub 段 25947-26999
重叠 753 端口 (生产实证 71 个双池争抢, mihomo 静默跳过冲突 → 互踢回滚风暴)。
teleapisub 搬 29701-30699, 本测试锁死各池段位永久不重叠。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import teleapi_pool_refresh as tas  # noqa: E402
import sub_pool_refresh as sub  # noqa: E402
import skyward_pool_refresh as sky  # noqa: E402


def _range(mod):
    return set(range(mod.BASE_PORT, mod.MAX_PORT + 1))


def test_teleapisub_and_sub_ports_do_not_overlap():
    overlap = _range(tas) & _range(sub)
    assert not overlap, (
        f"teleapisub {tas.BASE_PORT}-{tas.MAX_PORT} 与 sub "
        f"{sub.BASE_PORT}-{sub.MAX_PORT} 重叠 {len(overlap)} 端口: "
        f"{sorted(overlap)[:10]}"
    )


def test_skyward_and_other_pools_do_not_overlap():
    sky_r = _range(sky)
    for name, mod in (("sub", sub), ("teleapisub", tas)):
        overlap = sky_r & _range(mod)
        assert not overlap, f"skyward 与 {name} 重叠 {len(overlap)} 端口"


def test_teleapisub_moved_out_of_s8isp_range():
    """teleapisub 新段不得落进 s8isp 27xxx (999 个已占) 或其它已知段。"""
    tas_r = _range(tas)
    assert not (tas_r & set(range(27001, 28000))), "teleapisub 与 s8isp 27xxx 段重叠"


def test_next_free_ports_never_crosses_easytier_or_mesh_chain(tmp_path):
    """2026-12-06 P0 回归: freebatch 31 口从 11067 连号横跨 11080(easytier)/11081(mesh-chain)/11082。

    验证 next_free_ports 自动跳过 RESERVED_INFRA_PORTS (11080-11089) 与 easytier 配置端口。
    """
    import node_pipeline as np_mod  # noqa: E402
    et_toml = tmp_path / "easytier.toml"
    et_toml.write_text(
        'socks5_proxy = "socks5://127.0.0.1:11080"\n'
        '[[port_forward]]\nbind_addr = "127.0.0.1:11095"\n',
        encoding="utf-8",
    )
    manifest = {"groups": {"proxya": {"bridge_ports": {"declared": "11053-11066", "realized": "11053-11066"}}}}
    ports = np_mod.next_free_ports(manifest, 31, config_dir=tmp_path, easytier_toml=et_toml)
    assert len(ports) == 31
    assert not (set(ports) & set(range(11080, 11090)))
    assert 11095 not in ports
    assert ports[0] == 11096


def test_next_free_ports_skips_unmanifested_disk_bridge_yaml(tmp_path):
    """验证扫描 config/*-bridge.yaml 覆盖未记入 node_groups.yaml 的 huawei 等桥核端口。"""
    import yaml  # noqa: E402
    import node_pipeline as np_mod  # noqa: E402
    (tmp_path / "huawei-bridge.yaml").write_text(
        yaml.dump({"listeners": [{"name": f"tele-{i}", "port": 11098 + i} for i in range(15)]}),
        encoding="utf-8",
    )
    manifest = {"groups": {"proxya": {"bridge_ports": {"declared": "11053-11079", "realized": "11053-11079"}}}}
    ports = np_mod.next_free_ports(manifest, 5, config_dir=tmp_path, easytier_toml=None)
    assert ports == [11090, 11091, 11092, 11093, 11094]
    ports_big = np_mod.next_free_ports(manifest, 10, config_dir=tmp_path, easytier_toml=None)
    assert ports_big[0] == 11113


def test_import_standalone_rejects_conflicting_port_base(tmp_path, monkeypatch):
    """显式传 --port-base 撞上 11080-11089 时必须在写配置前拒绝退出。"""
    import argparse  # noqa: E402
    import import_standalone as isa  # noqa: E402
    monkeypatch.setattr(isa, "REPO", tmp_path)
    (tmp_path / "config").mkdir(exist_ok=True)
    monkeypatch.setattr(isa.np, "load_manifest", lambda: {"groups": {}, "updated": "x"})
    monkeypatch.setattr(isa, "load_source", lambda s: {"proxies": [
        {"name": f"n{i}", "type": "http", "server": "1.1.1.1", "port": 80} for i in range(5)
    ]})
    rc = isa.cmd_import(argparse.Namespace(
        source="x", group="bad", region="us-west", tier="standard", prefix=None,
        filter_type="http", filter_server="", tags="residential", port_base=11078,
        fault_domain="t", replace=False, dry_run=False,
    ))
    assert rc == 2
    assert not (tmp_path / "config/bad-bridge.yaml").exists()
