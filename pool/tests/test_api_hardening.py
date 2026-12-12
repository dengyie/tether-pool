"""tests/test_api_hardening.py - api/server.py 正确性收口回归 (2026-12-06)。

覆盖四块收口:
1. ADMIN_TOKEN guard 收口 —— 「仅 ADMIN_TOKEN」不再是死配置: 管理路径有鉴权,
   业务路径按 guard 设计 (读 fail-open / 写 fail-closed)。
2. 异常归一 —— 容量类 (CapacityExhaustedError / allocator 兼容短语) -> 503 +
   X-Exhausted-Reason; 普通 RuntimeError -> 500 (不再伪装成容量 503)。
3. 驱逐收敛 —— janitor 7d 层与 POST /v1/nodes/{name}/evict 共享
   _evict_node_core 后, 两条路径终态一致。
4. revive_node 坏 yaml -> 400 (不再 500 抛栈)。
"""

from datetime import datetime, timedelta

import pytest
from starlette.testclient import TestClient

import api.server
from core.models import EgressType, HealthStatus, ProxyNode
from core.router import CapacityExhaustedError


ADMIN_TOKEN = "admin-secret-01"


@pytest.fixture
def client():
    """独立 client fixture (conftest 不提供; 同 test_api.py 口径, 走隔离 storage)。"""
    return TestClient(api.server.app)


def _mk(storage, name, port=21000, status=HealthStatus.HEALTHY.value, dead_since=None):
    storage.upsert_node(ProxyNode(
        name=name, host="10.0.0.1", port=port, region="tokyo",
        egress_type=EgressType.WARP_IPV6.value, tags=[],
        status=status, dead_since=dead_since))
    return storage.get_node(name)


_YAML_NODE = ("- name: {name}\n"
              "  host: 10.0.0.1\n"
              "  port: {port}\n"
              "  region: tokyo\n"
              "  egress_type: warp_ipv6\n")


# ---------------- 1) ADMIN_TOKEN guard 边界 ----------------

def test_admin_only_token_guard_boundary(client, monkeypatch):
    """仅设置 ADMIN_TOKEN (API_TOKEN="" / SERVICE_TOKENS={}):
    - 管理路径带 token 放行、不带 401
    - 业务读路径 fail-open (mesh 内网现状)、写路径 fail-closed 401
    - admin token 不能越权业务写端点
    """
    monkeypatch.setattr(api.server, "API_TOKEN", "")
    monkeypatch.setattr(api.server, "SERVICE_TOKENS", {})
    monkeypatch.setattr(api.server, "ADMIN_TOKEN", ADMIN_TOKEN)

    # 管理路径 (GET /v1/nodes): 不带 token -> 401; 带正确 admin token -> 200
    assert client.get("/v1/nodes").status_code == 401
    assert client.get("/v1/nodes", headers={
        "Authorization": f"Bearer {ADMIN_TOKEN}"}).status_code == 200

    # 管理路径写端点: 错误 token 401; 正确 token 进入 handler (节点不存在 -> 404)
    assert client.post("/v1/circuit/reset?node_name=no-such").status_code == 401
    res = client.post("/v1/circuit/reset?node_name=no-such", headers={
        "Authorization": f"Bearer {ADMIN_TOKEN}"})
    assert res.status_code == 404
    assert "no-such" in res.json()["detail"]  # handler 已执行 (鉴权已过)

    # 业务读路径 fail-open (guard 设计: 仅 ADMIN_TOKEN 不改变其它路径语义)
    assert client.get("/v1/stats").status_code == 200
    assert client.get("/health").status_code == 200

    # 业务写路径 fail-closed: 无凭据 401; admin token 也不得越权业务写
    assert client.post(
        "/v1/allocation/release?service=svc-x&account_id=acc-x").status_code == 401
    assert client.post(
        "/v1/allocation/release?service=svc-x&account_id=acc-x",
        headers={"Authorization": f"Bearer {ADMIN_TOKEN}"}).status_code == 401


