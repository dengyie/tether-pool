"""
api/server.py - FastAPI composition root for the IP Pool System.

Auth middleware, background lifecycle loops, and domain routers live in focused
modules (`api.auth`, `api.lifecycle`, `api.routes_nodes`, `api.routes_export`,
`api.routes_allocation`, `api.backbone`). Those submodules never import
`api.server`; instead they read mutable singletons and config constants from
this module's state dynamically so runtime config reloads and test monkeypatches
(`monkeypatch.setattr(api.server, ...)`) propagate seamlessly.
"""

import asyncio
import logging
import math
import os
import sys
import threading
from contextlib import asynccontextmanager
from typing import Any, Dict, Optional, Tuple

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from api import auth, lifecycle, routes_allocation, routes_export
from api.access_log import RedactQueryTokenFilter
from api.auth import ADMIN_PATH_PREFIXES, AUTH_COOKIE_NAME
from api.backbone import build_router, make_auth_dependency
from api.backbone_p2 import build_p2_router
from api.routes_allocation import build_allocation_router
from api.routes_export import (
    _EXPORT_CLASH_DEFAULT_LIMIT,
    _EXPORT_CLASH_DEFAULT_MIN_SCORE,
    _EXPORT_CLASH_MAX_LIMIT,
    build_export_router,
)
from api.routes_nodes import build_nodes_router
from api.routes_observability import (
    HealthEventStore,
    build_observability_router,
    record_pool_health_transition,
)
from api.routes_subscriptions import build_subscriptions_router
from core.allocator import AllocationEngine
from core.metrics import MetricsCollector
from core.models import BanReportRequest, LeaseInfo, ProxyNode
from core.prober import Prober
from core.router import Router
from core.storage import Storage
from core.subscription_registry import SubscriptionJobManager, SubscriptionRegistry

CONFIG_FILE = os.environ.get(
    "IP_POOL_CONFIG",
    os.path.join(os.path.dirname(os.path.dirname(__file__)), "config", "nodes.yaml"),
)
DASHBOARD_HTML = os.path.join(
    os.path.dirname(os.path.dirname(__file__)), "web", "templates", "dashboard.html"
)

# Optional bearer-token auth for the control plane. When set, /health stays public and
# every other endpoint requires the token, provided as `Authorization: Bearer <token>`,
# a `?token=` query parameter, or the `ip_pool_token` cookie set by /dashboard.
API_TOKEN = os.environ.get("IP_POOL_API_TOKEN", "").strip()
# 2026-12-05: 管理专用令牌 —— 运维调用 /v1/nodes/*/evict 等管理端点需要
# 凭据, 但本部署只有 service tokens; 启用全局 IP_POOL_API_TOKEN 会把本机
# 无 token 的 /metrics 读取 (Komari) 一并 401。该令牌只匹配管理路径,
# 不改变其它路径的 fail-open / fail-closed 语义。
ADMIN_TOKEN = os.environ.get("IP_POOL_ADMIN_TOKEN", "").strip()
# Per-service tokens (需求 §8, 2026-11-14): 独立于全局 token 的 service 级令牌,
# 格式 `service=token[,service2=token2]` (token 用 hex, 不含逗号/等号)。
SERVICE_TOKENS: Dict[str, str] = {}
for _pair in os.environ.get("IP_POOL_SERVICE_TOKENS", "").split(","):
    if "=" in _pair:
        _svc, _tok = _pair.split("=", 1)
        if _svc.strip() and _tok.strip():
            SERVICE_TOKENS[_svc.strip()] = _tok.strip()

# 2026-11-19 review P0 / 2026-12-06: 启动鉴权配置告警 (全未设 / 仅 ADMIN_TOKEN / 正常)
if not API_TOKEN and not SERVICE_TOKENS and not ADMIN_TOKEN:
    print("[auth] ⚠️ IP_POOL_API_TOKEN / IP_POOL_SERVICE_TOKENS / IP_POOL_ADMIN_TOKEN 均未设置: "
          "全部端点 (含 DELETE/bulk-disable/config reload 等破坏性写) 仅靠 mesh 网络隔离保护; "
          "生产部署请至少配置其一")
