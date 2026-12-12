"""
api/lifecycle.py - Node config loading, eviction, probe sweeps, and janitor loops.

No `api.server` import: all functions accept `state` and read/write mutable
singletons and runtime constants on `state` dynamically.
"""

import asyncio
import gc
import math
import os
import time
from datetime import datetime, timedelta
from typing import Any

from core.circuit import CircuitBreaker
from core.locks import BINDING_WRITE_LOCK
from core.models import HealthStatus, ProxyNode
from core.quality import IPQualityEvaluator
from core.yaml_util import yaml_safe_load


def apply_config_settings(state: Any, data: dict) -> None:
    """Apply YAML settings without changing the process environment.

    YAML is a reloadable source of defaults, while an environment variable that
    is present remains authoritative.  Keeping the two sources separate is
    essential: writing YAML values into ``os.environ`` makes a later reload
    mistake those old values for explicit environment overrides and prevents a
    removed YAML setting from returning to its default.
    """
    settings = data.get("settings") if isinstance(data, dict) else None
    if not isinstance(settings, dict):
        settings = {}

    specs = {
        "probe_interval_seconds": (
            "IP_POOL_PROBE_INTERVAL", "PROBE_INTERVAL_SECONDS", 300, int, 1, 86400,
        ),
        "probe_timeout_seconds": (
            "IP_POOL_PROBE_TIMEOUT", None,
            float(getattr(state, "DEFAULT_PROBE_TIMEOUT", 12.0)), float, 0.05, 300.0,
        ),
        "probe_concurrency": (
            "IP_POOL_PROBE_CONCURRENCY", "PROBE_CONCURRENCY", 50, int, 1, 1000,
        ),
        "probe_history_keep_days": (
            "IP_POOL_PROBE_HISTORY_KEEP_DAYS", "PROBE_HISTORY_KEEP_DAYS", 7, int, 1, 365,
        ),
    }

    def _parse_bounded(raw_val: Any, parser: Any, lo: float, hi: float):
        if isinstance(raw_val, bool):
            raise ValueError("boolean not allowed for numeric setting")
        parsed = parser(raw_val)
        if parser is float and not math.isfinite(parsed):
            raise ValueError("non-finite float")
        if parsed < lo or parsed > hi:
            raise ValueError(f"value {parsed} outside [{lo}, {hi}]")
        return parsed

    values = {}
    for key, (env_name, attr_name, default, parser, lo, hi) in specs.items():
        raw_value = settings.get(key)
        value = default
        if raw_value is not None:
            try:
                value = _parse_bounded(raw_value, parser, lo, hi)
            except (TypeError, ValueError):
                print(f"[-] settings.{key}={raw_value!r} is not a valid {parser.__name__} in [{lo}, {hi}]; using default")

        # Presence, rather than truthiness, defines explicit environment
        # configuration.  An invalid explicit value falls back to the default
        # instead of allowing a previous YAML value to leak across reloads.
        if env_name in os.environ:
            try:
                value = _parse_bounded(os.environ[env_name], parser, lo, hi)
            except (TypeError, ValueError):
                print(f"[-] {env_name}={os.environ[env_name]!r} is not a valid {parser.__name__} in [{lo}, {hi}]; using default")
                value = default
        values[key] = value
        if attr_name is not None:
            setattr(state, attr_name, value)

    # Prober reads its timeout for each request.  Update the live instance so a
    # reload takes effect without rebuilding the server or mutating env state.
    prober = getattr(state, "prober", None)
    if prober is not None:
        prober.timeout = values["probe_timeout_seconds"]


