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
import math
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, FrozenSet, List, Optional, Sequence, Tuple

from core.export_selector import (
    Selection,
    SelectionConfig,
    export_share_include_residential,
    membership_hash,
    select_nodes,
    summarize_selection,
)
from core.models import ProxyNode
from core.storage_base import canonical_region

logger = logging.getLogger(__name__)

# The gateway accepts these pinned statuses (gateway/server.py _open_pinned_upstream);
# keeping a member that is still servable is preferable to yanking the entry and
# forcing the consumer to rewrite its config mid-generation.
_SERVABLE = frozenset({"healthy", "degraded", "half_open"})

_MAX_CACHED_KEYS = 16
# Fallback generation age: 2 sweeps. A sweep refreshes every 300 s; expiry only
# matters if the sweep loop stalls, and then the DB is still the best truth.
_FALLBACK_TTL_SECONDS = 600.0
_EMPTY_TTL_SECONDS = 30.0
SHARE_MAX_LIMIT = 2000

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
    last_used_mono: float = 0.0
    include_residential: Optional[bool] = None
    policy_sig: Optional[Tuple[Any, ...]] = None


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


def _cache_map(state: Any) -> Dict[Tuple[Any, ...], _Entry]:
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


def _key_tuple(
    limit: int, min_score: int, region: Optional[str], mode: Optional[str] = None
) -> Tuple[Any, ...]:
    norm_region = _normalize_region(region)
    if (mode or "").strip().lower() == "share":
        return (int(limit), int(min_score), norm_region, "share")
    return (int(limit), int(min_score), norm_region)


_SHARE_BASE_REGION_FLOORS: Tuple[Tuple[str, int], ...] = (
    ("hk", 10),
    ("jp", 10),
    ("sg", 10),
    ("us", 10),
    ("eu", 8),
    ("tw", 4),
    ("kr", 3),
)


def _scale_share_region_floors(limit: int, reserved: int = 0) -> Dict[str, int]:
    """Scale base share floors by limit/100 while capping total + reserved at int(limit * 0.75)."""
    lim = int(limit)
    if lim < 4:
        return {}
    max_total = int(lim * 0.75) - max(0, int(reserved))
    if max_total <= 0:
        return {}
    floors: Dict[str, int] = {}
    for reg, base in _SHARE_BASE_REGION_FLOORS:
        scaled = int((base * lim) / 100.0 + 0.5)
        if scaled > 0:
            floors[reg] = scaled
    if not floors:
        return {}
    while sum(floors.values()) > max_total:
        trimmed = False
        for reg, _ in reversed(_SHARE_BASE_REGION_FLOORS):
            if floors.get(reg, 0) > 0:
                floors[reg] -= 1
                if floors[reg] == 0:
                    del floors[reg]
                trimmed = True
                if sum(floors.values()) <= max_total:
                    break
        if not trimmed:
            break
    return floors


def _share_latency_policy(state: Any) -> Tuple[float, float]:
    """Return (max_latency_ms, residential_max_latency_ms) for share export."""
    raw_max = getattr(state, "_EXPORT_CLASH_SHARE_MAX_LATENCY_MS", None) if state is not None else None
    raw_res = getattr(state, "_EXPORT_CLASH_SHARE_RESIDENTIAL_MAX_LATENCY_MS", None) if state is not None else None
    max_lat = 2000.0 if (raw_max is None or raw_max == "") else max(0.0, float(raw_max))
    res_lat = 3500.0 if (raw_res is None or raw_res == "") else max(0.0, float(raw_res))
    return max_lat, res_lat


def _normalize_csv_tuple(raw: Any) -> Tuple[str, ...]:
    if not raw:
        return ()
    if isinstance(raw, str):
        items = raw.split(",")
    else:
        items = raw
    return tuple(sorted({str(x).strip().lower() for x in items if str(x).strip()}))


def _share_exclude_fault_domains(state: Any) -> Tuple[str, ...]:
    if state is None:
        return ()
    return _normalize_csv_tuple(getattr(state, "_EXPORT_CLASH_SHARE_EXCLUDE_FAULT_DOMAINS", ()))


