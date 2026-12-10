"""
api/clash_export_cache.py - One cached generation per export parameter set (2026-12-10, §108).

Problem this solves: the probe sweep writes each node's row as soon as its probe
finishes (`update_probe_result` per node, ~110-160 s total). A request that reads
`list_nodes(status="healthy")` mid-sweep therefore sees half-refreshed latencies
and the ranking flips *within* one sweep. Combined with the old name-based
tie-break, the consumer re-imported and rewrote its Clash config on 77% of polls
(1391/1798 rounds) even when nothing was actually wrong.

This module freezes the membership once per sweep (and lazily on a cold start or
after TTL) and serves that membership until the next sweep. Members that stop
being servable are dropped from the response without re-sorting or back-filling;
the next generation decides replacements, so a single dead node cannot cascade
into an alphabetically-selected refill.

Policy lives in `core/export_selector.py`; this layer is only state + metrics.
"""

import asyncio
import logging
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core.export_selector import Selection, SelectionConfig, select_nodes
from core.models import ProxyNode

logger = logging.getLogger(__name__)

# The gateway accepts these pinned statuses (gateway/server.py _open_pinned_upstream);
# keeping a member that is still servable is preferable to yanking the entry and
# forcing the consumer to rewrite its config mid-generation.
_SERVABLE = frozenset({"healthy", "degraded", "half_open"})

_MAX_CACHED_KEYS = 16
# Fallback generation age: 2 sweeps. A sweep refreshes every 300 s; expiry only
# matters if the sweep loop stalls, and then the DB is still the best truth.
_FALLBACK_TTL_SECONDS = 600.0

# Default generation key. Derived from the policy dataclass on purpose: this used
# to be a hardcoded `(30, 70, None)` while the route default moved to 65 (§114),
# which silently split the cache into two keys — the sweep built (30, 70, None)
# and every request built (30, 65, None), so the served generation had no
# previous membership (hysteresis off, newcomers always 0) and the sweep-end
# refresh was thrown away.
DEFAULT_KEY: Tuple[int, int, Optional[str]] = (
    int(SelectionConfig.limit), int(SelectionConfig.min_score), None,
)


@dataclass
class _Entry:
    selection: Selection
    generation: int
    created_at: float          # wall clock, for the payload
    created_mono: float        # monotonic, for TTL


@dataclass
class ExportSnapshot:
    """What /v1/export/clash returns: cached generation + live-member filter."""

    nodes: List[ProxyNode]
    eligible: int
    qualified: int
    truncated: bool
    newcomers: int
    fd_max: int
    membership_hash: str
    composition: Dict[str, Any] = field(default_factory=dict)
    generation: int = 0
    created_at: float = 0.0
    served_from_cache: bool = True


def _cache_map(state: Any) -> Dict[Tuple[int, int, Optional[str]], _Entry]:
    cache = getattr(state, "_clash_export_cache", None)
    if not isinstance(cache, dict):
        cache = {}
        setattr(state, "_clash_export_cache", cache)
    return cache


def _lock(state: Any) -> threading.Lock:
    lock = getattr(state, "_clash_export_lock", None)
    if lock is None:
        lock = threading.Lock()
        setattr(state, "_clash_export_lock", lock)
    return lock


def _ttl(state: Any) -> float:
    interval = float(getattr(state, "PROBE_INTERVAL_SECONDS", 300) or 300)
    return max(_FALLBACK_TTL_SECONDS, interval * 2)


def _config(state: Any, key: Tuple[int, int, Optional[str]]) -> SelectionConfig:
    limit, min_score, region = key
    return SelectionConfig(
        limit=limit,
        min_score=min_score,
        region=region,
        exclude_cn=bool(getattr(state, "_EXPORT_CLASH_EXCLUDE_CN", True)),
        fault_domain_cap=int(getattr(state, "_EXPORT_CLASH_FD_CAP", 8)),
        max_new=int(getattr(state, "_EXPORT_CLASH_MAX_NEW", 5)),
    )


