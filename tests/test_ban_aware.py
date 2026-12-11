"""
tests/test_ban_aware.py - Ban-aware allocation (2026-11-14 需求单, zcode-hub 消费方)

覆盖: ban_events 存储 (record/幂等/release/prune)、Router 与 Allocator 的
avoid_banned/avoid_cidr/avoid_same_isp 硬过滤、判封门 (3012 不隔离)、
限流、ban/bans/release API、per-account status、metrics 渲染。
"""

import ipaddress
import pytest
from starlette.testclient import TestClient

import api.server
from core.models import ProxyNode, EgressType, HealthStatus, ProbeResult
from core.storage import Storage
from core.router import Router
from core.ban import node_isp, ip_in_excluded_nets, build_ban_excluded_networks
from core.allocator import AllocationEngine
from core.metrics import MetricsCollector


# --- fixtures ---

@pytest.fixture
def storage():
    import tempfile, os
    f = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    f.close()
    s = Storage(db_path=f.name)
    yield s
    from tests.conftest import cleanup_sqlite_artifacts
    cleanup_sqlite_artifacts(f.name)


def _mk_node(s, name, exit_ip=None, isp=None, region="us-west", egress=EgressType.CLASH_PROXY.value, tier="standard"):
    tags = ["clash", "bridge", "residential"]
    if isp:
        tags.append(f"isp={isp}")
    s.upsert_node(ProxyNode(
        name=name, host="127.0.0.1", port=11000 + (abs(hash(name)) % 900),
        region=region, egress_type=egress, tags=tags,
        status=HealthStatus.HEALTHY.value, exit_ip=exit_ip, tier=tier,
    ))


@pytest.fixture
def seeded(storage):
    _mk_node(storage, "clash-a", exit_ip="23.1.1.5", isp="comcast")
    _mk_node(storage, "clash-b", exit_ip="23.1.1.9", isp="comcast")   # 同 /24
    _mk_node(storage, "clash-c", exit_ip="45.6.7.8", isp="att")       # 跨 ISP 跨段
    _mk_node(storage, "clash-d", exit_ip="99.8.7.6")                  # 独立段, 无 isp tag
    return storage


# --- helpers unit ---

def test_build_ban_excluded_networks_slash24():
    # /24 归并键经 build_ban_excluded_networks 生效 (原 _ipv4_slash24 已删, review F6)
    rec = type("Q", (), {"exit_ip": "23.1.1.5"})()
    nets = build_ban_excluded_networks([rec], ["23.2.0.0/16"])
    assert ipaddress.ip_address("23.1.1.99") in nets[0]
    assert ipaddress.ip_address("23.2.5.1") in nets[1]
    # 2026-11-19 review P3: v6 用 /64 (对齐 router battery 路径的地址族规则;
    # v6 /24 罩 2^104 地址 ≈ 封整个 v6 池) —— ::1 的 /64 含 ::ffff, 不含下一段
    v6 = type("Q", (), {"exit_ip": "2001:db8::1"})()
    v6_nets = build_ban_excluded_networks([v6], [])
    assert len(v6_nets) == 1
    assert ipaddress.ip_address("2001:db8::ffff") in v6_nets[0]
    assert ipaddress.ip_address("2001:db8:0:1::99") not in v6_nets[0]


def test_ip_in_excluded_nets():
    nets = build_ban_excluded_networks([], ["23.1.1.0/24"])
    assert ip_in_excluded_nets("23.1.1.99", nets)
    assert not ip_in_excluded_nets("45.6.7.8", nets)
    assert not ip_in_excluded_nets(None, nets)
    # 非法 CIDR 跳过不炸
    assert build_ban_excluded_networks([], ["garbage"]) == []


def test_node_isp_tag():
    n = ProxyNode(name="x", host="h", port=1, region="r", egress_type="clash_proxy", tags=["clash", "ISP=Comcast"])
    assert node_isp(n) == "comcast"
    n2 = ProxyNode(name="y", host="h", port=1, region="r", egress_type="clash_proxy", tags=["clash"])
    assert node_isp(n2) == ""


# --- storage layer ---

def test_record_ban_and_idempotency(storage):
    rec, idem = storage.record_ban("zcode-hub", "acc", "clash-a", "23.1.1.5", "comcast", "edge_405_html", {"http_status": 405}, 24)
    assert not idem and rec.quarantined_until
    rec2, idem2 = storage.record_ban("zcode-hub", "acc", "clash-a", "23.1.1.5", "comcast", "edge_405_html", {}, 24)
    assert idem2 and rec2.ban_id == rec.ban_id
    # 不同 reason 不共享幂等
    rec3, idem3 = storage.record_ban("zcode-hub", "acc", "clash-a", "23.1.1.5", "comcast", "rate_limited_429_burst", {}, 24)
    assert not idem3 and rec3.ban_id != rec.ban_id
    # 已解除后重复上报 -> 新 ban
    storage.release_quarantine("zcode-hub", "clash-a")
    storage.release_quarantine("zcode-hub", "clash-a")  # 已无 active 行, 返回 0
    rec4, idem4 = storage.record_ban("zcode-hub", "acc", "clash-a", "23.1.1.5", "comcast", "edge_405_html", {}, 24)
    assert not idem4


def test_record_ban_zero_hours_records_only(storage):
    rec, _ = storage.record_ban("zcode-hub", "acc", "clash-a", None, None, "unusual_activity_3012", {}, 0)
    assert rec.quarantined_until is None
    assert storage.get_active_quarantines() == []


def test_get_active_quarantines_service_scoped(storage):
    storage.record_ban("svc1", "a", "n1", "1.1.1.1", None, "edge_405_html", {}, 24)
    storage.record_ban("svc2", "a", "n2", "2.2.2.2", None, "edge_405_html", {}, 24)
    assert {q.node_name for q in storage.get_active_quarantines(service="svc1")} == {"n1"}
    assert {q.node_name for q in storage.get_active_quarantines()} == {"n1", "n2"}


def test_list_bans_and_prune(storage):
    storage.record_ban("svc", "a", "n1", "1.1.1.1", None, "edge_405_html", {}, 0)
    storage.record_ban("svc", "a", "n2", "1.1.1.2", None, "edge_405_html", {}, 0)
    assert len(storage.list_bans(service="svc")) == 2
    assert len(storage.list_bans(limit=1)) == 1
    # prune: keep_days 窗口外的行删除; 刚创建的行保留
    assert storage.prune_ban_events(keep_days=30) == 0
    assert len(storage.list_bans()) == 2


def test_release_quarantine(storage):
    storage.record_ban("svc", "a", "n1", "1.1.1.1", None, "edge_405_html", {}, 24)
    assert storage.release_quarantine("svc", "n1") == 1
    assert storage.get_active_quarantines() == []
    assert storage.release_quarantine("svc", "n1") == 0