def load_initial_nodes(state: Any) -> int:
    config_file = state.CONFIG_FILE
    storage = state.storage
    prober = state.prober

    if not os.path.exists(config_file):
        print(f"[-] Config file not found: {config_file}")
        return 0
    with open(config_file, "r", encoding="utf-8") as f:
        data = yaml_safe_load(f)
        if not data or not isinstance(data, dict):
            print(f"[-] Config file {config_file} parsed empty; skipping node load")
            return 0
        apply_config_settings(state, data)
    nodes_data = data.get("nodes", []) or []
    # geo-fixed 护栏 (区域纠偏 2026-11-14): yaml 是配置源而探活是事实源 —— 带
    # geo-fixed 标记的 gen 节点, 其 region 由探活事务按出口真实国家校正过
    # (update_probe_result), yaml 快照可能滞后。upsert ON CONFLICT 无条件覆盖
    # region, 重启会把滞后标签写回去 (下一轮探活虽会再纠正, 但产生错误路由窗口),
    # 故重启加载时对这类节点直接以 DB 权威值覆盖 yaml 条目。
    db_region_by_name = {}
    try:
        for row in storage.list_nodes():
            if "geo-fixed" in (row.tags or []):
                db_region_by_name[row.name] = (row.region, row.provider_region)
    except Exception as e:
        print(f"[!] geo-fixed guard skipped (list_nodes failed: {e})")
    overridden = 0
    for item in nodes_data:
        db_vals = db_region_by_name.get(item.get("name"))
        if db_vals and db_vals[0]:
            item["region"] = db_vals[0]
            item["provider_region"] = db_vals[1]
            tags = list(item.get("tags") or [])
            if "geo-fixed" not in tags:
                tags.append("geo-fixed")
            item["tags"] = tags
            overridden += 1
    if overridden:
        print(f"[+] geo-fixed guard: {overridden} node(s) region taken from DB (probe is source of truth)")
    # tombstone 护栏 (janitor 2026-11-15): 连续 DEAD 7d 已被驱逐的节点不在
    # yaml 重载/自上报里复活 —— 否则驱逐会被每次重启撤销。
    # 2026-11-23 F3: 读取与 upsert 全 span 纳入 BINDING_WRITE_LOCK —— 旧版在锁外
    # 读 tombstones, janitor 驱逐 (持此锁) 插进「读快照 → upsert」之间时节点仍会
    # 复活 (TOCTOU)。janitor 侧 record_tombstone + delete_node 同持此锁, 锁内读
    # 快照后驱逐要么先完成 (本函数看到 tombstone 跳过) 要么在后 (upsert 先落,
    # janitor 照常删), 不再有交错复活窗口。
    with BINDING_WRITE_LOCK:
        tombstones = storage.get_tombstones()
        skipped_tombstoned = 0
        if tombstones:
            before = len(nodes_data)
            nodes_data = [item for item in nodes_data if item.get("name") not in tombstones]
            skipped_tombstoned = before - len(nodes_data)
            if skipped_tombstoned:
                print(f"[+] tombstone guard: {skipped_tombstoned} evicted node(s) skipped on reload "
                      f"(POST /v1/nodes/{{name}}/revive to lift)")
        pending = []
        for item in nodes_data:
            configured_tier = item.get("tier")
            score, init_tier, _ = IPQualityEvaluator.evaluate_node(
                tags=item.get("tags", []),
                egress_type=item.get("egress_type"),
                status="unprobed",
                configured_tier=configured_tier
            )
            node = ProxyNode(
                name=item["name"],
                host=item["host"],
                port=item["port"],
                protocol=item.get("protocol", "socks5h"),
                region=item["region"],
                egress_type=item.get("egress_type"),
                tags=item.get("tags", []),
                weight=item.get("weight", 100),
                relay_mode=item.get("relay_mode", "relay_fallback"),
                relay_hop_node=item.get("relay_hop_node"),
                # Fault-domain identity may be declared in the authority config; when
                # omitted, ProxyNode derives it from host (see effective_fault_domain).
                fault_domain=item.get("fault_domain", "") or "",
                provider_region=item.get("provider_region", "") or "",
                # Node-level probe target override (mesh CN nodes bypass GFW-blocked
                # Cloudflare probe segments; empty = default ladder in prober).
                probe_url=item.get("probe_url", "") or "",
                tier=init_tier,
                configured_tier=configured_tier,
                quality_score=score
            )
            pending.append(node)
        # 2026-12-05 可用性 review: 原来逐条 upsert_node (每条一个 commit/fsync),
        # 1683 节点 ≈ 35s, 期间 uvicorn 尚未 listen —— 每次重启都必然产生一段
        # 「supervisor RUNNING 但 :9100 拒连」的黑洞。改批量单事务后只付一次
        # fsync, 且打印实测耗时便于回归比对。
        _t_load = time.perf_counter()
        storage.upsert_nodes(pending)
        print(f"[+] Loaded/upserted {len(nodes_data)} nodes into storage "
              f"in {time.perf_counter() - _t_load:.2f}s (batch txn).")

        # Nodes absent from the authority config are marked DEAD so the existing self-healing
        # path can re-home their bindings. Hard deletion is destructive (it cascades to
        # account_allocations and leases) and therefore requires an explicit opt-in.
        # F3: prune/mark-dead 与 tombstone 读取同锁 —— janitor 驱逐不与 reload 交错。
        if len(nodes_data) >= state.MIN_CONFIG_NODES_FOR_PRUNE:
            keep_names = [item["name"] for item in nodes_data]
            if state.PRUNE_MISSING_NODES:
                pruned = storage.prune_nodes_except(keep_names)
                if pruned:
                    for _pname in pruned:
                        prober.forget_node_lock(_pname)
                        CircuitBreaker.forget_node(_pname)
                    print(f"[!] Deleted {len(pruned)} nodes absent from {os.path.basename(config_file)} "
                          f"(IP_POOL_PRUNE_MISSING_NODES=1)")
            else:
                stale = storage.mark_nodes_missing_as_dead(keep_names)
                if stale:
                    print(f"[+] Marked {len(stale)} nodes absent from {os.path.basename(config_file)} as DEAD "
                          f"(bindings preserved for self-healing)")
        count = len(nodes_data)
    del nodes_data, data, pending
    gc.collect()
    return count