def _prev_names(state: Any, key: Tuple[int, int, Optional[str]]) -> Tuple[str, ...]:
    """Previous membership for hysteresis: same key first, then the default key.

    A one-off filtered request (e.g. `region=tokyo`) should not restart the
    membership from scratch; borrowing the default generation keeps the
    incumbent budget meaningful.
    """
    cache = _cache_map(state)
    entry = cache.get(key) or cache.get(DEFAULT_KEY)
    return entry.selection.names if entry else ()


def _record_metrics(
    state: Any,
    selection: Selection,
    trigger: str,
    key: Tuple[int, int, Optional[str]],
) -> None:
    """Emit generation counters/gauges. Best-effort: metrics must never break export."""
    storage = getattr(state, "storage", None)
    if storage is None:
        return
    try:
        storage.incr_metrics([
            ("ip_pool_export_generation_total", {"trigger": trigger}, 1.0),
            ("ip_pool_export_newcomers_total", {}, float(selection.newcomers)),
        ])
        # The unlabelled gauges describe the *default* export — the generation the
        # probe sweep refreshes. A caller-driven filtered generation (region= /
        # min_score= / limit=) would overwrite them with a much smaller set and
        # leave the value unreadable, so only the default key may write them
        # (§114 review P2-2). Filtered rebuilds still bump the counters above.
        if key != DEFAULT_KEY:
            return
        gauges = {
            "ip_pool_export_members": len(selection.nodes),
            "ip_pool_export_eligible": selection.eligible,
            "ip_pool_export_fault_domain_max": selection.fd_max,
            "ip_pool_export_ipv4_capable": int(selection.composition.get("ipv4_capable", 0)),
        }
        for name, value in gauges.items():
            storage.set_metric(name, {}, float(value))
    except Exception:
        logger.warning("export metrics write failed", exc_info=True)


def _prune_cache(cache: Dict[Tuple[int, int, Optional[str]], _Entry]) -> None:
    """Keep the cache bounded: region/limit/min_score are caller-controlled."""
    if len(cache) <= _MAX_CACHED_KEYS:
        return
    for key, _entry in sorted(cache.items(), key=lambda kv: kv[1].created_mono)[:-_MAX_CACHED_KEYS]:
        cache.pop(key, None)


def _rebuild(
    state: Any,
    key: Tuple[int, int, Optional[str]],
    cache: Dict[Tuple[int, int, Optional[str]], _Entry],
    trigger: str,
) -> _Entry:
    """Build one generation. Caller must hold the lock."""
    storage = state.storage
    nodes = storage.list_nodes(status="healthy")
    selection = select_nodes(nodes, _config(state, key), _prev_names(state, key))
    generation = int(getattr(state, "_clash_export_generation", 0)) + 1
    state._clash_export_generation = generation
    entry = _Entry(
        selection=selection,
        generation=generation,
        created_at=time.time(),
        created_mono=time.monotonic(),
    )
    cache[key] = entry
    _prune_cache(cache)
    logger.info(
        "export generation %d (%s, limit=%s min_score=%s region=%s): "
        "members=%d eligible=%d qualified=%d newcomers=%d fd_max=%d ipv4=%d hash=%s",
        generation, trigger, key[0], key[1], key[2] or "-",
        len(selection.nodes), selection.eligible, selection.qualified,
        selection.newcomers, selection.fd_max,
        selection.composition.get("ipv4_capable", 0), selection.membership_hash,
    )
    _record_metrics(state, selection, trigger, key)
    return entry


