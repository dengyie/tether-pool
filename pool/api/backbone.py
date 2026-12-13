"""Backbone ingress entry registry API (Mango Backbone P0).

The router is built as a factory so it never imports or captures api.server globals:
the caller supplies a storage accessor and an auth-dependency factory. That keeps
this module importable in isolation and lets tests swap api.server.storage freely.

Auth contract (deliberately stricter than the legacy read fail-open):
  * no token configured at all          -> 503 (fail closed)
  * management (/v1/entries*)           -> IP_POOL_API_TOKEN or IP_POOL_ADMIN_TOKEN
  * public manifest (/v1/backbone/entries)
                                        -> IP_POOL_API_TOKEN or
                                           IP_POOL_SERVICE_TOKENS['backbone']
  * IP_POOL_ADMIN_TOKEN is NOT accepted on the public manifest: the global
    bearer middleware only recognises it on admin path prefixes, so claiming it
    here would be misleading. Documented in docs/API.md.
"""

from typing import Callable, Dict

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response

from core.auth_utils import secret_eq
from core.backbone_models import (
    BackboneEntry,
    EntryConfig,
    EntryCreate,
    EntryHealthReport,
    PublicBackboneEntry,
)
from core.store_entries import MAX_ENTRY_LIST_LIMIT

AuthDependencyFactory = Callable[[str], Callable[..., None]]


def _request_token(request: Request) -> str:
    auth_header = request.headers.get("authorization", "")
    if auth_header.startswith("Bearer "):
        return auth_header[len("Bearer "):].strip()
    return (request.cookies.get("ip_pool_token") or "").strip()


def make_auth_dependency(
    get_api_token: Callable[[], str],
    get_admin_token: Callable[[], str],
    get_service_tokens: Callable[[], Dict[str, str]],
) -> AuthDependencyFactory:
    """Build a `scope -> dependency` factory over dynamically-read token config.

    Getters (not values) are required so a test or runtime config reload that
    mutates api.server.API_TOKEN/ADMIN_TOKEN/SERVICE_TOKENS is observed per
    request; the router never freezes credentials at import time.
    """

    def factory(scope: str) -> Callable[..., None]:
        def dependency(request: Request) -> None:
            api_token = (get_api_token() or "").strip()
            admin_token = (get_admin_token() or "").strip()
            service_tokens = get_service_tokens() or {}
            token = _request_token(request)

            if scope == "admin":
                if not (api_token or admin_token or service_tokens):
                    raise HTTPException(
                        status_code=503,
                        detail="backbone API auth is not configured; set IP_POOL_API_TOKEN or IP_POOL_ADMIN_TOKEN",
                    )
                if token and (secret_eq(token, api_token) or secret_eq(token, admin_token)):
                    return
                raise HTTPException(status_code=401, detail="Unauthorized")

            if scope == "manifest":
                backbone_token = (service_tokens.get("backbone") or "").strip()
                # Deliberately excludes ADMIN_TOKEN (see module docstring).
                if not (api_token or backbone_token):
                    raise HTTPException(
                        status_code=503,
                        detail="backbone manifest auth is not configured; set IP_POOL_API_TOKEN or IP_POOL_SERVICE_TOKENS=backbone=<token>",
                    )
                if token and (secret_eq(token, api_token) or secret_eq(token, backbone_token)):
                    return
                raise HTTPException(status_code=401, detail="Unauthorized")

            if scope == "agent":
                backbone_token = (service_tokens.get("backbone") or "").strip()
                if not (api_token or admin_token or backbone_token):
                    raise HTTPException(
                        status_code=503,
                        detail="backbone agent auth is not configured; set IP_POOL_API_TOKEN, IP_POOL_ADMIN_TOKEN, or IP_POOL_SERVICE_TOKENS=backbone=<token>",
                    )
                if token and (
                    secret_eq(token, api_token)
                    or secret_eq(token, admin_token)
                    or secret_eq(token, backbone_token)
                ):
                    return
                raise HTTPException(status_code=401, detail="Unauthorized")

            raise RuntimeError(f"unknown backbone auth scope: {scope!r}")

        return dependency

    return factory


def build_router(
    get_storage: Callable[[], object],
    auth_dependency: AuthDependencyFactory,
) -> APIRouter:
    """Assemble the registry router.

    `auth_dependency(scope)` must return a FastAPI dependency callable; scopes are
    "admin" and "manifest". `get_storage()` is evaluated per request, never at
    import time."""
    require_admin = auth_dependency("admin")
    require_manifest = auth_dependency("manifest")
    router = APIRouter()

    @router.get(
        "/v1/entries",
        response_model=list[BackboneEntry],
        dependencies=[Depends(require_admin)],
    )
    def list_entries(limit: int = Query(100, ge=1, le=MAX_ENTRY_LIST_LIMIT)):
        return get_storage().list_entries(limit=limit)

    @router.post(
        "/v1/entries",
        response_model=BackboneEntry,
        dependencies=[Depends(require_admin)],
    )
    def create_entry(payload: EntryCreate):
        # Upsert semantics: POST is idempotent for an existing entry_id.
        return get_storage().upsert_entry(payload)

    @router.get(
        "/v1/entries/{entry_id}",
        response_model=BackboneEntry,
        dependencies=[Depends(require_admin)],
    )
    def get_entry(entry_id: str):
        entry = get_storage().get_entry(entry_id)
        if entry is None:
            raise HTTPException(status_code=404, detail="backbone entry not found")
        return entry

    @router.put(
        "/v1/entries/{entry_id}",
        response_model=BackboneEntry,
        dependencies=[Depends(require_admin)],
    )
    def replace_entry(payload: EntryConfig, entry_id: str = Path(min_length=1, max_length=64, pattern=r"^[a-z0-9][a-z0-9_-]*$")):
        # Full replace (no PATCH): enabled is carried in the same document.
        return get_storage().upsert_entry(
            EntryCreate(entry_id=entry_id, **payload.model_dump())
        )

    @router.delete(
        "/v1/entries/{entry_id}",
        dependencies=[Depends(require_admin)],
    )
    def delete_entry(entry_id: str):
        if not get_storage().delete_entry(entry_id):
            raise HTTPException(status_code=404, detail="backbone entry not found")
        return {"deleted": True, "entry_id": entry_id}

    @router.post(
        "/v1/entries/{entry_id}/health",
        response_model=BackboneEntry,
        dependencies=[Depends(require_admin)],
    )
    def report_health(entry_id: str, payload: EntryHealthReport):
        # Health-only update: this endpoint can never flip `enabled`.
        entry = get_storage().report_entry_health(entry_id, payload)
        if entry is None:
            raise HTTPException(status_code=404, detail="backbone entry not found")
        return entry

    @router.get(
        "/v1/backbone/entries",
        response_model=list[PublicBackboneEntry],
        dependencies=[Depends(require_manifest)],
    )
    def public_entries(
        response: Response,
        limit: int = Query(100, ge=1, le=MAX_ENTRY_LIST_LIMIT),
    ):
        response.headers["X-Contract-Version"] = "ingress-manifest.v1"
        return get_storage().list_public_entries(limit=limit)

    return router
