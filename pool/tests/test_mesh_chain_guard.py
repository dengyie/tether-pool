"""
tests/test_mesh_chain_guard.py - mesh chain 单点故障护栏 (2026-12-06)

本地 chain 网关 (127.0.0.1:11081, ip-pool-mesh-chain) 挂掉时, 全部 mesh
节点的拨号都是 ConnectionRefused —— 必须识别为 chain 级故障: 计数 +
[MESH_CHAIN_UNREACHABLE] 日志, 跳过节点级 DB 反馈 (探活写/隔离器/熔断),
不得把整个 mesh 舰队误标 dead。timeout 与其他 OSError 仍是节点级信号,
照常反馈。
"""

import asyncio
from unittest.mock import MagicMock

import pytest

from core.models import EgressType, HealthStatus, ProxyNode
from core.router import Router
from core.storage import Storage
import gateway.server as gateway_mod
from gateway.server import (
    MESH_CHAIN_TIMEOUT,
    ForwardProxyGateway,
    UpstreamFailoverError,
)


def _make_mesh_node(name: str = "mesh-guard-01") -> ProxyNode:
    return ProxyNode(
        name=name,
        host="10.144.144.77",
        port=10881,
        region="tokyo",
        egress_type=EgressType.WARP_IPV6.value,
        status=HealthStatus.HEALTHY.value,
        exit_ip="2a09:bac5:9::77",
    )


@pytest.fixture
def mesh_gateway(tmp_path, monkeypatch):
    """temp_storage + 3 个 mesh 节点网关; 抑制关闭 (生产口径) + 记录探活写。

    返回 (gateway, storage, node, probe_mock); socks5_connect_auth 的 patch
    统一走 monkeypatch (测试结束自动还原 gateway_mod 命名空间)。
    3 个节点保证 max_attempts=3 次重试都能拨到不同节点 (单节点时 attempt 1
    就 pool_exhausted, 触不到完整重试链)。"""
    db_path = str(tmp_path / "test_mesh_chain_guard.db")
    storage = Storage(db_path=db_path)
    router = Router(storage)
    gateway = ForwardProxyGateway(storage, router, host="127.0.0.1", port=0)
    node = _make_mesh_node()
    storage.upsert_node(node)
    for i in (2, 3):
        storage.upsert_node(_make_mesh_node(f"mesh-guard-{i:02d}"))

    # 生产 env 是 GATEWAY_SUPPRESS_MESH_FEEDBACK=0: 抑制关掉, chain 护栏
    # 必须仍然独立生效 —— 本 fixture 全程关抑制。
    monkeypatch.setattr(gateway_mod, "SUPPRESS_MESH_FEEDBACK", False)

    probe_mock = MagicMock(return_value=(MagicMock(), None))
    monkeypatch.setattr(storage, "update_probe_result", probe_mock)

    return gateway, storage, node, probe_mock


def _mesh_chain_metric_count(gateway) -> int:
    return sum(
        1 for entry in gateway._metrics_buffer
        if entry[0] == "ip_pool_mesh_chain_unreachable_total"
    )


@pytest.mark.asyncio
async def test_mesh_chain_refused_skips_node_feedback(mesh_gateway, monkeypatch):
    """用例 A: chain 网关 ConnectionRefused -> 不写库/不隔离, 计数 +N,
    调用方拿到 UpstreamFailoverError (换节点语义)。"""
    gateway, storage, node, probe_mock = mesh_gateway

    async def refused_connect_auth(*args, **kwargs):
        raise ConnectionRefusedError(111, "Connection refused")

    monkeypatch.setattr(gateway_mod, "socks5_connect_auth", refused_connect_auth)
    isolator_mock = MagicMock(return_value={"action": "no_isolator"})
    monkeypatch.setattr(gateway.isolator, "report_unreachable", isolator_mock)

    with pytest.raises(UpstreamFailoverError) as exc_info:
        await gateway._open_upstream(
            account_id="acct-chain-guard",
            region=None,
            egress_type=None,
            service=None,
            target_host="example.com",
            target_port=443,
        )
    assert exc_info.value.code == "no_healthy_target"

    # 关键断言: chain 级故障绝不写节点级探活失败, 也不触达隔离器
    assert probe_mock.call_count == 0
    assert isolator_mock.call_count == 0

    # max_attempts 次全 refused: 每次都计入 chain 单点故障指标
    assert _mesh_chain_metric_count(gateway) == gateway.max_attempts


@pytest.mark.asyncio
async def test_mesh_chain_timeout_still_reports_node(mesh_gateway, monkeypatch):
    """用例 B: mesh 节点 + TimeoutError -> 正常节点失败反馈 (写库被调用)。"""
    gateway, storage, node, probe_mock = mesh_gateway

    async def timeout_connect_auth(*args, **kwargs):
        await asyncio.sleep(0)
        raise asyncio.TimeoutError()

    monkeypatch.setattr(gateway_mod, "socks5_connect_auth", timeout_connect_auth)
    monkeypatch.setattr(
        gateway.isolator, "report_unreachable",
        MagicMock(return_value={"action": "no_isolator"}),
    )

    with pytest.raises(UpstreamFailoverError):
        await gateway._open_upstream(
            account_id="acct-chain-timeout",
            region=None,
            egress_type=None,
            service=None,
            target_host="example.com",
            target_port=443,
        )

    # timeout 是真实节点级信号: 每个 attempt 都写探活失败
    assert probe_mock.call_count == gateway.max_attempts
    # 不计入 chain unreachable 计数
    assert _mesh_chain_metric_count(gateway) == 0