def test_admin_path_prefix_matching_matrix(client, monkeypatch):
    """_is_admin_path 与旧 6 段 or 条件逐字等价: 精确项不带尾斜杠误判
    (/v1/nodesfoo 非管理路径), 前缀项 (含尾斜杠) 只按 startswith。"""
    monkeypatch.setattr(api.server, "API_TOKEN", "")
    monkeypatch.setattr(api.server, "SERVICE_TOKENS", {})
    monkeypatch.setattr(api.server, "ADMIN_TOKEN", ADMIN_TOKEN)

    ok = client.post("/v1/nodes", json={}, headers={
        "Authorization": f"Bearer {ADMIN_TOKEN}"})
    assert ok.status_code in (400, 422)  # 进入 handler (body 校验), 而非 401

    # /v1/nodesfoo 不是管理路径 (落到 /v1/nodes/{name} 动态路由 -> 404,
    # 绝不是 401) —— startswith('/v1/nodes') 的粗暴前缀误判已被排除
    assert client.get("/v1/nodesfoo", headers={
        "Authorization": f"Bearer {ADMIN_TOKEN}"}).status_code == 404
    assert client.get("/v1/nodesfoo").status_code == 404

    # 前缀条目: /v1/config/reload 与 /v1/circuit/events 都是管理路径
    assert client.post("/v1/config/reload", headers={
        "Authorization": f"Bearer {ADMIN_TOKEN}"}).status_code != 401
    assert client.post("/v1/config/reload").status_code == 401
    assert client.get("/v1/circuit/events", headers={
        "Authorization": f"Bearer {ADMIN_TOKEN}"}).status_code == 200
    assert client.get("/v1/circuit/events").status_code == 401


# ---------------- 2) 异常归一 ----------------

def _exhausted_client():
    # raise_server_exceptions=False: 让 re-raise 的普通异常落成 500 响应
    return TestClient(api.server.app, raise_server_exceptions=False)


def test_capacity_error_isinstance_maps_503(monkeypatch):
    """CapacityExhaustedError (isinstance 路径) -> 503 + X-Exhausted-Reason。"""
    def boom(*a, **k):
        raise CapacityExhaustedError("mutex exhausted")
    monkeypatch.setattr(api.server.allocator, "acquire_single", boom)
    res = _exhausted_client().post(
        "/v1/allocation/acquire?service=svc&account_id=acc&egress_preference=")
    assert res.status_code == 503
    assert res.headers["X-Exhausted-Reason"] == "mutex_exhausted"
    assert "mutex exhausted" in res.json()["detail"]


@pytest.mark.parametrize("phrase", [
    "exclusive exhausted: every eligible node is held by another account of this service",
    "No eligible nodes available for allocation",
])
def test_allocator_legacy_runtimeerror_phrases_still_503(monkeypatch, phrase):
    """兼容桥: allocator (白名单外未改) 的两类容量 RuntimeError 短语保持 503。"""
    def boom(*a, **k):
        raise RuntimeError(phrase)
    monkeypatch.setattr(api.server.allocator, "acquire_single", boom)
    res = _exhausted_client().post(
        "/v1/allocation/acquire?service=svc&account_id=acc&egress_preference=")
    assert res.status_code == 503
    if "exclusive exhausted" in phrase:
        assert res.headers["X-Exhausted-Reason"] == "mutex_exhausted"
    else:
        assert "X-Exhausted-Reason" not in res.headers


def test_generic_runtimeerror_now_maps_500(monkeypatch):
    """普通 RuntimeError 是 bug 不是容量: 归一后走 500 通道 (旧 catch-all 503)。"""
    def boom(*a, **k):
        raise RuntimeError("boom: internal sql state broken")
    monkeypatch.setattr(api.server.allocator, "acquire_single", boom)
    res = _exhausted_client().post(
        "/v1/allocation/acquire?service=svc&account_id=acc&egress_preference=")
    assert res.status_code == 500


def test_valueerror_still_maps_400(monkeypatch):
    """ValueError 保持既有 400 映射 (归一只动非容量分支)。"""
    def boom(*a, **k):
        raise ValueError("bad tier policy")
    monkeypatch.setattr(api.server.allocator, "acquire_single", boom)
    res = _exhausted_client().post(
        "/v1/allocation/acquire?service=svc&account_id=acc&egress_preference=")
    assert res.status_code == 400
    assert res.json()["detail"] == "bad tier policy"


# ---------------- 3) 驱逐收敛回归 ----------------

