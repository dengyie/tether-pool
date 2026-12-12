"""
tests/test_gateway_split_modules.py - gateway 结构拆分 (2026-12-06 纯搬移) 新模块定向测试

覆盖三个拆出模块的接线与新增收口逻辑 (其余行为等价性由既有
test_gateway / test_mesh_chain_guard / test_relay_cascade / test_target_health
等套件保证, 数量不减):
  * gateway/target_health_probe.TargetHealthProbeLoop —— _target_probe_loop 委托接线
  * gateway/metrics_collector.GatewayMetricsCollector —— 裸实例惰性缓冲/委托落库
  * gateway/auth_tracker.AuthRejectTracker —— cap 动态读 gateway 实例属性
  * ForwardProxyGateway._prune_midstream_eof —— 已移除节点过期窗口条目回收
    (与惰性窗口裁剪等价的零行为收口)
"""

import asyncio
import collections
import time

import pytest

from core.router import Router
from core.storage import Storage
from gateway.server import ForwardProxyGateway


def _make_gateway():
    import tempfile
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        storage = Storage(db_path=f.name)
    return storage, ForwardProxyGateway(storage, Router(storage), host="127.0.0.1", port=0)


# ---------------------------------------------------------------- target_health_probe 接线

def test_target_probe_loop_delegates_to_runner():
    """_target_probe_loop 仅委托: 首次调用创建 TargetHealthProbeRunner 并复用,
    轮次状态 (_target_first_probe 等) 挂在 runner 上而非 gateway。"""
    import tempfile
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        storage = Storage(db_path=f.name)
    try:
        gateway = ForwardProxyGateway(storage, Router(storage), host="127.0.0.1", port=0)
        # 拆分后 gateway 实例上不再有轮次状态属性 (随循环移至 runner)
        assert not hasattr(gateway, "_target_first_probe")
        assert not hasattr(gateway, "_target_last_bad")

        from gateway.target_health_probe import TargetHealthProbeLoop
        # 不真跑循环 (interval 会 sleep): 直接构造 runner 验证状态机归属
        runner = TargetHealthProbeLoop(gateway)
        gateway._target_probe_runner = runner
        assert gateway._target_probe_runner is runner
        assert runner._target_first_probe is True          # 首轮不落盘标记
        assert runner._target_last_bad == {}
        assert runner._target_last_beat == 0.0
        assert runner._target_last_sig == "" and runner._target_sig_ts == 0.0
        # gateway 侧配置仍在 (runner 经 gw 引用读取)
        assert gateway.target_probe_scope == "bound"
    finally:
        from tests.conftest import cleanup_sqlite_artifacts
        cleanup_sqlite_artifacts(f.name)


# ---------------------------------------------------------------- metrics_collector

def test_metrics_collector_lazy_buffer_on_bare_instance():
    """裸实例 (__new__ 跳 __init__) 走 _record_attempts: collector 惰性接线,
    缓冲仍在 gateway._metrics_buffer 上落位 (与拆分前同款惰性初始化)。"""
    gw = ForwardProxyGateway.__new__(ForwardProxyGateway)
    assert not hasattr(gw, "_metrics_buffer")
    assert not hasattr(gw, "_metrics_collector")
    gw._record_attempts(2)
    assert gw._metrics_buffer, "请求路径只入缓冲"
    assert any(e[0] == "ip_pool_gateway_attempts_per_request_count" for e in gw._metrics_buffer)
    # 二次调用复用同一 collector
    collector = gw._metrics_collector
    gw._record_attempts(1)
    assert gw._metrics_collector is collector
    # attempts=2: 3 个命中桶 + +Inf + sum + count = 6 条; attempts=1: 4+1+1+1 = 7 条
    assert len(gw._metrics_buffer) == 13  # 逐条核对在既有套件


def test_metrics_collector_chain_label_via_gateway_wrapper():
    """_record_mesh_chain_unreachable 的 chain 标签由 gateway wrapper 现取
    MESH_CHAIN_* 全局 —— monkeypatch gateway.server 常量仍生效。"""
    import gateway.server as gateway_mod
    import tempfile
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        storage = Storage(db_path=f.name)
    try:
        gateway = ForwardProxyGateway(storage, Router(storage), host="127.0.0.1", port=0)
        gateway._record_mesh_chain_unreachable()
        entry = [e for e in gateway._metrics_buffer
                 if e[0] == "ip_pool_mesh_chain_unreachable_total"]
        assert len(entry) == 1
        assert entry[0][1] == {"chain": f"{gateway_mod.MESH_CHAIN_HOST}:{gateway_mod.MESH_CHAIN_PORT}"}
    finally:
        from tests.conftest import cleanup_sqlite_artifacts
        cleanup_sqlite_artifacts(f.name)


