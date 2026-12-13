"""
tests/test_snapshot_patch.py - 快照原位 patch 回归 (2026-12-03 review 复现)

patch 路径走 model_copy(update=) 不做 pydantic 校验。曾把 UPDATE 参数的 DB
表示 (json.dumps 字符串) 直接喂给 tags 字段: 快照 node.tags 变 str,
core/ban.py node_isp 的 `for tag in node.tags` 逐字符迭代, avoid_same_isp
硬过滤静默失效。同连接提交 PRAGMA data_version 不变 → patch 同步的版本号
让坏快照在 TTL 10s 窗口内被 acquire 命中 (端到端复现)。
"""

import pytest

from core.models import ProxyNode, ProbeResult
from core.storage import Storage


@pytest.fixture
def storage():
    import tempfile, os
    f = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    f.close()
    s = Storage(db_path=f.name)
    yield s
    from tests.conftest import cleanup_sqlite_artifacts
    cleanup_sqlite_artifacts(f.name)


def _mk_healthy(s, name="t1"):
    s.upsert_node(ProxyNode(
        name=name, host="1.2.3.4", port=1, region="us-west",
        egress_type="clash_proxy", tags=["clash", "isp=pigeonw", "residential"],
        status="healthy", consecutive_successes=5,
    ))


def test_patch_keeps_tags_as_list_in_snapshot(storage):
    """探活成功后 TTL 窗口内的快照 node.tags 必须仍是 list (模型表示)。"""
    _mk_healthy(storage)
    storage.list_nodes_snapshot()  # 先建快照 (生产 sweep 前必有 acquire 建过)
    storage.update_probe_result(
        ProbeResult(node_name="t1", success=True, exit_ip="5.6.7.8", latency_ms=100.0)
    )
    node = next(n for n in storage.list_nodes_snapshot() if n.name == "t1")
    assert isinstance(node.tags, list), f"快照 tags 退化为 {type(node.tags).__name__}"
    assert node.tags == ["clash", "isp=pigeonw", "residential"]
    # node_isp 消费语义: for tag in tags 能提取 isp=
    isps = [t for t in (node.tags or []) if t.lower().startswith("isp=")]
    assert isps == ["isp=pigeonw"]


def test_patch_bad_type_conservative_invalidation(storage):
    """根因防线 (2026-12-03 tags 事故): patch 字段类型错误时必须保守全量失效,
    绝不让坏模型驻留快照。model_copy(update=) 不校验 -> 现在走 model_validate
    前置校验, 失败即 pop 快照, 下一读者从 DB 全量重建 (真值)。"""
    _mk_healthy(storage)
    storage.list_nodes_snapshot()
    key = str(storage.db_path)
    from core.store_nodes import NodeStore
    assert NodeStore._snapshots.get(key) is not None
    # 直接喂错型 (生产事故的原始形态: json 字符串喂 List[str] 字段)
    storage._patch_snapshot_node("t1", tags='["clash","isp=pigeonw"]')
    assert NodeStore._snapshots.get(key) is None, "坏型 patch 未触发保守失效, 坏模型驻留快照"
    # 下一读者全量重建, 拿 DB 真值
    node = next(n for n in storage.list_nodes_snapshot() if n.name == "t1")
    assert isinstance(node.tags, list)


def test_patch_validated_path_still_fast(storage):
    """正路回归: 合法字段照常原位 patch (不因加校验退化为全量失效)。"""
    _mk_healthy(storage)
    storage.list_nodes_snapshot()
    key = str(storage.db_path)
    from core.store_nodes import NodeStore
    storage.update_probe_result(
        ProbeResult(node_name="t1", success=True, exit_ip="5.6.7.8", latency_ms=88.0)
    )
    snap = NodeStore._snapshots.get(key)
    assert snap is not None, "合法 patch 不应击穿快照"
    node = next(n for n in snap if n.name == "t1")
    assert node.latency_ms == 88.0 and node.exit_ip == "5.6.7.8"
    assert isinstance(node.tags, list)


