"""
api/auth.py - Control-plane bearer/cookie authentication middleware & helpers.

No `api.server` import: `make_bearer_auth_middleware(state)` reads API_TOKEN,
ADMIN_TOKEN, SERVICE_TOKENS, AUTH_COOKIE_NAME, and ADMIN_PATH_PREFIXES dynamically
from `state` per request so runtime/test monkeypatches take effect immediately.
"""

import json
from typing import Any, Optional, Tuple

from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from core.auth_utils import secret_eq

AUTH_COOKIE_NAME = "ip_pool_token"

# admin 路径前缀集合 (2026-12-06 收口): ADMIN_TOKEN 只对这些管理路径生效。
# 无尾斜杠条目按「精确匹配或子路径」语义 (与旧 6 段 or 条件逐字等价 ——
# /v1/nodesfoo 不会因 startswith('/v1/nodes') 被误判为管理路径);
# 尾斜杠条目按 startswith 前缀语义。
ADMIN_PATH_PREFIXES = (
    "/v1/nodes", "/v1/config/", "/v1/probe", "/v1/circuit/", "/v1/entries", "/v1/subscriptions",
)

# Operator paths where ADMIN_TOKEN is also accepted alongside per-service tokens
# (without blocking per-service callers or opening POST /v1/feedback/ban to ADMIN_TOKEN).
ADMIN_OPERATOR_PATHS = ("/v1/feedback/bans", "/v1/feedback/ban/release")

# Exact /v1/backbone/* paths that enforce fail-closed route-level auth via
# Depends(require_manifest) / Depends(require_agent). Bypassing the global
# middleware prevents POST/GET agent requests without ?service= from being
# rejected before reaching FastAPI route dependencies, while unknown paths
# remain subject to the global middleware.
_BACKBONE_SELF_AUTH_PATHS = frozenset({
    "/v1/backbone/entries",
    "/v1/backbone/latency",
    "/v1/backbone/policy",
    "/v1/backbone/policy/evaluate",
    "/v1/backbone/usage/ingest",
    "/v1/backbone/usage/summary",
    "/v1/backbone/reconcile",
    "/v1/health-events",
    "/v1/observability/summary",
    "/v1/observability/nodes",
    "/v1/observability/trends",
    "/v1/export/clash/share-summary",
})

_AUTH_PEEK_BODY_LIMIT = 256 * 1024
_MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def _is_json_content_type(header_val: Optional[str]) -> bool:
    media_type = (header_val or "").split(";", 1)[0].strip().lower()
    return media_type == "application/json" or (
        media_type.startswith("application/") and media_type.endswith("+json")
    )


async def _read_bounded_body(request: Request, limit: int) -> Tuple[Optional[bytes], bool]:
    """Read request stream up to `limit` bytes, caching `_body` when within limit."""
    chunks = []
    total = 0
    async for chunk in request.stream():
        if not chunk:
            continue
        total += len(chunk)
        if total > limit:
            return None, True
        chunks.append(chunk)
    raw = b"".join(chunks)
    request._body = raw
    return raw, False


def is_admin_path(path: str, prefixes: tuple = ADMIN_PATH_PREFIXES) -> bool:
    """bearer_auth_middleware 的管理路径判定 (原 6 段 or 条件的单一来源)。"""
    for entry in prefixes:
        if entry.endswith("/"):
            if path.startswith(entry):
                return True
        elif path == entry or path.startswith(entry + "/"):
            return True
    return False


def _provided_token(request: Request, cookie_name: str = AUTH_COOKIE_NAME) -> str:
    """Token from the Authorization header, cookie, or query parameter.

    2026-11-23 F5: query `?token=` 只在 /dashboard 握手端点被接受 (换 cookie 后
    302 剥离) —— 其余端点一律不再从 query 读凭据。裸 URL (Referer/访问日志/
    浏览器历史) 泄漏面收敛到 dashboard 单端点, 且该端点成功即剥 query。"""
    auth_header = request.headers.get("authorization", "")
    if auth_header.startswith("Bearer "):
        return auth_header[len("Bearer "):].strip()
    cookie = request.cookies.get(cookie_name, "")
    if cookie:
        return cookie
    if request.url.path == "/dashboard":
        return request.query_params.get("token", "").strip()
    return ""


