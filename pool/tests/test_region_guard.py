"""
tests/test_region_guard.py - service 级 CN 区域红线 (2026-11-23 muse2api P1)

背景: muse2api 出口 100% 海外是账号风控硬要求 (国内 IP = 封号)。ip-pool
候选阶梯无 exclude_region, 全池兜底纳入 region='cn' 节点。本测试覆盖:

  1. region_guard 纯函数: is_cn_region 判定边界 (cn/cn-direct/前缀/空/global)
  2. Router acquire: 登记服务 (muse2api) 候选绝不落 CN; 非登记服务不受影响
  3. Router rehome (无约束账号): CN 节点不进 rehome 候选
  4. Allocator acquire_single: 控制面分配同样过滤
  5. 剔空语义: 候选全 CN 时宁 503 不放松 (红线不软化)
"""
import tempfile

import pytest

from core.models import ProxyNode, EgressType, HealthStatus, Tier
from core.storage import Storage
from core.router import Router
from core.allocator import AllocationEngine
from core.region_guard import is_cn_region, filter_cn_for_service, SERVICE_CN_EXCLUDED_SERVICES

from tests.conftest import cleanup_sqlite_artifacts


# --- fixtures ---

@pytest.fixture
def storage():
    f = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    f.close()
    s = Storage(db_path=f.name)
    yield s
    cleanup_sqlite_artifacts(f.name)


def _mk_node(s, name, region="us-west", egress=EgressType.CLASH_PROXY.value,
             tier="standard", status=HealthStatus.HEALTHY.value, exit_ip=None,
             host=None):
    # host 每节点独立 —— 同 host 节点属同一 fault_domain, rehome 时同域兄弟
    # 会被整体排除 (生产合理行为), 测试必须模拟多宿主真实拓扑。
    node = ProxyNode(
        name=name, host=host or f"10.144.144.{1 + abs(hash(name)) % 200}",
        port=11000 + (abs(hash(name)) % 900),
        protocol="socks5h", region=region, egress_type=egress, tier=tier,
        status=status, tags=["clash"],
        exit_ip=exit_ip or ("1.2.3.%d" % (abs(hash(name)) % 250)),
    )
    s.upsert_node(node)
    return node


# --- 1. 纯函数 ---

def test_is_cn_region_boundaries():
    assert is_cn_region("cn") is True
    assert is_cn_region("CN") is True                      # 大小写归一
    assert is_cn_region("cn-direct") is True               # newfree 实证标签
    assert is_cn_region("china") is True
    assert is_cn_region("cn-north") is True                # 前缀变体拦截
    assert is_cn_region("cn_north") is True
    assert is_cn_region("") is False
    assert is_cn_region(None) is False
    assert is_cn_region("global") is False                 # 失真兜底标签不误伤
    assert is_cn_region("misc") is False
    assert is_cn_region("us-west") is False
    assert is_cn_region("singapore") is False


def test_filter_only_registered_services():
    class N:
        def __init__(self, region):
            self.region = region
    nodes = [N("cn"), N("us-west"), N("sg")]
    # muse2api 已登记 → 剔 CN
    assert [n.region for n in filter_cn_for_service("muse2api", nodes)] == ["us-west", "sg"]
    # 未登记服务原样返回 (零影响)
    assert len(filter_cn_for_service("grok2api", nodes)) == 3
    assert len(filter_cn_for_service(None, nodes)) == 3
    assert "muse2api" in SERVICE_CN_EXCLUDED_SERVICES


# --- 2. Router acquire ---

def test_router_acquire_excludes_cn_for_muse2api(storage):
    _mk_node(storage, "cn-home-win", region="cn", egress=EgressType.NATIVE_IPV4.value)
    _mk_node(storage, "cn-sub-636", region="cn", egress=EgressType.CLASH_PROXY.value)
    _mk_node(storage, "us-native-ok", region="us-west", egress=EgressType.NATIVE_IPV4.value)
    router = Router(storage)

    lease = router.acquire_for_account(
        "acc-a", service="muse2api", egress_type=None, region=None)
    assert lease is not None
    assert lease.node_name == "us-native-ok"


def test_router_acquire_unaffected_services_can_use_cn(storage):
    """未登记服务 (grok2api 等) 行为完全不变 — CN 节点仍可选。"""
    _mk_node(storage, "cn-home-win", region="cn", egress=EgressType.NATIVE_IPV4.value)
    router = Router(storage)
    lease = router.acquire_for_account(
        "acc-b", service="grok2api", egress_type=None, region=None)
    assert lease is not None and lease.node_name == "cn-home-win"


def test_router_acquire_cn_only_pool_answers_none(storage):
    """候选全 CN 时红线不软化: muse2api 得 None (调用方 503), 绝不硬塞。"""
    _mk_node(storage, "cn-home-win", region="cn", egress=EgressType.NATIVE_IPV4.value)
    _mk_node(storage, "cn-sub-636", region="cn", egress=EgressType.CLASH_PROXY.value)
    router = Router(storage)
    lease = router.acquire_for_account(
        "acc-c", service="muse2api", egress_type=None, region=None)
    assert lease is None


# --- 3. Router rehome (无约束账号) ---

def test_rehome_unconstrained_account_never_lands_cn(storage):
    """无约束账号节点死亡 → rehome 候选不含 CN (此前走全池可用性阶梯可迁 CN)。"""
    _mk_node(storage, "us-dying", region="us-west", egress=EgressType.NATIVE_IPV4.value)
    _mk_node(storage, "cn-home-win", region="cn", egress=EgressType.NATIVE_IPV4.value)
    _mk_node(storage, "sg-warp-ok", region="singapore", egress=EgressType.WARP_IPV6.value)
    router = Router(storage)

    # 先把账号绑到 us-dying (控制面 batch 路径)
    storage.batch_save_allocations([("muse2api", "acc-d", "us-dying",
                                     "2026-11-23T00:00:00")])
    # 节点死亡 → rehome
    storage.update_node("us-dying", {"status": HealthStatus.DEAD.value,
                                     "circuit_state": HealthStatus.DEAD.value})
    out = router.rehome_leases_for_node("us-dying")
    details = out.get("details") or []
    names = [d["to_node"] for d in details if d.get("to_node")]
    assert names == ["sg-warp-ok"], names  # 绝不落 cn-home-win


# --- 4. Allocator 控制面 ---

def test_allocator_acquire_single_excludes_cn(storage):
    _mk_node(storage, "cn-home-win", region="cn", egress=EgressType.NATIVE_IPV4.value)
    _mk_node(storage, "us-native-ok", region="us-west", egress=EgressType.NATIVE_IPV4.value)
    eng = AllocationEngine(storage)
    item = eng.acquire_single(service="muse2api", account_id="acc-e",
                              egress_preference=None, region=None,
                              tier=None, tier_policy=None)
    assert item.node_name == "us-native-ok"


def test_allocator_unaffected_service_uses_cn(storage):
    _mk_node(storage, "cn-home-win", region="cn", egress=EgressType.NATIVE_IPV4.value)
    eng = AllocationEngine(storage)
    item = eng.acquire_single(service="other-svc", account_id="acc-f",
                              egress_preference=None, region=None,
                              tier=None, tier_policy=None)
    assert item.node_name == "cn-home-win"
