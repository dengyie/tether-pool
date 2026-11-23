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


def test_ha_watchdog_regex_covers_all_production_segments():
    """ha_watchdog 的 listener 计数正则必须覆盖生产全部端段 —— 2026-11-23
    生产实证旧正则漏 teleapi 112xx (40) + s8 28000-29668 (1669), 计数低估误判
    桥核异常。锁死每段代表端口与整段边界, 防回归。"""
    import re
    script = Path(__file__).resolve().parent.parent / "scripts" / "ha_watchdog.sh"
    text = script.read_text()
    m = re.search(r'grep -cE "([^"]+)"', text)
    assert m, "ha_watchdog.sh 未找到 listener 计数正则"
    pattern = re.compile(m.group(1))
    # 每段代表端口 (含旧正则遗漏的两个段)
    must_match = [
        11101, 11199, 11200, 11239,   # teleapi 11[12]xx
        12053, 12099,                  # pigeonw
        21001, 24873,                  # gen
        25001, 25099,                  # sub
        25501, 25699,                  # skyward
        27001, 27999, 28000, 29668,   # s8isp 27xxx + 28-29668 (旧漏)
        29701, 29968, 30699,           # teleapisub 新段
    ]
    for p in must_match:
        assert pattern.search(f":{p} "), f"watchdog 正则漏端口 {p}"
    # 不应圈到段外
    for p in (10999, 11000, 30700, 40000):
        assert not pattern.search(f":{p} "), f"watchdog 正则误圈段外端口 {p}"