@pytest.mark.asyncio
async def test_mesh_chain_success_calls_note_success(mesh_gateway, monkeypatch):
    """用例 C: mesh 节点拨号成功 -> note_success 被 to_thread 调用 (参数不变)。"""
    gateway, storage, node, probe_mock = mesh_gateway

    fake_reader, fake_writer = MagicMock(), MagicMock()

    async def ok_connect_auth(*args, **kwargs):
        return fake_reader, fake_writer

    monkeypatch.setattr(gateway_mod, "socks5_connect_auth", ok_connect_auth)
    note_mock = MagicMock()
    monkeypatch.setattr(gateway.isolator, "note_success", note_mock)

    got_node, reader, writer = await gateway._open_upstream(
        account_id="acct-chain-ok",
        region=None,
        egress_type=None,
        service=None,
        target_host="example.com",
        target_port=443,
    )

    assert got_node.name == node.name
    assert reader is fake_reader and writer is fake_writer
    # to_thread 穿透: 同步 mock 在线程内被调用, 参数仍是节点名
    note_mock.assert_called_once_with(node.name)
    # 成功路径不写探活失败
    assert probe_mock.call_count == 0
    assert _mesh_chain_metric_count(gateway) == 0


@pytest.mark.asyncio
async def test_mesh_chain_wait_for_budget_at_least_chain_timeout(mesh_gateway, monkeypatch):
    """用例 D: mesh 节点的外层 wait_for 预算 >= MESH_CHAIN_TIMEOUT
    (默认 attempt_timeout=2.0 < 4.0, 提前击穿即回归)。"""
    gateway, storage, node, probe_mock = mesh_gateway

    captured = {"outer": [], "leg": []}
    real_wait_for = asyncio.wait_for

    async def spy_wait_for(aw, timeout=None, **kwargs):
        # 链路里除 connect_upstream_adaptive 外无其它 wait_for; 到达这里
        # 的 timeout 即外层 attempt 预算。
        captured["outer"].append(timeout)
        return await real_wait_for(aw, timeout=timeout, **kwargs)

    async def refused_connect_auth(*args, **kwargs):
        captured["leg"].append(kwargs.get("timeout"))
        raise ConnectionRefusedError(111, "Connection refused")

    monkeypatch.setattr(asyncio, "wait_for", spy_wait_for)
    monkeypatch.setattr(gateway_mod, "socks5_connect_auth", refused_connect_auth)
    monkeypatch.setattr(
        gateway.isolator, "report_unreachable",
        MagicMock(return_value={"action": "no_isolator"}),
    )

    with pytest.raises(UpstreamFailoverError):
        await gateway._open_upstream(
            account_id="acct-chain-budget",
            region=None,
            egress_type=None,
            service=None,
            target_host="example.com",
            target_port=443,
        )

    assert captured["leg"], "chain leg was never dialled"
    # chain 腿自身预算 >= MESH_CHAIN_TIMEOUT
    assert all(t >= MESH_CHAIN_TIMEOUT for t in captured["leg"])
    # 外层 wait_for 预算 >= MESH_CHAIN_TIMEOUT (不再被 2s attempt 预算击穿)
    assert captured["outer"]
    assert all(t >= MESH_CHAIN_TIMEOUT for t in captured["outer"])


@pytest.mark.asyncio
async def test_mesh_chain_oserror_non_refused_reports_node(mesh_gateway, monkeypatch):
    """补充: 其他 OSError (如 ENETUNREACH, errno 101) 不是 chain 单点故障,
    仍按节点失败反馈; OSError(errno=61) (macOS ECONNREFUSED) 则算 chain 故障。"""
    gateway, storage, node, probe_mock = mesh_gateway

    async def netunreach_connect_auth(*args, **kwargs):
        raise OSError(101, "Network is unreachable")

    monkeypatch.setattr(gateway_mod, "socks5_connect_auth", netunreach_connect_auth)
    monkeypatch.setattr(
        gateway.isolator, "report_unreachable",
        MagicMock(return_value={"action": "no_isolator"}),
    )

    with pytest.raises(UpstreamFailoverError):
        await gateway._open_upstream(
            account_id="acct-chain-oserror",
            region=None,
            egress_type=None,
            service=None,
            target_host="example.com",
            target_port=443,
        )

    # 非 refused OSError: 照常节点级写库反馈
    assert probe_mock.call_count == gateway.max_attempts
    assert _mesh_chain_metric_count(gateway) == 0