elif not API_TOKEN and not SERVICE_TOKENS:
    print("[auth] ⚠️ 仅设置 IP_POOL_ADMIN_TOKEN: 只有管理路径 "
          f"({', '.join(ADMIN_PATH_PREFIXES)}) 有鉴权; 全局/业务 token 缺失 —— "
          "其余业务端点读路径维持 mesh 内网 fail-open、写路径 fail-closed (401), "
          "/metrics 等公开读不受影响; 需要业务消费方鉴权请补配 "
          "IP_POOL_SERVICE_TOKENS 或 IP_POOL_API_TOKEN")

PROBE_INTERVAL_SECONDS = int(os.environ.get("IP_POOL_PROBE_INTERVAL", "300"))
PROBE_CONCURRENCY = int(os.environ.get("IP_POOL_PROBE_CONCURRENCY", "50"))
PROBE_HISTORY_KEEP_DAYS = int(os.environ.get("IP_POOL_PROBE_HISTORY_KEEP_DAYS", "7"))
PROBE_SICK_INTERVAL_SECONDS = int(os.environ.get("IP_POOL_PROBE_SICK_INTERVAL", "60"))
PROBE_SICK_CONCURRENCY = int(os.environ.get("IP_POOL_PROBE_SICK_CONCURRENCY", "20"))
PROBE_SICK_CAP = int(os.environ.get("IP_POOL_PROBE_SICK_CAP", "100"))

JANITOR_INTERVAL_SECONDS = int(os.environ.get("IP_POOL_JANITOR_INTERVAL", "3600"))
JANITOR_FREEZE_HOURS = int(os.environ.get("IP_POOL_JANITOR_FREEZE_HOURS", "24"))
JANITOR_EVICT_DAYS = int(os.environ.get("IP_POOL_JANITOR_EVICT_DAYS", "7"))
JANITOR_RATIO_FREEZE = os.environ.get(
    "IP_POOL_JANITOR_RATIO_FREEZE", "1").strip().lower() in ("1", "true", "yes")
JANITOR_RATIO_WINDOW_DAYS = int(os.environ.get("IP_POOL_JANITOR_RATIO_WINDOW_DAYS", "7"))
JANITOR_RATIO_MIN_PROBES = int(os.environ.get("IP_POOL_JANITOR_RATIO_MIN_PROBES", "200"))
JANITOR_RATIO_MAX_OK = float(os.environ.get("IP_POOL_JANITOR_RATIO_MAX_OK", "0.30"))
JANITOR_THAW_HOURS = int(os.environ.get("IP_POOL_JANITOR_THAW_HOURS", "6"))
JANITOR_RATIO_MIN_AGE_MIN = int(os.environ.get("IP_POOL_JANITOR_RATIO_MIN_AGE_MIN", "30"))

DEFAULT_PROBE_TIMEOUT = 12.0
MIN_CONFIG_NODES_FOR_PRUNE = 10
PRUNE_MISSING_NODES = os.environ.get("IP_POOL_PRUNE_MISSING_NODES", "").strip() in ("1", "true", "yes")

storage = Storage()
router = Router(storage)
prober = Prober(
    storage,
    router=router,
    timeout=float(os.environ.get("IP_POOL_PROBE_TIMEOUT", str(DEFAULT_PROBE_TIMEOUT))),
    on_health_transition=lambda ev, res: record_pool_health_transition(_STATE, ev, res),
)
_health_event_store = HealthEventStore(maxlen=500)
subscription_registry = SubscriptionRegistry()
subscription_jobs = SubscriptionJobManager()
allocator = AllocationEngine(storage)
metrics_collector = MetricsCollector(storage, health_event_store=_health_event_store)