async def scheduled_probe_sweep(state: Any) -> None:
    """One scheduled-sweep tick (extracted from the loop so tests can drive it).

    与手动触发共享 `_probe_pending`（P3-2 根修）：定时 sweep 排队/运行期间手动
    POST /v1/probe 被合并；反之定时 tick 看到已有 pending 的手动触发时跳过——
    双向互斥，任何时刻最多一个全量探活在排队/执行，不会背靠背重复扫全池。
    """
    probe_lock = state._probe_lock
    if state._probe_pending or probe_lock.locked():
        print("[*] Probe sweep already queued/in progress; skipping this tick.")
        return
    state._probe_pending = True
    try:
        async with probe_lock:
            try:
                print("[*] Starting scheduled full pool probe...")
                _t0 = time.perf_counter()
                results = await state.prober.probe_all(concurrency=state.PROBE_CONCURRENCY)
                elapsed = time.perf_counter() - _t0
                healthy = sum(1 for r in results if r.success)
                # 静默降级护栏 (2026-12-05 review): 池过半不健时健康率本身就不可信,
                # 打印占比便于事后比对数轮趋势 —— target 探活那次全灭若发生在这里,
                # 会在 n 轮日志里以低于 50% 的占比连续出现, 不再无痕。
                # 2026-12-06 修正: 旧条件 `healthy and ...` 在 0 健康时反而不告警 ——
                # 巡检全灭是最严重的静默降级。改为「有结果且健康率 <50%」即告警
                # (含 0/N); results 为空仍不告警, 不把空池误报成降级。
                ratio = (healthy / len(results)) * 100 if results else 0.0
                print(f"[+] Scheduled probe finished: {healthy}/{len(results)} nodes healthy "
                      f"({ratio:.1f}%) in {elapsed:.0f}s.")
                if results and healthy / len(results) < 0.5:
                    print(f"[!] WARNING: probe healthy ratio {ratio:.1f}% < 50% — "
                          f"suspect systematic node/exit failure, check probe logs.")
                # prune 是 7 天历史的大 DELETE (百万行级), 事务持有写锁可达秒级;
                # 必须移出事件环 (三轮 review #5: 事件环上一次锁等待冻结全部端点 10s)
                keep_days = state.PROBE_HISTORY_KEEP_DAYS
                pruned = await asyncio.to_thread(state.storage.prune_event_tables,
                                                 keep_days=keep_days)
                pruned_total = {k: v for k, v in pruned.items() if v}
                if pruned_total:
                    detail = ", ".join(f"{k}={v}" for k, v in pruned_total.items())
                    print(f"[+] Pruned stale event rows (>{keep_days}d): {detail}")
                # 导出代际刷新 (2026-12-10 §108): sweep 是唯一批量改写 latency/status
                # 的路径, 代际边界必须落在这里 —— 否则 /v1/export/clash 的读取方会
                # 在 sweep 中途看到半新半旧的排名 (逐节点 update_probe_result, 整轮
                # 100s+), 消费方每次轮询都在重写配置。to_thread: 全表读+选择+指标写。
                try:
                    from api.clash_export_cache import refresh_generation
                    snap = await asyncio.to_thread(refresh_generation, state, "sweep")
                    if snap is not None:
                        print(f"[+] Export generation {snap.generation}: {len(snap.nodes)} members "
                              f"(new={snap.newcomers}, fd_max={snap.fd_max}, "
                              f"ipv4={snap.composition.get('ipv4_capable', 0)}, "
                              f"eligible={snap.eligible}, qualified={snap.qualified})")
                except Exception as e:
                    print(f"[-] Export generation refresh failed: {e}")
            finally:
                await state.prober.close_clients()
    finally:
        state._probe_pending = False