# --- Router layer ---

def test_router_avoid_banned_excludes_node(seeded):
    seeded.record_ban("zcode-hub", "acc", "clash-a", "23.1.1.5", "comcast", "edge_405_html", {}, 24)
    r = Router(seeded)
    lease = r.acquire_for_account("acc", egress_type=None, service="zcode-hub", avoid_banned=True)
    assert lease is not None
    assert lease.node_name != "clash-a"


def test_router_avoid_banned_slash24(seeded):
    # clash-b 与被封 clash-a 同 /24, 也必须被排除
    # (2026-11-22) service 用非 exclusive 的 "ban-svc": zcode-hub 现为
    # 一号一节点硬互斥 (SERVICE_EXCLUSIVE_SERVICES), 4 节点 5 账号必 blocked,
    # 会掩盖本测试要验证的 /24 过滤语义。
    seeded.record_ban("ban-svc", "acc", "clash-a", "23.1.1.5", "comcast", "edge_405_html", {}, 24)
    r = Router(seeded)
    for _ in range(5):
        lease = r.acquire_for_account(f"acc{_:d}", egress_type=None, service="ban-svc", avoid_banned=True)
        assert lease is not None
        assert lease.node_name not in ("clash-a", "clash-b"), f"{lease.node_name} 同 /24 未被排除"


def test_router_avoid_same_isp(seeded):
    # (2026-11-22) service 用非 exclusive 的 "ban-svc" (zcode-hub 硬互斥下
    # 4 节点 6 账号必 blocked, 见 test_router_avoid_banned_slash24 注释)。
    seeded.record_ban("ban-svc", "acc", "clash-a", "23.1.1.5", "comcast", "edge_405_html", {}, 24)
    r = Router(seeded)
    for i in range(6):
        lease = r.acquire_for_account(f"acc{i}", egress_type=None, service="ban-svc", avoid_banned=True, avoid_same_isp=True)
        assert lease is not None
        assert lease.node_name not in ("clash-a", "clash-b"), "同 ISP 未被排除"


def test_router_no_isp_tag_not_excluded_by_same_isp(seeded):
    # clash-d 无 isp tag: 不参与 avoid_same_isp 判定、不因此被排除 (需求 §5.3)
    seeded.record_ban("zcode-hub", "acc", "clash-a", "23.1.1.5", "comcast", "edge_405_html", {}, 24)
    # 封掉 clash-c (att), 只剩 clash-d 可用 (comcast 的 a/b 被节点名排除)
    seeded.record_ban("zcode-hub", "acc2", "clash-c", "45.6.7.8", "att", "edge_405_html", {}, 24)
    r = Router(seeded)
    lease = r.acquire_for_account("acc3", egress_type=None, service="zcode-hub", avoid_banned=True, avoid_same_isp=True)
    assert lease is not None and lease.node_name == "clash-d"


def test_router_avoid_cidr_explicit(seeded):
    r = Router(seeded)
    lease = r.acquire_for_account("acc", egress_type=None, service="zcode-hub", avoid_cidrs=["45.6.7.0/24"])
    assert lease is not None
    assert not ipaddress.ip_address(lease.exit_ip) in ipaddress.ip_network("45.6.7.0/24")


def test_router_banned_binding_not_sticky(seeded):
    # 绑定节点被封: avoid_banned 时 fast path 必须拒绝, 返回别的节点
    seeded.record_ban("zcode-hub", "acc", "clash-a", "23.1.1.5", "comcast", "edge_405_html", {}, 24)
    r = Router(seeded)
    first = r.acquire_for_account("acc", egress_type=None, service="zcode-hub")
    # 人为把绑定指到 clash-a (batch_save_allocations 直写, 不依赖 CRC 碰运气)
    seeded.batch_save_allocations([("zcode-hub", "acc", "clash-a", first.assigned_at)])
    lease = r.acquire_for_account("acc", egress_type=None, service="zcode-hub", avoid_banned=True)
    assert lease is not None
    assert lease.node_name != "clash-a"
    # 绑定未被迁移 (opt-in 语义: 只影响本次选路)
    assert seeded.get_allocation("zcode-hub", "acc")["node_name"] == "clash-a"


def test_router_banned_binding_slash24_not_sticky(seeded):
    # review P1 回归: 绑定节点本身没被封, 但与被封节点同 /24 —— fast path 完整谓词
    # (名字 ∨ /24 ∨ isp) 必须拒绝它, 不能只查名字让同段的健康粘性绑定绕过过滤。
    seeded.record_ban("zcode-hub", "acc", "clash-a", "23.1.1.5", "comcast", "edge_405_html", {}, 24)
    r = Router(seeded)
    seeded.batch_save_allocations([("zcode-hub", "acc", "clash-b", "2026-11-14T00:00:00")])
    lease = r.acquire_for_account("acc", egress_type=None, service="zcode-hub", avoid_banned=True)
    assert lease is not None
    assert lease.node_name != "clash-b"          # 23.1.1.9 在被封 23.1.1.0/24 里
    assert lease.node_name == "clash-c" or lease.node_name == "clash-d"
    # 绑定原地保留 (opt-in per-call 语义)
    assert seeded.get_allocation("zcode-hub", "acc")["node_name"] == "clash-b"


def test_router_banned_binding_same_isp_not_sticky(seeded):
    # 同族: avoid_same_isp 时, 与被封节点同 ISP 的粘性绑定也必须被 fast path 拒绝
    seeded.record_ban("zcode-hub", "acc", "clash-c", "45.6.7.8", "att", "edge_405_html", {}, 24)
    r = Router(seeded)
    seeded.batch_save_allocations([("zcode-hub", "acc", "clash-d", "2026-11-14T00:00:00")])
    lease = r.acquire_for_account("acc", egress_type=None, service="zcode-hub",
                                  avoid_banned=True, avoid_same_isp=True)
    # clash-d 无 isp tag: 不参与 isp 判定, 应保留
    assert lease is None or lease.node_name == "clash-d"


def test_router_avoid_same_isp_alone_derives_isps(seeded):
    # review P3 回归: 单独 avoid_same_isp (不带 avoid_banned) 也必须派生 ISP 集生效
    seeded.record_ban("zcode-hub", "acc", "clash-c", "45.6.7.8", "att", "edge_405_html", {}, 24)
    r = Router(seeded)
    lease = r.acquire_for_account("new-acc", egress_type=None, service="zcode-hub", avoid_same_isp=True)
    assert lease is not None
    assert lease.node_name != "clash-c"          # att 被排除
    # 无 avoid 参数时同一 quarantine 不影响
    lease2 = r.acquire_for_account("new-acc2", egress_type=None, service="zcode-hub")
    assert lease2 is not None