def _servable_nodes(state: Any, members: Sequence[ProxyNode]) -> List[ProxyNode]:
    """Drop members that are no longer servable, preserving generation order.

    Only the status is re-read: the returned nodes stay the generation snapshot,
    so `score`/`latency`/`exit_ip` in the payload still match the order the
    generation was ranked by (a mid-generation probe write must not produce a
    last-placed row with the highest live score).
    """
    if not members:
        return []
    storage = state.storage
    names = [n.name for n in members]
    lookup = getattr(storage, "list_nodes_by_names", None)
    if lookup is not None:
        current = {n.name: n for n in lookup(names)}
    else:  # pragma: no cover - defensive for alternate storage implementations
        current = {n.name: n for n in storage.list_nodes()}
    return [
        n for n in members
        if n.name in current and current[n.name].status in _SERVABLE
    ]


def reset(state: Any) -> None:
    """Drop every cached generation (tests, and policy-change escape hatch).

    Production does not need this: the sweep refreshes the default generation
    every probe interval, and a config/env change requires a process restart.
    """
    with _lock(state):
        setattr(state, "_clash_export_cache", {})
        setattr(state, "_clash_export_generation", 0)


def get_export(
    state: Any,
    limit: int,
    min_score: int,
    region: Optional[str],
) -> ExportSnapshot:
    """Serve the current generation, rebuilding on miss/expiry/all-members-gone."""
    key: Tuple[int, int, Optional[str]] = (int(limit), int(min_score), region)
    ttl = _ttl(state)
    with _lock(state):
        cache = _cache_map(state)
        entry = cache.get(key)
        trigger = "cache"
        if entry is None:
            trigger = "cold"
        elif time.monotonic() - entry.created_mono > ttl:
            trigger = "lazy"
        if trigger != "cache":
            entry = _rebuild(state, key, cache, trigger)
        live = _servable_nodes(state, entry.selection.nodes)
        if entry.selection.nodes and not live:
            # Whole generation became unservable (e.g. one host taking 10 members
            # down): a stale empty export is worse than an early rebuild.
            entry = _rebuild(state, key, cache, "empty")
            live = entry.selection.nodes
            trigger = "empty"

    selection = entry.selection
    return ExportSnapshot(
        nodes=live,
        eligible=selection.eligible,
        qualified=selection.qualified,
        truncated=selection.truncated,
        newcomers=selection.newcomers,
        fd_max=selection.fd_max,
        membership_hash=selection.membership_hash,
        composition=dict(selection.composition),
        generation=entry.generation,
        created_at=entry.created_at,
        served_from_cache=trigger == "cache",
    )


def refresh_generation(state: Any, reason: str = "sweep") -> Optional[ExportSnapshot]:
    """Rebuild the default generation. Called once at the end of a probe sweep.

    Runs in a worker thread (the sweep calls it through `asyncio.to_thread`) so
    the full-table read does not block the event loop.
    """
    try:
        return _refresh_default(state, reason)
    except Exception:
        logger.warning("export generation refresh failed (%s)", reason, exc_info=True)
        return None


def _refresh_default(state: Any, reason: str) -> ExportSnapshot:
    key = DEFAULT_KEY
    with _lock(state):
        entry = _rebuild(state, key, _cache_map(state), reason)
        live = _servable_nodes(state, entry.selection.nodes)
    selection = entry.selection
    return ExportSnapshot(
        nodes=live,
        eligible=selection.eligible,
        qualified=selection.qualified,
        truncated=selection.truncated,
        newcomers=selection.newcomers,
        fd_max=selection.fd_max,
        membership_hash=selection.membership_hash,
        composition=dict(selection.composition),
        generation=entry.generation,
        created_at=entry.created_at,
        served_from_cache=False,
    )


async def refresh_generation_async(state: Any, reason: str = "sweep") -> None:
    """Sweep-end hook: await without blocking the loop, never let a failure abort
    the probe loop's bookkeeping."""
    await asyncio.to_thread(refresh_generation, state, reason)


def generated_at(entry_created_at: float) -> str:
    return datetime.fromtimestamp(entry_created_at).isoformat(timespec="seconds")
