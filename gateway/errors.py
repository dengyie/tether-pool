"""
gateway/errors.py - Gateway error types, mesh-host/conn-refused predicates, and log/label sanitizers.

Pure move from gateway/server.py (zero gateway.server import).
"""

import base64
import ipaddress
import os
import urllib.parse
from typing import Optional

MESH_NETWORK = ipaddress.ip_network(os.environ.get("IP_POOL_MESH_NETWORK", "10.144.144.0/24"))

# R6 error semantics, consumed by downstreams to decide whether to retry.
ERR_POOL_EXHAUSTED = "pool_exhausted"
ERR_BINDING_REHOMED = "binding_rehomed"
ERR_NO_HEALTHY_TARGET = "no_healthy_target"


def _is_mesh_host(host: Optional[str]) -> bool:
    """True when the node lives on the mesh network (no direct route from tebi)."""
    if not host:
        return False
    try:
        return ipaddress.ip_address(host) in MESH_NETWORK
    except ValueError:
        return False


def _decode_basic_userpass(raw: str) -> str:
    """Proxy-Authorization "Basic <b64>" 凭据段的共享解码 (b64 + utf-8/replace)。

    _password_ok / _extract_routing_headers / handle_client(presented_user)
    三处同款解码收敛于此 (2026-12-06 顺手收口)。解码失败抛原始异常
    (binascii.Error 等) 不在此兜底 —— 各调用方失败语义不同 (False /
    warning+匿名 / "<b64-error>"); "basic " 前缀检查同样留在调用方
    (缺前缀 ≠ 坏 b64, 且 routing 路径缺前缀是静默跳过而非告警)。"""
    return base64.b64decode(raw[6:].strip()).decode("utf-8", "replace")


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


class MeshChainBackpressureError(MeshChainUnreachableError):
    """本地 mesh dial 信号量排队超时或队列内预算耗尽。

    属于网关侧并发背压而非目标节点故障: 跳过节点级断路器/隔离器惩罚。"""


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


def _escape_label(value: str) -> str:
    """Prometheus exposition-format label escaping (review #5): account_id
    来自客户端头, 未转义的 \" 与 \\n 可注入任意 metric 行毒化抓取。"""
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _sanitize_log_field(value: str, cap: int = 40) -> str:
    """pre-auth 可控输入的日志安全过滤: 不可打印字符替 '?', 截断到 cap。
    防日志伪造 (注入 \n 伪造日志行) 与超长 UA 刷日志体积。空串返回 '<none>'。"""
    cleaned = "".join(ch if ch.isprintable() else "?" for ch in value)[:cap]
    return cleaned or "<none>"


def _safe_log_target(target: str) -> str:
    """Keep auth diagnostics to a redacted host/port, never URL credentials or query.
    2026-12-05: 补 printable 过滤 (注释声称 printable 但实现没有 —— target 可含
    控制字符注入日志行), 与 user/ua 字段同规。"""
    try:
        parsed = urllib.parse.urlsplit(target)
        if parsed.hostname:
            host = parsed.hostname
            port = parsed.port
            return _sanitize_log_field(
                f"{host}:{port}" if port else host, cap=80)
        return _sanitize_log_field(
            target.split("?", 1)[0].split("#", 1)[0], cap=80)
    except (ValueError, UnicodeError):
        return "<invalid-target>"
