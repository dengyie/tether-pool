"""Admin-only control-plane routes for dynamic subscription lifecycle & refresh."""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Body, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator

from core.subscription_registry import (
    CONTRACT_VERSION,
    JobConflictError,
    SubscriptionError,
    SubscriptionJobManager,
    SubscriptionRegistry,
    preflight_subscription,
    validate_subscription_url,
)


class PreflightRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str = Field(..., min_length=1, max_length=2048)
    timeout: float = Field(default=20.0, ge=2.0, le=60.0)


class SubscriptionCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str = Field(..., min_length=1, max_length=2048)
    label: str = Field(default="", max_length=64)
    notes: str = Field(default="", max_length=240)
    relay: str = Field(default="", max_length=64)
    region_override: str = Field(default="", max_length=32)
    enabled: bool = True
    allow_duplicate: bool = False
    run_preflight: bool = False
    trigger_refresh: bool = False
    preflight: Optional[Dict[str, Any]] = None


class SubscriptionUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: Optional[str] = Field(default=None, max_length=2048)
    label: Optional[str] = Field(default=None, max_length=64)
    notes: Optional[str] = Field(default=None, max_length=240)
    relay: Optional[str] = Field(default=None, max_length=64)
    region_override: Optional[str] = Field(default=None, max_length=32)
    enabled: Optional[bool] = None


class RefreshTriggerRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target: Literal["sub", "overnight"] = "sub"
    trigger: str = Field(default="web_admin", max_length=64)
    slots: Optional[List[int]] = Field(default=None, max_length=20)

    @field_validator("slots", mode="before")
    @classmethod
    def _reject_bool_slots(cls, val: Any) -> Any:
        if val is None:
            return None
        if isinstance(val, list):
            for item in val:
                if isinstance(item, bool):
                    raise ValueError("slot id must be a positive integer, not boolean")
        return val


class HygieneRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dry_run: bool = True
    min_fail_streak: int = Field(default=5, ge=1, le=50)
    min_zero_healthy_streak: int = Field(default=3, ge=1, le=30)
    min_age_hours: int = Field(default=48, ge=0, le=720)
    min_remaining_enabled: int = Field(default=5, ge=1, le=100)
    include_expired: bool = True
    include_permanent_dead: bool = True


class ProbeAllRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    auto_disable_dead: bool = False


def _get_registry(state: Any) -> SubscriptionRegistry:
    reg = getattr(state, "subscription_registry", None)
    if not isinstance(reg, SubscriptionRegistry):
        reg = SubscriptionRegistry()
        setattr(state, "subscription_registry", reg)
    return reg


def _get_jobs(state: Any, registry: SubscriptionRegistry) -> SubscriptionJobManager:
    mgr = getattr(state, "subscription_jobs", None)
    if not isinstance(mgr, SubscriptionJobManager):
        mgr = SubscriptionJobManager(secrets_file=registry.secrets_file)
        setattr(state, "subscription_jobs", mgr)
    return mgr


def _resolve_dns_flag(state: Any) -> bool:
    return bool(getattr(state, "_SUBSCRIPTION_RESOLVE_DNS", True))


