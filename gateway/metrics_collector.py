"""
gateway/metrics_collector.py - 网关 metric 写入/批量落库/渲染 (自 gateway/server.py 纯搬移拆出)

包含:
  * per-request attempt 直方图的内存累计 (record_attempts, 原 _record_attempts)
  * chain 单点故障计数 (record_mesh_chain_unreachable, 原 _record_mesh_chain_unreachable)
  * 5s 批量落库循环与失败回灌封顶 (flush_loop/flush, 原 _metrics_flush_loop/_flush_metrics)
  * Prometheus 文本渲染 (render, 原 render_metrics)
  * relay 归因快照与周期汇总上报 (relay_summary/report_loop,
    原 ForwardProxyGateway.relay_summary/_relay_report_loop)

内存缓冲 `_metrics_buffer` 仍留在 gateway 实例上 (测试直接读写
`gateway._metrics_buffer`; collector 惰性初始化兼容测试 `__new__` 裸实例),
collector 构造时持有 gateway 引用。

SQLite 锁抖动窄域重试的判定与预算常量原定义于 server.py, 随 _flush_metrics
一并上移到本模块 (server 的 `_to_thread_lock_safe` 与本模块 flush 共用同一
判定; server 以 `from gateway.metrics_collector import ...` re-export,
`gateway_mod._is_db_lock_error` / `_DB_LOCK_RETRY_ATTEMPTS` 兼容不变)。
"""

import asyncio
import logging
import sqlite3
from typing import Any, Dict, List, Tuple

logger = logging.getLogger("tetherpool.gateway")

# 2026-12-05 锁抖动窄域重试 (原 server.py 常量, 值不变): 探活/刷新区并发写时
# SQLite "database is locked"/"database is table locked" 瞬时抖动, 对幂等单事务
# 写短退避原地重试即可, 无需放大 busy_timeout。预算口径: 退避 sleep 合计
# 0.75s; 但每次尝试可能先阻塞至 busy_timeout (10s)。适用边界 (探活写/
# acquire 重试/metrics flush) 见 server.py `_to_thread_lock_safe` 处注释。
_DB_LOCK_RETRY_ATTEMPTS = 3
_DB_LOCK_RETRY_BASE_DELAY = 0.25
_EXIT_USAGE_BUFFER_CAP = 4096


def resolve_gateway_entry_id(account_id: str = "", service: str = "") -> str:
    """Resolve gateway proxy credentials to a backbone reconcile entry_id."""
    clean_acct = str(account_id or "").strip()
    clean_svc = str(service or "").strip()
    if clean_acct.startswith("backbone-"):
        suffix = clean_acct[len("backbone-"):].strip()
        if suffix:
            return f"gateway:{suffix}"
    if clean_svc == "backbone" and clean_acct:
        return f"gateway:{clean_acct}"
    return "gateway:api"


def _is_db_lock_error(exc: BaseException) -> bool:
    # 只认 sqlite3 自身的锁类错误; 文案子串匹配仍保留 (locked/busy 文案随
    # SQLite 版本变化), 但类型闸门挡掉 "文本碰巧含 locked" 的非 DB 异常
    # (如 ValueError("locked up")) —— 那类重试是掩盖真 bug。
    if not isinstance(exc, sqlite3.OperationalError):
        return False
    text = str(exc).lower()
    return "locked" in text or "busy" in text


