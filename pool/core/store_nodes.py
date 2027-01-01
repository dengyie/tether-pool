"""
core/storage.py - SQLite storage engine for IP Pool System with Circuit Breaker support
"""

import sqlite3
import json
import os
import logging
import random
import threading
from typing import List, Optional, Dict, Tuple, Any, Sequence
from datetime import datetime, timedelta
from core.models import (
    ProxyNode, ProbeResult, PoolStats, HealthStatus,
    CircuitEvent, Tier
)
from core.circuit import CircuitBreaker
from core.storage_base import region_from_country, regions_match
from core.quality import IPQualityEvaluator

_UNCLASSIFIED_REGIONS = frozenset({"", "misc", "global", "unknown"})
_GEO_LOCKED_TAGS = frozenset({"geo-locked", "region-override", "private", "residential"})


# 节点 upsert 单源 SQL (2026-12-05 可用性 review): 抽成模块常量供
# upsert_node (单条) 与 upsert_nodes (批量单事务) 共用 —— 两处各写一份
# ON CONFLICT 语义迟早漂移, 而这里的分支直接决定 yaml 重载会不会覆盖
# 探活事实 (status/tier/quality_score/dead_since)。
_UPSERT_NODE_SQL = """
    INSERT INTO nodes (
        name, host, port, protocol, region, egress_type, tags, weight,
        exit_ip, latency_ms, status, fail_count, last_probed_at,
        circuit_state, consecutive_failures, consecutive_successes, next_probe_allowed_at,
        relay_mode, relay_hop_node, tier, configured_tier, quality_score,
        fault_domain, provider_region, probe_url, self_reported_at, dead_since
    )
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    ON CONFLICT(name) DO UPDATE SET
        host=excluded.host,
        port=excluded.port,
        protocol=excluded.protocol,
        region=excluded.region,
        egress_type=excluded.egress_type,
        -- 2026-12-05: frozen 是 janitor 判定 (探活降频), 不是 yaml 配置项。
        -- 实测每日刷新 reload 的 tags=excluded.tags 无条件覆盖会把冻结标签抹掉
        -- (冻结 04:25 -> 04:30 load 后消失), 冻结形同虚设。与 dead_since /
        -- next_probe_allowed_at 的既有保护同口径: 既有行的 frozen 不被 yaml 清掉。
        tags=CASE
            WHEN nodes.tags LIKE '%"geo-fixed"%' AND excluded.tags NOT LIKE '%"geo-fixed"%'
            THEN json_insert(
                CASE
                    WHEN nodes.tags LIKE '%"frozen"%' AND excluded.tags NOT LIKE '%"frozen"%'
                    THEN json_insert(excluded.tags, '$[#]', 'frozen')
                    ELSE excluded.tags END,
                '$[#]', 'geo-fixed'
            )
            WHEN nodes.tags LIKE '%"frozen"%' AND excluded.tags NOT LIKE '%"frozen"%'
            THEN json_insert(excluded.tags, '$[#]', 'frozen')
            ELSE excluded.tags END,
        weight=excluded.weight,
        relay_mode=excluded.relay_mode,
        relay_hop_node=excluded.relay_hop_node,
        configured_tier=COALESCE(excluded.configured_tier, nodes.configured_tier),
        tier=CASE WHEN nodes.status != 'unprobed' AND excluded.status = 'unprobed' THEN nodes.tier ELSE excluded.tier END,
        quality_score=CASE WHEN nodes.status != 'unprobed' AND excluded.status = 'unprobed' THEN nodes.quality_score ELSE excluded.quality_score END,
        status=CASE WHEN nodes.status = 'disabled' THEN nodes.status
                    WHEN excluded.status != 'unprobed' THEN excluded.status
                    ELSE nodes.status END,
        circuit_state=CASE WHEN nodes.status = 'disabled' THEN nodes.status
                           WHEN excluded.circuit_state != 'unprobed' THEN excluded.circuit_state
                           ELSE nodes.circuit_state END,
        consecutive_failures=CASE WHEN excluded.status != 'unprobed' THEN excluded.consecutive_failures ELSE nodes.consecutive_failures END,
        consecutive_successes=CASE WHEN excluded.status != 'unprobed' THEN excluded.consecutive_successes ELSE nodes.consecutive_successes END,
        next_probe_allowed_at=CASE WHEN excluded.status != 'unprobed' THEN excluded.next_probe_allowed_at ELSE nodes.next_probe_allowed_at END,
        fault_domain=CASE WHEN excluded.fault_domain != '' THEN excluded.fault_domain ELSE nodes.fault_domain END,
        provider_region=CASE WHEN excluded.provider_region != '' THEN excluded.provider_region ELSE nodes.provider_region END,
        -- probe_url: 节点级探活覆盖 (mesh CN 节点绕 GFW Cloudflare 段拦
        -- 截)。无条件写入 —— yaml/DTO 为权威源, 移除字段即回默认阶梯
        -- (review 根修: 非空覆盖会让已移除的探活目标永驻 DB 且 check 不报)。
        probe_url=excluded.probe_url,
        self_reported_at=COALESCE(excluded.self_reported_at, nodes.self_reported_at),
        -- janitor 锚点: upsert 不得清掉既有 DEAD 倒计时 (探活恢复由
        -- update_probe_result 清); 新节点携带的种子值也照写
        dead_since=COALESCE(excluded.dead_since, nodes.dead_since)
"""


def _node_upsert_params(node: ProxyNode) -> tuple:
    return (
        node.name, node.host, node.port, node.protocol, node.region,
        node.egress_type, json.dumps(node.tags), node.weight,
        node.exit_ip, node.latency_ms, node.status, node.fail_count, node.last_probed_at,
        node.circuit_state or node.status, node.consecutive_failures,
        node.consecutive_successes, node.next_probe_allowed_at,
        node.relay_mode, node.relay_hop_node,
        node.tier or Tier.STANDARD.value, node.configured_tier, node.quality_score or 50,
        node.fault_domain or "", node.provider_region or "", node.probe_url or "",
        node.self_reported_at,
        node.dead_since
    )