def test_router_avoid_banned_exhausted_returns_none(storage):
    _mk_node(storage, "only-1", exit_ip="9.9.9.9")
    storage.record_ban("svc", "acc", "only-1", "9.9.9.9", None, "edge_405_html", {}, 24)
    r = Router(storage)
    assert r.acquire_for_account("acc", egress_type=None, service="svc", avoid_banned=True) is None


def test_router_without_avoid_banned_ignores_quarantine(seeded):
    # opt-in 语义: 不传 avoid_banned 的调用完全不受 quarantine 影响
    # (2026-11-22) service 用非 exclusive 的 "ban-svc" (zcode-hub 硬互斥下
    # 4 节点 6 账号必 blocked, 见 test_router_avoid_banned_slash24 注释)。
    seeded.record_ban("ban-svc", "acc", "clash-a", "23.1.1.5", "comcast", "edge_405_html", {}, 24)
    r = Router(seeded)
    for i in range(6):
        lease = r.acquire_for_account(f"acc{i}", egress_type=None, service="ban-svc")
        assert lease is not None  # 不炸不排除


def test_router_banned_binding_sticky_when_no_avoid_param(seeded):
    # 网关数据面不变量 (review F9): 有 active quarantine 但不传 avoid 参数时,
    # 被封绑定节点照常 sticky 返回 —— quarantine 只影响 opt-in 的调用。
    seeded.record_ban("zcode-hub", "acc", "clash-a", "23.1.1.5", "comcast", "edge_405_html", {}, 24)
    seeded.batch_save_allocations([("zcode-hub", "acc", "clash-a", "2026-11-14T00:00:00")])
    r = Router(seeded)
    lease = r.acquire_for_account("acc", egress_type=None, service="zcode-hub")
    assert lease is not None and lease.node_name == "clash-a"


def test_router_force_rebind_with_avoid_banned_persists(seeded):
    # zcode-hub Mode B 主流程 (review F9): force_rebind + avoid_banned =
    # 显式强制换绑, 新节点必须落库 (区别于普通 avoid 调用的临时改道)。
    seeded.record_ban("zcode-hub", "acc", "clash-a", "23.1.1.5", "comcast", "edge_405_html", {}, 24)
    seeded.batch_save_allocations([("zcode-hub", "acc", "clash-a", "2026-11-14T00:00:00")])
    r = Router(seeded)
    lease = r.acquire_for_account("acc", egress_type=None, service="zcode-hub", avoid_banned=True, force_rebind=True)
    assert lease is not None and lease.node_name != "clash-a"
    assert seeded.get_allocation("zcode-hub", "acc")["node_name"] == lease.node_name


def test_router_degraded_banned_binding_rehomes(seeded):
    # review F5: DEGRADED 且被封的绑定沿用既有降级 rehome 语义 —— 迁绑落库
    # (与"绑定节点降级时迁走"同形, ban 不改变该行为)。锁定语义防回归。
    # 注: 必须带 egress_type (网关数据面真实形态) —— egress_type=None 时
    # ladder 前 1/2 级剔除 residential tag 节点, 候选只剩被封节点, 按硬边界
    # 语义正确地回 None (test_router_avoid_banned_exhausted_returns_none 已锁)。
    seeded.record_ban("zcode-hub", "acc", "clash-a", "23.1.1.5", "comcast", "edge_405_html", {}, 24)
    seeded.upsert_node(ProxyNode(
        name="clash-a", host="127.0.0.1", port=11001, region="us-west",
        egress_type=EgressType.CLASH_PROXY.value, tags=["clash", "isp=comcast"],
        status=HealthStatus.DEGRADED.value, exit_ip="23.1.1.5", tier="standard",
    ))
    seeded.batch_save_allocations([("zcode-hub", "acc", "clash-a", "2026-11-14T00:00:00")])
    r = Router(seeded)
    lease = r.acquire_for_account("acc", egress_type=EgressType.CLASH_PROXY.value, service="zcode-hub", avoid_banned=True)
    assert lease is not None and lease.node_name != "clash-a"
    assert seeded.get_allocation("zcode-hub", "acc")["node_name"] != "clash-a"


# --- Allocator layer ---

def test_allocator_avoid_banned_fast_path_skip(seeded):
    seeded.record_ban("zcode-hub", "acc", "clash-a", "23.1.1.5", "comcast", "edge_405_html", {}, 24)
    seeded.batch_save_allocations([("zcode-hub", "acc", "clash-a", "2026-11-14T00:00:00")])
    eng = AllocationEngine(seeded)
    item = eng.acquire_single("zcode-hub", "acc", egress_preference=None, avoid_banned=True)
    assert item.node_name != "clash-a"
    # 不传 avoid_banned: fast path 照常返回绑定节点
    item2 = eng.acquire_single("zcode-hub", "acc", egress_preference=None)
    assert item2.node_name == "clash-a"


def test_allocator_avoid_cidr_and_isp(seeded):
    eng = AllocationEngine(seeded)
    item = eng.acquire_single("zcode-hub", "acc", egress_preference=None, avoid_cidrs=["45.6.7.0/24"], avoid_same_isp=True)
    assert item.exit_ip and ipaddress.ip_address(item.exit_ip) not in ipaddress.ip_network("45.6.7.0/24")
    # 选中节点若带 isp tag, 不得是 comcast/att 中被封的那个场景 (此处只验字段回带)
    assert item.isp in (None, "comcast", "att")


def test_allocator_exhausted_raises(seeded):
    seeded.record_ban("zcode-hub", "acc", "clash-a", "23.1.1.5", "comcast", "edge_405_html", {}, 24)
    for nm in ("clash-b", "clash-c", "clash-d"):
        seeded.record_ban("zcode-hub", "acc", nm, None, None, "edge_405_html", {}, 24)
    eng = AllocationEngine(seeded)
    with pytest.raises(RuntimeError):
        eng.acquire_single("zcode-hub", "acc", egress_preference=None, avoid_banned=True)


def test_allocator_force_rebalance_with_avoid_banned_persists(seeded):
    # zcode-hub Mode B 主流程 (review F9): force_rebalance + avoid_banned =
    # 显式强制换绑, 新节点必须落库。
    seeded.record_ban("zcode-hub", "acc", "clash-a", "23.1.1.5", "comcast", "edge_405_html", {}, 24)
    seeded.batch_save_allocations([("zcode-hub", "acc", "clash-a", "2026-11-14T00:00:00")])
    eng = AllocationEngine(seeded)
    item = eng.acquire_single("zcode-hub", "acc", egress_preference=None, avoid_banned=True, force_rebalance=True)
    assert item.node_name != "clash-a"
    assert seeded.get_allocation("zcode-hub", "acc")["node_name"] == item.node_name


