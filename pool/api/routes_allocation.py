"""
api/routes_allocation.py - Lease acquisition, registration anti-sybil, ban feedback & allocation routes.

No `api.server` import: `build_allocation_router(state)` reads `storage`,
`router`, `allocator`, `BAN_RATE_LIMIT_PER_HOUR`, and `QUARANTINE_FLOOD_RATIO`
dynamically from `state` per request.
"""

from datetime import datetime, timedelta
from typing import Any, List, Optional

from fastapi import APIRouter, HTTPException, Query

from core.ban import node_isp
from core.locks import BINDING_WRITE_LOCK
from core.models import (
    AccountAllocationItem,
    AllocationOverviewResponse,
    BanReason,
    BanRecord,
    BanReportRequest,
    BanReportResponse,
    BatchAllocationRequest,
    BatchAllocationResponse,
    LeaseInfo,
    ProxyNode,
    RegistrationLease,
    lease_from_node,
)
from core.router import CapacityExhaustedError
from core.storage import Storage


def _lease_from_allocation(
    account_id: str,
    alloc: dict,
    st: Optional[Storage] = None,
) -> Optional[LeaseInfo]:
    if st is None:
        raise ValueError("storage instance is required")
    node = st.get_node(alloc["node_name"])
    if not node:
        return None
    return lease_from_node(node, account_id, alloc["allocated_at"])


def _resolve_ban_node(state: Any, report: BanReportRequest) -> ProxyNode:
    """node_id 缺省时按 service+account 找当前绑定节点 (account_allocations)。"""
    storage = state.storage
    if report.node_id:
        node = storage.get_node(report.node_id)
        if not node:
            raise HTTPException(status_code=400, detail=f"Unknown node_id: {report.node_id}")
        return node
    alloc = storage.get_allocation(report.service, report.account)
    if alloc and alloc.get("node_name"):
        node = storage.get_node(alloc["node_name"])
        if node:
            return node
    raise HTTPException(status_code=400, detail="No node_id given and no binding found for service+account")