# Single-flight guards & trigger coalescing state
_probe_lock = asyncio.Lock()
_host_probe_lock = asyncio.Lock()
HOST_PROBE_CONCURRENCY = int(os.environ.get("IP_POOL_HOST_PROBE_CONCURRENCY", "10"))
_last_probe_trigger_at: float = 0.0
_probe_pending: bool = False
PROBE_TRIGGER_COALESCE_SECONDS = 15

# Export & ban feedback settings
_EXPORT_CHANGES_CAP = 20000
_EXPORT_RELAY_HOST = os.environ.get("IP_POOL_EXPORT_RELAY_HOST", "").strip()
_EXPORT_RELAY_PORT = int(os.environ.get("IP_POOL_EXPORT_RELAY_PORT", "9101"))
# /v1/export/clash composition policy (2026-12-10, §108) — see core/export_selector.py.
# CN exclusion defaults ON: CN egress is a GFW/risk-control liability, not a quality
# issue, and the old route happily exported the 3 CN home/native rows when they scored
# well. FD cap keeps one dead box from taking a third of the subscription; MAX_NEW
# bounds per-generation displacement so consumers stop rewriting configs every poll.
_EXPORT_CLASH_EXCLUDE_CN = os.environ.get("IP_POOL_EXPORT_EXCLUDE_CN", "1").strip().lower() not in (
    "0", "false", "no", "off",
)
_EXPORT_CLASH_FD_CAP = int(os.environ.get("IP_POOL_EXPORT_FD_CAP", "8"))
_EXPORT_CLASH_MAX_NEW = int(os.environ.get("IP_POOL_EXPORT_MAX_NEW", "5"))
_EXPORT_CLASH_REGION_CAP = int(os.environ.get("IP_POOL_EXPORT_REGION_CAP", "0"))
_EXPORT_CLASH_EXCLUDE_NATIVE = os.environ.get(
    "IP_POOL_EXPORT_EXCLUDE_NATIVE", "0"
).strip().lower() in ("1", "true", "yes", "on")
_EXPORT_CLASH_SHARE_SOURCE_CAP = int(os.environ.get("IP_POOL_EXPORT_SHARE_SOURCE_CAP", "0") or 0)
_EXPORT_CLASH_SHARE_EXCLUDE_WARP = os.environ.get(
    "IP_POOL_EXPORT_SHARE_EXCLUDE_WARP", "1"
).strip().lower() not in ("0", "false", "no", "off")
_EXPORT_CLASH_SHARE_INCLUDE_RESIDENTIAL = os.environ.get(
    "IP_POOL_EXPORT_SHARE_INCLUDE_RESIDENTIAL", "0"
).strip().lower() in ("1", "true", "yes", "on")
def _parse_latency_cap_env(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        val = float(str(raw).strip())
        return val if math.isfinite(val) and val >= 0 else default
    except (TypeError, ValueError):
        return default


_EXPORT_CLASH_SHARE_MAX_LATENCY_MS = _parse_latency_cap_env("IP_POOL_EXPORT_SHARE_MAX_LATENCY_MS", 2000.0)
_EXPORT_CLASH_SHARE_RESIDENTIAL_MAX_LATENCY_MS = _parse_latency_cap_env(
    "IP_POOL_EXPORT_SHARE_RESIDENTIAL_MAX_LATENCY_MS", 3500.0
)


def _parse_csv_tuple_env(name: str, default: Tuple[str, ...] = ()) -> Tuple[str, ...]:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    return tuple(dict.fromkeys(
        part.strip().lower() for part in str(raw).split(",") if part.strip()
    ))


_EXPORT_CLASH_SHARE_EXCLUDE_FAULT_DOMAINS = _parse_csv_tuple_env(
    "IP_POOL_EXPORT_SHARE_EXCLUDE_FAULT_DOMAINS", ()
)
_EXPORT_CLASH_SHARE_TARGET_HEALTH_CLASSES = _parse_csv_tuple_env(
    "IP_POOL_EXPORT_SHARE_TARGET_HEALTH_CLASSES", ()
)
_EXPORT_SECRET = os.environ.get("GATEWAY_EXPORT_SECRET", "").strip()
# Generation cache for /v1/export/clash (single generation per probe sweep; refreshed
# by lifecycle.scheduled_probe_sweep and lazily on cold start/TTL expiry).
_clash_export_cache: Dict[Any, Any] = {}
_clash_export_lock = threading.Lock()
_clash_export_generation = 0
BAN_RATE_LIMIT_PER_HOUR = int(os.environ.get("IP_POOL_BAN_RATE_LIMIT_PER_HOUR", "30"))
QUARANTINE_FLOOD_RATIO = 0.30

embedded_gateway = None
_STATE = sys.modules[__name__]


def _embed_gateway_enabled() -> bool:
    return os.environ.get("IP_POOL_EMBED_GATEWAY", "0").strip().lower() in ("1", "true", "yes")


# --- Thin compatibility wrappers & helper re-exports ---
_is_admin_path = auth.is_admin_path
_provided_token = auth._provided_token
_request_service = auth._request_service

_encode_pinned_node = routes_export._encode_pinned_node
_clash_export_key = routes_export._clash_export_key
_binding_reason_breakdown = routes_export._binding_reason_breakdown


def _apply_config_settings(data: dict) -> None:
    return lifecycle.apply_config_settings(_STATE, data)


def load_initial_nodes():
    return lifecycle.load_initial_nodes(_STATE)


def _remove_from_config(name: str) -> bool:
    return lifecycle.remove_from_config(_STATE, name)


def _evict_node_core(name: str, reason: str) -> dict:
    return lifecycle.evict_node_core(_STATE, name, reason)


async def _scheduled_probe_sweep():
    return await lifecycle.scheduled_probe_sweep(_STATE)


async def background_probe_loop():
    return await lifecycle.background_probe_loop(_STATE)


async def _sick_probe_sweep():
    return await lifecycle.sick_probe_sweep(_STATE)


async def background_sick_probe_loop():
    return await lifecycle.background_sick_probe_loop(_STATE)


def _node_lifecycle_janitor_sweep():
    return lifecycle.node_lifecycle_janitor_sweep(_STATE)


async def background_node_janitor_loop():
    return await lifecycle.background_node_janitor_loop(_STATE)


def _background_task_guard(name: str, task: "asyncio.Task") -> None:
    return lifecycle.background_task_guard(name, task)


def _lease_from_allocation(account_id: str, alloc: dict, st: Optional[Storage] = None) -> Optional[LeaseInfo]:
    return routes_allocation._lease_from_allocation(account_id, alloc, st=st or storage)


def _resolve_ban_node(report: BanReportRequest) -> ProxyNode:
    return routes_allocation._resolve_ban_node(_STATE, report)


def configure_access_log_redaction() -> None:
    """Attach RedactQueryTokenFilter to uvicorn.access even without --log-config."""
    access_logger = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, RedactQueryTokenFilter) for f in access_logger.filters):
        access_logger.addFilter(RedactQueryTokenFilter())
    for handler in access_logger.handlers:
        if not any(isinstance(f, RedactQueryTokenFilter) for f in handler.filters):
            handler.addFilter(RedactQueryTokenFilter())