def test_patch_dead_since_anchor_and_revive(storage):
    """失败落 DEAD: 快照 dead_since 打锚; 成功复活 (rise=2): 清锚。"""
    _mk_healthy(storage)
    storage.list_nodes_snapshot()
    # 连败到 DEAD (threshold 见 circuit.py; 稳妥直接多探几次)
    for _ in range(12):
        storage.update_probe_result(
            ProbeResult(node_name="t1", success=False, latency_ms=0.0, error="timeout")
        )
    node = next(n for n in storage.list_nodes_snapshot() if n.name == "t1")
    assert node.status == "dead"
    assert node.dead_since is not None, "落 DEAD 未打锚"
    # 复活清锚 (rise=2: canary 成功先进 observation, 第二次成功才 HEALTHY;
    # 两次都走成功 patch 路径)
    storage.update_probe_result(
        ProbeResult(node_name="t1", success=True, exit_ip="5.6.7.8", latency_ms=100.0)
    )
    storage.update_probe_result(
        ProbeResult(node_name="t1", success=True, exit_ip="5.6.7.8", latency_ms=100.0)
    )
    node = next(n for n in storage.list_nodes_snapshot() if n.name == "t1")
    assert node.status == "healthy"
    assert node.dead_since is None, "复活未清锚"


# ------------------------------------------------------------- 采样行为 (F-1)

def test_sample_rate_zero_skips_steady_state_success(storage, monkeypatch):
    """rate=0 时稳态成功 (已 healthy 且连胜>=2) 的探活不落 probe_history;
    同一节点随后失败一轮仍全记 (circuit.py host 抖动查询只看 success=0)。"""
    monkeypatch.setattr(Storage, "PROBE_HISTORY_SAMPLE_RATE", 0.0)
    _mk_healthy(storage, name="s0")
    storage.update_probe_result(
        ProbeResult(node_name="s0", success=True, exit_ip="5.6.7.8", latency_ms=10.0)
    )  # 此轮前连胜>=5 且 healthy? 初始 consecutive_successes=5 -> 稳态, 采样跳写
    with storage._get_telemetry_conn() as conn:
        n = conn.execute(
            "SELECT COUNT(*) FROM probe_history WHERE node_name='s0' AND success=1"
        ).fetchone()[0]
    assert n == 0, "稳态成功轮未被采样跳写"
    # 失败轮不受采样影响
    storage.update_probe_result(
        ProbeResult(node_name="s0", success=False, latency_ms=0.0, error="timeout")
    )
    with storage._get_telemetry_conn() as conn:
        n = conn.execute(
            "SELECT COUNT(*) FROM probe_history WHERE node_name='s0' AND success=0"
        ).fetchone()[0]
    assert n == 1, "失败轮必须全记"


def test_sample_rate_zero_records_transition_success(storage, monkeypatch):
    """翻转轮 (非稳态, 如首胜/连胜<2) 的成功探活不受采样影响 —— rise=2 恢复
    证据与 DEAD->HALF_OPEN 复活证据必须全记。"""
    monkeypatch.setattr(Storage, "PROBE_HISTORY_SAMPLE_RATE", 0.0)
    storage.upsert_node(ProxyNode(
        name="fresh", host="1.2.3.4", port=1, region="us-west",
        egress_type="clash_proxy", status="degraded",
    ))
    storage.update_probe_result(
        ProbeResult(node_name="fresh", success=True, exit_ip="5.6.7.8", latency_ms=10.0)
    )
    with storage._get_telemetry_conn() as conn:
        n = conn.execute(
            "SELECT COUNT(*) FROM probe_history WHERE node_name='fresh' AND success=1"
        ).fetchone()[0]
    assert n == 1, "翻转轮成功被误采样丢弃, rise 恢复证据缺失"