def _share_target_health_classes(state: Any) -> Tuple[str, ...]:
    if state is None:
        return ()
    return _normalize_csv_tuple(getattr(state, "_EXPORT_CLASH_SHARE_TARGET_HEALTH_CLASSES", ()))


def _share_target_bad_nodes(state: Any, classes: Tuple[str, ...]) -> FrozenSet[str]:
    if not classes or state is None:
        return frozenset()
    gw = getattr(state, "embedded_gateway", None)
    th = getattr(gw, "target_health", None)
    if th is None:
        return frozenset()
    bad: set = set()
    for cls in classes:
        bad.update(th.cached_bad_nodes(cls))
    return frozenset(bad)


def _share_policy_sig(state: Any) -> Tuple[Any, ...]:
    excl_fds = _share_exclude_fault_domains(state)
    th_classes = _share_target_health_classes(state)
    bad_nodes = _share_target_bad_nodes(state, th_classes)
    bad_hash = membership_hash(sorted(bad_nodes)) if bad_nodes else ""
    return (
        export_share_include_residential(state),
        *_share_latency_policy(state),
        excl_fds,
        th_classes,
        bad_hash,
    )


def _config(state: Any, key: Tuple[Any, ...]) -> SelectionConfig:
    limit, min_score, region = key[0], key[1], key[2]
    is_share = len(key) > 3 and key[3] == "share"
    state_region_cap = int(getattr(state, "_EXPORT_CLASH_REGION_CAP", 0) or 0)
    if is_share:
        unbounded = int(limit) == 0
        eff_limit = SHARE_MAX_LIMIT if unbounded else int(limit)
        eff_region_cap = (
            0
            if (region or unbounded)
            else (state_region_cap if state_region_cap > 0 else max(6, math.ceil(eff_limit * 0.20)))
        )
        state_share_src_cap = int(getattr(state, "_EXPORT_CLASH_SHARE_SOURCE_CAP", 0) or 0)
        eff_fd_cap = (
            0
            if unbounded
            else (state_share_src_cap if state_share_src_cap > 0 else max(8, math.ceil(eff_limit * 0.22)))
        )
        eff_exclude_warp = bool(getattr(state, "_EXPORT_CLASH_SHARE_EXCLUDE_WARP", True))
        base_max_new = int(getattr(state, "_EXPORT_CLASH_MAX_NEW", 5))
        eff_max_new = -1 if unbounded else max(base_max_new, math.ceil(eff_limit * 0.15))
        include_res = export_share_include_residential(state)
        res_floor = 0
        if include_res and not region:
            if unbounded:
                res_floor = min(30, eff_limit)
            elif eff_limit >= 4:
                res_floor = min(
                    max(1, int((15 * eff_limit) / 100.0 + 0.5)),
                    max(1, int(eff_limit * 0.20)),
                )
                res_floor = min(res_floor, max(0, int(eff_limit * 0.75)))
        eff_region_floors = (
            {}
            if (region or unbounded)
            else _scale_share_region_floors(eff_limit, reserved=res_floor)
        )
        max_lat_ms, res_max_lat_ms = _share_latency_policy(state)
        excl_fds = _share_exclude_fault_domains(state)
        th_classes = _share_target_health_classes(state)
        bad_nodes = _share_target_bad_nodes(state, th_classes)
        return SelectionConfig(
            limit=eff_limit,
            min_score=min_score,
            region=region,
            exclude_cn=bool(getattr(state, "_EXPORT_CLASH_EXCLUDE_CN", True)),
            exclude_residential=not include_res,
            exclude_native=True,
            exclude_warp=eff_exclude_warp,
            fault_domain_cap=eff_fd_cap,
            region_cap=eff_region_cap,
            max_new=eff_max_new,
            use_source_diversity=True,
            region_floors=eff_region_floors,
            deprioritize_misc=True,
            prioritize_share_allow=True,
            residential_floor=res_floor,
            every_region_min=0 if region else 1,
            max_latency_ms=max_lat_ms,
            residential_max_latency_ms=res_max_lat_ms,
            require_exit_ip=True,
            max_consecutive_failures=0,
            exclude_fault_domains=excl_fds,
            exclude_node_names=bad_nodes,
        )
    eff_limit = SHARE_MAX_LIMIT if int(limit) == 0 else int(limit)
    eff_region_cap = 0 if region else state_region_cap
    return SelectionConfig(
        limit=eff_limit,
        min_score=min_score,
        region=region,
        exclude_cn=bool(getattr(state, "_EXPORT_CLASH_EXCLUDE_CN", True)),
        exclude_residential=True,
        exclude_native=bool(getattr(state, "_EXPORT_CLASH_EXCLUDE_NATIVE", False)),
        fault_domain_cap=int(getattr(state, "_EXPORT_CLASH_FD_CAP", 8)),
        region_cap=eff_region_cap,
        max_new=int(getattr(state, "_EXPORT_CLASH_MAX_NEW", 5)),
    )


