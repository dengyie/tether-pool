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

import json
import os
import re
import sys
import threading
import time
import weakref
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Deque, Dict, List, Literal, Optional, Tuple, Union

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field

from api import clash_export_cache
from core.export_selector import (
    SHARE_ALLOW_TAG,
    SHARE_DENY_TAG,
    export_score as _selector_export_score,
)
from core.storage_base import canonical_region
from core.store_entries import publish_ttl_seconds
from core.store_events import finite_latency_ms, summarize_latencies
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
    tag_list = [str(t).strip().lower() for t in (tags or []) if t]
    for tag in tag_list:
        if re.fullmatch(r"s\d+", tag):
            return tag
    for cand in ("skyward", "teleapisub", "pigeonw", "freebatch", "proxya", "manual", "home"):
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


_TRENDS_CACHE_TTL_SECONDS = 60.0
_TRENDS_CACHE_MAX_ENTRIES = 64
_TRENDS_CACHE: Dict[Tuple[int, int, int], Tuple[float, Any, Dict[str, Any]]] = {}
_TRENDS_CACHE_LOCK = threading.Lock()
_POLICY_RANK = {"allow": 0, "auto": 1, "deny": 2}
_STATUS_RANK = {"healthy": 0, "degraded": 1, "half_open": 2, "unprobed": 3, "dead": 4, "disabled": 5}


def _parse_iso_utc(raw: Any) -> Optional[datetime]:
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return raw.astimezone(timezone.utc) if raw.tzinfo is not None else raw.replace(tzinfo=timezone.utc)
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.astimezone(timezone.utc) if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _format_iso_utc(raw: Any) -> Optional[str]:
    dt = _parse_iso_utc(raw)
    if dt is not None:
        return dt.isoformat().replace("+00:00", "Z")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return None


