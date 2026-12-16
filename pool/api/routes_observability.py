"""Unified observability summary and health-event stream routes (Phase 4).

Provides:
- ``POST /v1/health-events``: record normalized health events from pool, share,
  ingress entries, or gateway using ``mango_shared.health_map`` diagnostic mappings.
- ``GET /v1/health-events``: query recent buffered health events (newest first).
- ``GET /v1/observability/summary``: aggregate non-secret pool, share-export,
  backbone reconcile, binding, quarantine, and health-event telemetry for
  consoles (e.g., clash.mangoqwq.com admin UI) and runbooks.
"""

from __future__ import annotations

import os
import re
import sys
import threading
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Deque, Dict, List, Literal, Optional, Tuple, Union

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from api import clash_export_cache
from core.export_selector import (
    SHARE_ALLOW_TAG,
    SHARE_DENY_TAG,
    export_score as _selector_export_score,
)
from core.storage_base import canonical_region
from core.subscription_parser import redact_secrets

_REPO_SHARED = Path(__file__).resolve().parents[2] / "shared"
_DEPLOY_ROOT = Path(__file__).resolve().parents[1]
for _cand in (_REPO_SHARED, _DEPLOY_ROOT):
    if _cand.is_dir() and str(_cand) not in sys.path:
        sys.path.insert(0, str(_cand))

try:
    from mango_shared.health_map import (
        POOL_HEALTH_TO_SHARE,
        SHARE_HEALTH_TO_POOL,
        map_pool_health,
        map_share_health,
    )
except ImportError:  # standalone fallback mirroring shared/mango_shared/health_map.py
    SHARE_HEALTH_TO_POOL = {
        "alive": "healthy",
        "suspect": "degraded",
        "dead": "dead",
        "unmanaged": "disabled",
    }
    POOL_HEALTH_TO_SHARE = {
        "healthy": "alive",
        "degraded": "suspect",
        "half_open": "suspect",
        "dead": "dead",
        "disabled": "unmanaged",
        "unprobed": "unmanaged",
    }

    def map_share_health(value: str, *, default: Optional[str] = None) -> str:
        key = value.strip().lower() if isinstance(value, str) else ""
        if key in SHARE_HEALTH_TO_POOL:
            return SHARE_HEALTH_TO_POOL[key]
        if default is not None:
            return default
        raise ValueError(f"unknown share health state: {value!r}")

    def map_pool_health(value: str, *, default: Optional[str] = None) -> str:
        key = value.strip().lower() if isinstance(value, str) else ""
        if key in POOL_HEALTH_TO_SHARE:
            return POOL_HEALTH_TO_SHARE[key]
        if default is not None:
            return default
        raise ValueError(f"unknown pool health state: {value!r}")


CONTRACT_VERSION = "health-events.v1"
VALID_SOURCES = ("pool", "share", "entry", "gateway")
_POOL_STATES = ("healthy", "degraded", "half_open", "dead", "unprobed", "disabled")
_SHARE_STATES = ("alive", "suspect", "dead", "unmanaged")
AuthDependencyFactory = Callable[[str], Callable[..., None]]


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class HealthEventIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=128)
    source: Literal["pool", "share", "entry", "gateway"]
    status: str = Field(..., min_length=1, max_length=32)
    at: Optional[str] = Field(default=None, max_length=64)
    latency_ms: Optional[float] = Field(default=None, ge=0.0, le=300000.0)
    reason: Optional[str] = Field(default=None, max_length=256)


class HealthEventBatchPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    events: List[HealthEventIn] = Field(..., min_length=1, max_length=100)