def _normalize_region(region: Optional[str]) -> Optional[str]:
    cleaned = (region or "").strip()
    return canonical_region(cleaned) if cleaned else None


def _prev_names(state: Any, key: Tuple[Any, ...]) -> Tuple[str, ...]:
    """Previous membership for hysteresis, scoped strictly to the same key."""
    entry = _cache_map(state).get(key)
    return entry.selection.names if entry else ()


def _record_metrics(
    state: Any,
    selection: Selection,
    trigger: str,
    key: Tuple[Any, ...],
    *,
    had_previous: bool = False,
) -> None:
    """Emit generation counters/gauges. Best-effort: metrics must never break export."""
    storage = getattr(state, "storage", None)
    if storage is None:
        return
    try:
        items = [
            ("ip_pool_export_generation_total", {"trigger": trigger}, 1.0),
            ("ip_pool_export_newcomers_total", {}, float(selection.newcomers)),
        ]
        storage.incr_metrics(items)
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


def _prune_cache(cache: Dict[Tuple[Any, ...], _Entry]) -> None:
    """Evict least-recently-used non-default keys while keeping DEFAULT_KEY pinned."""
    if len(cache) <= _MAX_CACHED_KEYS:
        return
    victims = sorted(
        ((k, e.last_used_mono or e.created_mono) for k, e in cache.items() if k != DEFAULT_KEY),
        key=lambda kv: kv[1],
    )
    excess = len(cache) - _MAX_CACHED_KEYS
    for key, _ in victims[:excess]:
        cache.pop(key, None)


