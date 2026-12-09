"""
core/models.py - Domain models for IP Pool System
"""

from enum import Enum
from typing import List, Optional, Dict, Union
from pydantic import BaseModel, ConfigDict, Field, AliasChoices, field_validator


class EgressType(str, Enum):
    WARP_IPV6 = "warp_ipv6"
    NATIVE_IPV4 = "native_ipv4"
    NATIVE_IPV6 = "native_ipv6"
    CLASH_PROXY = "clash_proxy"


class RelayMode(str, Enum):
    DIRECT_ONLY = "direct_only"          # 仅允许直连
    RELAY_PREFERRED = "relay_pref"       # 优先中继（适合跨境恶劣节点）
    RELAY_FALLBACK = "relay_fallback"    # 直连优先，超时/失败自动跳板中继 (默认)


class HealthStatus(str, Enum):
    HEALTHY = "healthy"      # Closed circuit: fully operational
    DEGRADED = "degraded"    # Unstable: high latency or single failure
    DEAD = "dead"            # Open circuit: isolated / failing
    HALF_OPEN = "half_open"  # Trial probe circuit: cooldown elapsed
    UNPROBED = "unprobed"
    DISABLED = "disabled"    # Admin-disabled: never probed, never auto-recovers;
                             # excluded from allocation. Only /v1/nodes/{name}/enable
                             # (or a pool refresh rebuilding the node) lifts it.


class Tier(str, Enum):
    PREMIUM = "premium"
    STANDARD = "standard"


class TierPolicy(str, Enum):
    STANDARD_FIRST = "standard_first"    # 默认：保护优质自建资源，优先使用普通池
    PREMIUM_FIRST = "premium_first"      # 核心/敏感业务：优先优质池，不可用时降级普通池
    PREMIUM_ONLY = "premium_only"        # 严禁降级，只使用优质池
    STANDARD_ONLY = "standard_only"      # 严禁占用优质池，只使用普通池


class ProxyNode(BaseModel):
    name: str
    host: str
    port: int
    protocol: str = "socks5h"
    region: str
    egress_type: str
    tags: List[str] = Field(default_factory=list)
    weight: int = 100
    exit_ip: Optional[str] = None
    latency_ms: Optional[float] = None
    # 平滑延迟 (2026-12-10 §110): 探活成功时按 α=0.3 更新, 半衰期约 2-3 轮。
    # 导出评分优先用它 —— 单次探测在 min_score 档位崖上抖动 200ms 就能翻转 83/67,
    # 实测现役 30 成员中 6 个是"一次幸运采样"入列 (末次 362ms / 中位 1198ms)。
    # 仅导出侧消费; allocator/gateway/quality_score 仍用未平滑的 latency_ms。
    latency_ewma: Optional[float] = None
    status: str = HealthStatus.UNPROBED.value
    fail_count: int = 0
    last_probed_at: Optional[str] = None
    circuit_state: str = HealthStatus.UNPROBED.value
    consecutive_failures: int = 0
    consecutive_successes: int = 0
    next_probe_allowed_at: Optional[str] = None
    # 最近一次探活失败摘要 (2026-11-19 P1-5): 断路器冷却内节点在 GET /v1/nodes
    # 只能看到 "dead + 退避锚点", 看不到为什么 —— 运维排障要再查 probe_history。
    # 冗余一份最新 error 到节点行, 排障一眼可见 (skip 语义可见化的存储侧)。
    last_probe_error: Optional[str] = None
    relay_mode: str = RelayMode.RELAY_FALLBACK.value
    relay_hop_node: Optional[str] = None
    tier: str = Tier.STANDARD.value
    configured_tier: Optional[str] = None
    quality_score: int = 50
    # Fault-domain identifiers: a host failure must isolate every listener on the
    # same box in one sweep instead of 25 independent circuit trips. When
    # `fault_domain` is empty the storage layer derives it from `host`.
    fault_domain: str = ""
    provider_region: str = ""
    # Node-level probe target override (2026-11-18 mesh 宿主机收编): 节点自己的
    # 探活 URL。CN 家宽/CN 机房 native 出口下 GFW 会拦 Cloudflare 段
    # (api.ipify.org / cdn-cgi/trace)，用可直达目标覆盖，如 https://ipinfo.io/ip
    # (纯 IP 文本)；空 = 按默认阶梯 (native_ipv4 -> ipify, 其余 -> CF trace)。
    # yaml/DTO 为权威源, 移除字段即回默认阶梯 (upsert 无条件写入)。
    probe_url: str = ""
    # Node-side last liveness heartbeat (e.g. EasyTier peer timestamp).
    self_reported_at: Optional[str] = None
    # 连续 DEAD 锚点 (janitor 2026-11-15): DEAD 落锤时写, 离开 DEAD 清空。
    # 连续 24h -> 冻结 (frozen tag, 探活降频), 连续 7d -> 驱逐。
    dead_since: Optional[str] = None

    @field_validator("probe_url")
    @classmethod
    def validate_probe_url(cls, v: str) -> str:
        v = (v or "").strip()
        if v and not v.lower().startswith(("http://", "https://")):
            raise ValueError(f"probe_url must be empty or start with http(s)://, got: {v!r}")
        return v

    @property
    def proxy_url(self) -> str:
        return f"{self.protocol}://{self.host}:{self.port}"

    @property
    def effective_fault_domain(self) -> str:
        """Failure-domain key: explicit fault_domain wins, else the connection host."""
        return self.fault_domain.strip() or self.host