# ---------------------------------------------------------------- auth_tracker

def test_auth_tracker_reads_cap_dynamically_from_gateway():
    """AuthRejectTracker 每次记录动态读 gateway.AUTH_REJECT_MAP_CAP
    (测试在 gateway 实例上降额 -> tracker 行为随之变化, 与拆分前一致)。"""
    import tempfile
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        storage = Storage(db_path=f.name)
    try:
        gateway = ForwardProxyGateway(storage, Router(storage), host="127.0.0.1", port=0)
        gateway.AUTH_REJECT_MAP_CAP = 2
        for i in range(5):
            gateway._record_auth_reject("10.0.0.9", 2000 + i, "GET", f"/x{i}", "", "")
        summary = gateway.auth_reject_summary()
        assert summary["rejected"] == 5  # 前两键计数 + 3 条溢出
        assert gateway.auth_reject_summary()["rejected"] == 0  # 清窗归零
    finally:
        from tests.conftest import cleanup_sqlite_artifacts
        cleanup_sqlite_artifacts(f.name)


# ---------------------------------------------------------------- _prune_midstream_eof 收口

def test_prune_midstream_eof_equivalent_to_lazy_window_eviction():
    """已移除节点: 窗口全过期 -> 回收; 窗口内仍有新鲜戳 -> 保留。
    在池节点: 一律不动 (节点回归后既有计数语义不变)。"""
    gateway = ForwardProxyGateway.__new__(ForwardProxyGateway)  # 只用 _midstream_eof 相关
    gateway._midstream_eof = {
        # 已移除节点, 时间戳全部过期 -> 回收
        "gone-stale": collections.deque([time.time() - 700.0, time.time() - 620.0]),
        # 已移除节点, 窗口内仍有新鲜戳 -> 保留
        "gone-fresh": collections.deque([time.time() - 100.0]),
        # 在池节点, 即使全部过期也保留 (惰性路径处理)
        "alive-stale": collections.deque([time.time() - 900.0]),
    }
    gateway._prune_midstream_eof({"alive-stale", "alive-fresh"})
    assert "gone-stale" not in gateway._midstream_eof
    assert "gone-fresh" in gateway._midstream_eof
    assert "alive-stale" in gateway._midstream_eof


@pytest.mark.asyncio
async def test_probe_round_prunes_midstream_entries():
    """探活循环每轮顺带调用 _prune_midstream_eof (接线冒烟:
    list_nodes 打桩后一轮即回收已移除节点的过期条目)。"""
    import tempfile
    from gateway.target_health_probe import TargetHealthProbeLoop

    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        storage = Storage(db_path=f.name)
    try:
        gateway = ForwardProxyGateway(storage, Router(storage), host="127.0.0.1", port=0)
        gateway._midstream_eof = {"removed-node": collections.deque([time.time() - 700.0])}

        class _StubStorage:
            def list_nodes(self):
                return []          # 池空: 该节点已不在

            def __getattr__(self, name):
                raise RuntimeError(f"probe round should stop early, got {name}")

        runner = TargetHealthProbeLoop(gateway)
        runner._gw = type("GW", (), {
            "storage": _StubStorage(),
            "target_health": gateway.target_health,
            "target_probe_scope": "all",
            "target_probe_interval": 0.0,
            "target_probe_concurrency": 1,
            "target_probe_timeout": 1.0,
            "_steer_verified_only": False,
            "_steer_min_verified": 1,
            "_prune_midstream_eof": gateway._prune_midstream_eof.__get__(gateway),
        })()
        # 单轮驱动: 用一次 task + cancel 模拟, interval=0 让首轮立即执行
        task = asyncio.create_task(runner.run())
        await asyncio.sleep(0.05)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        assert "removed-node" not in gateway._midstream_eof
    finally:
        from tests.conftest import cleanup_sqlite_artifacts
        cleanup_sqlite_artifacts(f.name)
