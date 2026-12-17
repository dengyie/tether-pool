"""
api/routes_nodes.py - Node CRUD, config reload, probe triggers, circuit, cooldown & battery routes.

No `api.server` import: `build_nodes_router(state)` reads mutable dependencies
and constants from `state` dynamically per request.
"""

import asyncio
import time
from typing import Any, List, Literal, Optional

import yaml
from fastapi import APIRouter, BackgroundTasks, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator

from api import clash_export_cache
from api.lifecycle import evict_node_core as _lifecycle_evict_node_core
from api.lifecycle import load_initial_nodes as _lifecycle_load_initial_nodes
from core.circuit import CircuitBreaker
from core.export_selector import (
    SHARE_ALLOW_TAG,
    SHARE_DENY_TAG,
    export_share_include_residential,
    is_node_export_shareable,
)
from core.locks import BINDING_WRITE_LOCK
from core.models import (
    BatteryEventReport,
    CircuitEvent,
    HealthStatus,
    IpCooldownRecord,
    NodeCreateRequest,
    NodeUpdateRequest,
    PoolStats,
    ProbeResult,
    ProxyNode,
)
from core.quality import IPQualityEvaluator
from core.target_health import validate_probe_target
from core.yaml_util import yaml_safe_load


class _SharePolicyRequest(BaseModel):
    policy: str


class SharePolicyBatchItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=128)
    policy: Literal["auto", "allow", "deny"]

    @field_validator("name")
    @classmethod
    def _strip_name(cls, val: str) -> str:
        cleaned = val.strip()
        if not cleaned:
            raise ValueError("node name must not be empty")
        return cleaned


class SharePolicyBatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: List[SharePolicyBatchItem] = Field(..., min_length=1, max_length=100)


def _apply_share_policy(storage: Any, name: str, policy: str) -> Optional[ProxyNode]:
    """Mutate explicit share_allow/share_deny tags on a node and persist via storage."""
    existing = storage.get_node(name)
    if not existing:
        return None
    new_tags = [
        t for t in (existing.tags or [])
        if t not in (SHARE_ALLOW_TAG, SHARE_DENY_TAG)
    ]
    if policy == "allow":
        new_tags.append(SHARE_ALLOW_TAG)
    elif policy == "deny":
        new_tags.append(SHARE_DENY_TAG)
    return storage.update_node(name, {"tags": new_tags})