async def background_probe_loop(state: Any) -> None:
    while True:
        try:
            await scheduled_probe_sweep(state)
        except Exception as e:
            print(f"[-] Scheduled probe error: {e}")
        await asyncio.sleep(max(1, int(getattr(state, "PROBE_INTERVAL_SECONDS", 300) or 1)))


async def sick_probe_sweep(state: Any) -> None:
    """One sick-sweep tick: fast re-probe of DEGRADED nodes only (extracted
    for test drivability, same pattern as _scheduled_probe_sweep)."""
    if state._probe_lock.locked():
        return
    now_iso = datetime.now().isoformat()
    all_degraded = await asyncio.to_thread(
        state.storage.list_nodes, status=HealthStatus.DEGRADED.value
    )
    sick = [
        n for n in all_degraded
        if not n.next_probe_allowed_at or n.next_probe_allowed_at <= now_iso
    ][:state.PROBE_SICK_CAP]
    if not sick:
        return
    results = await state.prober.probe_all(concurrency=state.PROBE_SICK_CONCURRENCY, nodes=sick)
    recovered = sum(1 for r in results if r.success)
    print(f"[+] Sick probe finished: {recovered}/{len(sick)} degraded nodes recovering.")


async def background_sick_probe_loop(state: Any) -> None:
    while True:
        try:
            await sick_probe_sweep(state)
        except Exception as e:
            print(f"[-] Sick probe error: {e}")
        await asyncio.sleep(state.PROBE_SICK_INTERVAL_SECONDS)