class CircuitEvent(BaseModel):
    id: Optional[int] = None
    node_name: str
    from_state: str
    to_state: str
    reason: str
    created_at: str


class ProbeResult(BaseModel):
    node_name: str
    success: bool
    exit_ip: Optional[str] = None
    latency_ms: float = 0.0
    error: Optional[str] = None
    # 出口国家码 (CF trace loc= 字段, ISO 两字母大写), 仅 clash 代理路径有;
    # gen 区域漂移纠偏 (region_from_country) 依赖它, native v4 路径为 None。
    country_code: Optional[str] = None


class LeaseInfo(BaseModel):
    account_id: str
    node_name: str
    proxy_url: str
    exit_ip: Optional[str] = None
    region: str
    egress_type: str
    assigned_at: str
    tier: Optional[str] = None
    rebind_count: int = 0
    last_rebind_reason: str = ""
    binding_epoch: int = 0
    # 目标级兜底旗标 (2026-11-14): 绑定节点被目标类健康集软排除, 本 lease 是
    # 改道候选节点的临时结果 —— 绑定未动, 网关据此计量 steer 事件。
    steered: bool = False
    # 拨号字段直传 (数据流优化 2026-11-14): router 在 acquire 时手里就有完整
    # node, 顺手携带连接四元组 —— 网关不必再 get_node 一次 (legacy 镜像 lease
    # 路径无这些字段, 为 None 时网关回退查库, 行为不变)。
    host: Optional[str] = None
    port: Optional[int] = None
    relay_mode: Optional[str] = None
    relay_hop_node: Optional[str] = None

    @property
    def name(self) -> str:
        """ProxyNode 风格别名: 网关在 lease 携带拨号字段时直接鸭子类型当节点用。"""
        return self.node_name


def lease_from_node(node, account_id: str, assigned_at: str, steered: bool = False) -> LeaseInfo:
    """从节点对象构造 LeaseInfo 的唯一工厂 (2026-11-28 review P2: 原 router×3 +
    api×1 四处逐字重复的字段列表收敛到一处 —— LeaseInfo 新增拨号类字段时只需
    改这里, 四条路径自动携带)。node 需有 name/proxy_url/exit_ip/region/
    egress_type/tier/host/port/relay_mode/relay_hop_node 属性 (ProxyNode 与
    lease 均满足)。"""
    return LeaseInfo(
        account_id=account_id,
        node_name=node.name,
        proxy_url=node.proxy_url,
        exit_ip=node.exit_ip,
        region=node.region,
        egress_type=node.egress_type,
        assigned_at=assigned_at,
        tier=node.tier,
        host=node.host,
        port=node.port,
        relay_mode=node.relay_mode,
        relay_hop_node=node.relay_hop_node,
        steered=steered,
    )


class BindingEpochInfo(BaseModel):
    service: str
    epoch: int
    changed_at: Optional[str] = None
    last_change_reason: Optional[str] = None


class BindingChangeRecord(BaseModel):
    id: Optional[int] = None
    service: str
    epoch: int
    account_id: str
    from_node: Optional[str] = None
    # 2026-11-15 review P1: 删除类变更 to_node=NULL ("绑定已消失"),
    # 下游 reconcile 据此把这批账户摘除而非改绑。
    to_node: Optional[str] = None
    reason: str
    created_at: str


class PoolStats(BaseModel):
    total_nodes: int
    healthy_nodes: int
    degraded_nodes: int
    dead_nodes: int
    unprobed_nodes: int
    warp_ipv6_count: int
    native_ipv4_count: int
    native_ipv6_count: int
    clash_proxy_count: int = 0
    region_distribution: dict
    tier_distribution: Dict[str, int] = Field(default_factory=dict)
    average_quality_score: float = 50.0