class HealthEventStore:
    """Bounded in-memory diagnostic ring buffer for recent health events."""

    def __init__(self, maxlen: int = 500) -> None:
        self.maxlen = max(1, int(maxlen))
        self._lock = threading.Lock()
        self._events: Deque[Dict[str, Any]] = deque(maxlen=self.maxlen)
        self._counts: Dict[Tuple[str, str], int] = {}

    def append_many(self, events: List[HealthEventIn]) -> Tuple[int, int]:
        normalized: List[Dict[str, Any]] = []
        now_iso = _utc_now_iso()
        for ev in events:
            raw_status = ev.status.strip().lower()
            try:
                if ev.source == "share":
                    pool_status = map_share_health(raw_status)
                    share_status = raw_status
                else:
                    share_status = map_pool_health(raw_status)
                    pool_status = raw_status
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc

            at_val = (ev.at or "").strip() or now_iso
            rec = {
                "name": ev.name.strip(),
                "source": ev.source,
                "status": raw_status,
                "pool_status": pool_status,
                "share_status": share_status,
                "at": at_val,
                "recorded_at": now_iso,
                "latency_ms": round(float(ev.latency_ms), 2) if ev.latency_ms is not None else None,
                "reason": (ev.reason or "").strip(),
            }
            normalized.append(rec)

        with self._lock:
            for rec in normalized:
                self._events.append(rec)
                key = (rec["source"], rec["share_status"])
                self._counts[key] = self._counts.get(key, 0) + 1
            return len(normalized), len(self._events)

    def query(
        self,
        *,
        source: Optional[str] = None,
        name: Optional[str] = None,
        status: Optional[str] = None,
        limit: int = 50,
    ) -> Tuple[List[Dict[str, Any]], int]:
        src_f = source.strip().lower() if source else None
        name_f = name.strip() if name else None
        status_f = status.strip().lower() if status else None
        with self._lock:
            total_buffered = len(self._events)
            items = list(reversed(self._events))
        out: List[Dict[str, Any]] = []
        for rec in items:
            if src_f and rec["source"] != src_f:
                continue
            if name_f and rec["name"] != name_f:
                continue
            if status_f and status_f not in (rec["status"], rec["pool_status"], rec["share_status"]):
                continue
            out.append(dict(rec))
            if len(out) >= limit:
                break
        return out, total_buffered

    def counts_snapshot(self) -> Dict[Tuple[str, str], int]:
        with self._lock:
            return dict(self._counts)

    def summary(self, *, include_events: bool = False, limit: int = 20) -> Dict[str, Any]:
        with self._lock:
            buffered = len(self._events)
            counts_by_source: Dict[str, Dict[str, int]] = {}
            for (src, st), cnt in sorted(self._counts.items()):
                counts_by_source.setdefault(src, {})[st] = cnt
            recent = list(reversed(self._events))[:limit] if include_events else []
        return {
            "buffered": buffered,
            "capacity": self.maxlen,
            "counts_by_source": counts_by_source,
            "recent": [dict(r) for r in recent],
        }


def _get_store(state: Any) -> HealthEventStore:
    store = getattr(state, "_health_event_store", None)
    if not isinstance(store, HealthEventStore):
        store = HealthEventStore(maxlen=500)
        setattr(state, "_health_event_store", store)
    return store


def _safe_share_status(status: str) -> str:
    return map_pool_health(status or "unprobed", default="unmanaged")


def _source_tag_for(tags: Any) -> str:
    tag_list = [str(t) for t in (tags or []) if t]
    for tag in tag_list:
        if re.fullmatch(r"s\d+", tag):
            return tag
    for cand in ("skyward", "teleapisub", "pigeonw", "manual", "home"):
        if cand in tag_list:
            return cand
    return "other"


def _share_policy_for(tags: Any) -> str:
    tag_set = {str(t) for t in (tags or []) if t}
    if SHARE_ALLOW_TAG in tag_set:
        return "allow"
    if SHARE_DENY_TAG in tag_set:
        return "deny"
    return "auto"


def record_pool_health_transition(
    state: Any,
    event: Any,
    probe_res: Any = None,
) -> bool:
    """Append an in-process pool health transition event to the HealthEventStore."""
    if event is None or state is None:
        return False
    from_state = str(getattr(event, "from_state", "") or "").strip().lower()
    to_state = str(getattr(event, "to_state", "") or "").strip().lower()
    if not to_state or from_state == to_state:
        return False
    name = str(getattr(event, "node_name", "") or "").strip()
    if not name:
        return False
    if to_state not in _POOL_STATES:
        return False

    raw_lat = getattr(probe_res, "latency_ms", None) if probe_res is not None else None
    latency_ms: Optional[float] = None
    if raw_lat is not None:
        try:
            lat_f = float(raw_lat)
            if 0.0 <= lat_f <= 300000.0:
                latency_ms = lat_f
        except (TypeError, ValueError):
            latency_ms = None

    raw_reason = str(getattr(event, "reason", "") or "").strip()
    if from_state and raw_reason:
        reason_text = f"{from_state}->{to_state}: {raw_reason}"
    else:
        reason_text = raw_reason or f"{from_state}->{to_state}"
    safe_reason = redact_secrets(reason_text)[:256]

    at_raw = str(getattr(event, "created_at", "") or "").strip()
    at_val = (at_raw or _utc_now_iso())[:64]

    ev = HealthEventIn(
        name=name[:128],
        source="pool",
        status=to_state,
        at=at_val,
        latency_ms=latency_ms,
        reason=safe_reason,
    )
    _get_store(state).append_many([ev])
    return True