def build_allocation_router(state: Any) -> APIRouter:
    router = APIRouter()

    @router.get("/v1/acquire", response_model=LeaseInfo)
    def get_bound_lease(
        account_id: str = Query(..., description="Unique account ID / email"),
        service: Optional[str] = Query(None, description="Service namespace (defaults to 'default')")
    ):
        """
        Reads the account's current binding without creating one.

        Acquiring is a state change and lives on POST; a GET must stay safe so that
        prefetches, retries and link previews cannot silently bind accounts or consume
        capacity.
        """
        storage = state.storage
        svc = service or "default"
        alloc = storage.find_allocation_by_account(account_id, service=svc)
        lease = _lease_from_allocation(account_id, alloc, st=storage) if alloc else None
        if not lease:
            raise HTTPException(status_code=404, detail=f"No binding for account '{account_id}' in service '{svc}'")
        return lease

    @router.post("/v1/acquire", response_model=LeaseInfo)
    def acquire_node(
        account_id: str = Query(..., description="Unique account ID / email"),
        egress_type: Optional[str] = Query(None, description="Optional egress type constraint (warp_ipv6, native_ipv4, native_ipv6)"),
        region: Optional[str] = Query(None, description="Optional target region (tokyo, netherlands, singapore, india)"),
        tier: Optional[str] = Query(None, description="Optional quality tier constraint (premium or standard)"),
        tier_policy: Optional[str] = Query(None, description="Optional tier routing policy (standard_first, premium_first, premium_only, standard_only)"),
        force_rebind: bool = Query(False, description="Force re-allocating a new node"),
        # 2026-11-19 review P2: /v1/allocation/acquire 用 force_rebalance, 两个名字
        # 语义相同; 拼错的名字此前被 FastAPI 静默忽略 → 强制换绑 no-op 且 200。
        force_rebalance: bool = Query(False, description="Alias of force_rebind (accepted on both endpoints to kill the param drift)"),
        service: Optional[str] = Query(None, description="Service namespace (defaults to 'default')"),
        region_strict: bool = Query(False, description="Treat region as a hard constraint: never relax it to another region (empty candidate set instead)"),
        bind_persist: bool = Query(False, description="Persist the selected node even when the stored binding only failed this call's constraint filter (reason=constraint_rebind)")
    ):
        """
        Acquires (or returns) the account's sticky binding.

        `egress_type`/`region`/`tier` are optional constraints for this call: when the account
        already has a healthy binding that does not match them, the constrained node is
        returned without overwriting the stored binding. Use `force_rebind=true` to
        deliberately re-point the account.

        `region_strict=true` stops the ladder from relaxing `region`: with no candidate in
        the requested region the call returns 503 instead of a cross-region fallback.

        `bind_persist=true` persists the constrained selection (reason `constraint_rebind`)
        and stores the call's constraint set with the binding, so auto_rehome keeps the
        account inside its promised region.
        """
        lease = state.router.acquire_for_account(
            account_id=account_id,
            egress_type=egress_type,
            region=region,
            tier=tier,
            tier_policy=tier_policy,
            force_rebind=force_rebind or force_rebalance,
            service=service,
            region_strict=region_strict,
            bind_persist=bind_persist
        )
        if not lease:
            raise HTTPException(status_code=503, detail="No available proxy node matching criteria")
        return lease

    # --- Registration Anti-Sybil Endpoints ---

    @router.post("/v1/acquire_for_registration", response_model=RegistrationLease)
    def acquire_for_registration(
        account_id: str = Query(..., description="Unique registration account ID / email"),
        target_service: str = Query(..., description="Target service identifier (e.g., grok_reg, openai_signup)"),
        cooldown: int = Query(1800, ge=0, le=86400, description="IP cooldown seconds after registration (0-86400)"),
        region: Optional[str] = Query(None, description="Optional target region preference"),
        egress_type: Optional[str] = Query(None, description="Optional preferred egress type (clash_proxy, native_ipv4, warp_ipv6)"),
        tier: Optional[str] = Query("premium", description="Optional quality tier preference (defaults to premium for registration protection)"),
        region_strict: bool = Query(False, description="Hard region boundary: return 503 instead of cross-region fallback when target region has no clean exits"),
    ):
        """
        Dedicated anti-sybil egress lease assignment for batch registration bots.
        Ensures exit IP has not been used for target_service within the cooldown period.

        2026-11-15 review api#7: GET → POST —— 本端点消耗 IP cooldown 并持久化
        lease, 是状态变更; GET 会带 cookie 的链接预取/预加载静默烧 cooldown
        (与 GET /v1/acquire 的 safe-GET 不变式同一条)。
        """
        lease = state.router.acquire_for_registration(
            account_id=account_id,
            target_service=target_service,
            region=region,
            egress_type=egress_type,
            tier=tier,
            cooldown_seconds=cooldown,
            region_strict=region_strict,
        )
        if not lease:
            raise HTTPException(status_code=503, detail="No clean proxy node available for registration (all candidates cooled)")
        return lease

    # --- Ban Feedback & Quarantine (ban-aware allocation, 2026-11-14 需求单) ---

    @router.post("/v1/feedback/ban", response_model=BanReportResponse, status_code=202)
    def report_ban(report: BanReportRequest):
        """
        封禁上报 (需求 §4.1): 边缘 HTML 405 = IP 级封禁权威信号 -> service 维度 quarantine。
        幂等: 同 node+reason 在隔离窗内重复上报返回同一 ban_id (不叠加时长)。
        判封门 (§5.1): unusual_activity_3012 且 evidence.body_kind != html -> 只记录不隔离。
        限流 (§8): 单 service 每小时 <= 30 次, 超出 429。
        """
        # scope 契约诚实 (review F8): P0 只实现 service 维度, 其他值显式拒绝而非静默
        # 当 service 处理 —— 消费方传 scope=global 期待全局隔离时必须得到明确失败。
        if report.scope and report.scope != "service":
            raise HTTPException(status_code=422, detail=f"scope '{report.scope}' is not implemented; this build only supports scope=service")
        storage = state.storage
        ban_limit = state.BAN_RATE_LIMIT_PER_HOUR
        # 限流: 计数含只记录的上报 (消费方 bug 打穿控制面同样要挡)
        if storage.count_bans_since(report.service, (datetime.now() - timedelta(hours=1)).isoformat()) >= ban_limit:
            raise HTTPException(status_code=429, detail=f"ban report rate limit exceeded ({ban_limit}/hour for service {report.service})")

        node = _resolve_ban_node(state, report)

        quarantine_hours = report.quarantine_hours
        if report.reason == BanReason.UNUSUAL_ACTIVITY_3012.value and (report.evidence or {}).get("body_kind") != "html":
            # 应用层 JSON 3012 在 zcode 语境多为「请求形状不对」(2.7.5 口径):
            # 默认不触发隔离, 由 evidence.body_kind 决定 —— 消费方确认是边缘 HTML
            # 才隔离, 否则只记录。
            quarantine_hours = 0

        record, idempotent = storage.record_ban(
            service=report.service,
            account=report.account,
            node_name=node.name,
            exit_ip=node.exit_ip,
            isp=node_isp(node) or None,
            reason=report.reason,
            evidence=report.evidence,
            quarantine_hours=quarantine_hours,
        )
        storage.incr_metric("ip_pool_ban_events_total", {"service": report.service, "reason": report.reason})
        return BanReportResponse(
            ban_id=record.ban_id,
            node_id=node.name,
            exit_ip=record.exit_ip,
            isp=record.isp,
            quarantine_until=record.quarantined_until,
            idempotent=idempotent,
        )

    @router.get("/v1/feedback/bans", response_model=List[BanRecord])
    def list_bans_history(
        service: Optional[str] = Query(None, description="Filter by service"),
        limit: int = Query(100, ge=1, le=1000, description="Max rows (newest first)")
    ):
        """封禁历史列表 (P1): 含已过期与已解除的记录, 供归因与审计。"""
        return state.storage.list_bans(service=service, limit=limit)

    @router.post("/v1/feedback/ban/release")
    def release_ban_quarantine(
        service: str = Query(..., description="Service scope of the quarantine"),
        node_id: str = Query(..., description="Node to release from quarantine")
    ):
        """人工解除隔离 (P1): 置 released_at, 该节点立即回到 avoid_banned 候选集。"""
        released = state.storage.release_quarantine(service, node_id)
        return {"success": released > 0, "service": service, "node_id": node_id, "released": released}

    # --- Universal Account Allocation & Distribution Endpoints ---

    @router.post("/v1/allocation/batch", response_model=BatchAllocationResponse)
    def batch_allocate_accounts(request: BatchAllocationRequest):
        """
        Universal batch account allocation interface (e.g. grok2api 2,100+ accounts).
        Evenly distributes accounts across pool exits (e.g. 100 WARP IPv6 nodes) with minimal variance.
        Generates both direct SOCKS5 and transparent gateway URLs.
        """
        try:
            return state.allocator.batch_allocate(request)
        except ValueError as ve:
            raise HTTPException(status_code=400, detail=str(ve))
        except Exception as e:
            # F6 (二轮 review): 异常串可能含内部路径/SQL, 只落日志, 响应体给类型摘要
            print(f"[-] batch_allocate failed: {type(e).__name__}: {e}")
            raise HTTPException(status_code=500, detail="batch allocation failed (internal error, see api logs)")

    @router.post("/v1/allocation/acquire", response_model=AccountAllocationItem)
    def acquire_account_allocation(
        service: str = Query(..., description="Service identifier, e.g. grok2api"),
        account_id: str = Query(..., description="Unique account ID or email"),
        egress_preference: Optional[str] = Query(None, description="Preferred egress type (defaults to warp_ipv6 unless `type` is provided)"),
        type: Optional[str] = Query(None, description="Optional alias of egress_preference (accepted when egress_preference is omitted)"),
        region: Optional[str] = Query(None, description="Optional region preference"),
        region_strict: bool = Query(False, description="Treat region as a hard constraint: never relax it to another region (empty candidate set / 503 instead). 需求 §4.2 硬边界"),
        tier: Optional[str] = Query(None, description="Optional tier filter: premium or standard"),
        tier_policy: Optional[str] = Query(None, description="Optional tier policy: standard_first, premium_first, premium_only, standard_only"),
        force_rebalance: bool = Query(False, description="Force reallocating to a different node"),
        # 2026-11-19 review P2: 与 /v1/acquire 的 force_rebind 同语义, 两个端点互认别名
        force_rebind: bool = Query(False, description="Alias of force_rebalance (accepted on both endpoints to kill the param drift)"),
        exclude_node: Optional[str] = Query(None, description="Comma-separated node names to exclude for this call"),
        avoid_banned: bool = Query(False, description="Exclude quarantined (banned) nodes and their /24 for this service"),
        avoid_cidr: Optional[str] = Query(None, description="Comma-separated CIDR list to exclude, e.g. 23.230.200.0/24"),
        avoid_same_isp: bool = Query(False, description="Cross-ISP selection: skip nodes whose isp=<name> tag matches a banned node's ISP"),
        exclusive: bool = Query(False, description="One-account-one-node hard mutex: skip nodes already allocated to another account of this service; exhausted pool answers 503 instead of sharing a node")
    ):
        """
        On-demand allocation for a single account with load-aware capacity distribution.
        Ban-aware (2026-11-14): avoid_banned/avoid_cidr/avoid_same_isp are opt-in hard
        filters — exhausted candidates answer 503, constraints are never relaxed.
        region_strict=true stops the ladder from relaxing `region` to another region
        (same semantics as POST /v1/acquire; an exhausted region answers 503).
        """
        # F7 (二轮 review): 非法 CIDR 原先在 build_ban_excluded_networks 里被静默跳过,
        # 消费方拼错网段时得到"过滤生效"的假象。入口先校验, 拼错 -> 422 明确失败。
        avoid_cidrs: Optional[List[str]] = None
        if avoid_cidr:
            import ipaddress as _ipaddress
            avoid_cidrs = []
            for c in avoid_cidr.split(","):
                c = c.strip()
                if not c:
                    continue
                try:
                    _ipaddress.ip_network(c, strict=False)
                except ValueError:
                    raise HTTPException(status_code=422, detail=f"invalid CIDR in avoid_cidr: '{c}'")
                avoid_cidrs.append(c)

        effective_egress = egress_preference if egress_preference is not None else (type or "warp_ipv6")
        exclude_nodes = (
            {n.strip() for n in exclude_node.split(",") if n.strip()} or None
            if exclude_node
            else None
        )

        storage = state.storage
        try:
            result = state.allocator.acquire_single(
                service=service,
                account_id=account_id,
                egress_preference=effective_egress,
                region=region,
                tier=tier,
                tier_policy=tier_policy,
                force_rebalance=force_rebalance or force_rebind,
                avoid_banned=avoid_banned,
                avoid_cidrs=avoid_cidrs,
                avoid_same_isp=avoid_same_isp,
                exclusive=exclusive,
                region_strict=region_strict,
                exclude_nodes=exclude_nodes,
            )
            # 防汛告警 (需求 §5.5): 该 service 的 active quarantine 打穿健康池 30% 时
            # 响应加 warning (语义照常返回, 告警走 metrics + 此字段)。
            # 仅 ban-aware 调用才付这两条查询的成本 (review F4) —— 无 avoid 参数的
            # 热路径不查。计数按节点去重 (同节点多 reason 的多行只算一个节点, review F7)。
            if avoid_banned or avoid_same_isp or avoid_cidr:
                quarantined_count = len({q.node_name for q in storage.get_active_quarantines(service=service)})
                healthy_count = storage.get_stats().healthy_nodes
                if healthy_count and quarantined_count > healthy_count * state.QUARANTINE_FLOOD_RATIO:
                    result.warning = "quarantine_flood"
            return result
        except ValueError as ve:
            raise HTTPException(status_code=400, detail=str(ve))
        except CapacityExhaustedError as ce:
            # 专用容量异常 (2026-12-06 异常归一): isinstance 判定, 不再字符串匹配。
            # 503 语义 = 容量耗尽; exclusive 耗尽携带 X-Exhausted-Reason: mutex_exhausted。
            print(f"[-] allocation acquire capacity exhausted: {ce}")
            if "No eligible nodes available" in str(ce) and not exclusive:
                raise HTTPException(
                    status_code=503,
                    detail="no available node for this constraint set (see api logs for cause)",
                ) from ce
            raise HTTPException(
                status_code=503,
                detail=("one-account-one-node mutex exhausted: all eligible nodes "
                        "are held by other accounts of this service"),
                headers={"X-Exhausted-Reason": "mutex_exhausted"},
            ) from ce
        except RuntimeError as re_:
            # 兼容桥: 现役抛出点 core/allocator.py:538 (本次改动白名单外) 仍以
            # RuntimeError(str) 承载两类容量语义, 按短语识别转 503; allocator
            # 切换 raise CapacityExhaustedError 后本桥整体删除。除这两条短语外
            # 的 RuntimeError 是普通 bug —— re-raise 走 500 通道, 不再让内部
            # 错误伪装成容量 503 (响应体绝不回显异常串, F6 口径)。
            msg = str(re_)
            if "exclusive exhausted" in msg:
                raise HTTPException(
                    status_code=503,
                    detail=("one-account-one-node mutex exhausted: all eligible nodes "
                            "are held by other accounts of this service"),
                    headers={"X-Exhausted-Reason": "mutex_exhausted"},
                ) from re_
            if "No eligible nodes available" in msg:
                raise HTTPException(
                    status_code=503,
                    detail="no available node for this constraint set (see api logs for cause)"
                ) from re_
            print(f"[-] allocation acquire failed: {type(re_).__name__}: {re_}")
            raise
        except Exception as e:
            # F6 (二轮 review): 异常串可能含内部路径/SQL, 只落日志; 500 走
            # FastAPI 通道 (server 内部错误不该吞, 也不该伪装成容量 503)。
            print(f"[-] allocation acquire failed: {type(e).__name__}: {e}")
            raise

    @router.get("/v1/allocation/status", response_model=AllocationOverviewResponse)
    def get_allocation_overview():
        """
        Statistical overview of account distributions and node capacity utilization.
        """
        return state.storage.get_allocations_overview()

    @router.get("/v1/allocation/status/account")
    def get_account_allocation_status(
        service: str = Query(..., description="Service identifier"),
        account: str = Query(..., description="Account ID (X-Account-Id namespace)")
    ):
        """
        Per-account binding & quarantine status (需求 §4.3, 程序用):
        绑定节点 + exit_ip/isp + 该 service 的 active quarantine 清单 + 池健康快照。
        (既有池级 overview 保留在 /v1/allocation/status, 此路由为 per-account 载荷。)
        """
        storage = state.storage
        alloc = storage.get_allocation(service, account)
        node = None
        bound_at = None
        if alloc and alloc.get("node_name"):
            node = storage.get_node(alloc["node_name"])
            bound_at = alloc.get("allocated_at")
        quarantined = [
            {
                "node_id": q.node_name,
                "exit_ip": q.exit_ip,
                "reason": q.reason,
                "until": q.quarantined_until,
            }
            for q in storage.get_active_quarantines(service=service)
        ]
        stats = storage.get_stats()
        return {
            "service": service,
            "account": account,
            "node_id": node.name if node else None,
            "exit_ip": node.exit_ip if node else None,
            "isp": (node_isp(node) or None) if node else None,
            "bound_at": bound_at,
            "quarantined": quarantined,
            "pool_health": {
                "healthy": stats.healthy_nodes,
                "quarantined": len(quarantined),
                "total": stats.total_nodes,
            },
        }

    @router.get("/v1/allocation/accounts")
    def list_service_allocations(
        service: str = Query(..., description="Service identifier"),
        # 2026-11-19 review P2: 大服务 (cpa 1564 / grok2api 2100+) 全量返回无界
        limit: int = Query(0, ge=0, le=20000, description="Cap the number of returned allocations (0 = no cap)")
    ):
        """
        List all active account allocations for a given service.
        """
        # 2026-12-06: query service 未 strip 会放过 " " 这类全空白值 (静默查空 /
        # 污染 namespace), strip 后判空直接 422
        service = service.strip()
        if not service:
            raise HTTPException(status_code=422, detail="service must be a non-empty string")
        allocs = state.storage.list_allocations_by_service(service)
        return allocs[:limit] if limit else allocs

    @router.get("/v1/allocation/node-tiers")
    def list_service_node_tiers(
        service: str = Query(..., description="Service identifier"),
    ):
        """
        Node tier snapshot scoped to the caller's own allocations.

        2026-11-30: /v1/nodes 是 admin-only（service token 按 2026-11-28 鉴权
        review 设计禁止踏上 admin 路径），但消费方需要**自己 allocation 所占节点**
        的 tier 做 tier 契约巡检（TetherPool tier 固化守护：acquire 忘带 tier /
        standard_first 兜底 / 手工改绑 = 机房 standard 节点打 claim 风控高危）。
        Scope = 仅本 service 当前 allocation 的节点名 → tier；全量节点清单仍
        admin-only。zcode-hub tier 巡检 8/8 次 401 静默失败的根修端点。
        """
        storage = state.storage
        allocs = storage.list_allocations_by_service(service)
        tiers: dict[str, str] = {}
        for alloc in allocs:
            node_name = (alloc.get("node_name") or "").strip()
            if not node_name:
                continue
            node = storage.get_node(node_name)
            if node is not None:
                tiers[node_name] = getattr(node, "tier", "") or ""
        return tiers

    @router.post("/v1/allocation/release")
    def release_account_allocation(
        service: str = Query(..., description="Service identifier"),
        account_id: str = Query(..., description="Account ID to release")
    ):
        """
        Release or unbind an account allocation.
        """
        # 四轮 review S2: delete_allocation 是 account_allocations 写者, 必须持
        # BINDING_WRITE_LOCK —— 否则能插进并发 acquire 的「读绑定 → 选节点 → 落库」
        # RMW 窗口, release 提交后又被 batch_save 的 INSERT ON CONFLICT 复活
        # (delete_allocation docstring 明示的复活问题)。
        with BINDING_WRITE_LOCK:
            success = state.storage.delete_allocation(service, account_id)
        return {"success": success, "service": service, "account_id": account_id}

    return router