def _rebuild(
    state: Any,
    key: Tuple[Any, ...],
    cache: Dict[Tuple[Any, ...], _Entry],
    trigger: str,
    *,
    healthy_nodes: Optional[Sequence[ProxyNode]] = None,
    touch_last_used: bool = True,
) -> _Entry:
    """Build one generation. Caller must hold the lock."""
    nodes = healthy_nodes if healthy_nodes is not None else state.storage.list_nodes(status="healthy")
    prev_entry = cache.get(key)
    had_previous = prev_entry is not None
    prev = prev_entry.selection.names if had_previous else ()
    selection = select_nodes(nodes, _config(state, key), prev)
    generation = int(getattr(state, "_clash_export_generation", 0)) + 1
    state._clash_export_generation = generation
    now_mono = time.monotonic()
    last_used_mono = (
        now_mono
        if (touch_last_used or prev_entry is None)
        else (prev_entry.last_used_mono or prev_entry.created_mono)
    )
    is_share = len(key) > 3 and key[3] == "share"
    policy_sig = _share_policy_sig(state) if is_share else None
    entry = _Entry(
        selection=selection,
        generation=generation,
        created_at=time.time(),
        created_mono=now_mono,
        last_used_mono=last_used_mono,
        include_residential=policy_sig[0] if policy_sig is not None else None,
        policy_sig=policy_sig,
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
    _record_metrics(state, selection, trigger, key, had_previous=had_previous)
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


def _snapshot_from_entry(
    entry: _Entry,
    live: List[ProxyNode],
    *,
    served_from_cache: bool,
) -> ExportSnapshot:
    selection = entry.selection
    if len(live) != len(selection.nodes):
        comp, fd_max, mhash = summarize_selection(live)
    else:
        comp = dict(selection.composition)
        fd_max = selection.fd_max
        mhash = selection.membership_hash
    return ExportSnapshot(
        nodes=live,
        eligible=selection.eligible,
        qualified=selection.qualified,
        truncated=selection.truncated,
        newcomers=selection.newcomers,
        fd_max=fd_max,
        membership_hash=mhash,
        composition=comp,
        generation=entry.generation,
        created_at=entry.created_at,
        served_from_cache=served_from_cache,
    )


def get_export(
    state: Any,
    limit: int,
    min_score: int,
    region: Optional[str],
    mode: Optional[str] = None,
) -> ExportSnapshot:
    """Serve the current generation, rebuilding on miss/expiry/all-members-gone."""
    key = _key_tuple(limit, min_score, region, mode=mode)
    is_share = len(key) > 3 and key[3] == "share"
    current_policy_sig = _share_policy_sig(state) if is_share else None
    ttl = _ttl(state)
    with _lock(state):
        cache = _cache_map(state)
        entry = cache.get(key)
        now_mono = time.monotonic()
        trigger = "cache"
        if entry is None:
            trigger = "cold"
        elif is_share and entry.policy_sig != current_policy_sig:
            trigger = "policy"
        else:
            effective_ttl = min(ttl, _EMPTY_TTL_SECONDS) if not entry.selection.nodes else ttl
            if now_mono - entry.created_mono > effective_ttl:
                trigger = "lazy"
        if trigger != "cache":
            entry = _rebuild(state, key, cache, trigger)
        else:
            entry.last_used_mono = now_mono
        live = _servable_nodes(state, entry.selection.nodes)
        if entry.selection.nodes and not live:
            # Whole generation became unservable (e.g. one host taking 10 members
            # down): a stale empty export is worse than an early rebuild.
            entry = _rebuild(state, key, cache, "empty")
            live = entry.selection.nodes
            trigger = "empty"

    return _snapshot_from_entry(entry, live, served_from_cache=(trigger == "cache"))


def refresh_generation(state: Any, reason: str = "sweep") -> Optional[ExportSnapshot]:
    """Rebuild the default generation and all active cached keys once per sweep."""
    try:
        return _refresh_default(state, reason)
    except Exception:
        logger.warning("export generation refresh failed (%s)", reason, exc_info=True)
        return None


def _refresh_default(state: Any, reason: str) -> ExportSnapshot:
    with _lock(state):
        cache = _cache_map(state)
        healthy_nodes = state.storage.list_nodes(status="healthy")
        ttl = _ttl(state)
        now_mono = time.monotonic()
        other_keys = [k for k in list(cache.keys()) if k != DEFAULT_KEY]
        default_entry = _rebuild(
            state, DEFAULT_KEY, cache, reason, healthy_nodes=healthy_nodes
        )
        for key in other_keys:
            entry = cache.get(key)
            if entry is None:
                continue
            last_used = entry.last_used_mono or entry.created_mono
            if now_mono - last_used > ttl:
                cache.pop(key, None)
                continue
            _rebuild(
                state,
                key,
                cache,
                reason,
                healthy_nodes=healthy_nodes,
                touch_last_used=False,
            )
        live = _servable_nodes(state, default_entry.selection.nodes)
    return _snapshot_from_entry(default_entry, live, served_from_cache=False)


async def refresh_generation_async(state: Any, reason: str = "sweep") -> None:
    """Sweep-end hook: await without blocking the loop, never let a failure abort
    the probe loop's bookkeeping."""
    await asyncio.to_thread(refresh_generation, state, reason)


def invalidate(state: Any) -> int:
    """Clear all cached export generations so policy changes take effect immediately."""
    with _lock(state):
        cache = _cache_map(state)
        cleared = len(cache)
        cache.clear()
    return cleared


def generated_at(entry_created_at: float) -> str:
    return datetime.fromtimestamp(entry_created_at).isoformat(timespec="seconds")