class RegistrationLease(BaseModel):
    account_id: str
    target_service: str
    node_name: str
    proxy_url: str
    exit_ip: Optional[str] = None
    region: str
    egress_type: str
    cooldown_seconds: int = 1800
    leased_at: str
    cooled_until: str
    relay_mode: str = RelayMode.RELAY_FALLBACK.value
    relay_hop: Optional[str] = None
    tier: Optional[str] = None


class IpCooldownRecord(BaseModel):
    id: Optional[int] = None
    exit_ip: str
    target_service: str
    node_name: str
    cooled_until: str
    created_at: str


class BanReason(str, Enum):
    EDGE_405_HTML = "edge_405_html"                      # 边缘 HTML 页 = IP 级封禁权威信号
    UNUSUAL_ACTIVITY_3012 = "unusual_activity_3012"      # 应用层 JSON，默认只记录不隔离
    RATE_LIMITED_429_BURST = "rate_limited_429_burst"


class BanReportRequest(BaseModel):
    """封禁上报（需求 2026-11-14, zcode-hub 消费方）。

    body_kind=html 的边缘页是判 IP 封的权威信号；应用层 JSON 3012 在 zcode
    语境多为「请求形状不对」，API 层对它强制 quarantine_hours=0（只记录）。

    account 字段接受 account_id 别名（契约对齐 2026-11-14: acquire 端用
    account_id、ban body 历史上用 account，两拼写均收，内部统一为 account）。
    node_id 同理收 node_name 别名（2026-11-14 实战事故: 消费端 agent 发
    node_name 被 pydantic 静默丢弃 -> 缺省回退隔离了绑定节点而非真凶 ——
    显式指认节点是 ban 语义的核心，未知字段绝不能再静默吞）。
    """
    model_config = ConfigDict(populate_by_name=True)
    service: str = Field(..., min_length=1)
    account: str = Field(..., min_length=1, validation_alias=AliasChoices("account", "account_id"))
    node_id: Optional[str] = Field(None, validation_alias=AliasChoices("node_id", "node_name"))  # 缺省 = 该账号当前绑定节点
    reason: str = Field(..., min_length=1)
    evidence: Dict[str, object] = Field(default_factory=dict)
    quarantine_hours: int = Field(24, ge=0, le=24 * 30)
    scope: str = "service"                               # P0 仅 service 维度生效

    @field_validator("reason")
    @classmethod
    def validate_reason(cls, v: str) -> str:
        v_clean = v.strip().lower()
        if v_clean not in (r.value for r in BanReason):
            raise ValueError(f"Invalid ban reason: '{v}'. Must be one of {[r.value for r in BanReason]}")
        return v_clean


class BanReportResponse(BaseModel):
    ban_id: str
    node_id: str
    exit_ip: Optional[str] = None
    isp: Optional[str] = None
    quarantine_until: Optional[str] = None
    idempotent: bool = False


class BanRecord(BaseModel):
    id: Optional[int] = None
    ban_id: str
    service: str
    account: str
    node_name: str
    exit_ip: Optional[str] = None
    isp: Optional[str] = None
    reason: str
    # 出参为反序列化后的对象 (落库为 json 字符串); 历史坏行兜底原样字符串
    evidence: Union[Dict[str, object], str] = Field(default_factory=dict)
    quarantined_until: Optional[str] = None
    released_at: Optional[str] = None
    created_at: str


class BatteryEventType(str, Enum):
    RATE_LIMITED_429 = "rate_limited_429"
    BANNED_401 = "banned_401"
    TURNSTILE_FAILED = "turnstile_failed"
    TIMEOUT = "timeout"
    SUCCESS = "success"


class BatteryEventReport(BaseModel):
    account_id: str
    node_name: Optional[str] = None
    event_type: str
    target_service: Optional[str] = None
    force_rebind: bool = True


class AllocationStrategy(str, Enum):
    BALANCED_ROUND_ROBIN = "balanced_round_robin"
    CONSISTENT_HASH = "consistent_hash"


class AccountAllocationItem(BaseModel):
    account_id: str
    node_name: str
    proxy_url: str
    gateway_proxy_url: str
    exit_ip: Optional[str] = None
    region: str
    egress_type: str
    service: str
    allocated_at: str
    tier: Optional[str] = None
    # ban-aware allocation 扩展 (2026-11-14)：isp 来自节点 tags 的 isp=<name> 约定
    # （无 tags 时为 None）；warning 仅在 quarantine_flood 等降级场景非空。
    isp: Optional[str] = None
    warning: Optional[str] = None