@asynccontextmanager
async def lifespan(app: FastAPI):
    global embedded_gateway
    configure_access_log_redaction()
    # 2026-11-28 review P1: load_initial_nodes 是 800+ 节点 × 逐条 sqlite 事务的
    # 同步操作, 直接在事件环上跑会阻塞所有启动期请求 —— 移到线程池。
    await asyncio.to_thread(load_initial_nodes)
    gw = None
    if _embed_gateway_enabled():
        from gateway.server import build_gateway, configure_gateway_logging
        configure_gateway_logging()
        gw = build_gateway(storage, router)
        await gw.start()
        embedded_gateway = gw
        app.state.gateway = gw
    # Initial probe in background on startup
    probe_task = asyncio.create_task(background_probe_loop())
    sick_task = asyncio.create_task(background_sick_probe_loop())
    janitor_task = asyncio.create_task(background_node_janitor_loop())
    for _name, _task in (("probe", probe_task),
                         ("sick_probe", sick_task),
                         ("janitor", janitor_task)):
        _task.add_done_callback(lambda t, n=_name: _background_task_guard(n, t))
    try:
        yield
    finally:
        if gw is not None:
            try:
                await gw.stop()
            finally:
                embedded_gateway = None
                app.state.gateway = None
        # Await the cancellation so in-flight probe sockets are closed before shutdown
        # instead of being torn down mid-await during interpreter exit.
        probe_task.cancel()
        sick_task.cancel()
        janitor_task.cancel()
        await asyncio.gather(probe_task, sick_task, janitor_task, return_exceptions=True)
        # 2026-12-03 client 池: 关停复用的 httpx.AsyncClient (SOCKS 连接池)
        await prober.close_clients()


