"""
gateway/server.py - High-Performance Local Unified Forward Proxy Gateway (:9101)
Transparently maps client requests to sticky EasyTier SOCKS5 exits based on headers.
"""

import asyncio
import ipaddress
import base64
import collections
import logging
import os
import sqlite3
import sys
import socket
import struct
import time
import urllib.parse
import uuid
from typing import Optional, Tuple, Dict, Any

# Ensure project root is in sys.path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.models import ProxyNode, RelayMode, ProbeResult, HealthStatus
from core.auth_utils import secret_eq
from core.storage import Storage
from core.router import Router
from core.failover import FailureDomainIsolator, EasytierPeerMonitor
from core.prober import Prober
from core.target_health import TargetHealthTracker, TARGET_CLASS_CANARIES, classify_target
# 2026-11-19 分层重构: transport/relay/auth 三层拆出, 此处 re-export 保持
# `from gateway.server import parse_host_port/pump_streams/...` 兼容
from gateway.transport import (  # noqa: F401
    CONNECT_TIMEOUT, socks5_handshake_on_stream, socks5_connect,
    socks5_relay_connect, socks5_connect_auth, parse_host_port,
)
from gateway.relay import (  # noqa: F401
    BUFFER_SIZE, HALF_CLOSE_GRACE_SECONDS, pump_streams,
)
from gateway.auth import (  # noqa: F401
    INTERNAL_ROUTING_HEADERS, _is_internal_header, ParsedCredentials,
    RoutingContext, parse_proxy_credentials,
)


DEFAULT_GATEWAY_HOST = os.environ.get("GATEWAY_HOST", "127.0.0.1")
DEFAULT_GATEWAY_PORT = int(os.environ.get("GATEWAY_PORT", "9101"))

# R1: bounded failover budget. The old code hardcoded `range(2)`, which meant a dead node
# was retried exactly once and then the request died — even though the pool had dozens of
# healthy exits. 3 attempts matches the acceptance target (3 x <=2s < 6s worst case).
GATEWAY_MAX_ATTEMPTS = max(1, int(os.environ.get("GATEWAY_MAX_ATTEMPTS", "3")))
# No wait by default: an all-healthy pool almost never retries, and adding sleep here
# stacks directly onto the user-visible request latency.
GATEWAY_RETRY_BACKOFF_MS = max(0, int(os.environ.get("GATEWAY_RETRY_BACKOFF_MS", "0")))
# R4: hard ceiling on a *single* attempt, including any relay fallback chaining. Without
# this the RELAY_FALLBACK path could spend 2s direct + 2s relay per attempt, so three
# attempts would blow the 6s budget on a host that is simply gone.
# 四轮 review G2: 预算在 direct/relay 腿间对半分片 —— direct 挂起时 relay 级联
# 仍保有半个预算可达, 而不是被 direct 吃满后永远轮不到。
GATEWAY_ATTEMPT_TIMEOUT = float(os.environ.get("GATEWAY_ATTEMPT_TIMEOUT", "2.0"))

# 2026-11-27 mesh 网关链修法 (2026-12-03 恢复, 11-28 optimize 重构时被误删;
# 2026-12-05 再次合并恢复: 12-04 23:51 的 server.py 部署基于旧副本整文件覆盖,
# mesh chain 分支与反馈抑制守卫整段丢失, typed 拨号全 502):
# tebi 无 10.144.144.0/24 路由, mesh 节点直连腿永远挂起 (SYN 挂起耗尽 attempt
# 预算, 中继/应急桥永远轮不到), 且中继跳板是公网节点、够不着私有 mesh 地址,
# 应急桥会静默出错误区域的出口。mesh 节点改走本地 chain 网关 (节点名做
# SOCKS5 用户名, 与 prober 同款), 三条旧腿全部跳过。与 prober 共用
# IP_POOL_MESH_NETWORK / IP_POOL_MESH_CHAIN_PROXY。
MESH_NETWORK = ipaddress.ip_network(os.environ.get("IP_POOL_MESH_NETWORK", "10.144.144.0/24"))
_MESH_CHAIN_PROXY = os.environ.get("IP_POOL_MESH_CHAIN_PROXY", "127.0.0.1:11081")
_MESH_CHAIN_HOST, _, _MESH_CHAIN_PORT = _MESH_CHAIN_PROXY.rpartition(":")
MESH_CHAIN_HOST = _MESH_CHAIN_HOST or "127.0.0.1"
MESH_CHAIN_PORT = int(_MESH_CHAIN_PORT or "11081")
# chain 腿超时下限 (2026-12-05 review): mesh peer RTT 300ms+ 且有丢包时,
# chain 三段握手 (本地 chain -> easytier socks -> 节点 socks) 偶超通用
# attempt 预算 2s, 首拨失败重试才成功 (实测 typed 首拨 4.48s)。mesh 腿
# 给 4s 下限, 非 mesh 腿预算不变。
MESH_CHAIN_TIMEOUT = float(os.environ.get("IP_POOL_MESH_CHAIN_TIMEOUT", "4.0"))

# 2026-11-27 反馈抑制 (临时缓解): 网关 CONNECT/中途断流失败对 mesh 节点
# 不写库、不触发熔断/隔离。mesh 节点健康以 prober 为准; 网关侧失败多为
# 链路级 (无路由/中继不可达), 误记为节点死亡会系统性打死刚恢复的节点。
# 恢复方法: supervisor conf 里 GATEWAY_SUPPRESS_MESH_FEEDBACK=0 后重启
# ip-pool-gateway。链修好、网关失败重新变成真实信号后应关掉本抑制。
SUPPRESS_MESH_FEEDBACK = os.environ.get("GATEWAY_SUPPRESS_MESH_FEEDBACK", "1").strip() not in ("0", "false", "no")


def _is_mesh_host(host: Optional[str]) -> bool:
    """True when the node lives on the mesh network (no direct route from tebi)."""
    if not host:
        return False
    try:
        return ipaddress.ip_address(host) in MESH_NETWORK
    except ValueError:
        return False

# R4: EasyTier peer-table monitoring (whole-host fast detection).
EASYTIER_MONITOR_ENABLED = os.environ.get("EASYTIER_MONITOR_ENABLED", "1").strip() not in ("0", "false", "no")
# 2026-12-05 性能 review: `easytier-cli peer` 单次实测 347~611ms CPU (RPC + 表格
# 解析), 1s 间隔 ≈ 25% 一个核持续空转 (系统 busy 只有 0.64/2 核, 这项纯浪费)。
# 默认 5s (env 可回 1s): miss_threshold=2 下检测窗口 ~10s, 仍远小于事故前 15s
# HTTP 探活超时的代价; peer 表只用于整机丢失判定, 慢 5s 不改故障语义。
EASYTIER_SCAN_INTERVAL_SEC = float(os.environ.get("EASYTIER_SCAN_INTERVAL_SEC", "5.0"))

# How long the surviving direction may keep draining after the opposite side EOFs.

# R6 error semantics, consumed by downstreams to decide whether to retry.
ERR_POOL_EXHAUSTED = "pool_exhausted"
ERR_BINDING_REHOMED = "binding_rehomed"
ERR_NO_HEALTHY_TARGET = "no_healthy_target"


# 2026-12-05 锁抖动窄域重试: 探活/刷新区并发写时 SQLite "database is locked"/
# "database is table locked" 瞬时抖动 (busy_timeout 10s 内偶发), 对**幂等单事务**
# 写 (update_probe_result, BEGIN IMMEDIATE 全有或全无) 短退避原地重试即可,
# 无需放大 busy_timeout (那会把所有写者拖长持有窗口)。
# 仅 sqlite3.OperationalError 且文案含 locked/busy 才重试, 其它异常立即抛出。
# 预算口径: 退避 sleep 合计 0.75s; 但每次尝试可能先阻塞至 busy_timeout (10s),
# 最坏墙钟 ≈ 3×10s + 0.75s —— 不是 "<1s", 是用墙钟换写入成功率。
# 适用边界:
#   * update_probe_result: 单事务读改写, 失败即 rollback, 原地重跑安全。
#   * acquire_for_account: 多读 + 单条持久化 (batch_save_allocations 单条
#     = 单事务全有或全无), 阶梯 re-entrant 且 router 内无内存副作用
#     (gateway 计数在成功返回后才累加), 整调用重试语义 = 同一约束集再分配一次。
# 不适用: 多条记录 rehome sweep (>CHUNK 条 = 多事务, 崩中间留半迁移)、
# isolator.report_unreachable (纯内存)。这些保持裸 to_thread。
_DB_LOCK_RETRY_ATTEMPTS = 3
_DB_LOCK_RETRY_BASE_DELAY = 0.25


def _is_db_lock_error(exc: BaseException) -> bool:
    # 只认 sqlite3 自身的锁类错误; 文案子串匹配仍保留 (locked/busy 文案随
    # SQLite 版本变化), 但类型闸门挡掉 "文本碰巧含 locked" 的非 DB 异常
    # (如 ValueError("locked up")) —— 那类重试是掩盖真 bug。
    if not isinstance(exc, sqlite3.OperationalError):
        return False
    text = str(exc).lower()
    return "locked" in text or "busy" in text


async def _to_thread_lock_safe(func, *args, **kwargs):
    """asyncio.to_thread + SQLite locked/busy 短退避重试。

    仅重试 sqlite3.OperationalError 且文案含 locked/busy 的异常 (见
    _is_db_lock_error); 其它异常直接上抛。重试语义依赖调用方保证 func
    可原地重跑 —— 单事务写, 或 re-entrant 且无内存副作用的分配调用
    (适用边界见上方模块注释)。"""
    delay = _DB_LOCK_RETRY_BASE_DELAY
    for attempt in range(_DB_LOCK_RETRY_ATTEMPTS):
        try:
            return await asyncio.to_thread(func, *args, **kwargs)
        except Exception as exc:
            if attempt < _DB_LOCK_RETRY_ATTEMPTS - 1 and _is_db_lock_error(exc):
                logger.warning("db lock contention on %s (attempt %d), retrying in %.2fs",
                               getattr(func, "__name__", repr(func)), attempt + 1, delay)
                await asyncio.sleep(delay)
                delay *= 2
                continue
            raise

# Routing metadata consumed by the gateway itself; never forwarded to origins.
logger = logging.getLogger("tetherpool.gateway")


class NoPoolNodesError(RuntimeError):
    """No usable node in the pool: a capacity condition (503), not an upstream fault."""


class MeshChainUnreachableError(RuntimeError):
    """本地 mesh chain 网关 (MESH_CHAIN_HOST:PORT) 本身不可达 (ConnectionRefused)。

    这是 chain 单点故障而非节点故障: chain 进程挂掉时**所有** mesh 节点的拨号
    都会同样 ConnectionRefused (Errno 111/61), 逐节点写库会把整个 mesh 舰队
    误标 dead。调用方必须单独识别本异常并跳过节点级 DB 反馈 (探活写 /
    isolator.report_unreachable / 熔断 rehome), 只计数 + 换下一节点; 健康判定
    留给 prober, 等 chain 进程恢复。仅 ConnectionRefused 归入此类 ——
    timeout / 其他 OSError 仍是真实的节点级信号, 照常反馈。"""


def _is_conn_refused(exc: BaseException) -> bool:
    """ConnectionRefused 判定 (含 asyncio/OSError 包装形态)。

    ConnectionRefusedError 在 Linux/macOS 均是 OSError 子类, 但经 asyncio
    传输层包装后可能退化为带 errno 的裸 OSError —— errno 111 (Linux
    ECONNREFUSED) / 61 (macOS ECONNREFUSED) 都算。"""
    if isinstance(exc, ConnectionRefusedError):
        return True
    return isinstance(exc, OSError) and getattr(exc, "errno", None) in (111, 61)