class BatchAllocationRequest(BaseModel):
    service: str = "default"
    # 2026-11-19 review P2: 无上限 accounts 会在 BINDING_WRITE_LOCK 下阻塞全控制面
    accounts: List[str] = Field(..., max_length=5000)
    strategy: str = AllocationStrategy.BALANCED_ROUND_ROBIN.value
    egress_preference: Optional[str] = EgressType.WARP_IPV6.value
    region: Optional[str] = None
    tier: Optional[str] = None
    tier_policy: Optional[str] = None
    max_accounts_per_ip: int = 50
    force_rebalance: bool = False


class BatchAllocationResponse(BaseModel):
    service: str
    total_accounts: int
    allocated_nodes_count: int
    min_accounts_per_node: int
    max_accounts_per_node: int
    avg_accounts_per_node: float
    allocations: Dict[str, AccountAllocationItem]


class NodeAllocationStat(BaseModel):
    node_name: str
    region: str
    egress_type: str
    exit_ip: Optional[str] = None
    account_count: int


class AllocationOverviewResponse(BaseModel):
    total_allocations: int
    service_distribution: Dict[str, int]
    node_stats: List[NodeAllocationStat]


class NodeCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    host: str = Field(..., min_length=1)
    port: int = Field(..., ge=1, le=65535, description="Port number must be between 1 and 65535")
    protocol: str = Field("socks5h", description="Proxy protocol (socks5h, socks5, http, https)")
    region: str = Field(..., min_length=1)
    egress_type: str = Field(..., min_length=1)
    tags: List[str] = Field(default_factory=list)
    weight: int = Field(100, ge=1, le=1000)
    tier: Optional[str] = None
    configured_tier: Optional[str] = None
    relay_mode: str = RelayMode.RELAY_FALLBACK.value
    relay_hop_node: Optional[str] = None
    fault_domain: str = ""
    provider_region: str = ""
    probe_url: str = ""

    @field_validator("tier", "configured_tier")
    @classmethod
    def validate_tier(cls, v: Optional[str]) -> Optional[str]:
        if v is not None:
            v_clean = v.strip().lower()
            if v_clean not in (Tier.PREMIUM.value, Tier.STANDARD.value):
                raise ValueError(f"Invalid tier: '{v}'. Must be '{Tier.PREMIUM.value}' or '{Tier.STANDARD.value}'")
            return v_clean
        return None

    @field_validator("protocol")
    @classmethod
    def validate_protocol(cls, v: str) -> str:
        v_clean = v.strip().lower()
        if v_clean not in ("socks5h", "socks5", "http", "https"):
            raise ValueError(f"Unsupported protocol: '{v}'. Must be socks5h, socks5, http, or https")
        return v_clean


class NodeUpdateRequest(BaseModel):
    host: Optional[str] = None
    port: Optional[int] = Field(None, ge=1, le=65535)
    protocol: Optional[str] = None
    region: Optional[str] = None
    egress_type: Optional[str] = None
    tags: Optional[List[str]] = None
    weight: Optional[int] = Field(None, ge=1, le=1000)
    status: Optional[str] = None
    tier: Optional[str] = None
    configured_tier: Optional[str] = None
    relay_mode: Optional[str] = None
    relay_hop_node: Optional[str] = None
    fault_domain: Optional[str] = None
    provider_region: Optional[str] = None
    self_reported_at: Optional[str] = None

    @field_validator("tier", "configured_tier")
    @classmethod
    def validate_tier(cls, v: Optional[str]) -> Optional[str]:
        if v is not None:
            v_clean = v.strip().lower()
            if v_clean not in (Tier.PREMIUM.value, Tier.STANDARD.value):
                raise ValueError(f"Invalid tier: '{v}'. Must be '{Tier.PREMIUM.value}' or '{Tier.STANDARD.value}'")
            return v_clean
        return None

    @field_validator("status")
    @classmethod
    def validate_status(cls, v: Optional[str]) -> Optional[str]:
        if v is not None:
            v_clean = v.strip().lower()
            valid_statuses = {s.value for s in HealthStatus}
            if v_clean not in valid_statuses:
                raise ValueError(f"Invalid status: '{v}'. Must be one of {valid_statuses}")
            return v_clean
        return None

    @field_validator("protocol")
    @classmethod
    def validate_protocol(cls, v: Optional[str]) -> Optional[str]:
        if v is not None:
            v_clean = v.strip().lower()
            if v_clean not in ("socks5h", "socks5", "http", "https"):
                raise ValueError(f"Unsupported protocol: '{v}'. Must be socks5h, socks5, http, or https")
            return v_clean
        return None


def fmt_exc(exc: BaseException) -> str:
    """Format an exception cleanly without losing type name when str(exc) is empty (e.g. asyncio.TimeoutError)."""
    msg = str(exc).strip()
    return msg if msg else type(exc).__name__
