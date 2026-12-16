"""Backbone P2 API router (latency matrix, policy engine, usage metering & reconcile).

Zero `api.server` import: storage and auth dependency factory are injected by
the composition root (`api/server.py`).
"""

from typing import Callable, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import ValidationError

from core.backbone_p2_models import (
    LatencyMatrixCell,
    LatencyReportRequest,
    PolicyDecisionResponse,
    PolicyEvaluateRequest,
    ReconcileResponse,
    UsageIngestRequest,
    UsageIngestResponse,
    UsageSummaryResponse,
    validate_date_utc,
)
from core.backbone_policy import evaluate_backbone_policy

AuthDependencyFactory = Callable[[str], Callable[..., None]]


def build_p2_router(
    get_storage: Callable[[], object],
    auth_dependency: AuthDependencyFactory,
) -> APIRouter:
    """Assemble the Backbone P2 router with fail-closed agent auth."""
    require_agent = auth_dependency("agent")
    router = APIRouter()

    @router.post(
        "/v1/backbone/latency",
        dependencies=[Depends(require_agent)],
    )
    def report_latency(payload: LatencyReportRequest):
        storage = get_storage()
        upserted = storage.upsert_latency_samples(payload.samples)
        return {"upserted": upserted}

    @router.get(
        "/v1/backbone/latency",
        response_model=List[LatencyMatrixCell],
        dependencies=[Depends(require_agent)],
    )
    def list_latency(
        entry_id: Optional[str] = Query(default=None),
        exit_node: Optional[str] = Query(default=None),
        max_age_seconds: Optional[int] = Query(default=None, ge=1, le=86400),
        limit: int = Query(default=500, ge=1, le=2000),
    ):
        storage = get_storage()
        return storage.list_latency_matrix(
            entry_id=entry_id,
            exit_node=exit_node,
            max_age_seconds=max_age_seconds,
            limit=limit,
        )

    @router.get(
        "/v1/backbone/policy",
        response_model=PolicyDecisionResponse,
        dependencies=[Depends(require_agent)],
    )
    def get_policy(
        entry_id: str = Query(..., min_length=1, max_length=64),
        user_tier: Literal["premium", "standard"] = Query(default="standard"),
        target_region: Optional[str] = Query(default=None),
        target_service: Optional[str] = Query(default=None),
        egress_type: Optional[str] = Query(default=None),
        limit: int = Query(default=10, ge=1, le=100),
        max_latency_age_seconds: int = Query(default=600, ge=30, le=86400),
    ):
        try:
            req = PolicyEvaluateRequest(
                entry_id=entry_id,
                user_tier=user_tier,
                target_region=target_region,
                target_service=target_service,
                egress_type=egress_type,
                limit=limit,
                max_latency_age_seconds=max_latency_age_seconds,
            )
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=exc.errors()) from exc
        storage = get_storage()
        try:
            return evaluate_backbone_policy(storage, req)
        except KeyError as exc:
            raise HTTPException(
                status_code=404,
                detail=f"backbone entry not found: {req.entry_id}",
            ) from exc

    @router.post(
        "/v1/backbone/policy/evaluate",
        response_model=PolicyDecisionResponse,
        dependencies=[Depends(require_agent)],
    )
    def evaluate_policy(payload: PolicyEvaluateRequest):
        storage = get_storage()
        try:
            return evaluate_backbone_policy(storage, payload)
        except KeyError as exc:
            raise HTTPException(
                status_code=404,
                detail=f"backbone entry not found: {payload.entry_id}",
            ) from exc

    @router.post(
        "/v1/backbone/usage/ingest",
        response_model=UsageIngestResponse,
        dependencies=[Depends(require_agent)],
    )
    def ingest_usage(payload: UsageIngestRequest):
        storage = get_storage()
        accepted, duplicate = storage.ingest_exit_usage(
            payload.batch_id,
            payload.records,
            date_utc=payload.date_utc,
        )
        return UsageIngestResponse(
            batch_id=payload.batch_id,
            accepted=accepted,
            duplicate=duplicate,
        )

    @router.get(
        "/v1/backbone/usage/summary",
        response_model=UsageSummaryResponse,
        dependencies=[Depends(require_agent)],
    )
    def usage_summary(
        date_utc: Optional[str] = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
        entry_id: Optional[str] = Query(default=None),
        exit_node: Optional[str] = Query(default=None),
        limit: int = Query(default=200, ge=1, le=2000),
    ):
        try:
            validated_date = validate_date_utc(date_utc)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        storage = get_storage()
        return storage.get_exit_usage_summary(
            date_utc=validated_date,
            entry_id=entry_id,
            exit_node=exit_node,
            limit=limit,
        )

    @router.get(
        "/v1/backbone/reconcile",
        response_model=ReconcileResponse,
        dependencies=[Depends(require_agent)],
    )
    def reconcile_usage(
        date_utc: Optional[str] = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
        drift_threshold: float = Query(default=0.05, ge=0.0, le=1.0),
        scope: Literal["backbone", "all"] = Query(default="backbone"),
        min_drift_bytes: int = Query(default=0, ge=0, le=1073741824),
    ):
        try:
            validated_date = validate_date_utc(date_utc)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        storage = get_storage()
        return storage.get_backbone_reconcile(
            date_utc=validated_date,
            drift_threshold=drift_threshold,
            scope=scope,
            min_drift_bytes=min_drift_bytes,
        )

    return router