async def _request_service(request: Request) -> Optional[str]:
    """返回请求声明的唯一 service scope，冲突或不可信校验时返回不可授权哨兵。"""
    scopes = [
        value.strip()
        for key in ("service", "target_service")
        for value in request.query_params.getlist(key)
        if value and value.strip()
    ]
    is_mutating = request.method.upper() in _MUTATING_METHODS
    if is_mutating and _is_json_content_type(request.headers.get("content-type")):
        raw_cl = request.headers.get("content-length")
        if raw_cl is not None:
            try:
                cl_val = int(raw_cl)
            except (TypeError, ValueError):
                cl_val = -1
            if cl_val < 0 or cl_val > _AUTH_PEEK_BODY_LIMIT:
                return "__ambiguous_service_scope__" if is_mutating else None
        raw_bytes, too_large = await _read_bounded_body(request, _AUTH_PEEK_BODY_LIMIT)
        if too_large or raw_bytes is None:
            return "__ambiguous_service_scope__" if is_mutating else None
        body = None
        if raw_bytes.strip():
            try:
                body = json.loads(raw_bytes.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                return "__ambiguous_service_scope__" if is_mutating else None
        if isinstance(body, dict):
            scopes.extend(
                value.strip()
                for key in ("service", "target_service")
                for value in (body.get(key),)
                if isinstance(value, str) and value.strip()
            )
    unique_scopes = set(scopes)
    if len(unique_scopes) > 1:
        return "__ambiguous_service_scope__"
    return next(iter(unique_scopes), None)


def make_bearer_auth_middleware(state: Any):
    """Build the HTTP auth middleware reading token configuration from `state` per request."""

    async def bearer_auth_middleware(request: Request, call_next):
        api_token = state.API_TOKEN
        service_tokens = state.SERVICE_TOKENS
        admin_token = state.ADMIN_TOKEN
        cookie_name = getattr(state, "AUTH_COOKIE_NAME", AUTH_COOKIE_NAME)
        admin_prefixes = getattr(state, "ADMIN_PATH_PREFIXES", ADMIN_PATH_PREFIXES)
        admin_operator_paths = getattr(state, "ADMIN_OPERATOR_PATHS", ADMIN_OPERATOR_PATHS)

        # 2026-12-06: guard 纳入 ADMIN_TOKEN —— 旧条件 `API_TOKEN or SERVICE_TOKENS`
        # 漏掉「仅 ADMIN_TOKEN」部署, 中间件整体旁路使管理令牌沦为死配置。
        if api_token or service_tokens or admin_token:
            if request.url.path != "/health" and request.url.path not in _BACKBONE_SELF_AUTH_PATHS:
                token = _provided_token(request, cookie_name=cookie_name)
                service_token_admin_path = is_admin_path(request.url.path, prefixes=admin_prefixes)
                norm_path = request.url.path.rstrip("/") or "/"
                is_admin_operator_path = norm_path in admin_operator_paths

                def _tok_eq(a: Optional[str], b: Optional[str]) -> bool:
                    return secret_eq(a, b)

                if api_token and _tok_eq(token, api_token):
                    authorized = True
                elif (admin_token
                      and (service_token_admin_path or is_admin_operator_path)
                      and _tok_eq(token, admin_token)):
                    authorized = True
                elif request.method.upper() in _MUTATING_METHODS and not token:
                    # Unauthenticated mutating requests are always unauthorized; never
                    # buffer chunked/oversized JSON bodies before checking credentials.
                    authorized = False
                else:
                    svc = await _request_service(request) if service_tokens else None
                    if svc == "__ambiguous_service_scope__":
                        authorized = False
                    elif (
                        request.url.path == "/v1/nodes"
                        and request.method in ("GET", "HEAD")
                        and service_tokens
                        and svc in (None, "backbone")
                        and token
                        and _tok_eq(token, (service_tokens.get("backbone") or "").strip())
                    ):
                        authorized = True
                    elif service_token_admin_path:
                        authorized = False
                    elif service_tokens and svc is not None and token and _tok_eq(token, service_tokens.get(svc)):
                        authorized = True
                    elif is_admin_operator_path:
                        authorized = False
                    elif api_token:
                        authorized = False
                    elif svc is None:
                        authorized = request.method in ("GET", "HEAD", "OPTIONS")
                    elif not service_tokens or svc not in service_tokens:
                        authorized = request.method in ("GET", "HEAD", "OPTIONS")
                    else:
                        authorized = False
                if not authorized:
                    if api_token:
                        # Browsers cannot attach an Authorization header to a navigation request,
                        # so entering the dashboard is a two-step handshake: ?token=... is exchanged
                        # for an HttpOnly cookie, after which the page's same-origin fetches carry it.
                        if request.url.path in ("/", "/dashboard") and request.method in ("GET", "HEAD"):
                            return HTMLResponse(
                                "<html><body style='font-family:system-ui;padding:2rem'>"
                                "<h3>IP Pool control plane</h3>"
                                "<p>Access requires a token. Open <code>/dashboard?token=&lt;YOUR_TOKEN&gt;</code>.</p>"
                                "</body></html>",
                                status_code=401,
                            )
                        return JSONResponse({"detail": "Unauthorized"}, status_code=401)
                    # 仅有 per-service token 的部署: dashboard 走既有现状, 其余拒绝
                    return JSONResponse({"detail": "Unauthorized"}, status_code=401)
            if request.query_params.get("token") and request.url.path == "/dashboard":
                response = RedirectResponse(url="/dashboard", status_code=302)
                response.set_cookie(
                    cookie_name, token, httponly=True, samesite="lax", path="/"
                )
                return response
        return await call_next(request)

    return bearer_auth_middleware