def remove_from_config(state: Any, name: str) -> bool:
    """把被驱逐的节点条目从 nodes.yaml 中同步删除 (块级: 从该条目的 'name:' 行
    到下一个 '- name:' 行或文件尾), 使驱逐与配置仓库一致, 防 reload 复活。
    删除前先写 .bak 备份。返回是否删了条目。

    三轮 review P0 修 (2026-11-15): 3426 条目的大文件绝不能 truncate-then-write
    —— 进程崩溃/并发 reload 读到半截文件, 若条目数 > MIN_CONFIG_NODES_FOR_PRUNE
    还会触发毁灭性 prune。tmp + os.replace 原子落盘。

    2026-11-23 S4: 刷新脚本 (sub/skyward/teleapi/pigeonw) 持
    /tmp/ip-pool-bridge-writer.lock 做整份 read-modify-write; 本函数若不持同一把
    锁, 驱逐删除会插进刷新脚本读-旧全量→写-新全量之间被整份覆盖回去 (节点复活)。
    flock 跨进程互斥, 阻塞获取 (驱逐低频, 等刷新完再删)。"""
    import errno as _errno
    import fcntl as _fcntl
    import tempfile as _tempfile
    from scripts.atomic_yaml import BRIDGE_WRITER_LOCK
    config_file = state.CONFIG_FILE
    _wfd = open(BRIDGE_WRITER_LOCK, "w")
    # 2026-11-28 review P1: 加重试上限 (~120s)。刷新脚本崩溃不释放锁时,
    # 无限等待会经 asyncio.to_thread 永久占死 janitor 线程池线程 —— 本函数由
    # _node_lifecycle_janitor_sweep 调用, janitor 循环会无声停摆。
    # 超时后记日志放弃本轮驱逐 (节点仍在 DB, 下轮 sweep 重试), 不阻塞监控循环。
    _lock_wait_deadline = time.monotonic() + 120
    while True:
        try:
            _fcntl.flock(_wfd, _fcntl.LOCK_EX | _fcntl.LOCK_NB)
            break
        except OSError as e:
            if e.errno not in (_errno.EAGAIN, _errno.EACCES):
                raise
            if time.monotonic() > _lock_wait_deadline:
                print(f"[!] eviction of '{name}': bridge-writer lock busy >120s, "
                      f"skipping this sweep round (will retry next sweep)")
                _wfd.close()
                return False
            time.sleep(1)
    try:
        with open(config_file, "r", encoding="utf-8") as f:
            lines = f.readlines()
        start = None
        for i, line in enumerate(lines):
            if line.rstrip("\n") == f"- name: {name}" or line.strip() == f"- name: {name}":
                start = i
                break
        if start is None:
            return False
        end = len(lines)
        for j in range(start + 1, len(lines)):
            if lines[j].startswith("- name:") or lines[j].strip() == "- name:":
                end = j
                break
        with open(config_file + ".bak", "w", encoding="utf-8") as f:
            f.writelines(lines)
        del lines[start:end]
        fd, tmp_path = _tempfile.mkstemp(dir=os.path.dirname(config_file) or ".",
                                         prefix=".nodes.yaml.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.writelines(lines)
            os.replace(tmp_path, config_file)  # 原子: 读者要么看旧全量要么看新全量
        except Exception:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
            raise
        return True
    finally:
        try:
            _fcntl.flock(_wfd, _fcntl.LOCK_UN)
        finally:
            _wfd.close()


def evict_node_core(state: Any, name: str, reason: str) -> dict:
    """驱逐 6 步共享核心 (2026-12-06 收敛): janitor 7d 层与
    POST /v1/nodes/{name}/evict 原各自维护一份逐字重复的驱逐序列, 漂移时
    两条路径行为分叉。单一来源步骤:
      1. record_tombstone        (防 reload/重启复活)
      2. update_node -> DEAD     (并发 acquire 立刻不可选)
      3. router.rehome_leases_for_node (解绑全部账号)
      4. delete_node(prune_bindings=True) (DB 删除)
      5. _remove_from_config     (yaml 同步删除, 带备份)
      6. prober.forget_node_lock (本进程驱逐锁条目清理)
    锁域: 1-4 全程持 BINDING_WRITE_LOCK (RLock 可重入 —— endpoint 在外层
    已持锁时安全; janitor 的 record_tombstone 由此从锁外并入锁内, 消除
    「墓碑落库前 reload 读到旧快照」的复活窗口, 与 load_initial_nodes 注释
    声明的口径一致); 5 的 _remove_from_config 最长等 bridge-writer flock
    120s, 6 是 prober 进程内清理 —— 两步留在锁外 (janitor 既有口径), 避免
    长 flock 等待把全池绑定写操作串行化卡死。
    返回 {deleted, yaml_removed, rehome_result}; 响应体组装留给调用方
    (janitor 只看 yaml_removed, endpoint 组装完整响应)。"""
    storage = state.storage
    router = state.router
    prober = state.prober
    with BINDING_WRITE_LOCK:
        storage.record_tombstone(name, reason)
        storage.update_node(name, {"status": HealthStatus.DEAD.value,
                                   "circuit_state": HealthStatus.DEAD.value})
        rehome_result = router.rehome_leases_for_node(name)
        deleted = storage.delete_node(name, prune_bindings=True)
    yaml_removed = remove_from_config(state, name)
    try:
        prober.forget_node_lock(name)
        CircuitBreaker.forget_node(name)
    except Exception:
        pass
    return {
        "deleted": bool(deleted),
        "yaml_removed": bool(yaml_removed),
        "rehome_result": rehome_result,
    }


def node_lifecycle_janitor_sweep(state: Any) -> dict:
    """One janitor tick (sync; DB/文件操作为主, 不需要 async)。

    探活优先级分层的最末端 (用户需求 2026-11-15): healthy 300s 全量轮 /
    degraded 60s 病号轮 / dead 正常退避冷却 / **连续 DEAD 24h 冻结 (frozen tag,
    全量轮不再探它)** / **连续 DEAD 7d 驱逐 (DB 删 + tombstone + yaml 删)**。
    冻结与驱逐都以 dead_since 为锚, 节点一旦探活恢复 (DEAD 离开) anchor 即被
    update_probe_result 清空, 自然退出冻结/驱逐倒计时。
    """
    storage = state.storage
    evict_days = state.JANITOR_EVICT_DAYS
    ratio_freeze = state.JANITOR_RATIO_FREEZE
    freeze_hours = state.JANITOR_FREEZE_HOURS
    ratio_min_age_min = state.JANITOR_RATIO_MIN_AGE_MIN
    ratio_window_days = state.JANITOR_RATIO_WINDOW_DAYS
    ratio_min_probes = state.JANITOR_RATIO_MIN_PROBES
    ratio_max_ok = state.JANITOR_RATIO_MAX_OK
    thaw_hours = state.JANITOR_THAW_HOURS

    # 2026-11-15 review P2: dead_since 锚点是 naive local 时间 (storage 全部
    # datetime.now().isoformat()), cutoff 必须同钟面 —— aware UTC 的 isoformat
    # 带 +00:00 后缀, 字符串比较混两种格式会偏移整个时区差 (CST=8h)。
    now = datetime.now()
    CircuitBreaker.prune_stale()
    evicted, frozen, thawed, chronic_frozen = [], [], [], []
    # ---- bound_region 漂移对账层 (前置在 7d 驱逐/冻结之前 + 持 BINDING_WRITE_LOCK) ----
    released_promises: list[dict[str, Any]] = []
    router = getattr(state, "router", None)
    dead_or_disabled = {HealthStatus.DEAD.value, HealthStatus.DISABLED.value}
    with BINDING_WRITE_LOCK:
        try:
            released_promises = storage.release_stale_region_promises()
        except Exception as e:
            print(f"[-] Janitor bound_region reconcile failed: {e}")
        if released_promises and router is not None:
            rehome_nodes = sorted({
                row["node_name"]
                for row in released_promises
                if row.get("node_status") in dead_or_disabled
            })
            for node_name in rehome_nodes:
                try:
                    router.rehome_leases_for_node(node_name)
                except Exception as e:
                    print(f"[-] Janitor post-release rehome {node_name} failed: {e}")
    # ---- 驱逐层 (7d): 必须先于冻结层跑, 否则同批节点先被 freeze 改 tag ----
    evict_cutoff = (now - timedelta(days=evict_days)).isoformat()
    for node in storage.list_dead_since_before(evict_cutoff):
        reason = f"janitor_evicted_dead_{evict_days}d"
        try:
            core = evict_node_core(state, node.name, reason)
            # 2026-12-02 review F1: yaml_removed=False = yaml 删除被跳过 (bridge-writer
            # 锁忙 >120s / 配置块缺失)。DB 已删但 yaml 残留时不得记入 evicted
            # (汇总行宣称 "DB + tombstone + yaml" 会失真), 单独留痕 —— yaml 残留
            # 块在下次 import/刷新持锁时会原样跳过 (name 不在 DB), 无行为危害。
            if core["yaml_removed"]:
                evicted.append(node.name)
            else:
                print(f"[!] Janitor evict {node.name}: DB/tombstone done but "
                      f"yaml removal skipped (lock busy or block missing)")
        except Exception as e:
            print(f"[-] Janitor evict {node.name} failed: {e}")
    # ---- 解冻复核层 (2026-12-05): 比例冻结到期先解冻, 让下一轮真正探一次 ----
    if ratio_freeze:
        for name in storage.list_frozen_due():
            try:
                if storage.unfreeze_node(name):
                    thawed.append(name)
            except Exception as e:
                print(f"[-] Janitor thaw {name} failed: {e}")
    thawed_set = set(thawed)
    # ---- 冻结层 (24h): 只处理未冻结的 (idempotent) ----
    freeze_cutoff = (now - timedelta(hours=freeze_hours)).isoformat()
    for node in storage.list_dead_since_before(freeze_cutoff):
        if node.name in thawed_set or "frozen" in node.tags:
            continue
        if storage.freeze_node(node.name):
            frozen.append(node.name)
    # ---- 慢性失败比例冻结层 (2026-12-05): 只停探活、不删节点 ----
    if ratio_freeze:
        bound_names = storage.list_bound_node_names()
        min_age_cutoff = (now - timedelta(minutes=ratio_min_age_min)).isoformat()
        for name in storage.list_chronic_failed(
                ratio_window_days, ratio_min_probes, ratio_max_ok):
            try:
                if name in thawed_set:
                    continue
                node = storage.get_node(name)
                if not node or "frozen" in node.tags:
                    continue
                if name in bound_names:
                    continue  # 绑定节点仍需 liveness 探活 (steering / 绑定自愈)
                if node.last_probed_at and node.last_probed_at >= min_age_cutoff:
                    continue  # 刚探过 (可能刚解冻复核), 下个 tick 再判
                if storage.freeze_node(name, thaw_seconds=thaw_hours * 3600):
                    chronic_frozen.append(name)
            except Exception as e:
                print(f"[-] Janitor chronic-freeze {name} failed: {e}")
    if evicted:
        print(f"[JANITOR] evicted {len(evicted)} node(s) dead >= {evict_days}d "
              f"(DB + tombstone + yaml): {', '.join(evicted[:20])}")
    if frozen:
        print(f"[JANITOR] frozen {len(frozen)} node(s) dead >= {freeze_hours}h "
              f"(probe downgraded): {', '.join(frozen[:20])}")
    if thawed:
        print(f"[JANITOR] thawed {len(thawed)} frozen node(s) for recheck "
              f"(thaw window {thaw_hours}h): {', '.join(thawed[:20])}")
    if chronic_frozen:
        print(f"[JANITOR] frozen {len(chronic_frozen)} chronic node(s) "
              f"(7d ok < {ratio_max_ok:.0%}, >= {ratio_min_probes} probes): "
              f"{', '.join(chronic_frozen[:20])}")
    if released_promises:
        by_svc: dict = {}
        for row in released_promises:
            by_svc[row["service"]] = by_svc.get(row["service"], 0) + 1
        print(f"[JANITOR] released {len(released_promises)} stale non-strict region "
              f"promise(s) (node region drifted after bind, rehome unblocked): "
              + ", ".join(f"{s}={c}" for s, c in sorted(by_svc.items()))
              + (f"; sample {released_promises[0]['bound_region']}->{released_promises[0]['node_region']}"
                 f" @{released_promises[0]['node_name']}"))
    return {"evicted": evicted, "frozen": frozen + chronic_frozen, "thawed": thawed,
            "region_promises_released": len(released_promises)}


async def background_node_janitor_loop(state: Any) -> None:
    while True:
        try:
            await asyncio.to_thread(node_lifecycle_janitor_sweep, state)
        except Exception as e:
            print(f"[-] Node janitor error: {e}")
        await asyncio.sleep(state.JANITOR_INTERVAL_SECONDS)


def background_task_guard(name: str, task: "asyncio.Task") -> None:
    """后台循环意外死亡时打印 CRITICAL (2026-12-05 review 静默失效面)。

    三个循环原本 create_task 后无 done_callback: 一旦因未捕获异常/意外结束,
    /health 仍返回 200、端点照常服务, 但探活/巡检彻底停摆 —— 与网关那次
    "target 探活全灭而系统看似正常" 同类的故障模式。取消是 lifespan 的正常
    关停路径, 故只在非 cancelled 的退出上告警。
    """
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        print(f"[!!] CRITICAL: background loop '{name}' died: {exc!r}")
    else:
        print(f"[!!] CRITICAL: background loop '{name}' exited unexpectedly (no exception)")