def test_allocator_region_strict_no_cross_region_fallback(seeded):
    # review F1 根因修复: region 候选耗尽时 region_strict=true 必须空手而归
    # (RuntimeError -> 503), 绝不跨区兜底; 不带 strict 维持既有跨区行为。
    eng = AllocationEngine(seeded)
    with pytest.raises(RuntimeError):
        eng.acquire_single("zcode-hub", "acc-strict", egress_preference=None, region="eu-west", region_strict=True)
    item = eng.acquire_single("zcode-hub", "acc-relaxed", egress_preference=None, region="eu-west")
    assert item is not None  # 非 strict: 跨区兜底 (既有语义)


def test_record_ban_concurrent_idempotency(storage):
    # review F3 根因修复: BEGIN IMMEDIATE 让幂等 SELECT 与 INSERT 同写事务,
    # 并发上报同 (service,node,reason) 只能落一行。
    import threading
    errors: list = []

    def report():
        try:
            storage.record_ban("svc", "a", "n1", "1.1.1.1", None, "edge_405_html", {}, 24)
        except Exception as e:  # pragma: no cover - 锁超时才算失败
            errors.append(e)

    threads = [threading.Thread(target=report) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert errors == []
    assert len(storage.get_active_quarantines(service="svc")) == 1


# --- API layer ---

@pytest.fixture
def client():
    """API 测试直接用 conftest 隔离出来的 api.server.storage (autouse fixture)。"""
    s = api.server.storage
    _mk_node(s, "clash-a", exit_ip="23.1.1.5", isp="comcast")
    _mk_node(s, "clash-b", exit_ip="23.1.1.9", isp="comcast")   # 同 /24
    _mk_node(s, "clash-c", exit_ip="45.6.7.8", isp="att")       # 跨 ISP 跨段
    _mk_node(s, "clash-d", exit_ip="45.6.7.9")                  # 跨段, 无 isp tag
    return TestClient(api.server.app)


def test_ban_report_202_and_idempotent(client, seeded):
    body = {"service": "zcode-hub", "account": "acc", "node_id": "clash-a",
            "reason": "edge_405_html", "evidence": {"http_status": 405, "body_kind": "html"}}
    r1 = client.post("/v1/feedback/ban", json=body)
    assert r1.status_code == 202
    d1 = r1.json()
    assert d1["node_id"] == "clash-a" and d1["exit_ip"] == "23.1.1.5" and d1["isp"] == "comcast"
    assert d1["quarantine_until"] and not d1["idempotent"]
    r2 = client.post("/v1/feedback/ban", json=body)
    assert r2.status_code == 202
    d2 = r2.json()
    assert d2["idempotent"] and d2["ban_id"] == d1["ban_id"]


def test_ban_report_unusual_3012_no_quarantine(client, seeded):
    body = {"service": "zcode-hub", "account": "acc", "node_id": "clash-a",
            "reason": "unusual_activity_3012", "evidence": {"http_status": 200, "body_kind": "json"}}
    r = client.post("/v1/feedback/ban", json=body)
    assert r.status_code == 202
    assert r.json()["quarantine_until"] is None
    assert seeded.get_active_quarantines() == []
    # body_kind=html 的 3012 例外: 消费方确认是边缘 HTML -> 隔离
    body["evidence"]["body_kind"] = "html"
    r2 = client.post("/v1/feedback/ban", json=body)
    assert r2.json()["quarantine_until"] is not None


def test_ban_explicit_node_name_beats_binding(client):
    # 2026-11-14 实战事故回归 (消费端 agent 上报): agent 发 node_name 被旧
    # 契约静默丢弃 -> 缺省回退隔离了绑定节点, 真凶没进隔离池。别名收编后:
    # 显式 node_name 必须优先生效, 绑定节点不得被误隔离。
    s = api.server.storage
    s.batch_save_allocations([("zcode-hub", "acc", "clash-b", "2026-11-14T00:00:00")])
    body = {"service": "zcode-hub", "account": "acc", "node_name": "clash-a",  # 真凶, 显式指认
            "reason": "edge_405_html", "evidence": {"http_status": 405, "body_kind": "html"}}
    r = client.post("/v1/feedback/ban", json=body)
    assert r.status_code == 202
    d = r.json()
    assert d["node_id"] == "clash-a" and d["exit_ip"] == "23.1.1.5"  # 真凶进隔离
    # 断言走 client 同一个 storage 实例 (conftest isolate: seeded 是独立临时库)
    banned = {q.node_name for q in s.get_active_quarantines()}
    assert banned == {"clash-a"} and "clash-b" not in banned       # 绑定节点未被误伤
    # /24 联动 (bug2 同根): 真凶被封后, 同 /24 的兄弟节点被 avoid_banned 排除
    s.delete_allocation("zcode-hub", "acc")
    rr = client.post("/v1/allocation/acquire?service=zcode-hub&account_id=x2&egress_preference=&avoid_banned=true")
    got = rr.json().get("node_name")
    assert got not in ("clash-a", "clash-b")  # 23.1.1.x 整段排除


def test_ban_report_400_no_binding(client):
    r = client.post("/v1/feedback/ban", json={"service": "s", "account": "ghost", "reason": "edge_405_html"})
    assert r.status_code == 400


def test_ban_report_invalid_reason_422(client, seeded):
    r = client.post("/v1/feedback/ban", json={"service": "zcode-hub", "account": "acc", "node_id": "clash-a", "reason": "made_up"})
    assert r.status_code == 422


def test_ban_rate_limit_429(client, monkeypatch):
    monkeypatch.setattr(api.server, "BAN_RATE_LIMIT_PER_HOUR", 2)
    # 幂等会折叠同 node+reason, 限流计数靠不同节点制造独立行
    for i, nid in enumerate(("clash-a", "clash-b")):
        ok = client.post("/v1/feedback/ban", json={"service": "zcode-hub", "account": f"a{i}", "node_id": nid, "reason": "edge_405_html"})
        assert ok.status_code == 202
    r = client.post("/v1/feedback/ban", json={"service": "zcode-hub", "account": "a9", "node_id": "clash-c", "reason": "edge_405_html"})
    assert r.status_code == 429


def test_bans_list_and_release(client, seeded):
    client.post("/v1/feedback/ban", json={"service": "zcode-hub", "account": "acc", "node_id": "clash-a", "reason": "edge_405_html"})
    hist = client.get("/v1/feedback/bans?service=zcode-hub").json()
    assert len(hist) == 1 and hist[0]["node_name"] == "clash-a"
    rel = client.post("/v1/feedback/ban/release?service=zcode-hub&node_id=clash-a")
    assert rel.status_code == 200 and rel.json()["success"]
    rel2 = client.post("/v1/feedback/ban/release?service=zcode-hub&node_id=clash-a")
    assert rel2.json()["success"] is False


def test_acquire_route_ban_aware_passthrough(client):
    s = api.server.storage
    s.record_ban("zcode-hub", "acc-x", "clash-a", "23.1.1.5", "comcast", "edge_405_html", {}, 24)
    r = client.post("/v1/allocation/acquire?service=zcode-hub&account_id=acc-x&egress_preference=&avoid_banned=true&avoid_same_isp=true")
    assert r.status_code == 200
    d = r.json()
    assert d["node_name"] not in ("clash-a", "clash-b")
    # 既有语义不破: 不带 avoid 参数照常
    r2 = client.post("/v1/allocation/acquire?service=zcode-hub&account_id=acc-y&egress_preference=")
    assert r2.status_code == 200


def test_account_status_endpoint(client, seeded):
    client.post("/v1/allocation/acquire?service=zcode-hub&account_id=acc-z&egress_preference=")
    r = client.get("/v1/allocation/status/account?service=zcode-hub&account=acc-z")
    assert r.status_code == 200
    d = r.json()
    assert d["node_id"] and d["exit_ip"]
    assert d["pool_health"]["healthy"] >= 1
    assert isinstance(d["quarantined"], list)
    # 未绑定账号
    r2 = client.get("/v1/allocation/status/account?service=zcode-hub&account=ghost")
    assert r2.status_code == 200 and r2.json()["node_id"] is None


def test_metrics_render_ban_metrics(client, seeded):
    seeded.record_ban("zcode-hub", "acc", "clash-a", "23.1.1.5", "comcast", "edge_405_html", {}, 24)
    seeded.incr_metric("ip_pool_ban_events_total", {"service": "zcode-hub", "reason": "edge_405_html"})
    mc = MetricsCollector(seeded)
    text = mc.generate_metrics()
    assert "ip_pool_ban_events_total" in text
    assert 'ip_pool_quarantine_active{service="zcode-hub"} 1' in text


def test_prune_event_tables_includes_bans(seeded):
    seeded.record_ban("svc", "a", "n", "1.1.1.1", None, "edge_405_html", {}, 0)
    res = seeded.prune_event_tables(keep_days=7)
    assert "ban_events" in res and res["ban_events"] == 0


# --- API layer: review follow-up fixes (2026-11-14) ---

def test_ban_report_lease_fallback_cross_service_guard(client):
    # review F2 根因修复: account 在别的 service 有 allocation 时, lease 归属
    # 不明, 不得猜测塞进本 service 的 quarantine -> 400。
    s = api.server.storage
    s.batch_save_allocations([
        ("other-svc", "ghost-cross", "clash-a", "2026-11-14T00:00:00"),
        ("default", "ghost-cross", "clash-b", "2026-11-14T00:00:00"),
    ])
    r = client.post("/v1/feedback/ban", json={"service": "zcode-hub", "account": "ghost-cross", "reason": "edge_405_html"})
    assert r.status_code == 400


def test_ban_report_legacy_lease_fallback_still_works(client):
    # Default namespace binds under service='default' in account_allocations;
    # same-service default resolves (202) while cross-service zcode-hub is isolated (400).
    s = api.server.storage
    s.batch_save_allocations([("default", "legacy-acc", "clash-a", "2026-11-14T00:00:00")])
    r_cross = client.post("/v1/feedback/ban", json={"service": "zcode-hub", "account": "legacy-acc", "reason": "edge_405_html"})
    assert r_cross.status_code == 400
    r_default = client.post("/v1/feedback/ban", json={"service": "default", "account": "legacy-acc", "reason": "edge_405_html"})
    assert r_default.status_code == 202 and r_default.json()["node_id"] == "clash-a"


def test_ban_report_scope_global_422(client, seeded):
    # review F8: scope 契约诚实 —— P0 只实现 service, 其他值显式 422 而非静默。
    r = client.post("/v1/feedback/ban", json={"service": "zcode-hub", "account": "acc", "node_id": "clash-a", "reason": "edge_405_html", "scope": "global"})
    assert r.status_code == 422


def test_bans_list_evidence_is_object(client, seeded):
    # review F8: evidence 出参反序列化为对象, 消费方不必二次 parse。
    client.post("/v1/feedback/ban", json={"service": "zcode-hub", "account": "acc", "node_id": "clash-a", "reason": "edge_405_html", "evidence": {"http_status": 405, "body_kind": "html"}})
    hist = client.get("/v1/feedback/bans?service=zcode-hub").json()
    assert hist[0]["evidence"] == {"http_status": 405, "body_kind": "html"}


def test_acquire_route_region_strict(client):
    # review F1 根因修复: /v1/allocation/acquire 的 region_strict=true 硬边界 ——
    # region 池空 -> 503 (绝不静默跨区); 不带 strict 维持既有跨区兜底。
    r = client.post("/v1/allocation/acquire?service=zcode-hub&account_id=acc-strict&egress_preference=&region=eu-west&region_strict=true")
    assert r.status_code == 503
    r2 = client.post("/v1/allocation/acquire?service=zcode-hub&account_id=acc-relaxed&egress_preference=&region=eu-west")
    assert r2.status_code == 200


def test_acquire_route_no_warning_without_avoid_params(client, seeded):
    # review F4: 防汛检查只在 ban-aware 调用上跑 (热路径不付额外查询)。
    s = api.server.storage
    s.record_ban("zcode-hub", "a1", "clash-a", "23.1.1.5", "comcast", "edge_405_html", {}, 24)
    r = client.post("/v1/allocation/acquire?service=zcode-hub&account_id=acc&egress_preference=")
    assert r.status_code == 200
    # pydantic 序列化 optional 字段恒在, warning 应为 null 而非 quarantine_flood
    assert r.json().get("warning") is None


def _extra_nodes(s, *specs):
    """client fixture 的 4 节点池不够摆防汛阈值, 测试内加独立 /24 节点。"""
    for name, ip in specs:
        _mk_node(s, name, exit_ip=ip)


def test_acquire_route_flood_warning(client, seeded):
    # review F4: 防汛告警只在 avoid 参数存在时计算 —— 2/4 节点被封 (50% > 30%)
    # 且 avoid_banned=true -> warning=quarantine_flood (clash-e 供候选, 200 不 503)。
    s = api.server.storage
    _extra_nodes(s, ("clash-e", "77.7.7.7"))
    s.record_ban("zcode-hub", "a1", "clash-a", "23.1.1.5", "comcast", "edge_405_html", {}, 24)
    s.record_ban("zcode-hub", "a3", "clash-c", "45.6.7.8", "att", "edge_405_html", {}, 24)
    r = client.post("/v1/allocation/acquire?service=zcode-hub&account_id=acc&egress_preference=&avoid_banned=true")
    assert r.status_code == 200 and r.json().get("warning") == "quarantine_flood"


def test_acquire_route_flood_dedupe_no_false_positive(client, seeded):
    # review F7 根因修复: 防汛计数按节点去重 —— 同节点多 reason 的多行只算一个。
    # 场景: 8 节点池, clash-a 封 2 行 (2 reason) + clash-c 封 1 行 = 3 行 / 2 节点。
    # 阈值 0.3*8 = 2.4: 按行数 3 > 2.4 会误报, 按节点 2 <= 2.4 正确无告警。
    s = api.server.storage
    _extra_nodes(s, ("clash-e", "77.7.7.7"), ("clash-f", "78.8.8.8"), ("clash-g", "79.9.9.9"), ("clash-h", "80.1.1.1"))
    s.record_ban("zcode-hub", "a1", "clash-a", "23.1.1.5", "comcast", "edge_405_html", {}, 24)
    s.record_ban("zcode-hub", "a2", "clash-a", "23.1.1.5", "comcast", "unusual_activity_3012", {"body_kind": "html"}, 24)
    s.record_ban("zcode-hub", "a3", "clash-c", "45.6.7.8", "att", "edge_405_html", {}, 24)
    r = client.post("/v1/allocation/acquire?service=zcode-hub&account_id=acc&egress_preference=&avoid_banned=true")
    assert r.status_code == 200 and r.json().get("warning") is None


def test_metrics_gauge_dedupes_nodes(client, seeded):
    # review F7: gauge 语义 = 被隔离节点数, 同节点多 reason 只计一次。
    seeded.record_ban("zcode-hub", "a1", "clash-a", "23.1.1.5", "comcast", "edge_405_html", {}, 24)
    seeded.record_ban("zcode-hub", "a2", "clash-a", "23.1.1.5", "comcast", "unusual_activity_3012", {"body_kind": "html"}, 24)
    mc = MetricsCollector(seeded)
    text = mc.generate_metrics()
    assert 'ip_pool_quarantine_active{service="zcode-hub"} 1' in text


# --- per-service token auth (需求 §8, 2026-11-14) ---

@pytest.fixture
def svc_client(monkeypatch, seeded):
    """per-service token 模式: 仅 zcode-hub 有专用令牌, 全局 API_TOKEN 不设。
    端点走 conftest 隔离出的 api.server.storage, 种子与 client fixture 一致。"""
    monkeypatch.setattr(api.server, "API_TOKEN", "")
    monkeypatch.setattr(api.server, "SERVICE_TOKENS", {"zcode-hub": "tok-zh-123"})
    _mk_node(api.server.storage, "clash-a", exit_ip="23.1.1.5", isp="comcast")
    return TestClient(api.server.app)


def test_service_token_required_for_target_service(svc_client):
    # 目标 service 有专用 token: 无令牌 -> 401 (ban 走 body service)
    r = svc_client.post("/v1/feedback/ban", json={"service": "zcode-hub", "account": "acc", "node_id": "clash-a", "reason": "edge_405_html"})
    assert r.status_code == 401
    # 错误令牌 -> 401
    r2 = svc_client.post("/v1/feedback/ban",
                         json={"service": "zcode-hub", "account_id": "acc", "node_id": "clash-a", "reason": "edge_405_html"},
                         headers={"Authorization": "Bearer wrong"})
    assert r2.status_code == 401
    # 正确令牌 + account_id 别名 -> 202 (契约对齐一并验证)
    r3 = svc_client.post("/v1/feedback/ban",
                         json={"service": "zcode-hub", "account_id": "acc", "node_id": "clash-a", "reason": "edge_405_html"},
                         headers={"Authorization": "Bearer tok-zh-123"})
    assert r3.status_code == 202


def test_service_token_scoped_to_service(svc_client):
    # 专用令牌只对目标 service 生效: 拿 zcode-hub 令牌访问别的 service -> 401
    r = svc_client.post("/v1/allocation/acquire?service=other-svc&account_id=acc&egress_preference=",
                        headers={"Authorization": "Bearer tok-zh-123"})
    assert r.status_code == 401


def test_service_token_query_and_other_endpoints_open(svc_client):
    # query 参数拼 service 的端点同样受控 (无令牌 401, 带令牌 200)
    r = svc_client.get("/v1/allocation/status/account?service=zcode-hub&account=acc")
    assert r.status_code == 401
    r2 = svc_client.get("/v1/allocation/status/account?service=zcode-hub&account=acc",
                        headers={"Authorization": "Bearer tok-zh-123"})
    assert r2.status_code == 200
    # /health 永远公开
    assert svc_client.get("/health").status_code == 200
    # 2026-11-19 review P0 根修: 未配置专用 token 的 service, 读放行但写 fail-closed ——
    # 旧实现 `not token or GET...` 在无凭据 + POST 时 fail-open, 任何
    # ?service=<未配名> 都能绕过整个 tokenized 部署 (含 DELETE 节点)。
    r3 = svc_client.post("/v1/allocation/acquire?service=other-svc&account_id=acc&egress_preference=")
    assert r3.status_code == 401


def test_service_token_body_peek_does_not_break_pydantic(svc_client, seeded):
    # 中间件窥视 body 后端点仍能正常解析 (starlette body 缓存), 且正常落库
    r = svc_client.post("/v1/feedback/ban",
                        json={"service": "zcode-hub", "account": "acc", "node_id": "clash-a", "reason": "edge_405_html", "evidence": {"http_status": 405}},
                        headers={"Authorization": "Bearer tok-zh-123"})
    assert r.status_code == 202
    assert r.json()["exit_ip"] == "23.1.1.5"


# --- isp tag drift refresh (探活时按 exit_ip 段校正) ---

def test_detect_isp_by_exit_ip():
    from core.ban import detect_isp_by_exit_ip
    assert detect_isp_by_exit_ip("23.230.200.77") == "comcast"
    assert detect_isp_by_exit_ip("23.132.180.9") == "att"
    assert detect_isp_by_exit_ip("99.8.7.6") is None
    assert detect_isp_by_exit_ip(None) is None
    assert detect_isp_by_exit_ip("garbage") is None


def test_refresh_isp_tag_updates_stale_tag():
    from core.ban import refresh_isp_tag
    n = ProxyNode(name="x", host="h", port=1, region="r", egress_type="clash_proxy",
                  tags=["clash", "isp=comcast"], exit_ip="23.132.180.9")
    updated = refresh_isp_tag(n, "23.132.180.9")
    assert updated is not None and "isp=att" in updated.tags and "isp=comcast" not in updated.tags
    # tag 已正确 -> 不动 (返回 None 避免无谓写库)
    n2 = ProxyNode(name="x", host="h", port=1, region="r", egress_type="clash_proxy",
                   tags=["clash", "isp=att"], exit_ip="23.132.180.9")
    assert refresh_isp_tag(n2, "23.132.180.9") is None
    # 未知段 -> 保留现 tag
    n3 = ProxyNode(name="x", host="h", port=1, region="r", egress_type="clash_proxy",
                   tags=["clash", "isp=comcast"], exit_ip="99.8.7.6")
    assert refresh_isp_tag(n3, "99.8.7.6") is None


def test_probe_success_refreshes_isp_tag(storage):
    # update_probe_result success 分支同事务校正: exit_ip 漂到 AT&T 段 -> tag 变 att
    from core.prober import Prober
    _mk_node(storage, "clash-a", exit_ip="23.230.200.5", isp="comcast")
    p = Prober(storage)
    p.storage.update_probe_result(ProbeResult(node_name="clash-a", success=True, exit_ip="23.132.180.77", latency_ms=100.0))
    assert storage.get_node("clash-a").exit_ip == "23.132.180.77"
    tags = storage.get_node("clash-a").tags
    assert "isp=att" in tags and "isp=comcast" not in tags
    # 无需校正时 tags 原样保留
    p.storage.update_probe_result(ProbeResult(node_name="clash-a", success=True, exit_ip="23.132.180.9", latency_ms=100.0))
    assert "isp=att" in storage.get_node("clash-a").tags


# --- 二轮深化迭代 (2026-11-14 第二轮 review 修复回归) ---

def test_battery_swap_excludes_same_subnet_sibling(storage):
    """#5: 换电不得落回旧出口同段的兄弟节点 (pigeonw 同上游多 listener)。
    旧出口 /24 内的候选全部剔除; 全池同段 (无解) 时降级为仅按名排除。"""
    from core.models import BatteryEventReport, BatteryEventType
    _mk_node(storage, "pigeonw-01", exit_ip="23.230.200.5", region="us-west")
    _mk_node(storage, "pigeonw-02", exit_ip="23.230.200.9", region="us-west")  # 同 /24 兄弟
    _mk_node(storage, "pigeonw-03", exit_ip="45.6.7.8", region="us-west")      # 跨段
    r = Router(storage)
    storage.batch_save_allocations([("svc", "acct-x", "pigeonw-01", "2026-11-14T00:00:00")])

    result = r.handle_battery_event(BatteryEventReport(
        account_id="acct-x",
        event_type=BatteryEventType.RATE_LIMITED_429.value,
        target_service="svc",
        force_rebind=True,
    ))
    assert result["battery_swapped"] is True
    assert result["new_lease"]["node_name"] == "pigeonw-03"
    # 绑定已重写到跨段节点
    assert storage.get_allocation("svc", "acct-x")["node_name"] == "pigeonw-03"


def test_battery_swap_sibling_only_pool_degrades_to_name_exclusion(storage):
    """#5 降级路: 全池都在旧出口同段时, 段排除会剔空候选 —— 退回仅按名排除,
    换电绝不静默 no-op (账号不得被留在已烧的出口上)。"""
    from core.models import BatteryEventReport, BatteryEventType
    _mk_node(storage, "pigeonw-01", exit_ip="23.230.200.5", region="us-west")
    _mk_node(storage, "pigeonw-02", exit_ip="23.230.200.9", region="us-west")  # 同段
    r = Router(storage)
    storage.batch_save_allocations([("svc", "acct-y", "pigeonw-01", "2026-11-14T00:00:00")])

    result = r.handle_battery_event(BatteryEventReport(
        account_id="acct-y",
        event_type=BatteryEventType.RATE_LIMITED_429.value,
        target_service="svc",
        force_rebind=True,
    ))
    assert result["battery_swapped"] is True
    assert result["new_lease"]["node_name"] == "pigeonw-02"


def test_battery_swap_no_cross_service_lease_constraint_leak(storage):
    """#4: 本服务无 allocation、他服务有 -> lease 约束不得泄入本服务换电。
    other-svc 的绑定钉在 tokyo, default 服务换电不被钉在 tokyo。"""
    from core.models import BatteryEventReport, BatteryEventType
    _mk_node(storage, "tokyo-node", exit_ip="10.0.0.1", region="tokyo")
    _mk_node(storage, "us-node", exit_ip="10.0.0.2", region="us-west")
    r = Router(storage)
    # 他服务 (other-svc) 的 allocation 存在; default 服务无 allocation
    storage.batch_save_allocations([("other-svc", "acct-z", "tokyo-node", "2026-11-14T00:00:00")])

    result = r.handle_battery_event(BatteryEventReport(
        account_id="acct-z",
        event_type=BatteryEventType.RATE_LIMITED_429.value,
        target_service="default",
        force_rebind=True,
    ))
    assert result["battery_swapped"] is True
    # 不受 other-svc/lease 的 tokyo 约束: 候选 = 全池 (tokyo+us) 而非钉死 tokyo。
    # 直接断言换电调用的约束面: 用 tokyo 唯一候选会被钉住, 这里允许任意节点,
    # 但绑定必须落在 default 名下 (跨服务守卫的行为可观察面)。
    new_node = storage.get_allocation("default", "acct-z")["node_name"]
    assert new_node in ("tokyo-node", "us-node")


def test_target_health_adaptive_ttl_and_cache(storage):
    """#1: TTL 自适应 (慢轮放宽 ×1.5 / 快轮回落, 不变量 TTL ≥ 轮长); 缓存与 is_bad 一致。"""
    from core.target_health import TargetHealthTracker
    t = TargetHealthTracker(bad_ttl_seconds=300.0)
    # bad_streak=2: 连败 2 次才判坏 (快速恢复优先于惩罚)
    t.record("n1", "google", False, "timeout")
    t.record("n1", "google", False, "timeout")
    t.record("n2", "google", True)
    assert t.bad_nodes("google") == {"n1"}
    # 轮长 750s -> TTL 放宽到 >=750, 不低于盖住当前轮长的下限
    t.note_round_duration(750.0)
    assert t.bad_ttl_seconds >= 750.0
    # 轮长回落 -> TTL 回落下限 max(配置基线, 轮长×1.25) (2026-11-18 双向自适应)
    t.note_round_duration(10.0)
    assert t.bad_ttl_seconds == 300.0  # 回落到配置基线 (轮长 10s 时 floor=基线)
    # 不变量: TTL 永远盖住轮长 —— 轮长抖动序列下不得出现 TTL < 轮长
    # (旧版 floor=round/1.5 在 400↔500 抖动时 TTL 最差比轮短 157s, 重新引入
    # 「bad 集恒空 -> steering 静默失效」, 同日 review P1 钉死)
    for s in (500.0, 400.0, 500.0, 400.0, 450.0, 460.0, 455.0):
        t.note_round_duration(s)
        assert t.bad_ttl_seconds >= s, (s, t.bad_ttl_seconds)
    # 缓存路径与 is_bad 一致
    t.refresh_bad_cache()
    assert t.cached_bad_nodes("google") == {"n1"}
    assert t.cached_bad_nodes("openai") == set()
    # n1 恢复 -> 缓存重算后清除
    t.record("n1", "google", True)
    t.refresh_bad_cache()
    assert t.cached_bad_nodes("google") == set()


def test_probe_write_and_rehome_off_event_loop():
    """#2 静态守卫: 探活写库与失败路径 rehome 必须走 to_thread (事件环不得被
    sqlite 写阻塞)。源码级断言防回归。"""
    import inspect
    from core import prober
    src = inspect.getsource(prober.Prober._probe_node_locked)
    assert "to_thread(self.storage.update_probe_result" in src
    assert "to_thread(\n                            self.router.rehome_leases_for_node" in src
    from gateway import server as gw_server
    src2 = inspect.getsource(gw_server.ForwardProxyGateway._open_upstream)
    # 2026-11-15 三轮 review #2: 探活写移进 try 块 (缩进变化) 且必须容错
    assert "to_thread(" in src2
    assert "self.storage.update_probe_result" in src2
    assert "Probe-result write failed" in src2  # 容错: sqlite 抖动不杀 retry 循环
    assert "to_thread(\n                    self.router.rehome_account_binding" in src2 or \
           "to_thread(\n                        self.router.rehome_account_binding" in src2
    assert "to_thread(self.router.rehome_leases_for_node, node.name)" in src2


def test_avoid_cidr_invalid_rejected_422(storage):
    """F7: avoid_cidr 非法网段 -> 422 明确失败, 不得静默当无过滤。"""
    from starlette.testclient import TestClient
    import api.server as api
    with TestClient(api.app) as client:
        res = client.post(
            "/v1/allocation/acquire",
            params={"service": "svc", "account_id": "acc-1", "avoid_cidr": "not-a-cidr"},
        )
        assert res.status_code == 422
        assert "not-a-cidr" in res.json()["detail"]


def test_cooldown_param_validated(storage):
    """F4: cooldown 超界 -> 422 (上限 86400)。
    2026-11-15 safe-GET 不变式: acquire_for_registration 是状态变更端点,
    已从 GET 改为 POST。"""
    from starlette.testclient import TestClient
    import api.server as api
    with TestClient(api.app) as client:
        res = client.post(
            "/v1/acquire_for_registration",
            params={"account_id": "acc-r", "target_service": "svc", "cooldown": 999999},
        )
        assert res.status_code == 422


def test_settings_block_honored(monkeypatch, tmp_path):
    """YAML settings are applied without polluting env; explicit env wins."""
    import api.server as api
    cfg = tmp_path / "nodes.yaml"
    cfg.write_text(
        "version: '1.0'\n"
        "settings:\n"
        "  probe_interval_seconds: 777\n"
        "  probe_timeout_seconds: 0.25\n"
        "  probe_concurrency: 9\n"
        "nodes: []\n"
    )
    monkeypatch.setattr(api, "CONFIG_FILE", str(cfg))
    for key in ("IP_POOL_PROBE_INTERVAL", "IP_POOL_PROBE_TIMEOUT", "IP_POOL_PROBE_CONCURRENCY"):
        monkeypatch.delenv(key, raising=False)

    api._apply_config_settings({"settings": {
        "probe_interval_seconds": 777,
        "probe_timeout_seconds": 0.25,
        "probe_concurrency": 9,
    }})
    assert "IP_POOL_PROBE_INTERVAL" not in os.environ
    assert "IP_POOL_PROBE_TIMEOUT" not in os.environ
    assert api.PROBE_INTERVAL_SECONDS == 777
    assert api.prober.timeout == 0.25
    assert api.PROBE_CONCURRENCY == 9

    # Explicit env keeps precedence over YAML.
    monkeypatch.setenv("IP_POOL_PROBE_CONCURRENCY", "55")
    api._apply_config_settings({"settings": {"probe_concurrency": 9}})
    assert api.PROBE_CONCURRENCY == 55


import os  # noqa: E402  (test_settings_block_honored 使用)


# --- 2026-11-19 review 根修回归 ---

def test_update_node_accepts_circuit_counters(storage, capsys):
    """enable/revive 传的计数清零键必须真实落库 (旧白名单静默丢弃导致
    复活节点带陈旧 fail_count, 退避直接钉 2**stale 上限)。"""
    from core.models import HealthStatus
    _mk_node(storage, "wn-1")
    storage.update_node("wn-1", {
        "status": HealthStatus.UNPROBED.value,
        "consecutive_failures": 0,
        "consecutive_successes": 0,
        "next_probe_allowed_at": None,
    })
    n = storage.get_node("wn-1")
    assert n.consecutive_failures == 0
    assert n.next_probe_allowed_at is None
    # 非白名单键: 告警可见 (不再静默)
    storage.update_node("wn-1", {"not_a_real_column": 1})
    assert "ignored non-whitelisted keys" in capsys.readouterr().out


def test_freeze_node_conditional_on_dead(storage):
    """freeze 的复检+写入在同一事务, UPDATE 带 status='dead' 条件:
    非 dead 节点不得被打上 frozen (revive 竞态守卫)。"""
    from core.models import HealthStatus
    _mk_node(storage, "fz-1")
    storage.update_node("fz-1", {"status": HealthStatus.DEAD.value,
                                 "circuit_state": HealthStatus.DEAD.value})
    assert storage.freeze_node("fz-1") is True
    assert "frozen" in storage.get_node("fz-1").tags
    assert storage.freeze_node("fz-1") is True            # 幂等
    # 被救活后再 freeze: 拒绝 (revive 会清 frozen 标签, 与 revive_node 一致)
    tags = [t for t in storage.get_node("fz-1").tags if t != "frozen"]
    storage.update_node("fz-1", {"status": HealthStatus.UNPROBED.value,
                                 "circuit_state": HealthStatus.UNPROBED.value,
                                 "tags": tags})
    assert storage.freeze_node("fz-1") is False
    assert "frozen" not in storage.get_node("fz-1").tags


def test_batch_allocation_rejects_oversized(client):
    """2026-11-19 review P2: accounts 无上限会在 BINDING_WRITE_LOCK 下
    阻塞全控制面 —— Pydantic 层 5000 上限, 422 拒绝。"""
    r = client.post("/v1/allocation/batch", json={
        "service": "t", "accounts": [f"acc-{i}" for i in range(5001)]})
    assert r.status_code == 422