class NodeStore:
    """节点域: CRUD / 探活结果 / 断路计数 / 冻结与墓碑 / 域隔离 / 剪枝。"""

    # 分块剪枝批大小 (类级常量, 测试会 monkeypatch 它验证分块边界)
    _PRUNE_CHUNK_SIZE = 5000

    # 全表快照缓存 (2026-11-23 吞吐优化): _get_candidates_for_tier_policy 每次
    # acquire 都 list_nodes() 全表扫 + 3000+ 行 Pydantic 映射, 且调用方持有
    # BINDING_WRITE_LOCK —— 锁内耗时 = 全服务串行化天花板。TTL + 写路径主动
    # 失效 (见各写方法末尾 _invalidate_node_cache); api/gateway 各进程各持一份,
    # 跨进程写依赖 TTL 兜底 (与 router._hub_candidates 同口径)。
    _SNAPSHOT_TTL = float(os.environ.get("IP_POOL_NODE_SNAPSHOT_TTL", "60"))
    # 稳态成功探活的 history 采样率 (2026-12-03): 失败/翻转轮全记, 仅 healthy
    # 稳态续命轮按 1/N 概率落 probe_history。0<d<=1; 设 1.0 恢复全量记录。
    PROBE_HISTORY_SAMPLE_RATE = float(os.environ.get("IP_POOL_PROBE_HISTORY_SAMPLE", "0.1"))
    # 平滑延迟 α (§110, 2026-12-10): 导出评分改用 EWMA 而非单次探测 —— 实测
    # 单采样在 min_score 崖 (700ms 档位) 抖动就能翻转 83/67, 现役 30 成员里
    # 6 个仅凭一次幸运采样入列。α=0.3 半衰期约 2-3 轮 (10-15min), 既跟手又抗噪。
    # 设 1.0 退化回"完全跟随最新探测"的旧行为 (rollback 开关)。
    LATENCY_EWMA_ALPHA = min(1.0, max(0.05, float(os.environ.get("IP_POOL_LATENCY_EWMA_ALPHA", "0.3"))))
    # 按 db_path 分桶: 类是 mixin 全局唯一, 测试里多 Storage 实例指向不同
    # SQLite 文件, 单值类级缓存会把 A 库的快照喂给 B 库 (test_gateway 串扰实证)
    _snapshots: Dict[str, List[ProxyNode]] = {}
    _snapshot_index: Dict[str, Dict[str, int]] = {}
    _snapshot_ts: Dict[str, float] = {}
    _snapshot_data_version: Dict[str, int] = {}
    _snapshot_lock = threading.Lock()

    def _invalidate_node_cache(self):
        key = str(getattr(self, "db_path", "?"))
        cls = type(self)
        cls._snapshots.pop(key, None)
        cls._snapshot_index.pop(key, None)

    def _patch_snapshot_node(self, name: str, new_version: Optional[int] = None, **fields) -> None:
        """探活写路径的快照原位更新 (2026-12-03 性能根修)。

        update_probe_result 每 5 分钟 sweep 调 ~3400 次, 原来每次都
        _invalidate_node_cache() 全量击穿 —— sweep 的 ~14 分钟窗口内几乎每个
        acquire 都在 BINDING_WRITE_LOCK 内重建全表快照 (锁内耗时 = 全服务
        串行化天花板)。改为在已有快照上原位替换该节点对象并同步 data_version,
        快照存活期间 acquire 保持 O(1) 命中; 字段集覆盖探活写会改的全部列
        (status/latency/exit_ip/circuit/计次/tier/quality/tags/region/dead_since
        /next_probe_allowed_at/last_probed_at/last_probe_error)。节点不在快照
        (尚未建缓存/刚增删) 时退回全量失效, 语义与旧路径一致。

        正确性边界: 写路径钩子仍在【事务提交前】执行 (与全量失效同窗口),
        data_version 读侧校验兜底交错; 跨进程写的失效由 data_version 或 TTL
        兜底 —— 本方法只在提交本进程自己的探活写时同步版本, 不会掩盖他人写。
        """
        key = str(getattr(self, "db_path", "?"))
        cls = type(self)
        with cls._snapshot_lock:
            snap = cls._snapshots.get(key)
            if snap is None:
                cls._snapshot_index.pop(key, None)
                return  # 无缓存可 patch (懒建语义, 下一读自然全量加载)
            dv = new_version if new_version is not None else self._current_data_version()
            if dv < 0:
                cls._snapshots.pop(key, None)
                cls._snapshot_index.pop(key, None)
                return
            index = cls._snapshot_index.get(key)
            pos = index.get(name) if index is not None else None
            if pos is not None and 0 <= pos < len(snap) and snap[pos].name == name:
                match_idx = pos
            else:
                match_idx = next((i for i, n in enumerate(snap) if n.name == name), None)
                if match_idx is not None:
                    cls._snapshot_index[key] = {n.name: i for i, n in enumerate(snap)}
            if match_idx is None:
                # 快照里没有该节点 (新节点 upsert 后立即探活等) -> 保守全量失效
                cls._snapshots.pop(key, None)
                cls._snapshot_index.pop(key, None)
                return
            try:
                # 🔒 根因防线 (2026-12-03 tags 事故): model_copy(update=) 跳过
                # pydantic 校验, 喂错型不报错只产出坏模型 (tags 传 json 串 ->
                # node_isp 逐字符迭代, avoid_same_isp 静默失效)。patch 前先按
                # 目标类型校验一遍, 失败即保守全量失效回 DB 真值 —— 宁可击穿
                # 也不让坏模型驻留快照。
                validated = ProxyNode.model_validate({**snap[match_idx].model_dump(), **fields})
            except Exception:
                cls._snapshots.pop(key, None)
                cls._snapshot_index.pop(key, None)
                return
            snap[match_idx] = validated
            cls._snapshot_data_version[key] = dv

    def _current_data_version(self) -> int:
        """SQLite 页库变更计数值 (本连接提交不变, 其它连接提交必 +1)。

        2026-11-23 C1 根修消费端护栏: 写路径的失效钩子在【事务提交前】执行,
        写窗口内读线程可能把旧数据以新鲜时间戳写入缓存存活满 TTL —— 入口
        失效防不住这个交错 (根修需把 11 处失效全部移进 finally, 触碰面太大)。
        读侧校验 data_version: 缓存命中且版本号与建缓存时不符 -> 视为失效。
        其它进程 (gateway) 的写同样被本进程读到 -> 跨进程也能提前感知。"""
        return self._get_table_version("nodes")

    def list_nodes_snapshot(self) -> List[ProxyNode]:
        """全表快照 (缓存版): 排序与 list_nodes() 的 ORDER BY name 一致。

        供 router 热路径使用; 本进程写路径已接失效钩子。缓存挂类级按 db_path
        分桶: NodeStore 是 mixin, Storage 组合类在 api/gateway 各进程内为单例,
        类级即实例级语义且不侵入 __init__ 继承链。"""
        import time as _time
        cls = type(self)
        key = str(getattr(self, "db_path", "?"))
        now = _time.time()
        snap = cls._snapshots.get(key)
        if snap is not None and now - cls._snapshot_ts.get(key, 0.0) <= cls._SNAPSHOT_TTL:
            # C1 护栏: 其它连接 (本进程写线程/跨进程) 在建缓存后提交过 -> 失效
            dv = self._current_data_version()
            if dv >= 0 and dv != cls._snapshot_data_version.get(key, dv):
                cls._snapshots.pop(key, None)
                cls._snapshot_index.pop(key, None)
            else:
                return snap
        with cls._snapshot_lock:
            now = _time.time()
            snap = cls._snapshots.get(key)
            if snap is not None and now - cls._snapshot_ts.get(key, 0.0) <= cls._SNAPSHOT_TTL:
                # 2026-11-28 review P2: data_version 查询移出锁外做不了 (双检语义
                # 需要), 但与第一分支同样只做一次 DB roundtrip, 锁上排队仅在此处
                # —— 保持原样, 不再嵌套二次查询。
                dv = self._current_data_version()
                if dv >= 0 and dv != cls._snapshot_data_version.get(key, dv):
                    cls._snapshots.pop(key, None)
                    cls._snapshot_index.pop(key, None)
                else:
                    return snap  # 双检: 等锁期间另一线程已加载
            snap = sorted(self.list_nodes(), key=lambda n: n.name)
            cls._snapshots[key] = snap
            cls._snapshot_index[key] = {n.name: i for i, n in enumerate(snap)}
            cls._snapshot_ts[key] = now
            cls._snapshot_data_version[key] = self._current_data_version()
            return snap

    def upsert_node(self, node: ProxyNode):
        self._invalidate_node_cache()  # 写路径失效节点快照缓存
        with self._get_conn() as conn:
            conn.execute(_UPSERT_NODE_SQL, _node_upsert_params(node))

    def upsert_nodes(self, nodes: List[ProxyNode]) -> int:
        """批量 upsert —— **单连接单事务** (启动加载路径专用)。

        2026-12-05 可用性 review: upsert_node 每条一次 commit (fsync), 启动
        加载 1683 个 yaml 节点 = 1683 次提交, 实测 api 启动期 `:9100` 有
        **~35s 端口未监听窗口** (supervisor 早已报 RUNNING, 监控误判为健康)。
        executemany 后同一份数据只付一次 fsync; SQL 与参数序列化与单条路径
        共用 `_UPSERT_NODE_SQL/_node_upsert_params`, 语义逐字一致。
        """
        if not nodes:
            return 0
        self._invalidate_node_cache()
        with self._get_conn() as conn:
            conn.executemany(_UPSERT_NODE_SQL, [_node_upsert_params(n) for n in nodes])
        return len(nodes)

    def update_node_status(self, node_name: str, status: str):
        self._invalidate_node_cache()  # 写路径失效节点快照缓存
        with self._get_conn() as conn:
            conn.execute("""
                UPDATE nodes SET
                    status = ?,
                    circuit_state = ?,
                    -- 2026-11-15 review #5: 离开 dead (进入观察/恢复) 清锚点;
                    -- 2026-12-13 根修: dead -> half_open 试探期间保留 dead_since,
                    -- 防止复核失败回 dead 时倒计时清零导致永不冻结/驱逐。
                    dead_since = CASE WHEN ? NOT IN ('dead', 'half_open') THEN NULL ELSE dead_since END
                WHERE name = ?
            """, (status, status, status, node_name))

    def combine_status_and_record_event(
        self, node_name: str, status: str,
        from_state: str, reason: str
    ):
        """
        单事务内「状态迁移 + 熔断事件」原子写 (四轮 review P1/P2)。

        P1: prober HALF_OPEN canary 之前是 update_node_status + record_circuit_event
        两次独立写, 事件行可能在中间状态读窗里与实际状态不符。
        P2: update_node_status 的 UPDATE 无 DISABLED 守卫 —— sweep 快照过期窗口里
        管理员刚 disable 的节点会被 HALF_OPEN 无条件覆盖, 违反管理意图 (与
        upsert CASE guard / sweep filter / update_probe_result 重读评估并列为
        DISABLED 第四条防线)。本方法用 CASE guard 保证只有「当前仍为 from_state」
        的行才迁移; DISABLED / 已被并发改态的节点不写、不发事件。
        """
        self._invalidate_node_cache()  # 写路径失效节点快照缓存
        updated = False
        now_str = datetime.now().isoformat()
        with self._get_conn() as conn:
            with self._immediate_txn(conn):
                cur = conn.execute("""
                    UPDATE nodes SET
                        status = ?,
                        circuit_state = ?,
                        dead_since = CASE WHEN ? NOT IN ('dead', 'half_open') THEN NULL ELSE dead_since END
                    WHERE name = ? AND status = ?
                """, (status, status, status, node_name, from_state))
                if cur.rowcount:
                    updated = True
                    row = conn.execute("SELECT region FROM nodes WHERE name = ?", (node_name,)).fetchone()
                    self._incr_circuit_transition(conn, row["region"] if row else "unknown", from_state, status)
        if updated:
            with self._get_telemetry_conn() as tconn:
                tconn.execute("""
                    INSERT INTO circuit_events (node_name, from_state, to_state, reason, created_at)
                    VALUES (?, ?, ?, ?, ?)
                """, (node_name, from_state, status, reason, now_str))

    def update_probe_result(self, res: ProbeResult, force: bool = False) -> Tuple[ProbeResult, Optional[CircuitEvent]]:
        """
        Records probe history and evaluates circuit breaker transition.
        Returns: (res, optional_circuit_event_if_transitioned)

        2026-12-03 性能根修: 探活写不再全量击穿快照 (sweep ~3400 次/轮 × 每次
        全表重建 = acquire 在写锁内反复 O(n) 重建)。事务提交后用 _patch_snapshot_node
        原位更新该节点, 字段集见该方法 docstring; 提交前仍先记录快照存在性,
        提交失败则维持旧快照 (数据未被改写, 不需要失效)。"""
        now_str = datetime.now().isoformat()
        transition_event: Optional[CircuitEvent] = None
        drift_labels: Optional[Dict[str, str]] = None
        should_record_probe = False
        state_changed = False
        new_ver: Optional[int] = None

        with self._get_conn() as conn:
            with self._immediate_txn(conn):
                row = conn.execute("SELECT * FROM nodes WHERE name = ?", (res.node_name,)).fetchone()
                if not row:
                    return res, None
                node = self._row_to_node(row)
                old_state = node.status

                if res.success:
                    prev_stable = (old_state == HealthStatus.HEALTHY.value
                                   and node.consecutive_successes >= 2)
                    should_record_probe = not (
                        prev_stable and random.random() >= self.PROBE_HISTORY_SAMPLE_RATE
                    )
                else:
                    should_record_probe = True

                row_tags = json.loads(row["tags"]) if row["tags"] else []
                if old_state == HealthStatus.DISABLED.value:
                    return res, None
                if "frozen" in row_tags and not force:
                    return res, None
                if "frozen" in row_tags and force and res.success:
                    row_tags = [tag for tag in row_tags if tag != "frozen"]

                new_fails = 0 if res.success else (node.consecutive_failures + 1)
                new_succs = (node.consecutive_successes + 1) if res.success else 0

                guard_blocked = False
                guard_reason = ""
                if not res.success and old_state == HealthStatus.DEGRADED.value:
                    allowed, guard_reason = CircuitBreaker.allow_trip(node, conn)
                    guard_blocked = not allowed

                new_state, reason, next_allowed = CircuitBreaker.evaluate(
                    node=node,
                    success=res.success,
                    latency_ms=res.latency_ms,
                    error=res.error,
                    consecutive_successes=new_succs,
                    conn=conn,
                    allow_flap_trip=not guard_blocked,
                )

                if guard_blocked and new_state == HealthStatus.DEAD.value:
                    new_state = HealthStatus.DEGRADED.value
                    reason = f"{guard_reason}: {reason[:40]}"
                elif (not res.success and new_state == HealthStatus.DEAD.value
                        and old_state not in (HealthStatus.DEAD.value, HealthStatus.HALF_OPEN.value)):
                    allowed, guard_reason = CircuitBreaker.allow_trip(node, conn)
                    if not allowed:
                        new_state = HealthStatus.DEGRADED.value
                        reason = f"{guard_reason}: {reason[:40]}"

                next_allowed_str = next_allowed.isoformat() if next_allowed else None
                cur_lat = res.latency_ms if res.success else node.latency_ms
                cur_ip = res.exit_ip if res.success else node.exit_ip
                q_score, q_tier, _ = IPQualityEvaluator.evaluate_node(
                    tags=node.tags,
                    egress_type=node.egress_type,
                    latency_ms=cur_lat,
                    status=new_state,
                    consecutive_failures=new_fails,
                    exit_ip=cur_ip,
                    configured_tier=node.configured_tier
                )

                # §110: 平滑延迟 —— 只在成功探测推进; 失败轮保留上一个可信值,
                # 避免把 0/超时值灌进 EWMA。首个样本直接取实测值。
                cur_ewma = node.latency_ewma
                if res.success and res.latency_ms and res.latency_ms > 0:
                    alpha = self.LATENCY_EWMA_ALPHA
                    base = cur_ewma if (cur_ewma and cur_ewma > 0) else res.latency_ms
                    cur_ewma = round(alpha * res.latency_ms + (1.0 - alpha) * base, 1)

                if res.success:
                    from core.ban import refresh_isp_tag
                    updated_node = refresh_isp_tag(node, res.exit_ip)
                    new_tags = updated_node.tags if updated_node else node.tags
                    if force and "frozen" in new_tags:
                        new_tags = [tag for tag in new_tags if tag != "frozen"]
                    new_region, new_provider_region = node.region, node.provider_region
                    probe_region = region_from_country(res.country_code)
                    cur_region_norm = (node.region or "").strip().lower()
                    probe_region_norm = (probe_region or "").strip().lower()
                    tags_lower = {str(t).strip().lower() for t in (node.tags or []) if t}
                    hard_locked = bool(tags_lower & {"geo-locked", "region-override"})
                    unclassified_locked = bool(tags_lower & _GEO_LOCKED_TAGS) or any(
                        t == "geo-fixed" or t.endswith("-geo-fixed") for t in tags_lower
                    )
                    can_auto_fix = (
                        ("genproxy" in tags_lower and not hard_locked)
                        or (cur_region_norm in _UNCLASSIFIED_REGIONS and not unclassified_locked)
                    )
                    if (
                        probe_region
                        and probe_region_norm not in _UNCLASSIFIED_REGIONS
                        and not regions_match(node.region, probe_region)
                        and can_auto_fix
                    ):
                        new_region = probe_region
                        new_provider_region = probe_region
                        if "geo-fixed" not in new_tags:
                            new_tags = list(new_tags) + ["geo-fixed"]
                        drift_labels = {"from": node.region or "unknown", "to": probe_region}
                    conn.execute("""
                        UPDATE nodes SET
                            exit_ip = ?,
                            latency_ms = ?,
                            latency_ewma = ?,
                            status = ?,
                            circuit_state = ?,
                            fail_count = 0,
                            consecutive_failures = ?,
                            consecutive_successes = ?,
                            next_probe_allowed_at = ?,
                            last_probed_at = ?,
                            tier = ?,
                            quality_score = ?,
                            tags = ?,
                            region = ?,
                            provider_region = ?,
                            dead_since = NULL,
                            last_probe_error = NULL
                        WHERE name = ?
                    """, (
                        res.exit_ip, res.latency_ms, cur_ewma, new_state, new_state,
                        new_fails, new_succs, next_allowed_str, now_str,
                        q_tier, q_score,
                        json.dumps(new_tags, ensure_ascii=False),
                        new_region, new_provider_region,
                        res.node_name
                    ))
                else:
                    dead_since_val = (node.dead_since or now_str) if new_state == HealthStatus.DEAD.value else None
                    conn.execute("""
                        UPDATE nodes SET
                            fail_count = fail_count + 1,
                            status = ?,
                            circuit_state = ?,
                            consecutive_failures = ?,
                            consecutive_successes = ?,
                            next_probe_allowed_at = ?,
                            last_probed_at = ?,
                            tier = ?,
                            quality_score = ?,
                            dead_since = ?,
                            last_probe_error = ?
                        WHERE name = ?
                    """, (
                        new_state, new_state, new_fails, new_succs,
                        next_allowed_str, now_str,
                        q_tier, q_score, dead_since_val,
                        (res.error or "")[:120] or None, res.node_name
                    ))

                if old_state != new_state:
                    state_changed = True
                    eff_region = new_region if res.success else node.region
                    self._incr_circuit_transition(conn, eff_region or "unknown", old_state, new_state)

                ver_row = conn.execute(
                    "SELECT version FROM table_versions WHERE table_name = 'nodes'"
                ).fetchone()
                new_ver = int(ver_row[0]) if ver_row else 0

        # Construct transition_event & patch in-memory snapshot immediately after hot commit
        # so cold telemetry errors never drop self-healing rehome or desync snapshots.
        if state_changed:
            transition_event = CircuitEvent(
                id=None,
                node_name=res.node_name,
                from_state=old_state,
                to_state=new_state,
                reason=reason,
                created_at=now_str,
            )

        ds_patch = None if res.success else dead_since_val

        patch_fields = dict(
            status=new_state,
            circuit_state=new_state,
            fail_count=0 if res.success else node.fail_count + 1,
            consecutive_failures=new_fails,
            consecutive_successes=new_succs,
            next_probe_allowed_at=next_allowed_str,
            last_probed_at=now_str,
            tier=q_tier,
            quality_score=q_score,
            latency_ewma=cur_ewma,
            last_probe_error=(res.error or "")[:120] or None,
        )
        if res.success:
            patch_fields["latency_ms"] = res.latency_ms
            patch_fields.update(
                exit_ip=res.exit_ip,
                tags=list(new_tags) if isinstance(new_tags, list) else new_tags,
                region=new_region,
                provider_region=new_provider_region,
                dead_since=None,
            )
        else:
            patch_fields.update(
                dead_since=ds_patch,
                last_probe_error=(res.error or "")[:120] or None,
            )

        self._patch_snapshot_node(res.node_name, new_version=new_ver, **patch_fields)

        # Cold telemetry & metrics are best-effort: never fail or trigger hot retry after commit.
        if should_record_probe or state_changed:
            try:
                with self._get_telemetry_conn() as tconn:
                    if should_record_probe:
                        tconn.execute("""
                            INSERT INTO probe_history (node_name, success, exit_ip, latency_ms, error, probed_at)
                            VALUES (?, ?, ?, ?, ?, ?)
                        """, (res.node_name, 1 if res.success else 0, res.exit_ip, res.latency_ms, res.error, now_str))
                    if state_changed:
                        cur = tconn.execute("""
                            INSERT INTO circuit_events (node_name, from_state, to_state, reason, created_at)
                            VALUES (?, ?, ?, ?, ?)
                        """, (res.node_name, old_state, new_state, reason, now_str))
                        if transition_event is not None:
                            transition_event.id = cur.lastrowid
            except Exception as tele_err:
                logging.getLogger("tetherpool.storage").warning(
                    "Telemetry write failed for %s (hot state preserved): %s", res.node_name, tele_err
                )

        if drift_labels:
            try:
                self.incr_metric("ip_pool_region_drift_fixed_total", drift_labels)
            except Exception as metric_err:
                logging.getLogger("tetherpool.storage").warning(
                    "Drift metric update failed for %s: %s", res.node_name, metric_err
                )

        return res, transition_event

    def get_node(self, name: str) -> Optional[ProxyNode]:
        with self._get_conn() as conn:
            row = conn.execute("SELECT * FROM nodes WHERE name = ?", (name,)).fetchone()
            if row:
                return self._row_to_node(row)
        return None

    def list_nodes(
        self,
        region: Optional[str] = None,
        egress_type: Optional[str] = None,
        status: Optional[str] = None,
        tier: Optional[str] = None
    ) -> List[ProxyNode]:
        query = "SELECT * FROM nodes WHERE 1=1"
        params = []
        if egress_type:
            query += " AND egress_type = ?"
            params.append(egress_type)
        if status:
            query += " AND status = ?"
            params.append(status)
        if tier:
            query += " AND tier = ?"
            params.append(tier)
        query += " ORDER BY name ASC"

        with self._get_conn() as conn:
            rows = conn.execute(query, params).fetchall()
            nodes = [self._row_to_node(r) for r in rows]

        region_filter = (region or "").strip()
        if region_filter:
            nodes = [n for n in nodes if regions_match(region_filter, n.region)]
        return nodes

    def list_nodes_by_names(self, names: Sequence[str]) -> List[ProxyNode]:
        """Fetch only the given node names (ORDER BY name for determinism).

        2026-12-10 §108: /v1/export/clash serves a cached generation and only needs
        to re-check that generation's ~30 members are still servable. This keeps
        that check off the 1600-row full-table scan the route used to do per poll.
        """
        if not names:
            return []
        placeholders = ",".join("?" for _ in names)
        with self._get_conn() as conn:
            rows = conn.execute(
                f"SELECT * FROM nodes WHERE name IN ({placeholders}) ORDER BY name ASC",
                tuple(names),
            ).fetchall()
            return [self._row_to_node(r) for r in rows]

    def reset_node_circuit(self, node_name: str) -> bool:
        """Manual operator reset of a tripped node back to healthy"""
        self._invalidate_node_cache()  # 写路径失效节点快照缓存
        node = self.get_node(node_name)
        if not node:
            return False
        with self._get_conn() as conn:
            conn.execute("""
                UPDATE nodes SET
                    status = 'healthy',
                    circuit_state = 'healthy',
                    fail_count = 0,
                    consecutive_failures = 0,
                    next_probe_allowed_at = NULL,
                    dead_since = NULL
                WHERE name = ?
            """, (node_name,))
        self.record_circuit_event(node_name, node.status, "healthy", "operator_manual_reset")
        return True

    def list_dead_since_before(self, iso_cutoff: str) -> List[ProxyNode]:
        """连续 DEAD 且 dead_since 早于 cutoff 的节点 (janitor 候选集)。"""
        with self._get_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM nodes WHERE status = 'dead' AND dead_since IS NOT NULL "
                "AND dead_since <= ? ORDER BY dead_since ASC", (iso_cutoff,)).fetchall()
            return [self._row_to_node(r) for r in rows]

    # 2026-12-05: thaw_seconds 给定时同时写入解冻复核时刻 (next_probe_allowed_at),
    # janitor 到期解冻后由下一次全量轮真正探一次 —— 比例冻结 (见 api/server.py
    # JANITOR_RATIO_*) 用; 不传则维持原语义 (永久冻结, 等人工 revive)。
    def freeze_node(self, node_name: str, thaw_seconds: Optional[float] = None) -> bool:
        """冻结: tags 加 frozen + status 保持 dead (探活降频由 prober 按标签识别,
        分配本就排除 DEAD)。幂等。
        2026-11-15 review P2: 快照与写入之间节点可能被 revive/enable 成
        UNPROBED —— 状态复检不过就不冻 (否则活节点被 frozen 标签挡出探活)。
        2026-11-19 review P3: 复检+写入合入同一 IMMEDIATE 事务, UPDATE 带
        status='dead' 条件 —— 消除"读旧快照判 dead, 写前被并发救活又被盖回
        dead+frozen"的状态腐坏窗口 (frozen 标签会挡住非强制探活, 卡死到人工 revive)。"""
        self._invalidate_node_cache()  # 写路径失效节点快照缓存
        with self._get_conn() as conn:
            with self._immediate_txn(conn):
                row = conn.execute("SELECT status, tags FROM nodes WHERE name = ?",
                                   (node_name,)).fetchone()
                if not row:
                    return False
                if row["status"] != HealthStatus.DEAD.value:
                    return False
                tags = json.loads(row["tags"] or "[]")
                newly_frozen = "frozen" not in tags
                if newly_frozen:
                    tags.append("frozen")
                thaw_at = None
                if thaw_seconds is not None:
                    thaw_at = (datetime.now() + timedelta(seconds=float(thaw_seconds))).isoformat()
                if thaw_at is not None:
                    cur = conn.execute(
                        "UPDATE nodes SET tags = ?, circuit_state = ?, next_probe_allowed_at = ? "
                        "WHERE name = ? AND status = ?",
                        (json.dumps(tags), HealthStatus.DEAD.value, thaw_at,
                         node_name, HealthStatus.DEAD.value))
                else:
                    cur = conn.execute(
                        "UPDATE nodes SET tags = ?, circuit_state = ? WHERE name = ? AND status = ?",
                        (json.dumps(tags), HealthStatus.DEAD.value,
                         node_name, HealthStatus.DEAD.value))
                if cur.rowcount == 0:
                    return False
        if newly_frozen:
            self.record_circuit_event(node_name, "dead", "dead", "janitor_frozen_dead_24h")
        return True

    def unfreeze_node(self, node_name: str) -> bool:
        '''解冻复核: 去掉 frozen 标签 + 清退避锚点, 让下一次全量轮真正探一次。
        状态保持 dead —— 失败由断路器重新冷却, 成功则 update_probe_result 正常
        转健康。幂等 (无 frozen 标签返回 False)。'''
        self._invalidate_node_cache()
        with self._get_conn() as conn:
            with self._immediate_txn(conn):
                row = conn.execute("SELECT tags FROM nodes WHERE name = ?",
                                   (node_name,)).fetchone()
                if not row:
                    return False
                tags = json.loads(row["tags"] or "[]")
                if "frozen" not in tags:
                    return False
                conn.execute(
                    "UPDATE nodes SET tags = ?, next_probe_allowed_at = NULL WHERE name = ?",
                    (json.dumps([t for t in tags if t != "frozen"]), node_name))
        self.record_circuit_event(node_name, "dead", "dead", "janitor_thaw_recheck")
        return True

    def list_frozen_due(self) -> List[str]:
        '''冻结到期需解冻复核的节点 (freeze_node(thaw_seconds=...) 写入时刻)。'''
        now_str = datetime.now().isoformat()
        with self._get_conn() as conn:
            rows = conn.execute(
                "SELECT name FROM nodes WHERE tags LIKE ? "
                "AND next_probe_allowed_at IS NOT NULL AND next_probe_allowed_at <= ?",
                ('%"frozen"%', now_str)).fetchall()
        return [r["name"] for r in rows]

    def list_chronic_failed(self, window_days: int = 7, min_probes: int = 200,
                            max_ok_ratio: float = 0.30) -> List[str]:
        '''历史成功率判据 (2026-12-05 补 janitor 锚点失效): dead_since 会被单次
        成功清零, 抖动节点永远到不了 24h 冻结 / 7d 驱逐 (实测 frozen=0、墓碑表
        未建)。探活事实必须与"连续 dead 时长"解耦, 故按 probe_history 近
        window_days 的逐节点成功率兜底 (冷遥测库查询)。'''
        cutoff = (datetime.now() - timedelta(days=window_days)).isoformat()
        with self._get_telemetry_conn() as conn:
            rows = conn.execute(
                "SELECT node_name, COUNT(*) AS n, "
                "SUM(CASE WHEN success = 1 THEN 1 ELSE 0 END) AS ok "
                "FROM probe_history WHERE probed_at >= ? "
                "GROUP BY node_name HAVING n >= ?",
                (cutoff, min_probes)).fetchall()
        return [r["node_name"] for r in rows
                if (r["ok"] or 0) * 1.0 / r["n"] < max_ok_ratio]

    def get_stats(self) -> PoolStats:
        with self._get_conn() as conn:
            agg = conn.execute("""
                SELECT
                    COUNT(*) AS total,
                    COALESCE(SUM(CASE WHEN status = 'healthy' THEN 1 ELSE 0 END), 0) AS healthy,
                    COALESCE(SUM(CASE WHEN status = 'degraded' THEN 1 ELSE 0 END), 0) AS degraded,
                    COALESCE(SUM(CASE WHEN status = 'dead' THEN 1 ELSE 0 END), 0) AS dead,
                    COALESCE(SUM(CASE WHEN status = 'unprobed' THEN 1 ELSE 0 END), 0) AS unprobed,
                    COALESCE(SUM(CASE WHEN egress_type = 'warp_ipv6' THEN 1 ELSE 0 END), 0) AS warp_v6,
                    COALESCE(SUM(CASE WHEN egress_type = 'native_ipv4' THEN 1 ELSE 0 END), 0) AS nat_v4,
                    COALESCE(SUM(CASE WHEN egress_type = 'native_ipv6' THEN 1 ELSE 0 END), 0) AS nat_v6,
                    COALESCE(SUM(CASE WHEN egress_type = 'clash_proxy' THEN 1 ELSE 0 END), 0) AS clash_proxy,
                    AVG(CASE WHEN status != 'dead' THEN quality_score ELSE NULL END) AS avg_score
                FROM nodes
            """).fetchone()
            total = agg["total"] or 0
            healthy = agg["healthy"] or 0
            degraded = agg["degraded"] or 0
            dead = agg["dead"] or 0
            unprobed = agg["unprobed"] or 0
            warp_v6 = agg["warp_v6"] or 0
            nat_v4 = agg["nat_v4"] or 0
            nat_v6 = agg["nat_v6"] or 0
            clash_proxy = agg["clash_proxy"] or 0
            avg_score = float(agg["avg_score"]) if agg["avg_score"] is not None else 50.0

            regions = {}
            for row in conn.execute("SELECT region, COUNT(*) as c FROM nodes GROUP BY region").fetchall():
                regions[row["region"]] = row["c"]

            tier_dist = {}
            for row in conn.execute("SELECT tier, COUNT(*) as c FROM nodes GROUP BY tier").fetchall():
                tier_dist[row["tier"] or "standard"] = row["c"]

            return PoolStats(
                total_nodes=total,
                healthy_nodes=healthy,
                degraded_nodes=degraded,
                dead_nodes=dead,
                unprobed_nodes=unprobed,
                warp_ipv6_count=warp_v6,
                native_ipv4_count=nat_v4,
                native_ipv6_count=nat_v6,
                clash_proxy_count=clash_proxy,
                region_distribution=regions,
                tier_distribution=tier_dist,
                average_quality_score=round(avg_score, 1)
            )

    def record_tombstone(self, node_name: str, reason: str):
        """驱逐登记: node_tombstones 表防 yaml 重载/自上报复活。"""
        with self._get_conn() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS node_tombstones (
                    node_name TEXT PRIMARY KEY,
                    reason TEXT,
                    created_at TEXT
                )
            """)
            conn.execute(
                "INSERT INTO node_tombstones (node_name, reason, created_at) VALUES (?, ?, ?) "
                "ON CONFLICT(node_name) DO UPDATE SET reason = excluded.reason",
                (node_name, reason, datetime.now().isoformat()))

    def get_tombstones(self) -> set:
        # 2026-11-15 review: fail-OPEN 会把驱逐节点当复活候选 —— 只容忍缺表
        # (未写入过任何 tombstone 的正常态), 其他错误 (locked/disk) 必须炸响。
        try:
            with self._get_conn() as conn:
                return {r[0] for r in conn.execute("SELECT node_name FROM node_tombstones").fetchall()}
        except sqlite3.OperationalError as e:
            if "no such table" in str(e):
                return set()
            raise

    def list_tombstones(self, limit: int = 50) -> List[Dict[str, Any]]:
        """List recent evicted node tombstones newest-first; tolerates absent table."""
        bounded_limit = max(1, min(int(limit), 500))
        try:
            with self._get_conn() as conn:
                rows = conn.execute(
                    "SELECT node_name, reason, created_at FROM node_tombstones "
                    "ORDER BY created_at DESC, node_name ASC LIMIT ?",
                    (bounded_limit,),
                ).fetchall()
                return [
                    {
                        "name": row[0],
                        "reason": row[1] or "",
                        "evicted_at": row[2] or "",
                    }
                    for row in rows
                ]
        except sqlite3.OperationalError as e:
            if "no such table" in str(e):
                return []
            raise

    def revive_tombstoned(self, node_name: str) -> bool:
        """人工复活: 清 tombstone (管理员判断节点真的回来了)。"""
        with self._get_conn() as conn:
            # 表是 record_tombstone 惰性建的: 从未写过 tombstone 的库直接 DELETE
            # 会 no such table (2026-11-15 review #4)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS node_tombstones (
                    node_name TEXT PRIMARY KEY,
                    reason TEXT,
                    created_at TEXT
                )
            """)
            cur = conn.execute("DELETE FROM node_tombstones WHERE node_name = ?", (node_name,))
            return cur.rowcount > 0

    def mark_nodes_missing_as_dead(self, keep_names: List[str]) -> List[str]:
        """
        Marks registry nodes absent from the authoritative inventory as DEAD.
        Excludes dynamic API-managed nodes (tagged 'api_managed') from being marked dead.

        Deliberately non-destructive: bindings stay intact and the existing self-healing
        path re-homes them to healthy nodes. Hard deletion is only performed when the
        operator explicitly opts in (see `prune_nodes_except`).
        """
        self._invalidate_node_cache()  # 写路径失效节点快照缓存
        with self._get_conn() as conn:
            # 读改写原子化 (2026-11-15 review storage#2): SELECT 基线与批量
            # UPDATE 曾跨事务, 探活成功可在两步之间把节点救活, 随后被本方法
            # 用陈旧基线无条件的 UPDATE 盖回 dead。加 status != 'dead' 条件,
            # 只标记仍非 dead 的节点 (且 COALESCE 保锚点)。
            with self._immediate_txn(conn):
                existing = [
                    r["name"] for r in conn.execute(
                        "SELECT name FROM nodes WHERE tags NOT LIKE '%\"api_managed\"%'"
                    ).fetchall()
                ]
                keep = set(keep_names)
                stale = [n for n in existing if n not in keep]
                if not stale:
                    return []
                placeholders = ",".join("?" * len(stale))
                # 2026-11-15 review #2: 非探活路径落 DEAD 也必须写 dead_since 锚点,
                # 否则续期分支永远保留 NULL —— 这批节点永远进不了冻结/驱逐倒计时
                conn.execute(
                    f"UPDATE nodes SET status = ?, circuit_state = ?, "
                    f"dead_since = COALESCE(dead_since, ?) "
                    f"WHERE status != 'dead' AND name IN ({placeholders})",
                    [HealthStatus.DEAD.value, HealthStatus.DEAD.value,
                     datetime.now().isoformat(), *stale]
                )
                return stale

    def prune_nodes_except(self, keep_names: List[str]) -> List[str]:
        """
        Removes nodes absent from the authoritative inventory along with their bindings.
        Excludes dynamic API-managed nodes (tagged 'api_managed') from being pruned.
        Returns the pruned node names. Callers must validate `keep_names` first.

        2026-11-15 review P1: 与 delete_node 同理, 被清节点的绑定必须推进
        epoch + 落 change 行, 否则下游 reconcile 看不到这批释放。
        """
        self._invalidate_node_cache()  # 写路径失效节点快照缓存
        now_str = datetime.now().isoformat()
        with self._get_conn() as conn:
            with self._immediate_txn(conn):
                existing = [
                    r["name"] for r in conn.execute(
                        "SELECT name FROM nodes WHERE tags NOT LIKE '%\"api_managed\"%'"
                    ).fetchall()
                ]
                stale = [n for n in existing if n not in set(keep_names)]
                if not stale:
                    return []
                orphaned = [
                    (r["service"], r["account_id"], r["node_name"])
                    for r in conn.execute(
                        "SELECT service, account_id, node_name FROM account_allocations "
                        f"WHERE node_name IN ({','.join('?' * len(stale))})",
                        stale,
                    ).fetchall()
                ]
                placeholders = ",".join("?" * len(stale))
                conn.execute(f"DELETE FROM account_allocations WHERE node_name IN ({placeholders})", stale)
                conn.execute(f"DELETE FROM nodes WHERE name IN ({placeholders})", stale)
                if orphaned:
                    touched = {s for s, _, _ in orphaned}
                    epoch = self._advance_binding_epochs(conn, touched, now_str)
                    for service, account_id, node_name in orphaned:
                        conn.execute("""
                            INSERT INTO binding_changes
                                (service, epoch, account_id, from_node, to_node, reason, created_at)
                            VALUES (?, ?, ?, ?, NULL, 'node_pruned_binding_orphaned', ?)
                        """, (service, epoch[service], account_id, node_name, now_str))
                return stale

    def delete_node(self, name: str, prune_bindings: bool = True) -> bool:
        """
        Deletes a single node by name.
        If prune_bindings is True, also deletes any attached allocations and leases.
        Returns True if the node existed and was deleted, False otherwise.

        2026-11-15 review P1: 被删节点上的绑定必须推进 epoch 并落 change 行
        (to_node=NULL), 否则下游 reconcile 永远不知道这些账户已失效 —— 正是
        R5b 要防的 "N 个账户挂在已消失出口" 故障类。janitor 驱逐路径
        (api/server.py) 在调用本方法前已先 rehome, 这里兜的是剩余绑定。
        """
        self._invalidate_node_cache()  # 写路径失效节点快照缓存
        now_str = datetime.now().isoformat()
        with self._get_conn() as conn:
            with self._immediate_txn(conn):
                cur = conn.execute("SELECT 1 FROM nodes WHERE name = ?", (name,)).fetchone()
                if not cur:
                    return False
                orphaned: List[tuple] = []
                if prune_bindings:
                    orphaned = [
                        (r["service"], r["account_id"], r["node_name"])
                        for r in conn.execute(
                            "SELECT service, account_id, node_name FROM account_allocations "
                            "WHERE node_name = ?", (name,)
                        ).fetchall()
                    ]
                    conn.execute("DELETE FROM account_allocations WHERE node_name = ?", (name,))
                conn.execute("DELETE FROM nodes WHERE name = ?", (name,))
                if orphaned:
                    touched = {s for s, _, _ in orphaned}
                    epoch = self._advance_binding_epochs(conn, touched, now_str)
                    for service, account_id, node_name in orphaned:
                        conn.execute("""
                            INSERT INTO binding_changes
                                (service, epoch, account_id, from_node, to_node, reason, created_at)
                            VALUES (?, ?, ?, ?, NULL, 'node_deleted_binding_orphaned', ?)
                        """, (service, epoch[service], account_id, node_name, now_str))
                return True

    def list_nodes_by_domain(self, fault_domain: str) -> List[ProxyNode]:
        """All nodes sharing a failure domain: explicit `fault_domain` or their connection host."""
        with self._get_conn() as conn:
            rows = conn.execute("""
                SELECT * FROM nodes
                WHERE fault_domain = ? OR (fault_domain = '' AND host = ?)
                ORDER BY name ASC
            """, (fault_domain, fault_domain)).fetchall()
            return [self._row_to_node(r) for r in rows]

    def domain_status_counts(self, fault_domain: str) -> Dict[str, int]:
        """Per-status node counts inside one failure domain (for quorum/alarm policy)."""
        with self._get_conn() as conn:
            rows = conn.execute("""
                SELECT status, COUNT(*) AS c FROM nodes
                WHERE fault_domain = ? OR (fault_domain = '' AND host = ?)
                GROUP BY status
            """, (fault_domain, fault_domain)).fetchall()
            return {
                nr["status"]: nr["c"] for nr in rows
            }

    def mark_domain_dead(self, fault_domain: str, reason: str = "failure_domain_isolation") -> Tuple[List[ProxyNode], Optional[CircuitEvent]]:
        """
        Marks every non-dead node sharing a failure domain as DEAD in one sweep (single
        transaction, single circuit event) instead of N independent per-node trips.
        Returns (affected_nodes, domain_event).
        """
        self._invalidate_node_cache()  # 写路径失效节点快照缓存
        now = datetime.now()
        cooldown_sec = CircuitBreaker.compute_cooldown(2)  # baseline ~60s domain cooldown
        next_allowed = (now + timedelta(seconds=cooldown_sec)).isoformat()
        now_str = now.isoformat()

        with self._get_conn() as conn:
            # 读改写原子化 (2026-11-15 review storage#2): SELECT 快照与 UPDATE
            # 之间探活可能把节点救活, UPDATE 用陈旧基线盖回 dead。
            # UPDATE 自带 status != 'dead' 条件兜底, 快照 affected 仅用于返回值
            # 与事件计数 (标签为 domain 级, 个别漂移可接受)。
            with self._immediate_txn(conn):
                rows = conn.execute("""
                    SELECT * FROM nodes
                    WHERE (fault_domain = ? OR (fault_domain = '' AND host = ?))
                      AND status != ?
                    ORDER BY name ASC
                """, (fault_domain, fault_domain, HealthStatus.DEAD.value)).fetchall()
                affected = [self._row_to_node(r) for r in rows]
                if not affected:
                    return [], None

                names = [n.name for n in affected]
                placeholders = ",".join("?" * len(names))
                # 2026-11-15 review #2: 域级隔离落 DEAD 同样要写 dead_since 锚点
                conn.execute(
                    f"UPDATE nodes SET status = ?, circuit_state = ?, consecutive_failures = MAX(consecutive_failures, 2), "
                    f"consecutive_successes = 0, next_probe_allowed_at = ?, last_probed_at = ?, "
                    f"dead_since = COALESCE(dead_since, ?) WHERE status != 'dead' AND name IN ({placeholders})",
                    [HealthStatus.DEAD.value, HealthStatus.DEAD.value, next_allowed, now_str,
                     now_str, *names]
                )
        with self._get_telemetry_conn() as tconn:
            cur = tconn.execute("""
                INSERT INTO circuit_events (node_name, from_state, to_state, reason, created_at)
                VALUES (?, 'domain_healthy', 'dead', ?, ?)
            """, (fault_domain, f"{reason}_{len(affected)}_listeners", now_str))
            event = CircuitEvent(
                id=cur.lastrowid,
                node_name=fault_domain,
                from_state="domain_healthy",
                to_state=HealthStatus.DEAD.value,
                reason=f"{reason}_{len(affected)}_listeners",
                created_at=now_str
            )
        return affected, event

    def update_node(self, name: str, updates: Dict[str, Any]) -> Optional[ProxyNode]:
        """
        Updates specific fields of a node by name.
        Supported fields: host, port, protocol, region, egress_type, tags, weight,
        status, circuit_state, tier, configured_tier, relay_mode, relay_hop_node,
        quality_score, fault_domain, provider_region, self_reported_at.
        Automatically synchronizes circuit_state with status and records circuit transition audit event.
        """
        self._invalidate_node_cache()  # 写路径失效节点快照缓存
        if not updates:
            return self.get_node(name)

        allowed_fields = {
            "host", "port", "protocol", "region", "egress_type", "tags",
            "weight", "status", "circuit_state", "tier", "configured_tier",
            "relay_mode", "relay_hop_node", "quality_score",
            "fault_domain", "provider_region", "self_reported_at",
            "dead_since",
            # 断路器计数与退避锚点 (2026-11-19 review P1): enable_node/revive_node
            # 传这三个键做真正的"新鲜重启"; 旧白名单静默丢弃导致复活节点带着
            # 陈旧 fail_count 重启, 一次 hiccup 退避直接钉到 2**stale 上限。
            "consecutive_failures", "consecutive_successes", "next_probe_allowed_at",
        }
        valid_updates = {k: v for k, v in updates.items() if k in allowed_fields}
        dropped = sorted(set(updates) - set(valid_updates))
        if dropped:
            # 2026-11-19 review P1: 静默丢键是陷阱 —— 非白名单键一律告警可见
            print(f"[storage] update_node({name}): ignored non-whitelisted keys: {dropped}")
        if not valid_updates:
            return self.get_node(name)

        # Synchronize status and circuit_state to prevent split-brain state machine
        if "status" in valid_updates and "circuit_state" not in valid_updates:
            valid_updates["circuit_state"] = valid_updates["status"]
        elif "circuit_state" in valid_updates and "status" not in valid_updates:
            valid_updates["status"] = valid_updates["circuit_state"]

        # Convert tags to json if provided as list
        if "tags" in valid_updates and isinstance(valid_updates["tags"], list):
            valid_updates["tags"] = json.dumps(valid_updates["tags"])

        now_str = datetime.now().isoformat()
        with self._get_conn() as conn:
            # 读改写原子化 (2026-11-15 review storage#1): get_node + UPDATE 曾是
            # 两个独立事务 —— janitor freeze 读 tags=[a], 并发探活成功提交
            # tags=[a,isp=x], freeze 再写 tags=[a,frozen] 会静默丢掉 isp=x。
            with self._immediate_txn(conn):
                row = conn.execute("SELECT * FROM nodes WHERE name = ?", (name,)).fetchone()
                if not row:
                    return None
                current_node = self._row_to_node(row)

                set_clauses = [f"{k} = ?" for k in valid_updates.keys()]
                values = list(valid_updates.values())
                values.append(name)
                cur = conn.execute(
                    f"UPDATE nodes SET {', '.join(set_clauses)} WHERE name = ?",
                    values
                )
                if cur.rowcount == 0:
                    return None

                status_changed = bool("status" in valid_updates and current_node.status != valid_updates["status"])
                if status_changed:
                    self._incr_circuit_transition(
                        conn, valid_updates.get("region") or current_node.region or "unknown",
                        current_node.status, valid_updates["status"]
                    )
    
        if status_changed:
            with self._get_telemetry_conn() as tconn:
                tconn.execute("""
                    INSERT INTO circuit_events (node_name, from_state, to_state, reason, created_at)
                    VALUES (?, ?, ?, ?, ?)
                """, (name, current_node.status, valid_updates["status"], "api_manual_patch", now_str))

        return self.get_node(name)

    def _chunked_prune(self, table: str, where_col: str, cutoff: str) -> int:
        """按 rowid 分块删除 `<where_col> < cutoff` 的旧行, 每块一个
        BEGIN IMMEDIATE 事务, 返回删除总行数。"""
        total = 0
        with self._get_conn() as conn:
            while True:
                with self._immediate_txn(conn):
                    cur = conn.execute(
                        f"DELETE FROM {table} WHERE rowid IN "
                        f"(SELECT rowid FROM {table} WHERE {where_col} < ? "
                        f"LIMIT {self._PRUNE_CHUNK_SIZE})",
                        (cutoff,),
                    )
                    n = cur.rowcount
                total += n
                if n < self._PRUNE_CHUNK_SIZE:
                    return total

    def prune_probe_history(self, keep_days: int = 7) -> int:
        """Deletes probe_history rows older than keep_days from cold telemetry DB."""
        cutoff = (datetime.now() - timedelta(days=keep_days)).isoformat()
        return self._chunked_prune_telemetry("probe_history", "probed_at", cutoff)