def test_janitor_and_endpoint_evict_converge(storage, tmp_path, monkeypatch):
    """janitor 7d 驱逐与 endpoint 驱逐共享 _evict_node_core 后终态一致:
    DB 行删除 + tombstone 登记 + yaml 块删除, 响应/汇总字段语义不变。"""
    _mk(storage, "ev-jan", port=21001, status=HealthStatus.DEAD.value,
        dead_since=(datetime.now() - timedelta(days=8)).isoformat())
    _mk(storage, "ev-api", port=21002)
    cfg = tmp_path / "nodes.yaml"
    cfg.write_text(
        "version: '1.0'\nnodes:\n"
        + _YAML_NODE.format(name="ev-jan", port=21001)
        + _YAML_NODE.format(name="ev-api", port=21002),
        encoding="utf-8")
    monkeypatch.setattr(api.server, "CONFIG_FILE", str(cfg))

    # janitor 路径
    sweep = api.server._node_lifecycle_janitor_sweep()
    assert "ev-jan" in sweep["evicted"]

    # endpoint 路径 (直调 handler; /v1/nodes/* 驱逐本就是管理端点语义)
    body = api.server.evict_node("ev-api", reason="manual_evict")
    assert body["evicted"] is True
    assert body["yaml_removed"] is True
    assert body["node_name"] == "ev-api"
    assert isinstance(body["rehome_result"], dict)

    # 终态收敛: 两节点在 DB/tombstone/yaml 三个面上的结果一致
    assert storage.get_node("ev-jan") is None
    assert storage.get_node("ev-api") is None
    tombstones = storage.get_tombstones()
    assert "ev-jan" in tombstones and "ev-api" in tombstones
    yaml_text = cfg.read_text(encoding="utf-8")
    assert "ev-jan" not in yaml_text and "ev-api" not in yaml_text
    assert "version: '1.0'" in yaml_text  # 其余条目不受影响

    # _evict_node_core 直接契约: 返回键供两个调用方消费 (yaml 里先补回条目,
    # 否则 _remove_from_config 因配置块缺失合理返回 False)
    _mk(storage, "ev-core", port=21003)
    cfg.write_text(
        "version: '1.0'\nnodes:\n"
        + _YAML_NODE.format(name="ev-core", port=21003),
        encoding="utf-8")
    core = api.server._evict_node_core("ev-core", "unit_reason")
    assert core["deleted"] is True and core["yaml_removed"] is True
    assert "ev-core" in storage.get_tombstones()
    assert "ev-core" not in cfg.read_text(encoding="utf-8")


# ---------------- 4) revive_node 坏 yaml ----------------

def test_revive_bad_yaml_returns_400(storage, tmp_path, monkeypatch):
    """坏 yaml 是调用方可修复的输入错误: 400 + 稳定摘要, 不再 500 抛栈;
    tombstone 状态不受影响 (未走到清墓碑段)。"""
    storage.record_tombstone("rv-bad", "janitor_evicted_dead_7d")
    cfg = tmp_path / "nodes.yaml"
    cfg.write_text("version: '1.0'\nnodes:\n  - name: [unclosed\n"
                   "  this is not: valid: yaml:\n", encoding="utf-8")
    monkeypatch.setattr(api.server, "CONFIG_FILE", str(cfg))
    with pytest.raises(api.server.HTTPException) as exc_info:
        api.server.revive_node("rv-bad")
    assert exc_info.value.status_code == 400
    assert "valid YAML" in exc_info.value.detail
    # 失败路径不消费 tombstone
    assert "rv-bad" in storage.get_tombstones()


def test_probe_sweep_warns_on_total_extinction(storage, monkeypatch, capsys):
    """静默降级护栏修正: 0/N 全灭 (旧条件 `healthy and ...` 静默) 必须告警;
    空结果 (results=[]) 仍不告警 —— 不把空池误报成降级。"""
    import asyncio

    async def fake_probe_all(concurrency=50, force=False):
        from core.models import ProbeResult
        return [ProbeResult(node_name=f"n{i}", success=False, error="down")
                for i in range(4)]

    monkeypatch.setattr(api.server.prober, "probe_all", fake_probe_all)
    asyncio.run(api.server._scheduled_probe_sweep())
    out = capsys.readouterr().out
    assert "WARNING: probe healthy ratio" in out, "0/N total extinction must warn"

    async def fake_probe_all_empty(concurrency=50, force=False):
        return []

    monkeypatch.setattr(api.server.prober, "probe_all", fake_probe_all_empty)
    asyncio.run(api.server._scheduled_probe_sweep())
    out = capsys.readouterr().out
    assert "WARNING: probe healthy ratio" not in out, "empty pool must not warn"