def _load_vendor_name_map(state: Any) -> Dict[str, str]:
    """Best-effort non-secret mapping from sticky sub node name to vendor display name."""
    reg = getattr(state, "subscription_registry", None)
    slots_file: Optional[Path] = None
    if reg is not None and hasattr(reg, "slots_file"):
        try:
            slots_file = Path(reg.slots_file)
        except Exception:
            slots_file = None
    if slots_file is None:
        env_slots = os.environ.get("IP_POOL_SUB_SLOTS_FILE", "").strip()
        if env_slots:
            slots_file = Path(env_slots)
        else:
            env_data = os.environ.get("IP_POOL_DATA_DIR", "").strip()
            if env_data:
                slots_file = Path(env_data) / "sub_slots.json"
            else:
                slots_file = Path("/opt/ip-pool/data/sub_slots.json")
    if not slots_file.is_file():
        return {}
    try:
        raw = json.loads(slots_file.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    slots = raw.get("slots") if isinstance(raw, dict) else None
    if not isinstance(slots, dict):
        return {}
    mapping: Dict[str, str] = {}
    for vendor, meta in slots.items():
        if not isinstance(meta, dict):
            continue
        try:
            port = int(meta["port"])
            seq = int(meta["seq"])
        except (KeyError, TypeError, ValueError):
            continue
        mapping[f"clash-{port}-sub-{seq:03d}"] = redact_secrets(str(vendor))
    return mapping


def _node_sort_key(item: Dict[str, Any], sort: str) -> Tuple[Any, ...]:
    if sort == "score":
        return (
            -float(item["quality_score"]),
            _STATUS_RANK.get(item["status"], 9),
            item["name"],
        )
    if sort == "latency":
        lat = item["latency_ms"]
        return (
            1 if lat is None else 0,
            float(lat) if lat is not None else 0.0,
            item["name"],
        )
    if sort == "bindings":
        return (
            -int(item["bindings_count"]),
            -float(item["quality_score"]),
            item["name"],
        )
    if sort == "failures":
        return (
            -int(item["consecutive_failures"]),
            _STATUS_RANK.get(item["status"], 9),
            item["name"],
        )
    if sort == "name":
        return (item["name"],)
    return (
        _POLICY_RANK.get(item["share_policy"], 9),
        _STATUS_RANK.get(item["status"], 9),
        -float(item["quality_score"]),
        item["name"],
    )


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
        share_limit: int = Query(default=30, ge=0, le=2000),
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
            lat_val = finite_latency_ms(n.latency_ms, non_negative=True)
            if lat_val is not None:
                region_lat_sum[reg] = region_lat_sum.get(reg, 0.0) + lat_val
                region_lat_cnt[reg] = region_lat_cnt.get(reg, 0) + 1

            eg = (n.egress_type or "unknown").strip() or "unknown"
            egress_types[eg] = egress_types.get(eg, 0) + 1
            tr = (n.tier or "standard").strip() or "standard"
            tiers[tr] = tiers.get(tr, 0) + 1

            tags = {str(t).strip().lower() for t in (n.tags or []) if t}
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
            lat_val = finite_latency_ms(n.latency_ms, non_negative=True)
            selected_nodes.append({
                "name": n.name,
                "region": canon,
                "status": n.status,
                "share_status": _safe_share_status(n.status),
                "quality_score": round(float(n.quality_score or 0.0), 1),
                "export_score": _selector_export_score(n),
                "latency_ms": round(lat_val, 1) if lat_val is not None else None,
                "egress_type": n.egress_type,
                "tier": n.tier,
                "source": _source_tag_for(n.tags),
                "share_policy": _share_policy_for(n.tags),
            })
        share_avg_lat, share_p50_lat, share_p90_lat = summarize_latencies(
            n.latency_ms for n in snap.nodes
        )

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

        bindings_by_service: Dict[str, int] = {}
        if hasattr(storage, "count_all_allocations_by_service"):
            try:
                raw_by_service = storage.count_all_allocations_by_service() or {}
                bindings_by_service = {str(k): int(v) for k, v in raw_by_service.items()}
            except Exception:
                bindings_by_service = {}

        tombstone_names: set = set()
        if hasattr(storage, "get_tombstones"):
            try:
                tombstone_names = set(storage.get_tombstones() or ())
            except Exception:
                tombstone_names = set()
        tombstones_recent: List[Dict[str, Any]] = []
        if hasattr(storage, "list_tombstones"):
            try:
                tombstones_recent = list(storage.list_tombstones(limit=30) or [])
            except Exception:
                tombstones_recent = []
        tombstones_total = max(len(tombstone_names), len(tombstones_recent))

        backbone_entries_summary: List[Dict[str, Any]] = []
        if hasattr(storage, "list_entries"):
            try:
                raw_entries = storage.list_entries(limit=100) or []
                now_utc = datetime.now(timezone.utc)
                cutoff_utc = now_utc - timedelta(seconds=publish_ttl_seconds())
                for entry in raw_entries:
                    checked_dt = _parse_iso_utc(getattr(entry, "health_checked_at", None))
                    checked_iso = checked_dt.isoformat().replace("+00:00", "Z") if checked_dt is not None else None
                    health_val = str(getattr(entry, "health", "unprobed") or "unprobed").strip().lower()
                    enabled_val = bool(getattr(entry, "enabled", False))
                    published = bool(
                        enabled_val
                        and health_val in ("healthy", "degraded")
                        and checked_dt is not None
                        and cutoff_utc < checked_dt <= now_utc
                    )
                    raw_ereg = str(getattr(entry, "region", "") or "").strip()
                    backbone_entries_summary.append({
                        "entry_id": str(getattr(entry, "entry_id", "")),
                        "region": canonical_region(raw_ereg) or raw_ereg or "global",
                        "protocol": str(getattr(entry, "protocol", "")),
                        "enabled": enabled_val,
                        "health": health_val,
                        "health_checked_at": checked_iso,
                        "published": published,
                    })
            except Exception:
                backbone_entries_summary = []

        backbone_top_latency: List[Dict[str, Any]] = []
        if hasattr(storage, "list_latency_matrix"):
            try:
                cells = list(storage.list_latency_matrix(limit=200) or [])
                cells.sort(
                    key=lambda c: (
                        float(getattr(c, "rtt_ms", 0.0)),
                        str(getattr(c, "entry_id", "")),
                        str(getattr(c, "exit_node", "")),
                    )
                )
                for cell in cells[:15]:
                    raw_loss = getattr(cell, "loss_rate", None)
                    if raw_loss is not None:
                        loss_rate = round(max(0.0, min(1.0, float(raw_loss))), 4)
                    else:
                        succ = getattr(cell, "success_rate", 1.0)
                        loss_rate = round(max(0.0, min(1.0, 1.0 - float(succ if succ is not None else 1.0))), 4)
                    backbone_top_latency.append({
                        "entry_id": str(getattr(cell, "entry_id", "")),
                        "exit_node": str(getattr(cell, "exit_node", "")),
                        "rtt_ms": round(float(getattr(cell, "rtt_ms", 0.0)), 1),
                        "loss_rate": loss_rate,
                        "measured_at": _format_iso_utc(getattr(cell, "measured_at", None)),
                    })
            except Exception:
                backbone_top_latency = []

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
                "limit": share_limit,
                "count": len(snap.nodes),
                "eligible": snap.eligible,
                "qualified": snap.qualified,
                "generation": snap.generation,
                "membership_hash": snap.membership_hash,
                "avg_latency_ms": share_avg_lat,
                "p50_latency_ms": share_p50_lat,
                "p90_latency_ms": share_p90_lat,
                "regions": dict(sorted(export_regions.items())),
                "sources": dict(sorted((snap.composition.get("sources") or {}).items())),
                "share_allow_nodes": sorted(share_allow_nodes),
                "share_deny_nodes": sorted(share_deny_nodes),
                "selected_nodes": selected_nodes,
            },
            "bindings": {
                "total": bindings_total,
                "by_region": dict(sorted(bindings_by_region.items())),
                "by_service": bindings_by_service,
            },
            "quarantines": {
                "active_nodes": len(quarantine_nodes),
                "by_service": dict(sorted(quarantine_by_service.items())),
            },
            "tombstones": {
                "total": tombstones_total,
                "recent": tombstones_recent,
            },
            "backbone": {
                "entries_total": int(backbone_metrics.get("entries_total", 0)),
                "entries_published": int(backbone_metrics.get("entries_published", 0)),
                "latency_pairs": int(backbone_metrics.get("latency_pairs", 0)),
                "reconcile": reconcile_summary,
                "entries": backbone_entries_summary,
                "top_latency": backbone_top_latency,
            },
            "health_events": _get_store(state).summary(
                include_events=include_events,
                limit=events_limit,
            ),
        }

    @router.get(
        "/v1/observability/nodes",
        dependencies=[Depends(require_agent)],
    )
    def list_observability_nodes(
        response: Response,
        q: str = Query(default=""),
        region: str = Query(default=""),
        status: str = Query(default=""),
        policy: str = Query(default=""),
        source: str = Query(default=""),
        preset: Literal["", "residential_standalone", "bound", "degraded", "disabled"] = Query(default=""),
        sort: Literal["policy", "score", "latency", "bindings", "failures", "name"] = Query(default="policy"),
        page: int = Query(default=1, ge=1),
        page_size: int = Query(default=25, ge=5, le=100),
    ):
        """Return server-filtered, sorted, paginated, strictly non-secret node telemetry."""
        response.headers["X-Contract-Version"] = CONTRACT_VERSION
        storage = state.storage
        nodes = storage.list_nodes()

        bindings_by_node: Dict[str, int] = {}
        if hasattr(storage, "count_all_allocations_by_node"):
            try:
                bindings_by_node = storage.count_all_allocations_by_node() or {}
            except Exception:
                bindings_by_node = {}

        quarantined_nodes: set[str] = set()
        if hasattr(storage, "get_active_quarantines"):
            try:
                quarantined_nodes = {
                    str(q_rec.node_name)
                    for q_rec in (storage.get_active_quarantines() or [])
                    if getattr(q_rec, "node_name", None)
                }
            except Exception:
                quarantined_nodes = set()

        vendor_map = _load_vendor_name_map(state)

        q_norm = (q or "").strip().lower()
        reg_norm = (region or "").strip().lower()
        reg_canon_filter = canonical_region(reg_norm) if reg_norm else ""
        st_norm = (status or "").strip().lower()
        pol_norm = (policy or "").strip().lower()
        src_norm = (source or "").strip().lower()
        preset_norm = (preset or "").strip().lower()

        all_regions: set[str] = set()
        all_sources: set[str] = set()
        matched: List[Dict[str, Any]] = []

        for n in nodes:
            tags = [str(t) for t in (n.tags or []) if t]
            raw_reg = str(n.region or "global").strip().lower() or "global"
            canon_reg = canonical_region(raw_reg) or "global"
            n_status = str(n.status or "unprobed").strip().lower() or "unprobed"
            n_policy = _share_policy_for(tags)
            n_source = _source_tag_for(tags)
            n_egress = str(n.egress_type or "").strip()
            n_tier = str(n.tier or "standard").strip() or "standard"

            all_regions.add(canon_reg)
            all_sources.add(n_source)

            if reg_norm and reg_norm not in (canon_reg, raw_reg) and reg_canon_filter != canon_reg:
                continue
            if st_norm and n_status != st_norm:
                continue
            if pol_norm and n_policy != pol_norm:
                continue
            if src_norm and n_source.lower() != src_norm:
                continue

            bindings_count = int(bindings_by_node.get(n.name, 0))
            if preset_norm == "residential_standalone":
                is_res_tag = any(t.lower() in ("residential", "home", "isp") for t in tags)
                is_standalone = not bool(re.fullmatch(r"s\d+", n_source))
                if not (
                    n_egress.lower() == "residential"
                    or n_tier.lower() == "premium"
                    or is_res_tag
                    or is_standalone
                ):
                    continue
            elif preset_norm == "bound":
                if bindings_count <= 0:
                    continue
            elif preset_norm == "degraded":
                if n_status not in ("degraded", "half_open", "dead"):
                    continue
            elif preset_norm == "disabled":
                if n_status != "disabled":
                    continue

            name_val = str(n.name or "")
            vendor_val = str(getattr(n, "vendor_name", None) or vendor_map.get(name_val) or "")
            exit_ip_val = str(n.exit_ip or "")
            fault_domain_val = str(getattr(n, "fault_domain", None) or "")

            if q_norm and not (
                q_norm in name_val.lower()
                or q_norm in vendor_val.lower()
                or q_norm in exit_ip_val.lower()
                or q_norm in canon_reg.lower()
                or q_norm in raw_reg
                or q_norm in n_source.lower()
                or q_norm in fault_domain_val.lower()
            ):
                continue

            raw_last_err = getattr(n, "last_probe_error", None)
            if raw_last_err is None:
                raw_last_err = getattr(n, "last_error", None)
            last_error_val = redact_secrets(str(raw_last_err).strip()) if (raw_last_err and str(raw_last_err).strip()) else None

            lat_val = finite_latency_ms(n.latency_ms, non_negative=True)
            matched.append({
                "name": name_val,
                "region": canon_reg,
                "status": n_status,
                "share_status": _safe_share_status(n_status),
                "egress_type": n_egress,
                "tier": n_tier,
                "quality_score": round(float(n.quality_score or 0.0), 1),
                "latency_ms": round(lat_val, 1) if lat_val is not None else None,
                "consecutive_failures": int(getattr(n, "consecutive_failures", 0) or 0),
                "share_policy": n_policy,
                "source": n_source,
                "exit_ip": exit_ip_val,
                "vendor_name": vendor_val,
                "tags": tags[:12],
                "bindings_count": bindings_count,
                "relay_mode": str(getattr(n, "relay_mode", None) or "relay_fallback"),
                "fault_domain": fault_domain_val,
                "circuit_state": str(getattr(n, "circuit_state", None) or n_status),
                "last_error": last_error_val,
                "last_probed_at": getattr(n, "last_probed_at", None),
                "is_quarantined": name_val in quarantined_nodes,
            })

        matched.sort(key=lambda item: _node_sort_key(item, sort))
        total = len(matched)
        total_pages = max(1, (total + page_size - 1) // page_size)
        safe_page = max(1, min(total_pages, page))
        start = (safe_page - 1) * page_size

        return {
            "ok": True,
            "total": total,
            "page": safe_page,
            "page_size": page_size,
            "total_pages": total_pages,
            "regions": sorted(all_regions),
            "sources": sorted(all_sources),
            "items": matched[start:start + page_size],
        }

    @router.get(
        "/v1/observability/trends",
        dependencies=[Depends(require_agent)],
    )
    def get_observability_trends(
        response: Response,
        hours: int = Query(default=24, ge=1, le=168),
        bucket_minutes: int = Query(default=60, ge=15, le=360),
    ):
        """Return cached (60s TTL) health, latency, and circuit-flap bucketed trends."""
        response.headers["X-Contract-Version"] = CONTRACT_VERSION
        storage = state.storage
        cache_key = (id(storage), int(hours), int(bucket_minutes))
        now_m = time.monotonic()

        with _TRENDS_CACHE_LOCK:
            cached = _TRENDS_CACHE.get(cache_key)
            if cached is not None:
                cached_ts, cached_ref, cached_payload = cached
                ref_ok = cached_ref is None or cached_ref() is storage
                if ref_ok and (now_m - cached_ts) < _TRENDS_CACHE_TTL_SECONDS:
                    return dict(cached_payload)

        if hasattr(storage, "get_telemetry_trends"):
            trends = storage.get_telemetry_trends(hours=hours, bucket_minutes=bucket_minutes)
        else:
            trends = {
                "labels": [],
                "probe_total": [],
                "probe_ok": [],
                "health_rate_pct": [],
                "avg_latency_ms": [],
                "p50_latency_ms": [],
                "p90_latency_ms": [],
                "circuit_transitions": [],
                "circuit_opens": [],
                "summary": {
                    "hours": hours,
                    "bucket_minutes": bucket_minutes,
                    "current_health_rate_pct": 0.0,
                    "delta_health_rate_pct": 0.0,
                    "current_avg_latency_ms": 0.0,
                    "current_p50_latency_ms": None,
                    "current_p90_latency_ms": None,
                    "total_probes": 0,
                    "total_circuit_transitions": 0,
                    "total_circuit_opens": 0,
                },
            }

        payload = {
            "ok": True,
            "contract_version": CONTRACT_VERSION,
            "generated_at": _utc_now_iso(),
            **trends,
        }
        try:
            storage_ref: Any = weakref.ref(storage)
        except TypeError:
            storage_ref = None

        with _TRENDS_CACHE_LOCK:
            if len(_TRENDS_CACHE) >= _TRENDS_CACHE_MAX_ENTRIES:
                expired = [
                    k for k, (ts, ref, _) in _TRENDS_CACHE.items()
                    if (now_m - ts) >= _TRENDS_CACHE_TTL_SECONDS or (ref is not None and ref() is None)
                ]
                for k in expired:
                    _TRENDS_CACHE.pop(k, None)
                if len(_TRENDS_CACHE) >= _TRENDS_CACHE_MAX_ENTRIES:
                    oldest_key = min(_TRENDS_CACHE.items(), key=lambda kv: kv[1][0])[0]
                    _TRENDS_CACHE.pop(oldest_key, None)
            _TRENDS_CACHE[cache_key] = (now_m, storage_ref, payload)

        return dict(payload)

    return router
