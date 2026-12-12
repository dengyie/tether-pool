"""tests/test_skyward_node_re.py - skyward 池 NODE_RE 与 slot_key 命名一致性回归。

2026-11-23 P1 根修回归锚: 旧正则 (3\\d\\d) 只匹配 3 位数字段, 而 slot_key 生成
clash-{3300+idx} (4 位) —— old_node_names 恒空, 每轮刷新整套追加 (生产实证同
名单累积 8 份重复)。本测试用 slot_key 的真实输出喂正则, 永久锁死两者一致。
"""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import skyward_pool_refresh as sky  # noqa: E402


def test_node_re_matches_real_slot_key_names():
    """NODE_RE 必须命中 slot_key 对全部合法 idx 的输出 (3301..3350 段)。"""
    for idx in range(1, 36):
        name = sky.slot_key(idx)["node"]
        assert sky.NODE_RE.match(name), f"NODE_RE misses real node name {name!r}"


def test_node_re_rejects_foreign_names():
    """不误匹配其它池/代次命名 (sub 3 位段历史名、teleapisub、pigeonw)。"""
    for foreign in [
        "clash-301-skyward-01",       # 3 位段 (历史/其它代次) 不属本池
        "clash-6214-teleapisub-214",
        "clash-25947-sub-000",
        "clash-301-pigeonw-01",
    ]:
        assert not sky.NODE_RE.match(foreign), f"NODE_RE wrongly matches {foreign!r}"


def test_node_re_source_pattern_is_anchored():
    """正则必须两端锚定 (防止子串误匹配)。"""
    assert sky.NODE_RE.pattern.startswith("^") and sky.NODE_RE.pattern.endswith("$")