class UpstreamFailoverError(Exception):
    """
    Retry budget exhausted for this request (R6).

    Carries the machine-readable `code` the gateway puts in `X-TetherPool-Error` so a
    downstream can distinguish "the whole pool is full" (shed load) from "your account's
    binding was dead and has now moved, retry once" (retry immediately) without parsing
    prose out of the response body.
    """

    def __init__(self, code: str, message: str, retry: Optional[int] = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.retry = retry

    @property
    def http_status(self) -> int:
        if self.code == ERR_BINDING_REHOMED:
            return 502
        return 503

    @property
    def http_reason(self) -> str:
        return "Bad Gateway" if self.http_status == 502 else "Service Unavailable"


class ForwardProxyGateway:
    def __init__(
        self,
        storage: Storage,
        router: Router,
        host: str = DEFAULT_GATEWAY_HOST,
        port: int = DEFAULT_GATEWAY_PORT,
        max_attempts: int = GATEWAY_MAX_ATTEMPTS,
        retry_backoff_ms: int = GATEWAY_RETRY_BACKOFF_MS,
        attempt_timeout: float = GATEWAY_ATTEMPT_TIMEOUT,
        isolator: Optional[FailureDomainIsolator] = None,
        peer_monitor: Optional[EasytierPeerMonitor] = None
    ):
        self.storage = storage
        self.router = router
        # 流中级 EOF 反馈 (2026-11-18): pump_streams "上游过早断开" 的滚动窗口
        # 计数, 达阈值写入一次探活失败 (断路器照常 degrade/exclude)。保守语义:
        # 上游站自身断流同样计入, 故阈值取多事件而非单发, 写入后清零重新累积 ——
        # 单渠道偶发上游抖动不会踢掉对其他消费方正常的节点。
        self._midstream_eof: dict = {}
        # fire-and-forget 后台任务持有集 (2026-11-19 review P3: 无引用的 task
        # 可能被 GC 中途回收; done 回调负责记日志)
        self._bg_tasks: set = set()
        self.host = host
        self.port = port
        self.server = None
        self.max_attempts = max(1, max_attempts)
        self.retry_backoff = max(0, retry_backoff_ms) / 1000.0
        self.attempt_timeout = max(0.1, attempt_timeout)
        # 网关共享密码（2026-11-14 深度 review 加固）：历史上 Basic password 只是文档
        # 约定的 "tetherpool"，网关从不校验 —— mesh 内任意进程可用任意/空密码消费全池
        # 出口。设 GATEWAY_PASSWORD 后强制校验（空值=维持旧行为，测试/本地零成本）。
        self.password: Optional[str] = os.environ.get("GATEWAY_PASSWORD", "").strip() or None
        # R3: one isolator per gateway; it degrades to single-node reporting for
        # domains that contain only one listener.
        self.isolator = isolator or FailureDomainIsolator(storage, router)
        # R4: optional peer-table watcher, started by `start()` when enabled.
        self.peer_monitor = peer_monitor
        self._peer_task = None
        # Relay attribution: per-account and per-exit counters let ops see which downstream
        # and which exit actually carry traffic. Both maps are capped so a hostile or buggy
        # downstream can never grow gateway memory without bound.
        self.relay_total: Dict[str, int] = {}
        self.relay_nodes: Dict[str, int] = {}
        # 2026-12-05 auth 拒绝溯源聚合: pre-auth 请求是可控输入, 逐条 logger.warning
        # 在 120s 周期探测 / 恶意扫描下无界刷日志。首见 (peer,target) 落全字段详单,
        # 窗口内重复只累加计数, 由 periodic reporter 汇总一条。双 map 均有界
        # (与 RELAY_LABEL_CAP 同款防御), 溢出条目并入 "<overflow>"。不落库。
        self._auth_reject_seen: set = set()
        self._auth_reject_counts: Dict[str, int] = {}
        self.AUTH_REJECT_MAP_CAP = 2000
        # 汇报节奏复用 relay_count reporter 的 relay_report_interval (60s 默认),
        # 不设独立常量 —— 曾有 AUTH_REJECT_REPORT_INTERVAL=600 但从未接线, 已删。
        self._auth_reject_window_start = time.monotonic()
        self.relay_count: int = 0
        self._relay_reported_count: int = 0
        # 0 disables the periodic reporter (per-connection DEBUG detail still exists).
        self.relay_report_interval = max(
            0.0, float(os.environ.get("GATEWAY_RELAY_SUMMARY_INTERVAL_SEC", "60"))
        )
        self._relay_task = None
        # 目标级健康兜底 (2026-11-14 宝可梦机场故障): 探活只测 ipify/CF, 机场出口对
        # Google/OpenAI 网段选择性故障时池仍报 healthy, 拨号又必然成功 (桥在本机),
        # R1 排除重试永远不触发 —— 业务请求会在中继建立后挂死。按目标类周期探活 +
        # 选路软排除 (临时 lease, 不迁移绑定), 候选被排除空时降级回绑定节点。
        self.target_health = TargetHealthTracker(
            bad_streak=max(1, int(os.environ.get("IP_POOL_TARGET_BAD_STREAK", "2"))),
            bad_ttl_seconds=float(os.environ.get("IP_POOL_TARGET_BAD_TTL", "660")),
            # 2026-12-05 ③: 退避/判决落盘, 重启不再归零 (原纯内存导致重启首轮
            # 全量重打 + 启动竞争期假坏集, 实测 bad 81->101)。
            state_path=os.environ.get(
                "IP_POOL_TARGET_HEALTH_STATE",
                "/opt/ip-pool/data/target_health_state.json"),
        )
        # 2026-12-05 ②: 只换到该目标类实测可达的节点 (scope=bound 下未探活的
        # unbound 替补 = 未验证, 是用户报障的间歇失败根因之一)。min_verified
        # 防冷启动/低覆盖时把候选压成空集; 不足时退化为"仅排除已知坏"。
        self._steer_verified_only = os.environ.get(
            "IP_POOL_STEER_VERIFIED_ONLY", "1") == "1"
        self._steer_min_verified = max(1, int(os.environ.get(
            "IP_POOL_STEER_MIN_VERIFIED", "10")))
        self._steer_universe_cache: Tuple[float, set] = (0.0, set())
        # 2026-12-05 ③: 启动后首轮判决一律不落盘 —— 实测每次重启首轮都是
        # 竞争期 ~280 条 Timeout (连接池/CPU 争用, 非真实节点故障), 若落盘
        # 下次重启就继承假坏集。稳态轮 (第 2 轮起) 才写。
        self._target_first_probe = True
        # 探活范围/节奏 (2026-12-05 负载治理): 全池 1311 healthy × 3 类 = 3933
        # 探测/轮, 实测轮长 318~461s ≫ 120s 间隔 → 常驻饱和 (2 vCPU load 7+)。
        # steer 只对实际承载账号的节点有意义: scope=bound 探 ~560 个绑定点位;
        # interval 300 + TTL 660 (≥2× 间隔) 保证覆盖率与故障记录留存。
        # concurrency 60 (非 40/120): 120 并发 × 3 类 + api 全池探活同跑时
        # 桥核握手段拥塞 → api 侧探活假失败 → 大批节点同时 degraded
        # (2026-12-05 02:03 实测 healthy 1311→606)。60 并发轮长 ~140s,
        # 仍远小于 300s 间隔, 突发压力减半。
        self.target_probe_scope = os.environ.get(
            "IP_POOL_TARGET_PROBE_SCOPE", "bound").strip().lower()
        self.target_probe_interval = max(
            0.0, float(os.environ.get("IP_POOL_TARGET_PROBE_INTERVAL", "300"))
        )
        self.target_probe_concurrency = max(
            1, int(os.environ.get("IP_POOL_TARGET_PROBE_CONCURRENCY", "60"))
        )
        self.target_probe_timeout = max(
            2.0, float(os.environ.get("IP_POOL_TARGET_PROBE_TIMEOUT", "8"))
        )
        self._target_probe_task = None
        self._target_last_bad: Dict[str, int] = {}
        # 心跳/静默失效护栏 (2026-12-05 review): target 探活历来只在坏集变化时
        # 打日志 —— is_permanent_redirect 事故期间全程零输出, 子系统死了数月
        # 无人知。改为每小时至少一条轮次摘要 + 失败占比异常立即 ERROR。
        self._target_last_beat = 0.0
        # 告警去重 (2026-12-05 实测反馈): 池里 `Timeout (>8s)` 长期占失败 90%,
        # 每轮都打同一条 systematic WARN 会变成 240 行/天 的噪声, 反而淹掉
        # "签名变了"这个真信号。同一签名只在首次或距上次告警 1h 时再报。
        self._target_last_sig = ""
        self._target_sig_ts = 0.0
        # steer 计量 (按目标类累计): 兜底实际改道了多少请求, /metrics 与 relay
        # summary 都能看到 —— "探活绿但业务死"期间的救流量直接可查。
        self.target_steers: Dict[str, int] = {}
        # metrics 缓冲 (数据流优化 2026-11-14): 旧实现每个请求往 SQLite 写一次
        # 直方图事务 —— 成功路径上唯一的写操作。改为内存累计 + 5s 批量刷盘,
        # 崩溃最多丢 5s 的 ops 计数 (非计费数据, 可接受)。
        self._metrics_buffer: list = []
        self._metrics_flush_interval = max(
            1.0, float(os.environ.get("GATEWAY_METRICS_FLUSH_SEC", "5"))
        )
        self._metrics_task = None

    # Cap on distinct labels per relay map; extra keys collapse into "other".
    RELAY_LABEL_CAP = 2000

    @classmethod
    def _relay_key(cls, raw: str, table: Dict[str, int], cap: int = None) -> str:
        """Collapses anonymous ids and overflow into bounded labels."""
        key = raw if not raw.startswith("anon_") else "anon"
        limit = cls.RELAY_LABEL_CAP if cap is None else cap
        if key not in table and len(table) >= limit:
            return "other"
        return key

    MIDSTREAM_EOF_THRESHOLD = 4       # 窗口内过早断开次数达到即写探活失败
    MIDSTREAM_EOF_WINDOW = 600.0      # 滚动窗口秒数

    def _handle_midstream_eol(self, node_name: str, outcome: str) -> None:
        """pump_streams 上游过早断开 (upstream_first/both_error) 的节点级反馈。

        滚动窗口计数达 MIDSTREAM_EOF_THRESHOLD -> 通过既有探活失败通道写一次
        (断路器 degrade/exclude), 写入后清零重新累积。与 CONNECT 失败反馈互补:
        CONNECT 失败管建连层, 这里管隧道建立后的流中断层 —— 坏线路在两个层面
        都会被自动退出分配, 不再依赖消费方日志 scraping 才能发现。"""
        if outcome != "upstream_reset":
            return  # 防御纵深: 非 reset 语义一律不计 (调用点已过滤, 双保险)
        try:
            dq = self._midstream_eof.setdefault(node_name, collections.deque())
            now = time.time()
            dq.append(now)
            while dq and now - dq[0] > self.MIDSTREAM_EOF_WINDOW:
                dq.popleft()
            if not dq:
                # 滚动窗口清空后删条目 (2026-11-28 review P2: 节点被驱逐/下线后
                # 残留空 deque 是无界 dict 缓慢泄漏; 有窗口数据才保留)。
                self._midstream_eof.pop(node_name, None)
                return
            if len(dq) < self.MIDSTREAM_EOF_THRESHOLD:
                return
            dq.clear()
            logger.warning("Midstream premature close threshold reached for %s (%s) — "
                           "recording probe failure (circuit breaker will degrade/exclude)",
                           node_name, outcome)
            # 2026-11-19 review P3: fire-and-forget task 需持引用 + done 回调,
            # 否则 CPython 可能中途回收 (反馈信号静默丢失且无痕迹)
            t = asyncio.get_running_loop().create_task(
                self._record_midstream_failure(node_name, outcome))
            self._bg_tasks.add(t)
            t.add_done_callback(self._bg_task_done)
        except Exception as e:
            logger.error("Midstream EOF feedback failed for %s: %s", node_name, e)

    def _bg_task_done(self, task: "asyncio.Task") -> None:
        """后台任务回收: 记录非取消异常, 释放引用。"""
        self._bg_tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            logger.error("background task failed: %s", task.exception())

    async def _record_midstream_failure(self, node_name: str, outcome: str) -> None:
        # 2026-11-27 反馈抑制: mesh 节点中途断流同样不写库 (与 CONNECT 失败同口径)。
        if SUPPRESS_MESH_FEEDBACK:
            try:
                _node = await asyncio.to_thread(self.storage.get_node, node_name)
                if _node is not None and _is_mesh_host(_node.host):
                    return
            except Exception:
                pass  # 查不到节点时按旧行为写库, 不静默丢信号
        try:
            _, _event = await _to_thread_lock_safe(
                self.storage.update_probe_result, ProbeResult(
                    node_name=node_name,
                    success=False,
                    error=f"gateway_midstream_eof: {outcome} (upstream closed before client)"[:120],
                )
            )
        except Exception as probe_err:
            # 与 CONNECT 失败反馈同口径: 写失败只丢观测, 不影响请求
            print(f"[-] Midstream probe-result write failed for {node_name}: {probe_err}")

    def _record_relay(self, account_id: str, node_name: str, target: str) -> None:
        acct = self._relay_key(account_id, self.relay_total, self.RELAY_LABEL_CAP)
        node = self._relay_key(node_name, self.relay_nodes, self.RELAY_LABEL_CAP)
        self.relay_total[acct] = self.relay_total.get(acct, 0) + 1
        self.relay_nodes[node] = self.relay_nodes.get(node, 0) + 1
        self.relay_count += 1
        # Per-connection detail stays at DEBUG: at one INFO line per relayed request the
        # production journal grew without bound. The periodic `relay_summary` reports the
        # same information once per interval, and /metrics keeps the exact counters, so
        # nothing is lost by demoting this line.
        logger.debug("relay established account=%s node=%s target=%s", acct, node, target)

    def relay_summary(self) -> Dict[str, Any]:
        """
        Bounded snapshot of relay activity since the previous report.

        Called only by the periodic reporter: a year of traffic costs one journald line
        per interval instead of one per connection. Returns the interval delta plus the
        top accounts and exits — which is what actually answers "who is using this".
        """
        delta = self.relay_count - self._relay_reported_count
        self._relay_reported_count = self.relay_count
        top_accounts = sorted(self.relay_total.items(), key=lambda kv: (-kv[1], kv[0]))[:5]
        top_nodes = sorted(self.relay_nodes.items(), key=lambda kv: (-kv[1], kv[0]))[:5]
        return {
            "relays": delta,
            "total": self.relay_count,
            "accounts": len(self.relay_total),
            "nodes": len(self.relay_nodes),
            "top_accounts": top_accounts,
            "top_nodes": top_nodes,
            "target_bad": self.target_health.bad_counts(),
            "target_steers": dict(self.target_steers),
        }

    @staticmethod
    def _escape_label(value: str) -> str:
        """Prometheus exposition-format label escaping (review #5): account_id
        来自客户端头, 未转义的 \" 与 \\n 可注入任意 metric 行毒化抓取。"""
        return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")

    @staticmethod
    def _sanitize_log_field(value: str, cap: int = 40) -> str:
        """pre-auth 可控输入的日志安全过滤: 不可打印字符替 '?', 截断到 cap。
        防日志伪造 (注入 \n 伪造日志行) 与超长 UA 刷日志体积。空串返回 '<none>'。"""
        cleaned = "".join(ch if ch.isprintable() else "?" for ch in value)[:cap]
        return cleaned or "<none>"

    @staticmethod
    def _safe_log_target(target: str) -> str:
        """Keep auth diagnostics to a redacted host/port, never URL credentials or query.
        2026-12-05: 补 printable 过滤 (注释声称 printable 但实现没有 —— target 可含
        控制字符注入日志行), 与 user/ua 字段同规。"""
        try:
            parsed = urllib.parse.urlsplit(target)
            if parsed.hostname:
                host = parsed.hostname
                port = parsed.port
                return ForwardProxyGateway._sanitize_log_field(
                    f"{host}:{port}" if port else host, cap=80)
            return ForwardProxyGateway._sanitize_log_field(
                target.split("?", 1)[0].split("#", 1)[0], cap=80)
        except (ValueError, UnicodeError):
            return "<invalid-target>"

    def _record_auth_reject(self, client_ip: str, client_port, method: str,
                            target: str, presented_user: str, ua: str) -> None:
        """auth 拒绝观测: 首见 (peer,target,method) 落全字段 warning, 重复只计数。

        目的 = 溯源 (source port 可与 netstat/lsof 关联找进程), 不是放宽鉴权。
        有界: set/dict 溢出并入 "<overflow>" 计数, 不无界增长; 不做 DB 写。"""
        key = (f"{client_ip}|{self._safe_log_target(target)}|"
               f"{self._sanitize_log_field(method.upper(), cap=16)}")
        if key not in self._auth_reject_seen:
            if len(self._auth_reject_seen) >= self.AUTH_REJECT_MAP_CAP:
                self._auth_reject_counts["<overflow>"] = \
                    self._auth_reject_counts.get("<overflow>", 0) + 1
                return
            self._auth_reject_seen.add(key)
            logger.warning(
                "gateway auth rejected: peer=%s port=%s method=%s target=%s user=%s ua=%s",
                client_ip,
                client_port if isinstance(client_port, int) else "<unix>",
                self._sanitize_log_field(method.upper(), cap=16),
                self._safe_log_target(target),
                self._sanitize_log_field(presented_user),
                self._sanitize_log_field(ua),
            )
        bucket = key if len(self._auth_reject_counts) < self.AUTH_REJECT_MAP_CAP else "<overflow>"
        self._auth_reject_counts[bucket] = self._auth_reject_counts.get(bucket, 0) + 1

    def auth_reject_summary(self) -> Dict[str, Any]:
        """periodic reporter 调用: 窗口内有界聚合快照并清窗。
        返回 {window_seconds, rejected, top}: top 是按计数排序的前 10 键。"""
        now = time.monotonic()
        window = now - self._auth_reject_window_start
        self._auth_reject_window_start = now
        counts, self._auth_reject_counts = self._auth_reject_counts, {}
        self._auth_reject_seen.clear()
        total = sum(counts.values())
        top = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:10]
        return {"window_seconds": round(window, 1), "rejected": total, "top": top}

    def render_metrics(self) -> bytes:
        lines = [
            "# HELP tetherpool_gateway_relay_total Relay connections established per account.",
            "# TYPE tetherpool_gateway_relay_total counter",
        ]
        for acct, count in sorted(self.relay_total.items()):
            lines.append('tetherpool_gateway_relay_total{account="%s"} %d'
                         % (self._escape_label(acct), count))
        lines.append("# HELP tetherpool_gateway_relay_by_node_total Relay connections established per exit node.")
        lines.append("# TYPE tetherpool_gateway_relay_by_node_total counter")
        for node, count in sorted(self.relay_nodes.items()):
            lines.append('tetherpool_gateway_relay_by_node_total{node="%s"} %d'
                         % (self._escape_label(node), count))
        lines.append("# HELP tetherpool_gateway_target_steers_total Requests steered away from target-class-bad exits (cumulative).")
        lines.append("# TYPE tetherpool_gateway_target_steers_total counter")
        for cls, count in sorted(self.target_steers.items()):
            lines.append('tetherpool_gateway_target_steers_total{class="%s"} %d'
                         % (self._escape_label(cls), count))
        return ("\n".join(lines) + "\n").encode()

    def _extract_routing_headers(self, headers_dict: Dict[str, str], client_ip: str) -> RoutingContext:
        """
        Extracts account_id, region, egress_type, service, tier, and tier_policy from headers or Proxy-Authorization.
        Supports:
        - X-Account-Id
        - Proxy-Authorization: Basic <base64(parametric_user:password)>
        - X-Region
        - X-Egress-Type
        - X-Tier: premium / standard
        - X-Tier-Policy: standard_first / premium_first / premium_only / standard_only
        - X-Service / X-Target-Service
        """
        account_id = headers_dict.get("x-account-id")
        auth_region = None
        auth_egress = None
        auth_service = None
        auth_tier = None
        auth_policy = None
        auth_force_rebind = False
        auth_region_strict = False
        auth_bind_persist = False
        auth_pinned_node = None

        if "proxy-authorization" in headers_dict:
            auth_val = headers_dict["proxy-authorization"].strip()
            if auth_val.lower().startswith("basic "):
                try:
                    # 解码容错与 _password_ok 同规 (errors="replace"): 密码门用
                    # replace 解码可放行非 UTF-8 用户名, 这里若用严格解码会把
                    # 已过 407 的请求静默打成 anon (不落库/丢粘性/无日志)。
                    decoded = base64.b64decode(auth_val[6:].strip()).decode("utf-8", "replace")
                    user_part = decoded.split(":", 1)[0] if ":" in decoded else decoded
                    parsed = parse_proxy_credentials(user_part)
                    if not account_id:
                        # 其余路由元数据维持 X-Account-Id 头优先 (既有消费方
                        # 双头并用, 解析用户名会改写绑定语义, 不动)。
                        account_id = parsed.account_id
                        auth_region = parsed.region
                        auth_egress = parsed.egress_type
                        auth_service = parsed.service
                        auth_tier = parsed.tier
                        auth_policy = parsed.tier_policy
                        auth_force_rebind = parsed.force_rebind
                        auth_region_strict = parsed.region_strict
                        auth_bind_persist = parsed.bind_persist
                    # pinned (2026-12-04) 不参与头优先级: 双头并存时若被
                    # X-Account-Id 抢占解析而静默丢弃 = 静默降级普通路由,
                    # 违反 pinned 逐节点独立出口语义。
                    auth_pinned_node = parsed.pinned_node
                except Exception as parse_err:
                    # 唯一剩余来源: b64 非法 (密码门已用同一 b64decode 放行,
                    # 理论不可达, 防御性兜底)。必须可观察, 不再静默吞。
                    logger.warning(
                        "credential parse failed (routing as anonymous): peer=%s err=%s",
                        client_ip, parse_err,
                    )

        if not account_id:
            # Ephemeral ID for anonymous requests so pool naturally distributes without pinning all localhost requests
            account_id = f"anon_{uuid.uuid4().hex[:8]}"

        region = headers_dict.get("x-region") or auth_region
        egress_type = headers_dict.get("x-egress-type") or auth_egress
        service = headers_dict.get("x-service") or headers_dict.get("x-target-service") or auth_service
        tier = headers_dict.get("x-tier") or auth_tier
        if tier:
            tier = tier.strip().lower()
        tier_policy = headers_dict.get("x-tier-policy") or auth_policy
        if tier_policy:
            tier_policy = tier_policy.strip().lower()

        rebind_hdr = headers_dict.get("x-rebind") or headers_dict.get("x-force-rebind")
        force_rebind = auth_force_rebind
        if rebind_hdr:
            force_rebind = rebind_hdr.strip().lower() in ("true", "1", "yes")

        strict_hdr = headers_dict.get("x-region-strict")
        region_strict = auth_region_strict
        if strict_hdr:
            region_strict = strict_hdr.strip().lower() in ("true", "1", "yes")

        persist_hdr = headers_dict.get("x-bind-persist")
        bind_persist = auth_bind_persist
        if persist_hdr:
            bind_persist = persist_hdr.strip().lower() in ("true", "1", "yes")

        return RoutingContext(
            account_id=account_id,
            region=region,
            egress_type=egress_type,
            service=service,
            tier=tier,
            tier_policy=tier_policy,
            force_rebind=force_rebind,
            region_strict=region_strict,
            bind_persist=bind_persist,
            pinned_node=auth_pinned_node
        )

    async def connect_upstream_adaptive(
        self,
        node: ProxyNode,
        target_host: str,
        target_port: int,
        timeout: float = CONNECT_TIMEOUT,
        allow_emergency_bridge: bool = True,
    ) -> Tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        """
        Adaptive upstream connection supporting Direct, Relay Cascade, and Fallback.
        Handles unreachable mesh nodes or sandboxed environments without IPv6.

        allow_emergency_bridge=False (pinned 路径专用, 2026-12-04): 禁用「级联全败
        时以 relay hop 直接作出口」的应急桥 —— 那会把出口 IP 换成中继节点, 违反
        pinned 逐节点独立出口语义。链路级回退 (direct -> 经 relay 级联到同一 node)
        保留, 因出口仍是该 pinned 节点。
        """
        # 2026-11-27 mesh 链修法 (2026-12-03 恢复, 2026-12-05 再合并): mesh 节点
        # 直连腿无路由必挂起, 中继腿够不着私有地址, 应急桥会静默出错误区域出口
        # —— 三条旧腿全部跳过, 只走本地 chain 网关 (节点名做 SOCKS5 用户名, 与
        # prober 同款); 失败即抛, 由调用方换下一个节点重试 (pinned 路径则报
        # pinned connect failed, chain 拨的正是 pinned 节点本身, 出口语义不变),
        # 不兜底到错误出口。chain 腿拿满整个 attempt 预算 (直连腿根本不存在)。
        if _is_mesh_host(node.host):
            # 2026-12-06 chain 单点故障护栏: 本地 chain 网关进程挂掉时, 这里
            # 每次拨号都是 ConnectionRefused —— 若按节点失败照常写库, 一次
            # chain 故障会把整个 mesh 舰队误标 dead。识别 refused 并改抛
            # MeshChainUnreachableError, 由调用方跳过节点级 DB 反馈。
            # 仅 ConnectionRefused 算 chain 故障; timeout/其他 OSError 仍按
            # 节点失败正常反馈 (raise 穿透)。
            try:
                return await socks5_connect_auth(
                    MESH_CHAIN_HOST, MESH_CHAIN_PORT,
                    target_host, target_port,
                    username=node.name,
                    timeout=max(self.attempt_timeout, MESH_CHAIN_TIMEOUT),
                )
            except Exception as exc:
                if not _is_conn_refused(exc):
                    raise
                self._record_mesh_chain_unreachable()
                logger.error(
                    "[MESH_CHAIN_UNREACHABLE] mesh chain gateway %s:%s refused "
                    "the dial (node=%s, target=%s:%s); skipping node-level DB "
                    "feedback — chain-level outage, all mesh nodes affected",
                    MESH_CHAIN_HOST, MESH_CHAIN_PORT, node.name,
                    target_host, target_port,
                )
                raise MeshChainUnreachableError(
                    f"mesh chain gateway {MESH_CHAIN_HOST}:{MESH_CHAIN_PORT} "
                    f"unreachable (connection refused); not a node fault"
                ) from exc

        # 热路径上 resolve_relay_hop 含同步 sqlite 查询 (busy 等待可达 10s),
        # 必须移出事件环 —— 否则 DB 抖动会冻结全部并发连接 (2026-11-28 review P0)。
        relay_hop = await asyncio.to_thread(self.router.resolve_relay_hop, node)

        # 1. DIRECT_ONLY mode
        if node.relay_mode == RelayMode.DIRECT_ONLY.value or not relay_hop:
            return await socks5_connect(node.host, node.port, target_host, target_port, timeout=timeout)

        # 四轮 review G2 (预算内链路公平分片): 外层 wait_for(attempt_timeout)
        # 拿的是同一预算, direct 腿曾吃满整个 2s (direct_timeout=min(10,2)=2.0),
        # direct 挂起时 relay 级联/应急桥在预算内永远轮不到 —— 恰好是 fallback
        # 存在的那个场景。给 relay 腿保底一半预算, direct 只拿剩余。
        budget = max(timeout, self.attempt_timeout)
        direct_budget = max(0.5, budget / 2.0)
        relay_budget = max(0.5, budget - direct_budget)

        # 2. RELAY_PREFERRED mode
        if node.relay_mode == RelayMode.RELAY_PREFERRED.value:
            try:
                return await socks5_relay_connect(
                    relay_host=relay_hop.host,
                    relay_port=relay_hop.port,
                    target_proxy_host=node.host,
                    target_proxy_port=node.port,
                    dest_host=target_host,
                    dest_port=target_port,
                    timeout=relay_budget
                )
            except Exception:
                return await socks5_connect(node.host, node.port, target_host, target_port, timeout=direct_budget)

        # 3. RELAY_FALLBACK mode (Default)
        try:
            return await socks5_connect(node.host, node.port, target_host, target_port, timeout=direct_budget)
        except Exception:
            # Direct connection failed (e.g. host unreachable, UDP blocked, no IPv6).
            # Fallback to relay cascade!
            try:
                return await socks5_relay_connect(
                    relay_host=relay_hop.host,
                    relay_port=relay_hop.port,
                    target_proxy_host=node.host,
                    target_proxy_port=node.port,
                    dest_host=target_host,
                    dest_port=target_port,
                    timeout=relay_budget
                )
            except Exception:
                if not allow_emergency_bridge:
                    # pinned 语义: 应急桥会换出口 IP, 禁用 —— 直接失败, 由调用方
                    # 报 pinned connect failed (绝不落到别的出口)。
                    raise
                # Both direct and chained relay failed; emergency bridge via relay hop directly as egress
                return await socks5_connect(relay_hop.host, relay_hop.port, target_host, target_port, timeout=relay_budget)

    def _record_attempts(self, attempts: int):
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
        # 由 _metrics_flush_loop 每 5s 批量落库 (崩一个 flush 周期至多丢 5s 计数)。
        # 惰性初始化: 测试里的 __new__ 裸实例与主流程都安全。
        buffer = getattr(self, "_metrics_buffer", None)
        if buffer is None:
            buffer = []
            self._metrics_buffer = buffer
        buffer.extend(entries)

    def _record_mesh_chain_unreachable(self):
        """chain 单点故障计数 (2026-12-06): 独立于节点级失败指标, 供运维区分
        「chain 网关进程挂了」与「mesh 节点死了」。与 _record_attempts 同款
        内存缓冲 + 5s 批量落库, 惰性初始化兼容测试裸实例。"""
        entries = [(
            "ip_pool_mesh_chain_unreachable_total",
            {"chain": f"{MESH_CHAIN_HOST}:{MESH_CHAIN_PORT}"}, 1.0,
        )]
        buffer = getattr(self, "_metrics_buffer", None)
        if buffer is None:
            buffer = []
            self._metrics_buffer = buffer
        buffer.extend(entries)

    async def _open_pinned_upstream(
        self,
        pinned_node: str,
        target_host: str,
        target_port: int,
        service: Optional[str],
    ):
        """钉住节点的单次拨号路径 (2026-12-04 clash 导出中继)。

        与常规 acquire 路径的差异: 不建/不读粘性绑定, 不做目标类 steer, 不因失败
        换节点重试, 失败后不 rehome。仅保留可观测性写 (probe 失败计数 + relay 归因
        + note_success), 这些不改出口选择。节点缺失/不健康 -> 503; 拨号失败 ->
        502; 均不得落到其它节点。
        """
        # fail-closed (2026-12-04): 空 token = 凭据格式损坏 (如被截断的
        # "clash-export__node_")。此时「想要哪个出口」未知 —— 静默普通路由会
        # 把请求换到任意出口; 显式 503 让上游立即发现凭据问题。
        if not pinned_node:
            self._record_attempts(1)
            raise UpstreamFailoverError(
                ERR_POOL_EXHAUSTED,
                "Empty pinned node token; refusing to route as normal "
                "(fail-closed, pinned semantics)",
            )
        node = await asyncio.to_thread(self.storage.get_node, pinned_node)
        if not node or node.status == HealthStatus.DISABLED.value:
            self._record_attempts(1)
            raise UpstreamFailoverError(
                ERR_POOL_EXHAUSTED,
                f"Pinned node {pinned_node} not found in pool",
            )
        if node.status not in (HealthStatus.HEALTHY.value, HealthStatus.DEGRADED.value,
                               HealthStatus.HALF_OPEN.value):
            self._record_attempts(1)
            raise UpstreamFailoverError(
                ERR_NO_HEALTHY_TARGET,
                f"Pinned node {pinned_node} is {node.status}; refusing to fail over "
                "to a different exit (pinned semantics)",
            )
        # mesh 节点走本地 chain 网关, chain 腿预算是 max(attempt_timeout,
        # MESH_CHAIN_TIMEOUT) (connect_upstream_adaptive 内部) —— 外层 wait_for
        # 必须不小于腿预算, 否则 chain 正常慢拨 (mesh RTT 300ms+) 会被提前击穿,
        # 失败归因错乱。非 mesh 节点预算不变。
        _pinned_budget = (
            max(self.attempt_timeout, MESH_CHAIN_TIMEOUT)
            if _is_mesh_host(node.host) else self.attempt_timeout
        )
        try:
            streams = await asyncio.wait_for(
                self.connect_upstream_adaptive(
                    node=node, target_host=target_host, target_port=target_port,
                    allow_emergency_bridge=False,
                ),
                timeout=_pinned_budget,
            )
        except MeshChainUnreachableError:
            # chain 单点故障 (2026-12-06): 全 mesh 节点拨号都会同样 refused,
            # 不是本节点的错 —— 跳过探活写库 (避免舰队误标 dead)。pinned 语义
            # 不变: 不换节点, 直接报错。
            self._record_attempts(1)
            logger.error("pinned upstream %s connect failed: mesh chain gateway "
                         "%s:%s unreachable; node feedback skipped (chain-level outage)",
                         node.name, MESH_CHAIN_HOST, MESH_CHAIN_PORT)
            raise UpstreamFailoverError(
                ERR_NO_HEALTHY_TARGET,
                f"Pinned node {node.name} connect failed; no failover (pinned semantics)",
            )
        except Exception as exc:
            # 可观测性: 失败喂断路器 (与常规路径同规), 但绝不换节点。
            try:
                await _to_thread_lock_safe(
                    self.storage.update_probe_result, ProbeResult(
                        node_name=node.name,
                        success=False,
                        error=f"pinned_connect_failed: {exc}"[:120],
                    )
                )
            except Exception as probe_err:
                print(f"[-] Probe-result write failed for pinned {node.name}: {probe_err}")
            self._record_attempts(1)
            # 2026-11-23 G2 同口径: 内部细节只落日志, 不进客户端响应体。
            logger.error("pinned upstream %s connect failed for %s: %s",
                         node.name, target_host, exc)
            raise UpstreamFailoverError(
                ERR_NO_HEALTHY_TARGET,
                f"Pinned node {node.name} connect failed; no failover (pinned semantics)",
            )
        self._record_attempts(1)
        try:
            # note_success 是同步 sqlite 调用 (failover.py), 移出事件环 ——
            # 否则一次 DB 抖动会冻结全部并发连接。
            await asyncio.to_thread(self.isolator.note_success, node.name)
        except Exception as note_err:
            print(f"[-] Isolator note_success failed for {node.name}: {note_err}")
        self._record_relay(f"pinned:{node.name}", node.name, f"{target_host}:{target_port}")
        return node, streams[0], streams[1]

    async def _steer_node_universe(self) -> set:
        """steering 收紧用的节点全集 (60s 缓存, 全表读走线程避免卡事件环)。

        仅用于「universe - good」求未验证集; 取不到时返回旧缓存, 空集会让
        gateway 退化为仅排除已知坏 (不制造空候选)。"""
        now = time.monotonic()
        ts, cached = self._steer_universe_cache
        if cached and now - ts < 60.0:
            return cached
        try:
            # 2026-12-05 性能: 用 TTL 快照 (list_nodes_snapshot 自带 data_version
            # 跨进程护栏) 代替每分钟一次全表读 + 1626 个 ProxyNode 反序列化。
            nodes = await asyncio.to_thread(self.storage.list_nodes_snapshot)
            cached = {n.name for n in nodes}
        except Exception as exc:
            logger.debug("steer universe refresh failed: %s", exc)
        self._steer_universe_cache = (now, cached or set())
        return self._steer_universe_cache[1]

    async def _open_upstream(
        self,
        account_id: str,
        region: Optional[str],
        egress_type: Optional[str],
        service: Optional[str],
        target_host: str,
        target_port: int,
        tier: Optional[str] = None,
        tier_policy: Optional[str] = None,
        force_rebind: bool = False,
        region_strict: bool = False,
        bind_persist: bool = False,
        pinned_node: Optional[str] = None,
    ):
        """
        Opens the upstream SOCKS5 tunnel for an account, bounded by `max_attempts` (R1).

        Only the CONNECT/dial phase happens here; once streams are returned the caller
        starts forwarding, and no retry can happen after that — a forwarded request must
        never be replayed (R1 constraint, and the exact reason grok2api's incident was
        expensive: it retried at the wrong layer).

        On each failure the node is (a) excluded for the rest of THIS request, (b) fed to
        the circuit breaker, and (c) reported to the failure-domain isolator so a dead
        host takes all of its listeners down in one sweep (R3). When the budget is spent,
        the account's durable binding is moved to a healthy node (R2) so the *next* request
        succeeds even if this one cannot.

        pinned_node (2026-12-04 clash 导出中继): 非空时完全绕过粘性绑定/steer/重试
        换节点/rehome —— 只拨该节点一次, 失败直接报错。逐节点独立出口语义下, 静默
        换出口 = 数据面谎言, 严禁。
        """
        # fail-closed (2026-12-04): `is not None` 而非 truthy —— 空 token
        # (凭据含 node_ 但值为空, 如 "clash-export__node_") 也必须走 pinned
        # 路径并显式报错, 绝不能静默降级为普通 acquire 路由 (那会把「钉住某
        # 节点」的请求偷换到任意出口)。
        if pinned_node is not None:
            return await self._open_pinned_upstream(
                pinned_node, target_host, target_port, service,
            )
        excluded: set = set()
        last_err: Optional[Exception] = None
        attempts = 0
        last_node_name: Optional[str] = None

        # 目标级软排除集 (兜底): 该目标类下探活连续失败的节点。所有 attempt 都携带,
        # attempt 0 用临时 lease 语义 (不迁移绑定); attempt >0 已是真实失败路径,
        # R2 持久重绑语义不变。
        target_cls = classify_target(target_host)
        # 热路径读预计算缓存 (二轮 review): bad_nodes() 每请求 O(N) 全表扫描,
        # 缓存由探活循环每轮 refresh, 轮内新鲜度足够 (TTL 自适应覆盖轮长)。
        steer_bad: set = set()
        if target_cls:
            bad = self.target_health.cached_bad_nodes(target_cls)
            good = (self.target_health.cached_good_nodes(target_cls)
                    if self._steer_verified_only else set())
            if self._steer_verified_only and len(good) >= self._steer_min_verified:
                # 2026-12-05 ②: 候选收紧为该类实测可达集。未探活的 unbound 节点
                # 一并排除 —— 宁可留在(或回到)绑定节点, 也不换成未验证出口。
                steer_bad = bad | (await self._steer_node_universe() - good)
            else:
                # 证据不足 (冷启动首轮/覆盖过低/开关关闭): 只排除已知坏, 与原行为一致。
                steer_bad = bad

        for attempt in range(self.max_attempts):
            if attempt > 0 and self.retry_backoff > 0:
                await asyncio.sleep(self.retry_backoff)

            # 2026-12-05: acquire 持久化是单条记录 (batch_save_allocations 单条
            # = 单事务全有或全无), 阶梯 re-entrant 且 router 内无内存副作用,
            # locked 抖动时整调用重试 = 同一约束集再来一次分配, 语义等价;
            # attempt 语义 (force_rebind/exclude_transient) 保持不变。
            lease = await _to_thread_lock_safe(
                self.router.acquire_for_account,
                account_id=account_id,
                region=region,
                egress_type=egress_type,
                tier=tier,
                tier_policy=tier_policy,
                service=service,
                force_rebind=force_rebind or (attempt > 0),
                exclude_nodes=excluded | steer_bad,
                region_strict=region_strict,
                bind_persist=bind_persist,
                exclude_transient=(attempt == 0),
            )
            if not lease and attempt == 0 and steer_bad:
                # 降级: 目标类坏节点占满候选 (如整个 us-west 池对该类失联) ->
                # 无引导重试。宁可走坏出口, 绝不 503 —— 坏出口上目标类之外的
                # 流量仍可用, 且探活恢复后自动回到绑定节点。
                lease = await _to_thread_lock_safe(
                    self.router.acquire_for_account,
                    account_id=account_id,
                    region=region,
                    egress_type=egress_type,
                    tier=tier,
                    tier_policy=tier_policy,
                    service=service,
                    force_rebind=force_rebind,
                    exclude_nodes=excluded,
                    region_strict=region_strict,
                    bind_persist=bind_persist,
                )
            if lease and attempt == 0 and target_cls and lease.steered:
                self.target_steers[target_cls] = self.target_steers.get(target_cls, 0) + 1
            if not lease:
                # The pool itself cannot serve this request; retrying cannot help.
                self._record_attempts(max(attempts, 1))
                raise UpstreamFailoverError(
                    ERR_POOL_EXHAUSTED,
                    "No available proxy nodes in IP pool"
                )

            # legacy 镜像 lease 无拨号字段时回退查库 (阻塞 sqlite, 同样移出事件环)
            node = lease if lease.host is not None else \
                await asyncio.to_thread(self.storage.get_node, lease.node_name)
            if not node:
                excluded.add(lease.node_name)
                continue

            last_node_name = node.name
            attempts += 1
            # mesh 节点的腿预算是 max(attempt_timeout, MESH_CHAIN_TIMEOUT)
            # (connect_upstream_adaptive 内部), 外层 wait_for 必须同下限 ——
            # 否则 chain 正常慢拨会被提前击穿并把节点误记失败。非 mesh 不变。
            _attempt_budget = (
                max(self.attempt_timeout, MESH_CHAIN_TIMEOUT)
                if _is_mesh_host(node.host) else self.attempt_timeout
            )
            try:
                streams = await asyncio.wait_for(
                    self.connect_upstream_adaptive(
                        node=node, target_host=target_host, target_port=target_port
                    ),
                    timeout=_attempt_budget,
                )
                self._record_attempts(attempts)
                # A listener answered: re-arm its domain so a genuine second outage is not
                # swallowed by the trip cooldown left over from the previous one.
                try:
                    # note_success 是同步 sqlite 调用 (failover.py), 移出事件环
                    # —— 成功路径也不能让一次 DB 抖动冻结全部并发连接。
                    await asyncio.to_thread(self.isolator.note_success, node.name)
                except Exception as note_err:
                    print(f"[-] Isolator note_success failed for {node.name}: {note_err}")
                # Per-account attribution for the unified gateway (ops hotfix carried over
                # from production: without it there is no way to see which downstream
                # account generated the traffic).
                self._record_relay(account_id, node.name, f"{target_host}:{target_port}")
                # 流中级 EOF 反馈 (2026-11-18): 调用方需要 node 身份才能把
                # "上游过早断开" 归因到具体节点 (原只返回 streams 无法归因)。
                return node, streams[0], streams[1]
            except Exception as exc:
                last_err = exc
                excluded.add(node.name)

                # 2026-11-27 反馈抑制 (临时缓解): mesh 节点 + 抑制开启时跳过
                # 本轮全部三步 (探活写库/隔离器/重绑), 健康判定只留给 prober。
                # 2026-12-06 chain 单点故障护栏: MeshChainUnreachableError 一律
                # 并入同口径跳过, **不受 SUPPRESS_MESH_FEEDBACK 开关控制** ——
                # 生产已关抑制 (GATEWAY_SUPPRESS_MESH_FEEDBACK=0), 但 chain 进程
                # 挂掉时的 ConnectionRefused 仍不是节点信号, 误写库会把整个
                # mesh 舰队标 dead。timeout/其他 OSError 不在此列, 照常反馈。
                _chain_unreachable = isinstance(exc, MeshChainUnreachableError)
                _suppress_mesh_feedback = (
                    (SUPPRESS_MESH_FEEDBACK or _chain_unreachable)
                    and _is_mesh_host(node.host)
                )
                if _suppress_mesh_feedback:
                    event = None
                    domain_result: Dict[str, object] = {"action": "suppressed_mesh_feedback"}
                else:
                    # 阻塞 sqlite 写移出事件环 (二轮 review #2): 失败路径在 3000 并发下
                    # 每次写库都是一次全事件环停顿; rehome 内部含写锁与多表事务, 同理。
                    # 三轮 review #2: 此写裸露时一次 sqlite 抖动会从 except 块直接炸出
                    # retry 循环 -> 请求 502 而不是换下一节点。失败路径的观测写必须
                    # 与业务重试解耦: 写失败只丢观测, 不杀 failover。
                    try:
                        _, event = await _to_thread_lock_safe(
                            self.storage.update_probe_result, ProbeResult(
                                node_name=node.name,
                                success=False,
                                error=f"gateway_connect_failed: {exc}"[:120],
                            )
                        )
                    except Exception as probe_err:
                        print(f"[-] Probe-result write failed for {node.name} (failover continues): {probe_err}")
                        event = None

                    # R3: a connection-layer failure is a host-level signal, not a port-level
                    # one. The isolator decides whether this collapses the whole domain, but
                    # only once the node's own circuit breaker has confirmed a DEAD transition
                    # (a single failed dial is not a host failure).
                    domain_result: Dict[str, object] = {"action": "no_isolator"}
                    if self.isolator is not None:
                        try:
                            # report_unreachable 内部含 isolator 锁 + 多表事务 (可能触发
                            # 全域 mark_dead + rehome), 同为阻塞调用, 移出事件环。
                            domain_result = await asyncio.to_thread(
                                self.isolator.report_unreachable,
                                node.name,
                                reason="gateway_connect_failed",
                                confirmed_dead=bool(
                                    event and event.to_state == HealthStatus.DEAD.value
                                ),
                            )
                        except Exception as isolation_err:
                            print(f"[-] Failure-domain isolation error for {node.name}: {isolation_err}")

                    # Per-node circuit trip still drains that node's own bindings when the
                    # domain did not trip (e.g. a genuinely single broken listener).
                    if (
                        domain_result.get("action") != "isolated"
                        and event
                        and event.to_state == HealthStatus.DEAD.value
                        and self.router
                    ):
                        try:
                            # 同 #2: rehome 含写锁事务, 移出事件环
                            await asyncio.to_thread(self.router.rehome_leases_for_node, node.name)
                        except Exception as rehome_err:
                            print(f"[-] Error rehoming leases for {node.name} on gateway failure: {rehome_err}")

        self._record_attempts(max(attempts, 1))
        try:
            await asyncio.to_thread(
                self.storage.incr_metric,
                "ip_pool_retry_exhausted_total",
                {"service": service or "default", "reason": "connect_failed"}
            )
        except Exception as metric_err:
            print(f"[-] Failed to record retry-exhausted metric: {metric_err}")

        # R2: the request is lost, but the ACCOUNT must not be. Move its durable binding
        # onto a healthy node so the next request does not hit the same dead host.
        rehome = {"rehomed": False, "reason": "no_attempts"}
        if last_node_name and self.router:
            try:
                # rehome 含 BINDING_WRITE_LOCK + 多表写事务, 同样移出事件环
                rehome = await asyncio.to_thread(
                    self.router.rehome_account_binding,
                    account_id=account_id,
                    failed_node_name=last_node_name,
                    service=service,
                    trigger="retry_exhausted",
                )
            except Exception as rebind_err:
                print(f"[-] Account rebind after retry exhaustion failed for {account_id}: {rebind_err}")

        if rehome.get("rehomed"):
            raise UpstreamFailoverError(
                ERR_BINDING_REHOMED,
                f"Retry budget exhausted on {last_node_name}; binding moved to "
                f"{rehome.get('to_node')}. Retry this request once.",
                retry=1,
            )
        if rehome.get("reason") == "already_rehomed":
            # A concurrent request for the same account already won the rebind. The durable
            # binding is now off the failed node, so this caller should also retry once
            # (reporting `no_healthy_target` here would wrongly tell the downstream to stop).
            raise UpstreamFailoverError(
                ERR_BINDING_REHOMED,
                f"Binding for {account_id} was already moved to {rehome.get('node')}. "
                f"Retry this request once.",
                retry=1,
            )

        reason_detail = "no_healthy_target" if rehome.get("reason") == "no_healthy_target" else "unavailable"
        # 2026-11-23 G2 (gateway 审计 F2): last_err 含出口节点 host:port 与内部
        # 拓扑细节, 不进客户端响应体 (X-TetherPool-Error 结构化头已够下游消费);
        # 只落服务端日志供排障 —— 与 api 侧"配置异常串只落日志"同口径。
        logger.error("no healthy target after %d attempt(s) for %s: %s: %s",
                     attempts, account_id, reason_detail, last_err)
        raise UpstreamFailoverError(
            ERR_NO_HEALTHY_TARGET,
            f"No healthy target available after {attempts} attempt(s): {reason_detail}",
        )

    async def _relay_and_monitor(self, client_reader, client_writer, upstream_node,
                                 remote_reader, remote_writer) -> None:
        """双分支共用的转发尾段: 泵流 (CONNECT 已写 200 / HTTP 已写请求行) +
        流中断反馈 + 确保上游 socket 关闭。upstream_reset 是唯一计入节点反馈
        的 outcome (P0 语义: 客户端先断/正常 EOF 不算上游之过)。
        """
        try:
            outcome = await pump_streams(client_reader, client_writer, remote_reader, remote_writer)
            if outcome == "upstream_reset":
                self._handle_midstream_eol(upstream_node.name, outcome)
        finally:
            remote_writer.close()

    def _metrics_exempt(self, method: str, target: str) -> bool:
        """GET /metrics (含 query 串) 免密; 路径变形 (/metrics/, //metrics) 不豁免。"""
        return method.upper() == "GET" and target.split("?")[0] == "/metrics"

    async def _write_and_close(self, client_writer: asyncio.StreamWriter, resp: bytes) -> None:
        """写一个完整 HTTP 响应并关闭连接 (每个 early-return 错误路径共用)。"""
        client_writer.write(resp)
        try:
            await client_writer.drain()
        finally:
            client_writer.close()

    @staticmethod
    def _error_response(status_line: str, headers_and_body: str) -> bytes:
        """拼一个 status line + 完整头部/正文块 的错误响应 (全部 early-return 路径共用)。"""
        return f"HTTP/1.1 {status_line}\r\n{headers_and_body}".encode()

    async def _open_upstream_or_respond(
        self, client_writer: asyncio.StreamWriter, route_ctx: "RoutingContext",
        target_host: str, target_port: int,
    ):
        """_open_upstream + 三类异常 -> 直接向客户端写响应并返回 None。

        成功时返回 (node, reader, writer)。错误分类与语义与原 handle_client 内联
        版本逐字一致: 503 池空 / failover 码透传 (+retry) / 其余一律 502。
        """
        try:
            return await self._open_upstream(
                account_id=route_ctx.account_id,
                region=route_ctx.region,
                egress_type=route_ctx.egress_type,
                service=route_ctx.service,
                target_host=target_host,
                target_port=target_port,
                tier=route_ctx.tier,
                tier_policy=route_ctx.tier_policy,
                force_rebind=route_ctx.force_rebind,
                region_strict=route_ctx.region_strict,
                bind_persist=route_ctx.bind_persist,
                pinned_node=route_ctx.pinned_node,
            )
        except NoPoolNodesError:
            # 2026-11-23 G2: 死代码通道审计发现 —— NoPoolNodesError 全仓无 raise
            # (池耗尽实际走 UpstreamFailoverError/ERR_POOL_EXHAUSTED), 保留 catch
            # 但响应给稳定短语不再透传 {pool_err} (防未来触发时外泄内部串)。
            # 2026-11-28 review P2: 类保留 —— catch 通道是池耗尽的防御性语义
            # (万一未来 acquire 改抛它, 503 响应仍正确), 删除反而放大未来改动
            # 风险; 已在注释中声明现状, 不作为维护负担。
            await self._write_and_close(client_writer, self._error_response(
                "503 Service Unavailable",
                f"X-TetherPool-Error: {ERR_POOL_EXHAUSTED}\r\nContent-Type: text/plain\r\n\r\n"
                "No pool nodes available.\r\n"))
            return None
        except UpstreamFailoverError as failover_err:
            retry_hdr = f", retry={failover_err.retry}" if failover_err.retry else ""
            await self._write_and_close(client_writer, self._error_response(
                f"{failover_err.http_status} {failover_err.http_reason}",
                f"X-TetherPool-Error: {failover_err.code}{retry_hdr}\r\n"
                f"Content-Type: text/plain\r\n\r\n{failover_err.message}\r\n"))
            return None
        except Exception as conn_err:
            # 2026-11-23 G2 (gateway 审计 F2): conn_err 含内部节点地址/握手细节,
            # 不外泄给数据面客户端; 稳定短语 + X-TetherPool-Error 头, 原文落日志。
            logger.error("upstream connect failed for %s: %s", route_ctx.account_id, conn_err)
            await self._write_and_close(client_writer, self._error_response(
                "502 Bad Gateway",
                "Content-Type: text/plain\r\n\r\nFailed to connect upstream node.\r\n"))
            return None

    def _password_ok(self, auth_header: str) -> bool:
        """Constant-shape check of the Basic password part against GATEWAY_PASSWORD.

        The username half is routing metadata (account/region/...) and stays free-form;
        only the password half is the shared secret. Header absent -> reject.
        比较逻辑共享化 (2026-11-28 review P2): core/auth_utils.secret_eq 单一实现,
        与 api `_tok_eq` 同源。
        """
        if not auth_header or not auth_header.lower().startswith("basic "):
            return False
        try:
            decoded = base64.b64decode(auth_header[6:].strip()).decode("utf-8", "replace")
        except Exception:
            return False
        presented = decoded.split(":", 1)[1] if ":" in decoded else ""
        return secret_eq(presented, self.password or "")

    async def handle_client(self, client_reader: asyncio.StreamReader, client_writer: asyncio.StreamWriter):
        peer = client_writer.get_extra_info("peername")
        client_ip = peer[0] if peer else "127.0.0.1"

        try:
            # 1. Read HTTP request line and headers
            header_data = await asyncio.wait_for(client_reader.readuntil(b"\r\n\r\n"), timeout=15.0)
            header_text = header_data.decode("iso-8859-1")
            lines = header_text.split("\r\n")
            if not lines or not lines[0]:
                client_writer.close()
                return

            req_line = lines[0]
            parts = req_line.split(" ")
            if len(parts) != 3 or not parts[0] or not parts[1] or not parts[2].startswith("HTTP/"):
                client_writer.close()
                return

            method, target, version = parts

            # Parse headers while preserving duplicates for framing validation. Header
            # ambiguity must be rejected before any upstream socket is opened.
            headers_dict = {}
            header_values = {}
            for line in lines[1:-2]:
                if not line or ":" not in line:
                    client_writer.close()
                    return
                k, v = line.split(":", 1)
                key = k.strip().lower()
                if not key or any(ord(ch) < 0x21 or ord(ch) > 0x7e for ch in key):
                    client_writer.close()
                    return
                value = v.strip()
                headers_dict[key] = value
                header_values.setdefault(key, []).append(value)

            content_lengths = header_values.get("content-length", [])
            parsed_lengths = []
            try:
                for value in content_lengths:
                    parsed_lengths.extend(int(part.strip()) for part in value.split(","))
            except (TypeError, ValueError):
                parsed_lengths = None
            framing_invalid = (
                parsed_lengths is None
                or any(length < 0 for length in (parsed_lengths or []))
                or len(set(parsed_lengths or [])) > 1
                or ("transfer-encoding" in header_values and bool(content_lengths))
            )
            if framing_invalid:
                # 四轮 review G1: 这里曾是 \\r\\n (字面反斜杠文本) —— 400 拒绝
                # 响应在 wire 上没有真实 CRLF, 任何客户端都解析失败。2026-11-19
                # framing 加固的「干净 400 + close」契约因此从未真正生效。
                client_writer.write(
                    b"HTTP/1.1 400 Bad Request\r\nConnection: close\r\n"
                    b"Content-Length: 0\r\n\r\n"
                )
                await client_writer.drain()
                client_writer.close()
                return

            # 2. Extract routing constraints
            route_ctx = self._extract_routing_headers(headers_dict, client_ip)

            # 2a. Shared-password gate (2026-11-14 review hardening): when
            # GATEWAY_PASSWORD is set, every request (CONNECT / plain HTTP / headers-only
            # routing) must present it in Proxy-Authorization. /metrics exempt so
            # Prometheus scrapers need no proxy credentials.
            if self.password and not self._metrics_exempt(method, target):
                if not self._password_ok(headers_dict.get("proxy-authorization", "")):
                    # 提取 presented username 做观测 (与 F1 同规: utf-8/replace 解码,
                    # 只留用户名前 40 字符, 不落密码), 用于定位无凭据/坏凭据的调用方。
                    # pre-auth 可控输入: 不可打印字符一律替 '?' —— 防日志伪造
                    # (decoded 可含 \n, 直接落日志会伪造日志行)。
                    presented_user = ""
                    raw_auth = headers_dict.get("proxy-authorization", "")
                    if raw_auth.lower().startswith("basic "):
                        try:
                            decoded = base64.b64decode(raw_auth[6:].strip()).decode("utf-8", "replace")
                            presented_user = "".join(
                                ch if ch.isprintable() else "?"
                                for ch in decoded.split(":", 1)[0]
                            )[:40]
                        except Exception:
                            presented_user = "<b64-error>"
                    # 2026-12-05: 溯源字段升级 —— source port (与 netstat/lsof 关联
                    # 定位本机调用方进程) + method + 截断 UA; 首见详单, 重复计数聚合,
                    # 防周期探测/扫描无界刷日志。鉴权边界不变: 仍然 407 + close。
                    self._record_auth_reject(
                        client_ip,
                        peer[1] if peer else None,
                        method,
                        target,
                        presented_user,
                        headers_dict.get("user-agent", ""),
                    )
                    if method.upper() == "CONNECT":
                        resp = b"HTTP/1.1 407 Proxy Authentication Required\r\nProxy-Authenticate: Basic realm=\"tetherpool\"\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
                    else:
                        body = b"auth required\n"
                        resp = (
                            b"HTTP/1.1 407 Proxy Authentication Required\r\n"
                            b"Content-Type: text/plain\r\n"
                            + f"Content-Length: {len(body)}\r\n".encode("ascii")
                            + b"Connection: close\r\n\r\n" + body
                        )
                    client_writer.write(resp)
                    await client_writer.drain()
                    client_writer.close()
                    return

            # Internal Prometheus endpoint: GET /metrics never proxies; it reports the
            # gateway's own per-account relay counters (ops hotfix carried over from prod).
            if method.upper() == "GET" and target.split("?")[0] == "/metrics":
                body = self.render_metrics()
                resp = ("HTTP/1.1 200 OK" + "\r\n"
                        + "Content-Type: text/plain; version=0.0.4\r\n"
                        + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n").encode() + body
                client_writer.write(resp)
                await client_writer.drain()
                client_writer.close()
                return

            # 3. Handle HTTP CONNECT (HTTPS)
            if method.upper() == "CONNECT":
                try:
                    target_host, target_port = parse_host_port(target, default_port=443)
                except ValueError as ve:
                    err_resp = f"HTTP/1.1 400 Bad Request\r\nContent-Type: text/plain\r\n\r\nInvalid CONNECT target: {ve}\r\n".encode()
                    client_writer.write(err_resp)
                    await client_writer.drain()
                    client_writer.close()
                    return

                upstream = await self._open_upstream_or_respond(
                    client_writer, route_ctx, target_host, target_port,
                )
                if upstream is None:
                    return
                upstream_node, remote_reader, remote_writer = upstream

                # The upstream socket belongs to this request from the moment it is open:
                # close it on every exit path, including a client disconnect in the window
                # before the 200 response has been written.
                # 2026-11-19 review P1: 上面这条注释此前只是"声称" —— 200 写出/
                # drain 抛异常(浏览器取消竞态/上游 RST)会跳到外层 except, finally
                # 只关 client_writer, upstream fd 泄漏。现在 finally 兜底。
                try:
                    client_writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                    await client_writer.drain()
                    await self._relay_and_monitor(
                        client_reader, client_writer, upstream_node, remote_reader, remote_writer)
                finally:
                    try:
                        if not remote_writer.is_closing():
                            remote_writer.close()
                        await remote_writer.wait_closed()
                    except Exception:
                        pass

            # 4. Handle standard HTTP GET/POST/etc.
            else:
                parsed_url = urllib.parse.urlsplit(target)
                raw_host = parsed_url.netloc or headers_dict.get("host", "")
                try:
                    target_host, target_port = parse_host_port(raw_host, default_port=80)
                except ValueError as ve:
                    err_resp = f"HTTP/1.1 400 Bad Request\r\nContent-Type: text/plain\r\n\r\nInvalid Host: {ve}\r\n".encode()
                    client_writer.write(err_resp)
                    await client_writer.drain()
                    client_writer.close()
                    return

                path_and_query = parsed_url.path or "/"
                if parsed_url.query:
                    path_and_query += f"?{parsed_url.query}"

                # The body is relayed as opaque bytes, so chunked framing cannot
                # safely be stripped or forwarded. Reject before acquiring an
                # upstream socket; headers_dict already normalizes field names.
                if "transfer-encoding" in headers_dict:
                    client_writer.write(
                        b"HTTP/1.1 400 Bad Request\r\nContent-Type: text/plain\r\n"
                        b"Connection: close\r\n\r\n"
                        b"chunked request bodies are not supported by this proxy; use Content-Length\r\n")
                    await client_writer.drain()
                    return

                upstream = await self._open_upstream_or_respond(
                    client_writer, route_ctx, target_host, target_port,
                )
                if upstream is None:
                    return
                upstream_node, remote_reader, remote_writer = upstream

                # Reconstruct clean HTTP request without internal headers.
                # 2026-11-15 review #8: 除逐名过滤外, 还必须剥 Connection 头
                # 点名的 hop-by-hop 头 + 无条件剥 transfer-encoding/te/upgrade/
                # keep-alive/trailer —— 网关把 body 当不透明字节流泵, 转发
                # 分帧头会产生冲突框架 (request-smuggling 面)。
                connection_named: set = set()
                for line in lines[1:]:
                    if ":" in line:
                        k, v = line.split(":", 1)
                        if k.strip().lower() == "connection":
                            connection_named.update(
                                t.strip().lower() for t in v.split(",") if t.strip())
                HOP_BY_DROP = {"transfer-encoding", "te", "upgrade",
                               "keep-alive", "trailer", "proxy-connection"}
                new_req_lines = [f"{method} {path_and_query} {version}"]
                for line in lines[1:]:
                    if ":" in line:
                        k, _ = line.split(":", 1)
                        kl = k.strip().lower()
                        if not _is_internal_header(k) and kl not in connection_named \
                                and kl not in HOP_BY_DROP:
                            new_req_lines.append(line)
                new_req_lines.append("Connection: close")
                new_req_payload = "\r\n".join(new_req_lines) + "\r\n\r\n"

                # 2026-11-19 review P1: 与 CONNECT 分支同款 fd 泄漏兜底 ——
                # 请求写出/drain 阶段的异常不得跳过 upstream socket 的释放。
                try:
                    remote_writer.write(new_req_payload.encode("iso-8859-1"))
                    await remote_writer.drain()
                    await self._relay_and_monitor(
                        client_reader, client_writer, upstream_node, remote_reader, remote_writer)
                finally:
                    try:
                        if not remote_writer.is_closing():
                            remote_writer.close()
                        await remote_writer.wait_closed()
                    except Exception:
                        pass

        except Exception as e:
            # 2026-11-19 review P3: print 改 logger (数据面诊断进统一日志管道,
            # 且 {e} 可能内嵌请求原文, logging 的转义路径比裸 print 稳)
            # 2026-11-28 review P2: 外层兜底补 exc_info —— 意外异常 (含 fd 泄漏类)
            # 无栈无从定位。
            logger.error("Gateway client error (%s): %s", client_ip, e, exc_info=True)
        finally:
            # Every exit path (early returns included) must release the client socket.
            try:
                if not client_writer.is_closing():
                    client_writer.close()
                await client_writer.wait_closed()
            except Exception:
                pass

    async def _peer_monitor_loop(self):
        """
        R4: scans the EasyTier peer table once per interval. A missing peer means the whole
        host is gone, which the isolator converts into one domain trip — measured in
        seconds rather than the 15s HTTP-probe timeout that made the incident expensive.
        """
        assert self.peer_monitor is not None
        while True:
            try:
                await asyncio.to_thread(self.peer_monitor.scan_once)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("EasyTier peer monitor error: %s", exc)
            await asyncio.sleep(EASYTIER_SCAN_INTERVAL_SEC)

    async def _relay_report_loop(self):
        """
        Emits the bounded relay summary once per interval.

        This is what keeps per-connection attribution observable without writing a line
        per relayed request: the counters in /metrics stay exact, and the journal gets a
        single aggregated line per interval with the top accounts and exits.
        """
        while True:
            await asyncio.sleep(self.relay_report_interval)
            try:
                summary = self.relay_summary()
                if summary["relays"]:
                    # 四轮 review P3: account_id 源自客户端头, summary 行曾把
                    # top_accounts/top_nodes 原样 %s 进 journald —— 带 \n 的
                    # account_id 可伪造日志行 (2026-11-19 只修了 target/user,
                    # 这里是同类漏网)。节点名经 _relay_key 收敛后来自配置, 但
                    # 统一转义最便宜。
                    _esc = self._escape_label
                    _top = lambda pairs: [( _esc(k), v) for k, v in pairs]
                    logger.info(
                        "relay summary %ss: relays=%d total=%d accounts=%d nodes=%d "
                        "top_accounts=%s top_nodes=%s target_bad=%s target_steers=%s",
                        int(self.relay_report_interval), summary["relays"],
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
                ar = self.auth_reject_summary()
                if ar["rejected"]:
                    logger.warning(
                        "auth reject summary %ss: rejected=%d top=%s",
                        ar["window_seconds"], ar["rejected"], ar["top"],
                    )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("auth reject summary error: %s", exc)

    async def _metrics_flush_loop(self):
        """把内存里的直方图缓冲批量落库 (5s 一批); 失败时回灌并封顶防膨胀。"""
        while True:
            await asyncio.sleep(self._metrics_flush_interval)
            await self._flush_metrics()

    async def _flush_metrics(self):
        if not self._metrics_buffer:
            return
        entries, self._metrics_buffer = self._metrics_buffer, []
        delay = 0.25
        for attempt in range(3):
            try:
                # 2026-11-19 review P1: 批量落库 (可达 5 万条) 曾直接跑在事件环上,
                # 与 prober 争 SQLite 锁时会卡住全部 relay 连接 —— 移入线程。
                await asyncio.to_thread(self.storage.incr_metrics, entries)
                return
            except Exception as exc:
                # 2026-12-05: 探活/刷新区并发写时 database is locked 瞬时抖动,
                # 整批回灌会等到下个 5s 周期才再试 —— 加重锁竞争。锁类错误
                # 短退避原地重试, 其它错误立即回灌。
                # 2026-12-06: 字符串匹配升级为 _is_db_lock_error 类型闸门
                # (sqlite3.OperationalError 且文案含 locked/busy) —— 与
                # _to_thread_lock_safe 同一判定函数, 文本碰巧含 locked 的
                # 非 DB 异常 (如 ValueError("locked up")) 不再原地空转。
                if attempt < 2 and _is_db_lock_error(exc):
                    await asyncio.sleep(delay)
                    delay *= 2
                    continue
                logger.error("Failed to flush gateway metrics (%d entries, attempt %d): %s",
                             len(entries), attempt + 1, exc)
                break
        self._metrics_buffer = entries + self._metrics_buffer
        if len(self._metrics_buffer) > 50000:
            del self._metrics_buffer[:len(self._metrics_buffer) - 50000]

    async def _target_probe_loop(self):
        """
        目标类健康探活循环 (兜底): 每轮对每个目标类的 canary URL 探测全池健康节点。

        判坏需连续 bad_streak 次失败 (tracker 内建), 一次成功立即清除。只在坏计数
        变化时打日志 —— 稳态零输出, 故障时一条摘要, 恢复时一条摘要。
        """
        prober = Prober(self.storage, timeout=self.target_probe_timeout)
        sem = asyncio.Semaphore(self.target_probe_concurrency)
        while True:
            await asyncio.sleep(self.target_probe_interval)
            round_start = time.monotonic()
            try:
                # 2026-11-19 review P1: 全表读移出事件环 (与 prober 争锁可达秒级)
                nodes = await asyncio.to_thread(self.storage.list_nodes)
                healthy_all = [n for n in nodes
                               if n.status == HealthStatus.HEALTHY.value]
                # 内存卫生: 已删/退役节点的 (node, class) 条目永远不会再被
                # record/TTL 触达, 每轮裁剪一次 (数据流 review 2026-11-14)。
                # 用全量 healthy 集裁剪 (而非探测子集): 未绑定的历史条目按 TTL
                # 自然过期, 不因 scope 收窄被误删后再探测。
                self.target_health.prune({n.name for n in healthy_all})
                if self.target_probe_scope == "bound":
                    # 2026-12-05 负载治理: steer 只对承载账号的节点有意义。
                    bound = await asyncio.to_thread(self.storage.list_bound_node_names)
                    healthy = [n for n in healthy_all if n.name in bound]
                else:
                    healthy = healthy_all
                if not healthy:
                    logger.debug("target probe: no eligible nodes (scope=%s), skip round",
                                 self.target_probe_scope)
                    await asyncio.sleep(0)
                    continue
                round_ok: Dict[str, int] = {}
                round_fail: Dict[str, int] = {}
                round_skip: Dict[str, int] = {}
                round_errs: "collections.Counter[str]" = collections.Counter()
                for cls, url in TARGET_CLASS_CANARIES.items():
                    async def _one(node: ProxyNode, cls=cls, url=url):
                        # 慢性坏退避 (2026-12-05): 已判坏且未到重检时刻的
                        # (node,class) 沿用上轮判决, 不再每轮白烧 8s 超时 ——
                        # 91 个绑定节点对 google/openai 单向阻断, 每轮 25-30s
                        # 探测全是噪声; 判决在 hold_until 前保持, steering 不放行。
                        if not self.target_health.should_probe(node.name, cls):
                            round_skip[cls] = round_skip.get(cls, 0) + 1
                            return
                        async with sem:
                            res = await prober.probe_target_service(node, url)
                        self.target_health.record(node.name, cls, res.success, res.error or "")
                        if res.success:
                            round_ok[cls] = round_ok.get(cls, 0) + 1
                        else:
                            round_fail[cls] = round_fail.get(cls, 0) + 1
                            # 聚合同类错误签名: 系统性故障 (依赖/代码/网络) 会
                            # 表现为成千上万条同字符串失败, 这是"静默全灭"的探针。
                            round_errs[(res.error or "unknown")[:80]] += 1

                    # return_exceptions: 单个探测异常不得吞掉本轮其余结果 (un-awaited 孤儿任务教训)
                    await asyncio.gather(*[_one(n) for n in healthy], return_exceptions=True)
                counts = self.target_health.bad_counts()
                # 轮末释放探活 client 池 (2026-12-05 内存治理): 每节点 1 个
                # AsyncClient 常驻连接池, 412 个约 100MB, 而两轮之间的空闲期
                # 占一半时间。close_clients 只关本循环专属 Prober 的池, 下一轮
                # 重建 (共享 SSL ctx, 单价极低)。实测: 轮末 fd 496→~105;
                # RSS 峰值 169MB→次轮 162MB 复用 (HWM 173MB 不涨) —— glibc
                # 不整页归还, 但堆内复用, 不再跨轮累积。
                await prober.close_clients()
                # TTL 自适应 (二轮 review): 轮长 > TTL 时 bad 记录在下一轮判定前就
                # 过期, steering 恒空。按实测轮长放宽 TTL, 并重算热路径坏集缓存。
                self.target_health.note_round_duration(time.monotonic() - round_start)
                # 2026-12-05 ③: 整轮 verdict 可疑 (启动竞争/瞬时网络黑洞: 失败占比
                # >=50%, 或单一签名占失败 >=80% 且 >=20 例) 时不写盘 —— 持久化的
                # 唯一价值是跨重启延续真实退避, 污染轮次写盘只会让下次重启继承更差
                # 的判决 (实测启动竞争轮 bad 81->101)。运行期缓存照旧, 磁盘保持
                # 上一轮健康快照; 与下方告警护栏同一判据。
                _tp = sum(round_ok.values()) + sum(round_fail.values())
                _tf = sum(round_fail.values())
                # 不落盘的两种情形: ① 启动后首轮 (竞争期假失败, 实测 ~280 Timeout)
                # ② 失败占比 >=50% (疑系统性故障, 整轮 verdict 不可信)。
                # 注意不能用"单一签名占 80%"判据: 本池慢性坏节点本来就全是
                # Timeout 签名 (约 240/957), 该判据会让每轮都不可信 -> 持久化失效。
                _round_untrusted = self._target_first_probe or (_tp >= 20 and _tf / _tp >= 0.5)
                self.target_health.refresh_bad_cache(persist=not _round_untrusted)
                self._target_first_probe = False
                # 2026-12-05 ②: 每轮打印已验集规模 (steering 收紧的可用候选);
                # 1 行/5min, 让"是否在只换已验证节点"可审计, 不靠读代码。
                if self._steer_verified_only:
                    logger.info(
                        "target-health verified sets: google=%d openai=%d claude=%d "
                        "(scope=%s, min_verified=%d)",
                        len(self.target_health.cached_good_nodes("google")),
                        len(self.target_health.cached_good_nodes("openai")),
                        len(self.target_health.cached_good_nodes("claude")),
                        self.target_probe_scope, self._steer_min_verified)
                round_elapsed = time.monotonic() - round_start
                total_probes = sum(round_ok.values()) + sum(round_fail.values())
                total_fails = sum(round_fail.values())
                if counts != self._target_last_bad:
                    logger.info(
                        "target-health transition: bad=%s (was=%s) "
                        "[classes: google/openai/claude, scope=%s nodes=%d, skipped=%d, "
                        "interval=%ss, round=%.0fs]",
                        counts, self._target_last_bad, self.target_probe_scope,
                        len(healthy), sum(round_skip.values()),
                        int(self.target_probe_interval),
                        round_elapsed,
                    )
                    self._target_last_bad = counts
                # 2026-12-05 review 静默失效护栏: is_permanent_redirect 事故期间
                # 每次探测都 AttributeError, 但只有坏集从 {} 变满时才打一条
                # transition, 之后数月零输出。现在每轮聚合:
                #   - 失败占比 >=50% -> ERROR (含最高频错误签名), 5 分钟内可见;
                #   - 单一签名占失败 >=80% -> WARNING (系统性故障特征: 依赖删属性/
                #     证书失效/路由黑洞, 与真实个别节点故障区分);
                #   - 其余每小时一条 INFO 心跳, 证明循环活着、steering 数据新鲜。
                top_err, top_n = (round_errs.most_common(1) or [("", 0)])[0]
                # top3 一起打: 单一签名告警时还需要看次高频是什么 (e.g. 大部分
                # Timeout + 少量 403 与"全是同一异常"是两种不同事故)。
                top3 = ", ".join(f"{e!r}x{n}" for e, n in round_errs.most_common(3)) or "-"
                if total_probes >= 20 and total_fails / total_probes >= 0.5:
                    logger.error(
                        "target probe ANOMALY: %d/%d failed (%.0f%%) round=%.0fs "
                        "top=[%s] — steering 不可信, 疑系统性故障",
                        total_fails, total_probes,
                        100.0 * total_fails / total_probes, round_elapsed, top3,
                    )
                    self._target_last_beat = time.time()
                elif total_fails >= 20 and top_n >= 0.8 * total_fails:
                    # 同一签名 1h 内只报一次 (见 __init__ 的 _target_last_sig);
                    # 签名变化说明故障模式换了, 立即再报。
                    if top_err != self._target_last_sig or \
                            time.time() - self._target_sig_ts >= 3600:
                        logger.warning(
                            "target probe systematic failure suspected: %d/%d failed, "
                            "%d hits on %r (round=%.0fs) top=[%s]",
                            total_fails, total_probes, top_n, top_err, round_elapsed, top3,
                        )
                        self._target_last_sig = top_err
                        self._target_sig_ts = time.time()
                    self._target_last_beat = time.time()
                elif time.time() - self._target_last_beat >= 3600:
                    per_class = ", ".join(
                        f"{c}={round_ok.get(c, 0)}/{round_ok.get(c, 0) + round_fail.get(c, 0)}"
                        for c in TARGET_CLASS_CANARIES)
                    logger.info(
                        "target probe round: ok %s (nodes=%d, round=%.0fs, bad=%s)",
                        per_class, len(healthy), round_elapsed, counts)
                    self._target_last_beat = time.time()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("target probe sweep error: %s", exc)

    async def start(self):
        self.server = await asyncio.start_server(self.handle_client, self.host, self.port)
        logger.info("Unified Forward Proxy Gateway listening on %s:%s", self.host, self.port)

        def _task_done_callback(name: str):
            def _cb(task: asyncio.Task):
                # 后台循环死亡必须炸响而不是静默 (2026-11-15 review: target probe
                # loop 因缺 import time 首轮 NameError 静默全灭, steer 子系统
                # 上线即失效无人知晓)。CancelledError 是正常停机, 不算事。
                if task.cancelled():
                    return
                exc = task.exception()
                if exc:
                    logger.critical("Background loop %s DIED: %r — feature is now inert!", name, exc)
            return _cb

        if self.peer_monitor is not None and EASYTIER_MONITOR_ENABLED:
            self._peer_task = asyncio.create_task(self._peer_monitor_loop())
            self._peer_task.add_done_callback(_task_done_callback("peer_monitor"))
            logger.info("EasyTier peer monitor started (whole-host fast detection)")
        if self.relay_report_interval > 0:
            self._relay_task = asyncio.create_task(self._relay_report_loop())
            self._relay_task.add_done_callback(_task_done_callback("relay_report"))
            logger.info("Relay summary every %ss (per-connection detail at DEBUG)",
                        int(self.relay_report_interval))
        if self.target_probe_interval > 0:
            self._target_probe_task = asyncio.create_task(self._target_probe_loop())
            self._target_probe_task.add_done_callback(_task_done_callback("target_probe"))
            logger.info("Target-health probing every %ss (scope=%s, classes=%s, concurrency=%d)",
                        int(self.target_probe_interval), self.target_probe_scope,
                        ",".join(TARGET_CLASS_CANARIES), self.target_probe_concurrency)
        self._metrics_task = asyncio.create_task(self._metrics_flush_loop())
        self._metrics_task.add_done_callback(_task_done_callback("metrics_flush"))
        logger.info("Gateway metrics flush every %ss (in-memory accumulation)",
                    int(self._metrics_flush_interval))

    async def stop(self):
        # 最终刷盘: 进程退出前把残余计数落库 (尽力而为, 失败不阻塞停机)
        try:
            await asyncio.wait_for(self._flush_metrics(), timeout=5.0)
        except Exception:
            pass
        for task_attr in ("_peer_task", "_relay_task", "_target_probe_task", "_metrics_task"):
            task = getattr(self, task_attr)
            if task:
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass
                setattr(self, task_attr, None)
        # 2026-11-28 review P2: fire-and-forget 的 midstream 反馈任务同样回收,
        # 不再只靠 loop teardown 兜底。
        bg = list(getattr(self, "_bg_tasks", ()))
        for t in bg:
            t.cancel()
        if bg:
            await asyncio.gather(*bg, return_exceptions=True)
            self._bg_tasks.clear()
        if self.server:
            self.server.close()
            await self.server.wait_closed()


async def main():
    logging.basicConfig(
        level=os.environ.get("GATEWAY_LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    # 探活每请求一行 httpx INFO ("HTTP Request: CONNECT ...") 曾占日志 99%
    # (20k 行样本中 19,920 行), 1h ~41MB 无信息量写盘。降到 WARNING。
    for _noisy in ("httpx", "httpcore"):
        logging.getLogger(_noisy).setLevel(logging.WARNING)
    storage = Storage()
    router = Router(storage)
    isolator = FailureDomainIsolator(storage, router)

    mesh_overrides: Dict[str, str] = {}
    raw_overrides = os.environ.get("EASYTIER_HOST_MAP", "").strip()
    if raw_overrides:
        # Format: "10.144.144.12=mesh-nl,10.144.144.21=aws-tokyo"
        for pair in raw_overrides.split(","):
            if "=" in pair:
                mesh_ip, host_label = pair.split("=", 1)
                mesh_overrides[mesh_ip.strip()] = host_label.strip()

    peer_monitor = EasytierPeerMonitor(
        storage=storage,
        isolator=isolator,
        cli_path=os.environ.get("EASYTIER_CLI", "easytier-cli"),
        host_by_mesh_ip=mesh_overrides,
    )

    gateway = ForwardProxyGateway(storage, router, isolator=isolator, peer_monitor=peer_monitor)
    await gateway.start()
    try:
        await asyncio.Event().wait()
    except (KeyboardInterrupt, SystemExit):
        await gateway.stop()


if __name__ == "__main__":
    asyncio.run(main())