def build_subscriptions_router(state: Any) -> APIRouter:
    """Build admin-authenticated routes for /v1/subscriptions*."""
    router = APIRouter()

    @router.get("/v1/subscriptions")
    def list_subscriptions(response: Response):
        response.headers["X-Contract-Version"] = CONTRACT_VERSION
        registry = _get_registry(state)
        return registry.list_sources(state.storage)

    @router.post("/v1/subscriptions/preflight")
    def preflight_subscription_route(req: PreflightRequest, response: Response):
        response.headers["X-Contract-Version"] = CONTRACT_VERSION
        registry = _get_registry(state)
        fetcher = getattr(state, "_subscription_preflight_fetcher", None)
        try:
            existing = registry.existing_fingerprints()
            return preflight_subscription(
                req.url,
                existing_sources=existing,
                timeout=req.timeout,
                resolve_dns=_resolve_dns_flag(state),
                fetcher=fetcher,
            )
        except SubscriptionError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

    @router.post("/v1/subscriptions", status_code=201)
    def create_subscription(req: SubscriptionCreateRequest, response: Response):
        response.headers["X-Contract-Version"] = CONTRACT_VERSION
        registry = _get_registry(state)
        jobs = _get_jobs(state, registry)
        fetcher = getattr(state, "_subscription_preflight_fetcher", None)
        preflight_res = req.preflight
        try:
            resolve_dns = _resolve_dns_flag(state)
            validate_subscription_url(req.url, resolve_dns=resolve_dns)
            if req.run_preflight:
                preflight_res = preflight_subscription(
                    req.url,
                    existing_sources=registry.existing_fingerprints(),
                    resolve_dns=resolve_dns,
                    fetcher=fetcher,
                )
                if not preflight_res.get("ok"):
                    raise SubscriptionError(
                        422,
                        str(preflight_res.get("error") or "preflight check failed"),
                    )
            source = registry.add_source(
                state.storage,
                url=req.url,
                label=req.label,
                notes=req.notes,
                relay=req.relay,
                region_override=req.region_override,
                enabled=req.enabled,
                allow_duplicate=req.allow_duplicate,
                preflight_result=preflight_res,
            )
        except SubscriptionError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

        job_info = None
        if req.trigger_refresh and req.enabled:
            cmd_override = getattr(state, "_subscription_refresh_cmd_override", None)
            try:
                job_info = jobs.trigger_refresh(
                    target="sub",
                    trigger="web_import",
                    slots=[int(source["slot"])],
                    cmd_override=cmd_override,
                )
            except JobConflictError:
                job_info = {"status": "conflict", "message": "refresh already running"}

        return {
            "contract_version": CONTRACT_VERSION,
            "source": source,
            "preflight": preflight_res,
            "job": job_info,
        }

    @router.post("/v1/subscriptions/hygiene")
    def run_subscription_hygiene(
        response: Response,
        req: Optional[HygieneRequest] = Body(default=None),
    ):
        response.headers["X-Contract-Version"] = CONTRACT_VERSION
        effective = req or HygieneRequest()
        registry = _get_registry(state)
        return registry.evaluate_and_clean_hygiene(
            state.storage,
            dry_run=effective.dry_run,
            min_fail_streak=effective.min_fail_streak,
            min_zero_healthy_streak=effective.min_zero_healthy_streak,
            min_age_hours=effective.min_age_hours,
            min_remaining_enabled=effective.min_remaining_enabled,
            include_expired=effective.include_expired,
            include_permanent_dead=effective.include_permanent_dead,
        )

    @router.post("/v1/subscriptions/probe-all")
    def probe_all_subscriptions(req: ProbeAllRequest, response: Response):
        response.headers["X-Contract-Version"] = CONTRACT_VERSION
        registry = _get_registry(state)
        fetcher = getattr(state, "_subscription_preflight_fetcher", None)
        return registry.probe_all_sources(
            state.storage,
            auto_disable_dead=req.auto_disable_dead,
            resolve_dns=_resolve_dns_flag(state),
            fetcher=fetcher,
        )

    @router.post("/v1/subscriptions/{slot}/probe")
    def probe_subscription_slot(slot: int, response: Response):
        response.headers["X-Contract-Version"] = CONTRACT_VERSION
        registry = _get_registry(state)
        fetcher = getattr(state, "_subscription_preflight_fetcher", None)
        try:
            source, result = registry.probe_existing_source(
                state.storage,
                slot,
                resolve_dns=_resolve_dns_flag(state),
                fetcher=fetcher,
            )
            return {
                "contract_version": CONTRACT_VERSION,
                "source": source,
                "preflight": result,
            }
        except SubscriptionError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

    @router.patch("/v1/subscriptions/{slot}")
    def update_subscription(slot: int, req: SubscriptionUpdateRequest, response: Response):
        response.headers["X-Contract-Version"] = CONTRACT_VERSION
        registry = _get_registry(state)
        try:
            if req.url is not None and req.url.strip():
                validate_subscription_url(req.url, resolve_dns=_resolve_dns_flag(state))
            source = registry.update_source(
                state.storage,
                slot,
                url=req.url,
                label=req.label,
                notes=req.notes,
                relay=req.relay,
                region_override=req.region_override,
                enabled=req.enabled,
            )
            return {"contract_version": CONTRACT_VERSION, "source": source}
        except SubscriptionError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

    @router.delete("/v1/subscriptions/{slot}")
    def delete_subscription(
        slot: int,
        response: Response,
        purge: bool = Query(default=False),
    ):
        response.headers["X-Contract-Version"] = CONTRACT_VERSION
        registry = _get_registry(state)
        try:
            res = registry.delete_source(state.storage, slot, purge=purge)
            return {"contract_version": CONTRACT_VERSION, **res}
        except SubscriptionError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

    @router.post("/v1/subscriptions/refresh", status_code=202)
    def trigger_subscription_refresh(req: RefreshTriggerRequest, response: Response):
        response.headers["X-Contract-Version"] = CONTRACT_VERSION
        registry = _get_registry(state)
        jobs = _get_jobs(state, registry)
        cmd_override = getattr(state, "_subscription_refresh_cmd_override", None)
        try:
            norm_slots = registry.validate_refresh_slots(req.slots) if req.slots is not None else None
            if req.target == "overnight" and norm_slots:
                raise SubscriptionError(422, "targeted slots are not supported when target='overnight'")
            job = jobs.trigger_refresh(
                target=req.target,
                trigger=req.trigger,
                slots=norm_slots,
                cmd_override=cmd_override,
            )
            return {"contract_version": CONTRACT_VERSION, "job": job}
        except JobConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except SubscriptionError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

    @router.get("/v1/subscriptions/jobs")
    def get_subscription_jobs(response: Response):
        response.headers["X-Contract-Version"] = CONTRACT_VERSION
        registry = _get_registry(state)
        jobs = _get_jobs(state, registry)
        return jobs.get_jobs()

    return router