def build_nodes_router(state: Any) -> APIRouter:
    router = APIRouter()

    @router.get("/v1/stats", response_model=PoolStats)
    def get_stats():
        return state.storage.get_stats()

    @router.get("/v1/nodes", response_model=List[ProxyNode])
    def list_nodes(
        region: Optional[str] = None,
        egress_type: Optional[str] = None,
        status: Optional[str] = None,
        tier: Optional[str] = Query(None, description="Optional quality tier filter: premium or standard"),
        # 2026-11-19 review P2: 全表 ~3600 行 × 30 字段无界返回, 加游标式上限
        limit: int = Query(0, ge=0, le=20000, description="Cap the number of returned nodes (0 = no cap)")
    ):
        nodes = state.storage.list_nodes(region=region, egress_type=egress_type, status=status, tier=tier)
        return nodes[:limit] if limit else nodes

    @router.get("/v1/nodes/{name}", response_model=ProxyNode)
    def get_node(name: str):
        """Retrieves a single proxy node by its unique identifier."""
        node = state.storage.get_node(name)
        if not node:
            raise HTTPException(status_code=404, detail=f"Node '{name}' not found")
        return node

    @router.post("/v1/nodes", response_model=ProxyNode)
    def create_or_upsert_node(req: NodeCreateRequest):
        """
        Directly creates or updates a proxy node in the pool via API.
        Evaluates quality scores and configures quality tiers dynamically.
        Tags node with 'api_managed' to prevent pruning or demotion during static config reloads.

        2026-11-15 review P2: 被驱逐 (7d 死亡) 的节点名带 tombstone —— 任何消费方
        重新 POST 同名节点都会绕过 reload 护栏无声复活。必须走 /revive 显式通道。
        """
        storage = state.storage
        if req.name in storage.get_tombstones():
            raise HTTPException(
                status_code=409,
                detail=f"Node '{req.name}' is tombstoned (janitor-evicted); "
                       f"use POST /v1/nodes/{req.name}/revive to restore it")
        configured_tier = req.configured_tier or req.tier
        tags = list(req.tags)
        if "api_managed" not in tags:
            tags.append("api_managed")

        score, init_tier, _ = IPQualityEvaluator.evaluate_node(
            tags=tags,
            egress_type=req.egress_type,
            status="unprobed",
            configured_tier=configured_tier
        )
        final_tier = req.tier or init_tier
        node = ProxyNode(
            name=req.name,
            host=req.host,
            port=req.port,
            protocol=req.protocol,
            region=req.region,
            egress_type=req.egress_type,
            tags=tags,
            weight=req.weight,
            relay_mode=req.relay_mode,
            relay_hop_node=req.relay_hop_node,
            tier=final_tier,
            configured_tier=configured_tier,
            quality_score=score,
            fault_domain=req.fault_domain,
            provider_region=req.provider_region,
            probe_url=req.probe_url
        )
        storage.upsert_node(node)
        saved = storage.get_node(req.name)
        if not saved:
            raise HTTPException(status_code=500, detail="Failed to save node")
        return saved

    @router.patch("/v1/nodes/{name}", response_model=ProxyNode)
    def update_node(name: str, req: NodeUpdateRequest):
        """
        Updates specific attributes of an existing proxy node (weight, tags, tier, status, relay).
        If status is set to dead, automatically triggers rehoming of active account bindings.
        """
        storage = state.storage
        existing = storage.get_node(name)
        if not existing:
            raise HTTPException(status_code=404, detail=f"Node '{name}' not found")

        updates = req.model_dump(exclude_unset=True)
        if not updates:
            return existing

        if "tier" in updates and "configured_tier" not in updates:
            updates["configured_tier"] = updates["tier"]

        updated_node = storage.update_node(name, updates)
        if not updated_node:
            raise HTTPException(status_code=404, detail=f"Node '{name}' not found")

        if updates.get("status") == HealthStatus.DEAD.value:
            state.router.rehome_leases_for_node(name)

        return updated_node

    @router.post("/v1/nodes/bulk-disable")
    def bulk_disable_nodes(req: dict):
        """批量管理员禁用: body {"tag": "skyward"} 或 {"region": "hk"} (单池级熔断处置)。
        语义同单节点 disable: 探活不碰、不入分配、重启后仍生效; rehome 全部绑定。
        返回 {disabled: [...], skipped: [...]}。"""
        tag = (req.get("tag") or "").strip()
        region = (req.get("region") or "").strip()
        if not tag and not region:
            raise HTTPException(status_code=422, detail="body must provide 'tag' or 'region'")
        if tag and region:
            raise HTTPException(status_code=422, detail="provide only one of 'tag' or 'region'")
        reason = (req.get("reason") or f"bulk_disable:{tag or region}")[:80]
        storage = state.storage
        pool_router = state.router
        pool = [n for n in storage.list_nodes(region=region or None)
                if tag in (n.tags or [])] if tag else storage.list_nodes(region=region)
        targets = [n for n in pool if n.status != HealthStatus.DISABLED.value]
        disabled, skipped = [], []
        with BINDING_WRITE_LOCK:
            for n in targets:
                updated = storage.update_node(n.name, {"status": HealthStatus.DISABLED.value,
                                                       "circuit_state": HealthStatus.DISABLED.value})
                if not updated:
                    skipped.append(n.name)
                    continue
                storage.record_circuit_event(n.name, n.status, HealthStatus.DISABLED.value, reason)
                pool_router.rehome_leases_for_node(n.name)
                disabled.append(n.name)
        return {"disabled": disabled, "skipped": skipped, "count": len(disabled)}

    @router.post("/v1/nodes/{name}/disable", response_model=ProxyNode)
    def disable_node(name: str, req: dict = None):
        """管理员禁用 (2026-11-15): 与自动 DEAD 彻底分离 —— 探活跳过、永不自动恢复、
        不入分配; 重启/yaml 重载后仍生效 (upsert 保 DISABLED); 订阅池刷新重建节点
        条目时自然解除。节点上的绑定立即 rehome。"""
        storage = state.storage
        existing = storage.get_node(name)
        if not existing:
            raise HTTPException(status_code=404, detail=f"Node '{name}' not found")
        if existing.status == HealthStatus.DISABLED.value:
            return existing
        reason = ((req or {}).get("reason") or "admin_disabled")[:80]
        with BINDING_WRITE_LOCK:
            updated = storage.update_node(name, {"status": HealthStatus.DISABLED.value,
                                                 "circuit_state": HealthStatus.DISABLED.value})
            if not updated:
                raise HTTPException(status_code=500, detail="Failed to disable node")
            storage.record_circuit_event(name, existing.status, HealthStatus.DISABLED.value, reason)
            state.router.rehome_leases_for_node(name)
        return storage.get_node(name)

    @router.post("/v1/nodes/{name}/share-policy")
    def set_node_share_policy(name: str, req: _SharePolicyRequest):
        """Set explicit share export policy ('allow' | 'deny' | 'auto') for a node."""
        policy = (req.policy or "").strip().lower()
        if policy not in ("allow", "deny", "auto"):
            raise HTTPException(
                status_code=422,
                detail="policy must be one of 'allow', 'deny', or 'auto'",
            )
        updated = _apply_share_policy(state.storage, name, policy)
        if not updated:
            raise HTTPException(status_code=404, detail=f"Node '{name}' not found")
        clash_export_cache.invalidate(state)
        exclude_native_default = bool(getattr(state, "_EXPORT_CLASH_EXCLUDE_NATIVE", False))
        return {
            "name": updated.name,
            "policy": policy,
            "tags": list(updated.tags or []),
            "shareable_default": is_node_export_shareable(
                updated,
                exclude_cn=bool(getattr(state, "_EXPORT_CLASH_EXCLUDE_CN", True)),
                exclude_residential=True,
                exclude_native=exclude_native_default,
            ),
            "shareable_share_mode": is_node_export_shareable(
                updated,
                exclude_cn=True,
                exclude_residential=not export_share_include_residential(state),
                exclude_native=True,
                exclude_warp=True,
            ),
        }

    @router.post("/v1/nodes/share-policy/batch")
    def set_nodes_share_policy_batch(req: SharePolicyBatchRequest):
        """Batch-update explicit share export policies and invalidate clash export cache once."""
        storage = state.storage
        deduped_items = list({item.name: item for item in req.items}.values())
        not_found: List[str] = []
        results: List[dict] = []
        for item in deduped_items:
            updated = _apply_share_policy(storage, item.name, item.policy)
            if not updated:
                not_found.append(item.name)
                continue
            results.append({
                "name": updated.name,
                "share_policy": item.policy,
                "tags": list(updated.tags or []),
            })
        if results:
            clash_export_cache.invalidate(state)
        return {
            "updated_count": len(results),
            "not_found": not_found,
            "results": results,
        }

    @router.post("/v1/nodes/{name}/enable", response_model=ProxyNode)
    def enable_node(name: str):
        """解除管理员禁用: 回 UNPROBED, 由下一轮探活重新定级 (不直接 HEALTHY,
        避免 disabled 期间上游状态未知导致假阳性)。同时清 frozen tag —— 管理员
        明确按了恢复键, janitor 冻结层应让节点重新进全量探活。"""
        storage = state.storage
        existing = storage.get_node(name)
        if not existing:
            raise HTTPException(status_code=404, detail=f"Node '{name}' not found")
        if existing.status != HealthStatus.DISABLED.value:
            return existing
        new_tags = [t for t in (existing.tags or []) if t != "frozen"]
        storage.update_node(name, {"status": HealthStatus.UNPROBED.value,
                                   "circuit_state": HealthStatus.UNPROBED.value,
                                   "consecutive_failures": 0,
                                   "consecutive_successes": 0,
                                   "next_probe_allowed_at": None,
                                   "dead_since": None,
                                   "tags": new_tags})
        storage.record_circuit_event(name, HealthStatus.DISABLED.value,
                                     HealthStatus.UNPROBED.value, "admin_enabled")
        return storage.get_node(name)

    @router.post("/v1/nodes/{name}/revive", response_model=ProxyNode)
    def revive_node(name: str):
        """人工复活被 janitor 驱逐的节点 (tombstone 护栏只在 load_initial_nodes 挡
        yaml 重载; 管理员确认节点真的回来了, 显式清 tombstone + 重建条目)。

        三轮 review P1 修 (2026-11-15): 必须【先验证 yaml/DB 条目可复活, 再清
        tombstone】—— 反过来时, 若 yaml 里已无该条目 (驱逐路径本就删了它), 404
        已经把 tombstone 清掉了, 之后配置仓库同步回来该节点就绕过护栏无声复活。
        验证失败时 tombstone 原样保留。"""
        # 1) 先取 yaml 条目 (只读, 不动任何状态)。2026-12-06: 坏 yaml 是调用方
        # (管理员) 可修复的输入错误, 返回 400 而不是 500 抛栈; 全文落日志,
        # 响应体给稳定摘要 (F6 口径: 不回显可能含配置内容的解析错误串)。
        storage = state.storage
        yaml_item = None
        try:
            with open(state.CONFIG_FILE, "r", encoding="utf-8") as f:
                cfg = yaml_safe_load(f) or {}
        except yaml.YAMLError as exc:
            print(f"[-] revive '{name}': config file is not valid YAML: "
                  f"{type(exc).__name__}: {exc}")
            raise HTTPException(
                status_code=400,
                detail="config file is not valid YAML; fix nodes.yaml first") from exc
        for item in (cfg.get("nodes") or []):
            if item.get("name") == name:
                yaml_item = item
                break
        if not yaml_item and not storage.get_node(name):
            raise HTTPException(
                status_code=404,
                detail=f"Cannot revive '{name}': not in config file (tombstone kept)")
        # 2) 验证通过才清 tombstone (无 tombstone 也放行, 幂等)。
        # 2026-12-06: 清墓碑 + 重建条目的整段写操作纳入 BINDING_WRITE_LOCK ——
        # janitor 驱逐 (持此锁) 的「读 → delete」窗口若与 revive 的
        # upsert 交错, 被驱逐节点会被复活; 同锁后两者要么先要么后, 不再交错
        # (与 load_initial_nodes 的 tombstone 护栏同锁口径)。RLock 可重入,
        # 本 handler 无外层持锁, 直接获取。
        with BINDING_WRITE_LOCK:
            storage.revive_tombstoned(name)
            if not storage.get_node(name) and yaml_item:
                storage.upsert_node(ProxyNode(**{k: v for k, v in yaml_item.items()
                                                 if k in ProxyNode.model_fields}))
            node = storage.get_node(name)
            if not node:
                raise HTTPException(status_code=404, detail=f"'{name}' not found after revive attempt")
            storage.update_node(name, {"status": HealthStatus.UNPROBED.value,
                                       "circuit_state": HealthStatus.UNPROBED.value,
                                       "consecutive_failures": 0,
                                       "next_probe_allowed_at": None,
                                       "dead_since": None,
                                       "tags": [t for t in (node.tags or []) if t != "frozen"]})
            storage.record_circuit_event(name, HealthStatus.DEAD.value,
                                         HealthStatus.UNPROBED.value, "admin_revived_from_tombstone")
        return storage.get_node(name)

    @router.delete("/v1/nodes/{name}")
    def delete_node(
        name: str,
        rehome: bool = Query(True, description="Automatically rehome attached accounts before deleting")
    ):
        """
        Deletes a proxy node from the pool.
        Optionally auto-rehomes any bound accounts before removal.
        Uses BINDING_WRITE_LOCK and pre-marks node as DEAD so concurrent acquisitions cannot target it.
        """
        storage = state.storage
        with BINDING_WRITE_LOCK:
            existing = storage.get_node(name)
            if not existing:
                raise HTTPException(status_code=404, detail=f"Node '{name}' not found")

            # Pre-mark node as DEAD so no concurrent requests can select it during rehoming
            storage.update_node(name, {"status": HealthStatus.DEAD.value, "circuit_state": HealthStatus.DEAD.value})

            rehome_result = None
            if rehome:
                rehome_result = state.router.rehome_leases_for_node(name)

            deleted = storage.delete_node(name, prune_bindings=True)
            # 2026-11-28 review P2: 管理端删除同样清 prober 锁条目 (无界 dict 泄漏)。
            try:
                state.prober.forget_node_lock(name)
                CircuitBreaker.forget_node(name)
            except Exception:
                pass
            return {
                "deleted": deleted,
                "node_name": name,
                "rehome_result": rehome_result
            }

    @router.post("/v1/nodes/{name}/evict")
    def evict_node(name: str, reason: str = Query("manual_evict"),
                   force: bool = Query(False, description="Allow evicting a node with bound accounts")):
        '''管理员驱逐: 墓碑 + 删 DB + 删 yaml 块 (2026-12-05)。

        与 DELETE 的区别: DELETE 只删 DB, 而订阅刷新每天 04:30 重建 nodes.yaml,
        下一次 reload/重启会把节点从 yaml 原样加载回来 —— 驱逐先写 tombstone,
        load_initial_nodes 永久跳过该 name (含 reload 与重启两条路径)。
        带绑定的节点默认拒绝 (409), 需显式 force=true。

        2026-12-06: 6 步驱逐序列收敛到 _evict_node_core (与 janitor 7d 层同源);
        本端点保留 404/409 预检与完整响应体组装。外层锁保证「绑定预检 → 驱逐」
        无 TOCTOU, helper 内 RLock 可重入。'''
        storage = state.storage
        with BINDING_WRITE_LOCK:
            existing = storage.get_node(name)
            if not existing:
                raise HTTPException(status_code=404, detail=f"Node '{name}' not found")
            if name in storage.list_bound_node_names() and not force:
                raise HTTPException(
                    status_code=409,
                    detail=f"Node '{name}' has bound accounts; pass force=true to evict")
            core_fn = getattr(state, "_evict_node_core", None)
            core = core_fn(name, reason) if callable(core_fn) else _lifecycle_evict_node_core(state, name, reason)
        return {
            "evicted": core["deleted"],
            "node_name": name,
            "yaml_removed": core["yaml_removed"],
            "rehome_result": core["rehome_result"],
        }

    @router.post("/v1/config/reload")
    def reload_config():
        """
        Hot-reloads node topology from disk without requiring a systemd service restart.
        """
        try:
            load_fn = getattr(state, "load_initial_nodes", None)
            count = load_fn() if callable(load_fn) else _lifecycle_load_initial_nodes(state)
            return {
                "reloaded": True,
                "config_file": state.CONFIG_FILE,
                "nodes_loaded": count
            }
        except Exception as e:
            # F6 同口径: 配置异常串可能含磁盘路径, 只落日志
            print(f"[-] reload config failed: {type(e).__name__}: {e}")
            raise HTTPException(status_code=500, detail="Failed to reload config (internal error, see api logs)")

    @router.post("/v1/probe")
    async def trigger_probe(
        background_tasks: BackgroundTasks,
        force: bool = Query(False, description="Force-probe DEAD nodes even inside circuit cooldown (fast recovery after bridge-core restart)")
    ):
        """Trigger a full pool probe.

        确定性语义 (2026-11-12 根修): 排队等待 `_probe_lock` 而不是撞锁静默丢弃——
        重启后的 force 探活必须必然执行 (此前与后台扫描循环共锁 + 双侧静默跳过,
        start.sh 启动尾的触发会被首轮全量扫描吞掉)。同窗口内的重复触发合并去重,
        防御未鉴权端点被刷成探活风暴。
        """
        now = time.monotonic()
        probe_lock = state._probe_lock
        coalesce_seconds = state.PROBE_TRIGGER_COALESCE_SECONDS
        was_locked = probe_lock.locked()
        # 合并条件 = 「15s 窗口内已触发过」或「已排队/在跑的 sweep 尚未结束」。
        # 只看时间窗会漏掉排队时长超过窗口的 sweep (排队任务同样满足去重目的)。
        if state._probe_pending or now - state._last_probe_trigger_at < coalesce_seconds:
            # clamp ≥0: pending=True 而时间窗已过时，差值为负 —— 报给调用方/日志的
            # 剩余窗口只能表达「还有多久可再触发」，负数无意义 (P3-3)。
            remaining = round(max(0.0, coalesce_seconds - (now - state._last_probe_trigger_at)), 1)
            print(f"[probe] trigger coalesced (force={force}, pending={state._probe_pending}, "
                  f"window remaining={remaining}s, queued_behind_sweep={was_locked})")
            return {
                "message": "Probe trigger coalesced (a recent trigger is already queued)",
                "force": force,
                "coalesced": True,
                "queued_behind_running_sweep": was_locked,
                "window_remaining_seconds": remaining,
            }
        state._last_probe_trigger_at = now
        state._probe_pending = True

        async def _run_probe():
            try:
                async with probe_lock:
                    print(f"[probe] sweep starting (force={force}, queued_behind_sweep={was_locked})")
                    try:
                        results = await state.prober.probe_all(concurrency=state.PROBE_CONCURRENCY, force=force)
                        healthy = sum(1 for r in results if r.success)
                        print(f"[probe] sweep finished: {healthy}/{len(results)} healthy (force={force})")
                        # 手动 sweep 同样构成代际边界 (2026-12-10 §108): 否则强制探活后
                        # 导出仍停在旧代, 运维会误以为探活没生效。
                        try:
                            from api.clash_export_cache import refresh_generation
                            await asyncio.to_thread(refresh_generation, state, "manual")
                        except Exception as e:
                            print(f"[-] Export generation refresh failed (manual): {e}")
                    finally:
                        await state.prober.close_clients()
            finally:
                state._probe_pending = False

        background_tasks.add_task(_run_probe)
        return {
            "message": "Full pool probe queued in background",
            "force": force,
            "coalesced": False,
            "queued_behind_running_sweep": was_locked,
        }

    @router.post("/v1/probe/host", response_model=List[ProbeResult])
    async def probe_host(
        host: str = Query(..., description="Host IP (e.g. 10.144.144.81) to force-probe all its nodes"),
    ):
        """Host-level force probe (2026-11-19 warp 隧道僵死事故的运维抓手).

        场景: 宿主机 sing-box 重启/隧道层修复后, 单节点断路器退避使恢复最长等
        ~30min (MAX_COOLDOWN)。本端点对该 host 全部节点逐个 force=True 探活
        (绕过冷却), 同步返回每个节点的结果 —— 「重启 sing-box → 强制拉活」
        SOP 的一条命令通道。

        语义: 独立于全池 sweep 的 single-flight (自持小锁, 不占 _probe_lock),
        节点级 force probe 无冷却跳过, 失败也如实返回 —— 调用方 (运维/看门狗)
        拿到的就是隧道层的真实判决。
        """
        nodes = await asyncio.to_thread(state.storage.list_nodes)
        host_nodes = [n for n in nodes if n.host == host]
        if not host_nodes:
            raise HTTPException(status_code=404, detail=f"No nodes found for host {host}")

        async with state._host_probe_lock:
            print(f"[probe] host sweep starting: {host} ({len(host_nodes)} nodes, force)")
            results = await state.prober.probe_all(concurrency=state.HOST_PROBE_CONCURRENCY,
                                                   nodes=host_nodes, force=True)
            healthy = sum(1 for r in results if r.success)
            print(f"[probe] host sweep finished: {host} {healthy}/{len(results)} healthy")
        return results

    @router.post("/v1/probe/test_node", response_model=ProbeResult)
    async def test_single_node(node_name: str = Query(..., description="Node name to test")):
        """Immediately test a single node over EasyTier and return live egress result"""
        node = await asyncio.to_thread(state.storage.get_node, node_name)
        if not node:
            raise HTTPException(status_code=404, detail=f"Node {node_name} not found")
        res = await state.prober.probe_node(node, force=True)
        return res

    @router.post("/v1/probe/target", response_model=ProbeResult)
    async def test_target_service(
        node_name: str = Query(..., description="Node name to test"),
        target_url: str = Query(..., description="Target service URL to probe (e.g. https://x.com/i/flow/signup)")
    ):
        """Probe a specific business target URL through a proxy node to test anti-bot evasion"""
        node = await asyncio.to_thread(state.storage.get_node, node_name)
        if not node:
            raise HTTPException(status_code=404, detail=f"Node {node_name} not found")
        try:
            validate_probe_target(target_url)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        res = await state.prober.probe_target_service(node, target_url)
        return res

    @router.get("/v1/circuit/events", response_model=List[CircuitEvent])
    def list_circuit_events(limit: int = Query(50, ge=1, le=200)):
        """Retrieve recent circuit breaker transition and self-healing events"""
        return state.storage.list_circuit_events(limit=limit)

    @router.post("/v1/circuit/reset")
    def reset_node_circuit(node_name: str = Query(..., description="Node name to reset")):
        """Operator manual reset of a node back to healthy state"""
        success = state.storage.reset_node_circuit(node_name)
        if not success:
            raise HTTPException(status_code=404, detail=f"Node {node_name} not found")
        return {"message": f"Node {node_name} circuit reset to healthy"}

    @router.post("/v1/circuit/rehome")
    def trigger_node_rehome(node_name: str = Query(..., description="Node name whose leases should be migrated")):
        """Trigger manual lease re-homing for a node"""
        result = state.router.rehome_leases_for_node(node_name)
        return result

    @router.get("/v1/cooldowns", response_model=List[IpCooldownRecord])
    def list_cooldowns(target_service: Optional[str] = Query(None, description="Filter by target service")):
        """List active IP cooldown locks for anti-sybil tracking"""
        return state.storage.get_active_cooldowns(target_service=target_service)

    @router.post("/v1/release_cooldown")
    def release_cooldown(
        exit_ip: str = Query(..., description="Exit IP to release"),
        target_service: str = Query(..., description="Target service")
    ):
        """Early unlock of an IP from cooldown (e.g. registration failed before form submission)"""
        success = state.storage.release_ip_cooldown(exit_ip=exit_ip, target_service=target_service)
        return {"success": success, "exit_ip": exit_ip, "target_service": target_service}

    @router.post("/v1/battery/event")
    def report_battery_event(report: BatteryEventReport):
        """
        Downstream battery consumers (e.g., grok2api, cpa-manager-plus) report 429/401/Turnstile failures.
        Triggers automatic battery swapping (lease re-homing to a fresh healthy node).
        """
        result = state.router.handle_battery_event(report)
        return result

    @router.get("/v1/battery/events")
    def list_battery_events(
        account_id: Optional[str] = Query(None, description="Filter by account ID"),
        limit: int = Query(50, ge=1, le=200)
    ):
        """List recent battery lifecycle events"""
        return state.storage.list_battery_events(account_id=account_id, limit=limit)

    return router