def build_observability_router(
    state: Any,
    auth_dependency: AuthDependencyFactory,
) -> APIRouter:
    """Build authenticated Phase 4 health-events and unified observability routes."""
    require_agent = auth_dependency("agent")
    router = APIRouter()

    @router.post(
        "/v1/health-events",
        dependencies=[Depends(require_agent)],
    )
    def post_health_events(
        payload: Union[HealthEventBatchPayload, HealthEventIn],
        response: Response,
    ):
        response.headers["X-Contract-Version"] = CONTRACT_VERSION
        events = payload.events if isinstance(payload, HealthEventBatchPayload) else [payload]
        store = _get_store(state)
        accepted, buf_size = store.append_many(events)
        return {
            "accepted": accepted,
            "buffer_size": buf_size,
            "contract_version": CONTRACT_VERSION,
        }

    @router.get(
        "/v1/health-events",
        dependencies=[Depends(require_agent)],
    )
    def list_health_events(
        response: Response,
        source: Optional[Literal["pool", "share", "entry", "gateway"]] = Query(default=None),
        name: Optional[str] = Query(default=None, min_length=1, max_length=128),
        status: Optional[str] = Query(default=None, min_length=1, max_length=32),
        limit: int = Query(default=50, ge=1, le=200),
    ):
        response.headers["X-Contract-Version"] = CONTRACT_VERSION
        store = _get_store(state)
        items, buf_size = store.query(source=source, name=name, status=status, limit=limit)
        return {
            "count": len(items),
            "buffer_size": buf_size,
            "events": items,
        }

    @router.get(
        "/v1/observability/summary",
        dependencies=[Depends(require_agent)],
    )
    def get_observability_summary(
        response: Response,
        include_events: bool = Query(default=False),
        events_limit: int = Query(default=20, ge=1, le=100),
        share_limit: int = Query(default=30, ge=1, le=100),
        share_min_score: int = Query(default=65, ge=0, le=100),
        min_drift_bytes: Optional[int] = Query(default=None, ge=0, le=1073741824),
    ):
        """Return strictly non-secret aggregated telemetry across pool, share export, and backbone."""
        response.headers["X-Contract-Version"] = CONTRACT_VERSION
        if min_drift_bytes is not None:
            effective_min_drift = int(min_drift_bytes)
        else:
            raw_min_drift = os.environ.get("IP_POOL_RECONCILE_MIN_DRIFT_BYTES", "65536").strip()
            try:
                effective_min_drift = max(0, min(1073741824, int(raw_min_drift or "65536")))
            except ValueError:
                effective_min_drift = 65536
        storage = state.storage
        nodes = storage.list_nodes()

        pool_counts = {s: 0 for s in _POOL_STATES}
        share_counts = {s: 0 for s in _SHARE_STATES}
        regions: Dict[str, Dict[str, Any]] = {}
        region_lat_sum: Dict[str, float] = {}
        region_lat_cnt: Dict[str, int] = {}
        egress_types: Dict[str, int] = {}
        tiers: Dict[str, int] = {}
        share_allow_nodes: List[str] = []
        share_deny_nodes: List[str] = []

        for n in nodes:
            st = (n.status or "unprobed").strip().lower()
            pool_counts[st] = pool_counts.get(st, 0) + 1
            sh_st = _safe_share_status(st)
            share_counts[sh_st] = share_counts.get(sh_st, 0) + 1

            reg = canonical_region(n.region) or "global"
            reg_bucket = regions.setdefault(reg, {"total": 0, "healthy": 0, "avg_latency_ms": None})
            reg_bucket["total"] += 1
            if st == "healthy":
                reg_bucket["healthy"] += 1
            if n.latency_ms is not None and n.latency_ms >= 0:
                region_lat_sum[reg] = region_lat_sum.get(reg, 0.0) + float(n.latency_ms)
                region_lat_cnt[reg] = region_lat_cnt.get(reg, 0) + 1

            eg = (n.egress_type or "unknown").strip() or "unknown"
            egress_types[eg] = egress_types.get(eg, 0) + 1
            tr = (n.tier or "standard").strip() or "standard"
            tiers[tr] = tiers.get(tr, 0) + 1

            tags = n.tags or []
            if SHARE_ALLOW_TAG in tags:
                share_allow_nodes.append(n.name)
            if SHARE_DENY_TAG in tags:
                share_deny_nodes.append(n.name)

        for reg, bucket in regions.items():
            cnt = region_lat_cnt.get(reg, 0)
            if cnt > 0:
                bucket["avg_latency_ms"] = round(region_lat_sum[reg] / cnt, 1)

        snap = clash_export_cache.get_export(
            state, limit=share_limit, min_score=share_min_score, region=None, mode="share",
        )
        export_regions: Dict[str, int] = {}
        selected_nodes: List[Dict[str, Any]] = []
        for n in snap.nodes:
            canon = canonical_region(n.region) or "global"
            export_regions[canon] = export_regions.get(canon, 0) + 1
            selected_nodes.append({
                "name": n.name,
                "region": canon,
                "status": n.status,
                "share_status": _safe_share_status(n.status),
                "quality_score": round(float(n.quality_score or 0.0), 1),
                "export_score": _selector_export_score(n),
                "latency_ms": round(float(n.latency_ms), 1) if n.latency_ms is not None else None,
                "egress_type": n.egress_type,
                "tier": n.tier,
                "source": _source_tag_for(n.tags),
                "share_policy": _share_policy_for(n.tags),
            })

        bindings_dist = storage.get_metrics_bindings_distribution()
        bindings_by_region: Dict[str, int] = {}
        bindings_total = 0
        for row in bindings_dist:
            cnt = int(row.get("count", 0))
            reg = canonical_region(row.get("region")) or "global"
            bindings_by_region[reg] = bindings_by_region.get(reg, 0) + cnt
            bindings_total += cnt

        quarantines = storage.get_active_quarantines()
        quarantine_nodes = {q.node_name for q in quarantines}
        quarantine_by_service: Dict[str, int] = {}
        for q in quarantines:
            quarantine_by_service[q.service] = quarantine_by_service.get(q.service, 0) + 1

        backbone_metrics = {}
        if hasattr(storage, "get_backbone_metrics_summary"):
            try:
                backbone_metrics = storage.get_backbone_metrics_summary() or {}
            except Exception:
                backbone_metrics = {}

        reconcile_summary: Optional[Dict[str, Any]] = None
        if hasattr(storage, "get_backbone_reconcile"):
            try:
                rec = storage.get_backbone_reconcile(
                    scope="backbone",
                    min_drift_bytes=effective_min_drift,
                )
                rec_dict = rec.model_dump() if hasattr(rec, "model_dump") else dict(rec)
                reconcile_summary = {
                    "date_utc": rec_dict.get("date_utc"),
                    "reconcile_scope": rec_dict.get("reconcile_scope", "backbone"),
                    "ingress_total_bytes": int(rec_dict.get("ingress_total_bytes", 0)),
                    "exit_total_bytes": int(rec_dict.get("exit_total_bytes", 0)),
                    "drift_bytes": int(rec_dict.get("drift_bytes", 0)),
                    "drift_ratio": float(rec_dict.get("drift_ratio", 0.0)),
                    "min_drift_bytes": effective_min_drift,
                    "alert": bool(rec_dict.get("alert", False)),
                }
            except Exception:
                reconcile_summary = None

        return {
            "generated_at": _utc_now_iso(),
            "contract_version": CONTRACT_VERSION,
            "pool_health": {
                "total_nodes": len(nodes),
                "by_status": pool_counts,
                "share_mapped": share_counts,
            },
            "regions": dict(sorted(regions.items())),
            "egress_types": dict(sorted(egress_types.items())),
            "tiers": dict(sorted(tiers.items())),
            "share_export": {
                "count": len(snap.nodes),
                "eligible": snap.eligible,
                "qualified": snap.qualified,
                "generation": snap.generation,
                "membership_hash": snap.membership_hash,
                "regions": dict(sorted(export_regions.items())),
                "share_allow_nodes": sorted(share_allow_nodes),
                "share_deny_nodes": sorted(share_deny_nodes),
                "selected_nodes": selected_nodes,
            },
            "bindings": {
                "total": bindings_total,
                "by_region": dict(sorted(bindings_by_region.items())),
            },
            "quarantines": {
                "active_nodes": len(quarantine_nodes),
                "by_service": dict(sorted(quarantine_by_service.items())),
            },
            "backbone": {
                "entries_total": int(backbone_metrics.get("entries_total", 0)),
                "entries_published": int(backbone_metrics.get("entries_published", 0)),
                "latency_pairs": int(backbone_metrics.get("latency_pairs", 0)),
                "reconcile": reconcile_summary,
            },
            "health_events": _get_store(state).summary(
                include_events=include_events,
                limit=events_limit,
            ),
        }

    return router
