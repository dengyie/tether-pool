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