class GatewayMetricsCollector:
    """gateway metric 缓冲/落库/渲染 (行为与原 ForwardProxyGateway 内联版逐字一致)。"""

    def __init__(self, gateway):
        self._gw = gateway

    def record_attempts(self, attempts: int) -> None:
        """Feeds the R7 per-request attempt histogram (rendered by MetricsCollector)."""
        entries = []
        for bound in (1, 2, 3, 4):
            if attempts <= bound:
                entries.append((
                    "ip_pool_gateway_attempts_per_request_bucket",
                    {"le": str(bound)}, 1.0,
                ))
        entries.append((
            "ip_pool_gateway_attempts_per_request_bucket", {"le": "+Inf"}, 1.0
        ))
        entries.append((
            "ip_pool_gateway_attempts_per_request_sum", {}, float(attempts)
        ))
        entries.append((
            "ip_pool_gateway_attempts_per_request_count", {}, 1.0
        ))
        # 数据流优化: 成功路径上不再有 SQLite 写事务 —— 直方图计入内存缓冲,
        # 由 flush_loop (原 _metrics_flush_loop) 每 5s 批量落库 (崩一个 flush
        # 周期至多丢 5s 计数)。惰性初始化: 测试里的 __new__ 裸实例与主流程都安全。
        buffer = getattr(self._gw, "_metrics_buffer", None)
        if buffer is None:
            buffer = []
            self._gw._metrics_buffer = buffer
        buffer.extend(entries)

    def record_mesh_chain_unreachable(self, chain: str) -> None:
        """chain 单点故障计数 (2026-12-06): 独立于节点级失败指标, 供运维区分
        「chain 网关进程挂了」与「mesh 节点死了」。与 record_attempts 同款
        内存缓冲 + 5s 批量落库, 惰性初始化兼容测试裸实例。
        chain 标签 (HOST:PORT 文案) 由调用方传入 —— 取自 server 模块全局
        MESH_CHAIN_*, monkeypatch gateway.server 侧常量仍生效。"""
        entries = [(
            "ip_pool_mesh_chain_unreachable_total",
            {"chain": chain}, 1.0,
        )]
        buffer = getattr(self._gw, "_metrics_buffer", None)
        if buffer is None:
            buffer = []
            self._gw._metrics_buffer = buffer
        buffer.extend(entries)

    def record_pinned_refusal(self, reason: str) -> None:
        """Buffer fail-closed pinned refusal counter for batched flush."""
        entries = [(
            "ip_pool_gateway_pinned_unavailable_total",
            {"reason": reason}, 1.0,
        )]
        buffer = getattr(self._gw, "_metrics_buffer", None)
        if buffer is None:
            buffer = []
            self._gw._metrics_buffer = buffer
        buffer.extend(entries)

    def record_exit_usage(
        self,
        node_name: str,
        bytes_in: int,
        bytes_out: int,
        connections: int = 1,
        entry_id: str = "gateway",
    ) -> None:
        """Aggregates per-exit bytes/connections in memory until periodic flush."""
        if not node_name:
            return
        b_in = max(0, int(bytes_in))
        b_out = max(0, int(bytes_out))
        conns = max(0, int(connections))
        clean_entry = str(entry_id or "").strip() or "gateway"
        if clean_entry == "gateway":
            buf = getattr(self._gw, "_exit_usage_buffer", None)
            if buf is None:
                buf = {}
                self._gw._exit_usage_buffer = buf
            entry = buf.get(node_name)
            if entry is not None:
                entry[0] += b_in
                entry[1] += b_out
                entry[2] += conns
            elif len(buf) < _EXIT_USAGE_BUFFER_CAP:
                buf[node_name] = [b_in, b_out, conns]
            return
        attr_buf = getattr(self._gw, "_attributed_exit_usage_buffer", None)
        if attr_buf is None:
            attr_buf = {}
            self._gw._attributed_exit_usage_buffer = attr_buf
        key = (node_name, clean_entry)
        entry = attr_buf.get(key)
        if entry is not None:
            entry[0] += b_in
            entry[1] += b_out
            entry[2] += conns
        elif len(attr_buf) < _EXIT_USAGE_BUFFER_CAP:
            attr_buf[key] = [b_in, b_out, conns]

    def _requeue_exit_usage(self, snapshot: Dict[str, List[int]]) -> None:
        current = getattr(self._gw, "_exit_usage_buffer", None)
        if current is None:
            current = {}
            self._gw._exit_usage_buffer = current
        for node, vals in snapshot.items():
            existing = current.get(node)
            if existing is not None:
                existing[0] += vals[0]
                existing[1] += vals[1]
                existing[2] += vals[2]
            elif len(current) < _EXIT_USAGE_BUFFER_CAP:
                current[node] = [vals[0], vals[1], vals[2]]

    def _requeue_attributed_exit_usage(
        self, snapshot: Dict[Tuple[str, str], List[int]]
    ) -> None:
        current = getattr(self._gw, "_attributed_exit_usage_buffer", None)
        if current is None:
            current = {}
            self._gw._attributed_exit_usage_buffer = current
        for key, vals in snapshot.items():
            existing = current.get(key)
            if existing is not None:
                existing[0] += vals[0]
                existing[1] += vals[1]
                existing[2] += vals[2]
            elif len(current) < _EXIT_USAGE_BUFFER_CAP:
                current[key] = [vals[0], vals[1], vals[2]]

    async def flush_loop(self) -> None:
        """把内存里的直方图缓冲与出口用量缓冲批量落库 (5s 一批); 失败时回灌并封顶防膨胀。"""
        while True:
            await asyncio.sleep(self._gw._metrics_flush_interval)
            await self.flush()

    async def _flush_metrics_buffer(self) -> None:
        buf = getattr(self._gw, "_metrics_buffer", None)
        if not buf:
            return
        entries, self._gw._metrics_buffer = buf, []
        delay = _DB_LOCK_RETRY_BASE_DELAY
        for attempt in range(_DB_LOCK_RETRY_ATTEMPTS):
            try:
                # 2026-11-19 review P1: 批量落库 (可达 5 万条) 曾直接跑在事件环上,
                # 与 prober 争 SQLite 锁时会卡住全部 relay 连接 —— 移入线程。
                await asyncio.to_thread(self._gw.storage.incr_metrics, entries)
                return
            except Exception as exc:
                # 2026-12-05: 探活/刷新区并发写时 database is locked 瞬时抖动,
                # 整批回灌会等到下个 5s 周期才再试 —— 加重锁竞争。锁类错误
                # 短退避原地重试, 其它错误立即回灌。
                # 2026-12-06: 字符串匹配升级为 _is_db_lock_error 类型闸门
                # (sqlite3.OperationalError 且文案含 locked/busy) —— 与
                # _to_thread_lock_safe 同一判定函数, 文本碰巧含 locked 的
                # 非 DB 异常 (如 ValueError("locked up")) 不再原地空转。
                if attempt < _DB_LOCK_RETRY_ATTEMPTS - 1 and _is_db_lock_error(exc):
                    await asyncio.sleep(delay)
                    delay *= 2
                    continue
                logger.error("Failed to flush gateway metrics (%d entries, attempt %d): %s",
                             len(entries), attempt + 1, exc)
                break
        self._gw._metrics_buffer = entries + self._gw._metrics_buffer
        if len(self._gw._metrics_buffer) > 50000:
            del self._gw._metrics_buffer[:len(self._gw._metrics_buffer) - 50000]

    async def _flush_exit_usage_buffer(self) -> None:
        buf = getattr(self._gw, "_exit_usage_buffer", None)
        attr_buf = getattr(self._gw, "_attributed_exit_usage_buffer", None)
        if not buf and not attr_buf:
            return
        snapshot = buf if buf else {}
        attr_snapshot = attr_buf if attr_buf else {}
        if buf:
            self._gw._exit_usage_buffer = {}
        if attr_buf:
            self._gw._attributed_exit_usage_buffer = {}
        fn = getattr(self._gw.storage, "record_gateway_exit_usage", None)
        if fn is None:
            return
        rows: List[Tuple[Any, ...]] = [
            (node, vals[0], vals[1], vals[2]) for node, vals in snapshot.items()
        ]
        if attr_snapshot:
            rows.extend(
                (node, vals[0], vals[1], vals[2], entry_id)
                for (node, entry_id), vals in attr_snapshot.items()
            )
        delay = _DB_LOCK_RETRY_BASE_DELAY
        for attempt in range(_DB_LOCK_RETRY_ATTEMPTS):
            try:
                await asyncio.to_thread(fn, rows)
                return
            except Exception as exc:
                if attempt < _DB_LOCK_RETRY_ATTEMPTS - 1 and _is_db_lock_error(exc):
                    await asyncio.sleep(delay)
                    delay *= 2
                    continue
                logger.error(
                    "Failed to flush gateway exit usage (%d rows, attempt %d): %s",
                    len(rows), attempt + 1, exc,
                )
                break
        if snapshot:
            self._requeue_exit_usage(snapshot)
        if attr_snapshot:
            self._requeue_attributed_exit_usage(attr_snapshot)

    async def flush(self) -> None:
        await self._flush_metrics_buffer()
        await self._flush_exit_usage_buffer()

    def relay_summary(self):
        """
        Bounded snapshot of relay activity since the previous report.

        Called only by the periodic reporter: a year of traffic costs one journald line
        per interval instead of one per connection. Returns the interval delta plus the
        top accounts and exits — which is what actually answers "who is using this".
        """
        gw = self._gw
        delta = gw.relay_count - gw._relay_reported_count
        gw._relay_reported_count = gw.relay_count
        top_accounts = sorted(gw.relay_total.items(), key=lambda kv: (-kv[1], kv[0]))[:5]
        top_nodes = sorted(gw.relay_nodes.items(), key=lambda kv: (-kv[1], kv[0]))[:5]
        return {
            "relays": delta,
            "total": gw.relay_count,
            "accounts": len(gw.relay_total),
            "nodes": len(gw.relay_nodes),
            "top_accounts": top_accounts,
            "top_nodes": top_nodes,
            "target_bad": gw.target_health.bad_counts(),
            "target_steers": dict(gw.target_steers),
        }

    async def report_loop(self) -> None:
        """
        Emits the bounded relay summary once per interval.

        This is what keeps per-connection attribution observable without writing a line
        per relayed request: the counters in /metrics stay exact, and the journal gets a
        single aggregated line per interval with the top accounts and exits.
        """
        gw = self._gw
        while True:
            await asyncio.sleep(gw.relay_report_interval)
            try:
                # 经 gateway 实例方法现取 (非本地快照): monkeypatch
                # gateway.relay_summary / auth_reject_summary 仍生效。
                summary = gw.relay_summary()
                if summary["relays"]:
                    # 四轮 review P3: account_id 源自客户端头, summary 行曾把
                    # top_accounts/top_nodes 原样 %s 进 journald —— 带 \n 的
                    # account_id 可伪造日志行 (2026-11-19 只修了 target/user,
                    # 这里是同类漏网)。节点名经 _relay_key 收敛后来自配置, 但
                    # 统一转义最便宜。
                    _esc = gw._escape_label
                    _top = lambda pairs: [( _esc(k), v) for k, v in pairs]
                    logger.info(
                        "relay summary %ss: relays=%d total=%d accounts=%d nodes=%d "
                        "top_accounts=%s top_nodes=%s target_bad=%s target_steers=%s",
                        int(gw.relay_report_interval), summary["relays"],
                        summary["total"], summary["accounts"], summary["nodes"],
                        _top(summary["top_accounts"]), _top(summary["top_nodes"]),
                        summary.get("target_bad") or {},
                        summary.get("target_steers") or {},
                    )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("relay summary error: %s", exc)
            try:
                # 2026-12-05: auth 拒绝聚合摘要 (同节奏一条, 防刷日志);
                # 仅窗口内有拒绝才输出。
                ar = gw.auth_reject_summary()
                if ar["rejected"]:
                    logger.warning(
                        "auth reject summary %ss: rejected=%d top=%s",
                        ar["window_seconds"], ar["rejected"], ar["top"],
                    )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("auth reject summary error: %s", exc)

    def render(self) -> bytes:
        """Prometheus /metrics 文本 (原 ForwardProxyGateway.render_metrics)。"""
        gw = self._gw
        lines = [
            "# HELP tetherpool_gateway_relay_total Relay connections established per account.",
            "# TYPE tetherpool_gateway_relay_total counter",
        ]
        for acct, count in sorted(gw.relay_total.items()):
            lines.append('tetherpool_gateway_relay_total{account="%s"} %d'
                         % (gw._escape_label(acct), count))
        lines.append("# HELP tetherpool_gateway_relay_by_node_total Relay connections established per exit node.")
        lines.append("# TYPE tetherpool_gateway_relay_by_node_total counter")
        for node, count in sorted(gw.relay_nodes.items()):
            lines.append('tetherpool_gateway_relay_by_node_total{node="%s"} %d'
                         % (gw._escape_label(node), count))
        lines.append("# HELP tetherpool_gateway_target_steers_total Requests steered away from target-class-bad exits (cumulative).")
        lines.append("# TYPE tetherpool_gateway_target_steers_total counter")
        for cls, count in sorted(gw.target_steers.items()):
            lines.append('tetherpool_gateway_target_steers_total{class="%s"} %d'
                         % (gw._escape_label(cls), count))
        return ("\n".join(lines) + "\n").encode()
