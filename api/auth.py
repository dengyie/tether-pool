"""
api/auth.py - Control-plane bearer/cookie authentication middleware & helpers.

No `api.server` import: `make_bearer_auth_middleware(state)` reads API_TOKEN,
ADMIN_TOKEN, SERVICE_TOKENS, AUTH_COOKIE_NAME, and ADMIN_PATH_PREFIXES dynamically
from `state` per request so runtime/test monkeypatches take effect immediately.
"""

from typing import Any, Optional

from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from core.auth_utils import secret_eq

AUTH_COOKIE_NAME = "ip_pool_token"

# admin 路径前缀集合 (2026-12-06 收口): ADMIN_TOKEN 只对这些管理路径生效。
# 无尾斜杠条目按「精确匹配或子路径」语义 (与旧 6 段 or 条件逐字等价 ——
# /v1/nodesfoo 不会因 startswith('/v1/nodes') 被误判为管理路径);
# 尾斜杠条目按 startswith 前缀语义。
ADMIN_PATH_PREFIXES = (
    "/v1/nodes", "/v1/config/", "/v1/probe", "/v1/circuit/", "/v1/entries",
)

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
})

_AUTH_PEEK_BODY_LIMIT = 256 * 1024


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
    """返回请求声明的唯一 service scope，冲突时返回不可授权哨兵。

    支持通用 `service` 与反女巫/电池接口使用的 `target_service`；同时检查
    query 和 JSON body，避免额外参数遮蔽 handler 实际消费的业务作用域。
    Starlette 会缓存窥视过的 body，端点仍可正常解析。

    2026-11-23 F4: 鉴权中间件在验证 token 前就 await request.json() 读完整
    body —— 未认证请求可借超大 body 耗尽解析内存。加 content-length 上限
    (业务 body 只有几 KB 的 scope 声明; 超限视为无 body, 鉴权口径不受影响,
    后续 handler 自己按 413/422 拒绝)。"""
    scopes = [
        value.strip()
        for key in ("service", "target_service")
        for value in request.query_params.getlist(key)
        if value and value.strip()
    ]
    # 256KB 上限: scope 声明只需几字节; 巨型 body 不为鉴权而解析
    if (request.headers.get("content-type", "") or "").startswith("application/json"):
        try:
            raw_cl = request.headers.get("content-length")
            if raw_cl is not None and 0 <= int(raw_cl) <= _AUTH_PEEK_BODY_LIMIT:
                body = await request.json()
            else:
                body = None
        except (ValueError, TypeError):
            body = None  # 缺失/非数值 content-length -> 流式 body, 不窥视 (保守放行鉴权)
        except Exception:
            body = None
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

        # 2026-12-06: guard 纳入 ADMIN_TOKEN —— 旧条件 `API_TOKEN or SERVICE_TOKENS`
        # 漏掉「仅 ADMIN_TOKEN」部署, 中间件整体旁路使管理令牌沦为死配置。
        if api_token or service_tokens or admin_token:
            if request.url.path != "/health" and request.url.path not in _BACKBONE_SELF_AUTH_PATHS:
                token = _provided_token(request, cookie_name=cookie_name)
                svc = await _request_service(request) if service_tokens else None
                service_token_admin_path = is_admin_path(request.url.path, prefixes=admin_prefixes)

                def _tok_eq(a: Optional[str], b: Optional[str]) -> bool:
                    # 时序安全 + bytes 比较 —— 共享实现 core/auth_utils.secret_eq
                    # (2026-11-28 review P2: 与网关 _password_ok 同源不同名, 收敛单处)
                    return secret_eq(a, b)

                if api_token and _tok_eq(token, api_token):
                    authorized = True
                elif (admin_token and service_token_admin_path
                      and _tok_eq(token, admin_token)):
                    # 管理专用令牌: 仅 admin 路径; 消费方 token 不能借此变成
                    # 管理凭据 (上面 service_token_admin_path 分支仍拒绝它们)。
                    authorized = True
                elif (
                    request.url.path == "/v1/nodes"
                    and request.method in ("GET", "HEAD")
                    and service_tokens
                    and svc in (None, "backbone")
                    and token
                    and _tok_eq(token, (service_tokens.get("backbone") or "").strip())
                ):
                    # Least-privilege read-only node listing for backbone latency probers.
                    # Never grants writes, single-node admin routes, or other service tokens.
                    authorized = True
                elif service_token_admin_path:
                    # A consumer token must never become an admin credential merely by
                    # adding ?service=<consumer> to an infrastructure route.
                    authorized = False
                elif service_tokens and svc is not None and token and _tok_eq(token, service_tokens.get(svc)):
                    authorized = True
                elif api_token:
                    # 全局令牌模式 (既有行为): 除 /health 外一律要求全局令牌,
                    # dashboard 走 ?token= 换 cookie 握手。
                    authorized = False
                elif svc is None:
                    # 仅 per-service 模式: 读类端点 (GET/HEAD: dashboard / metrics /
                    # node_pipeline) 维持 Mesh 内网现状放行 (需求 §8)。
                    # 2026-11-15 review api#2: 破坏性端点 (POST/DELETE — delete /
                    # bulk-disable / config reload / circuit reset / disable) 若也
                    # fail-open, "tokenized 部署" 实际形同虚设 —— 任何无 service
                    # 请求都能删节点。写操作一律要求凭据 (全局令牌或对应 service 令牌)。
                    if request.method in ("GET", "HEAD", "OPTIONS"):
                        authorized = True
                    else:
                        authorized = False
                elif svc not in service_tokens:
                    # 未配专用令牌的 service: 读放行; 写一律要求凭据。
                    # 2026-11-19 review P0: 旧写法 `not token or method in GET...` 在
                    # "无凭据 + 写端点 + ?service=<任意未配名>" 时 fail-open, 一句
                    # query 参数就绕过了整个 fail-closed 设计 (注释声称的方向相反)。
                    authorized = request.method in ("GET", "HEAD", "OPTIONS")
                else:
                    # 目标 service 配了专用令牌: 必须持匹配令牌。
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