app = FastAPI(
    title="IP Pool System",
    description="Unified Global Egress IP Pool System with Dual-Stack Health Probing & Sticky Routing",
    version="1.0.0",
    lifespan=lifespan,
)

# Register auth middleware first (inner) and CORS outer so 401s also carry CORS headers.
bearer_auth_middleware = auth.make_bearer_auth_middleware(_STATE)
app.middleware("http")(bearer_auth_middleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Backbone ingress registry (P0 + P2) + domain routers
_backbone_auth_dep = make_auth_dependency(
    get_api_token=lambda: API_TOKEN,
    get_admin_token=lambda: ADMIN_TOKEN,
    get_service_tokens=lambda: SERVICE_TOKENS,
)
app.include_router(
    build_router(
        get_storage=lambda: storage,
        auth_dependency=_backbone_auth_dep,
    )
)
app.include_router(
    build_p2_router(
        get_storage=lambda: storage,
        auth_dependency=_backbone_auth_dep,
    )
)
_nodes_router = build_nodes_router(_STATE)
_export_router = build_export_router(_STATE, auth_dependency=_backbone_auth_dep)
_allocation_router = build_allocation_router(_STATE)
_observability_router = build_observability_router(_STATE, auth_dependency=_backbone_auth_dep)
_subscriptions_router = build_subscriptions_router(_STATE)
app.include_router(_nodes_router)
app.include_router(_export_router)
app.include_router(_allocation_router)
app.include_router(_observability_router)
app.include_router(_subscriptions_router)

# Re-export router endpoint callables on api.server so direct test callers continue to work.
for _route in (*_nodes_router.routes, *_export_router.routes, *_allocation_router.routes, *_observability_router.routes, *_subscriptions_router.routes):
    _ep = getattr(_route, "endpoint", None)
    if _ep is not None and getattr(_ep, "__name__", None):
        globals().setdefault(_ep.__name__, _ep)


@app.api_route("/", methods=["GET", "HEAD"], response_class=HTMLResponse)
def index():
    return RedirectResponse(url="/dashboard")


@app.api_route("/dashboard", methods=["GET", "HEAD"], response_class=HTMLResponse)
def get_dashboard():
    if os.path.exists(DASHBOARD_HTML):
        with open(DASHBOARD_HTML, "r", encoding="utf-8") as f:
            return HTMLResponse(content=f.read())
    return HTMLResponse(content="<h1>Dashboard file not found</h1>", status_code=404)


@app.api_route("/health", methods=["GET", "HEAD"])
def health():
    if _embed_gateway_enabled():
        listening = bool(
            embedded_gateway
            and embedded_gateway.server
            and embedded_gateway.server.is_serving()
        )
        if listening:
            return {
                "status": "ok",
                "service": "ip-pool",
                "mode": "core",
                "gateway_listening": True,
            }
        return JSONResponse(
            {
                "status": "degraded",
                "service": "ip-pool",
                "mode": "core",
                "gateway_listening": False,
            },
            status_code=503,
        )
    return {"status": "ok", "service": "ip-pool"}
