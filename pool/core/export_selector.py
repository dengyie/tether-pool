"""
core/export_selector.py - Composition policy for /v1/export/clash (2026-12-10, §108).

Pure functions, no I/O: callers hand in the healthy-node list plus the previous
generation's member names, and get back a deterministic selection. Keeping the
policy here (instead of inline in the route) makes it testable without a DB and
keeps the route about transport concerns (relay rewrite, payload shape).

Why a policy at all: the old route ranked by `(export_score desc, name asc)`.
Name is the tie-breaker, and in practice ~half the pool sits in the same 83
band, so a handful of latency probes flipping between sweeps reorders the list
alphabetically every poll. Measured on the live consumer: 1391 of 1798 import
rounds changed membership (77%), ~7.1 entries added per round, no metric at all.

Contract (in order):
  1. quality     export_score desc -> latency asc -> name asc (provenance-free,
                 same score the payload reports)
  2. identity    dedupe by (host, port), then by non-empty exit_ip: two rows
                 behind one egress are one usable exit, exporting both burns a
                 slot and doubles the blast radius
  3. geography   exclude CN regions (core.region_guard): GFW interference and
                 risk-control exposure, not a quality problem
  4. diversity   cap members per fault domain (default 8) so one box dying
                 cannot take out a third of the subscription
  5. hysteresis  at most `max_new` newcomers displace incumbents per generation
                 (a cap on displacement, not a quota), and only when their score
                 is *strictly* better than the member they push out. Incumbents
                 keep their slot while still eligible, so a stable pool exports a
                 stable list. Bounded displacement instead of sticky-forever.

Why "strictly better score" and not "better rank": production holds ~190
eligible nodes of which ~187 sit in the same 83 band, and the live slot-30/31
boundary was 445.1 ms vs 446.0 ms (a wall of nodes 0.5-3 ms apart). Ranking
uses latency as its secondary key, so sub-millisecond probe jitter reshuffles
that boundary every sweep and a rank-based swap rule rotates exactly `max_new`
members forever without any real quality change. Gating displacement on the
score band makes the wall inert: only a genuine tier jump (e.g. 83 -> 92) buys
a slot.
"""

import hashlib
import math
import os
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Dict, FrozenSet, Iterable, List, Optional, Sequence, Set, Tuple

from core.models import ProxyNode
from core.quality import IPQualityEvaluator
from core.region_guard import is_cn_region
from core.storage_base import canonical_region, regions_match

_SERVABLE_STATUSES = frozenset({"healthy"})

SHARE_ALLOW_TAG = "share_allow"
SHARE_DENY_TAG = "share_deny"
PRIVATE_EXCLUDED_TAGS = frozenset({"private", "owner_only", "self_hosted"})
RESIDENTIAL_TAGS = frozenset({"residential", "static-isp"})
DEFAULT_EXCLUDED_TAGS = frozenset({"residential", "private", "owner_only", SHARE_DENY_TAG})


def _normalized_tags(node: ProxyNode) -> Set[str]:
    return {s for s in (str(t).strip().lower() for t in (node.tags or []) if t) if s}


def is_residential_node(node: ProxyNode) -> bool:
    """Return True if a node is tagged or typed as residential / static-ISP."""
    if _normalized_tags(node) & RESIDENTIAL_TAGS:
        return True
    return str(getattr(node, "egress_type", "") or "").strip().lower() == "residential"


def export_share_include_residential(state: Any = None) -> bool:
    """Return True when share export & scoped gateway include overseas residential nodes."""
    if state is not None:
        raw = getattr(state, "_EXPORT_CLASH_SHARE_INCLUDE_RESIDENTIAL", None)
        if raw is not None:
            if isinstance(raw, bool):
                return raw
            if isinstance(raw, str):
                return raw.strip().lower() in ("1", "true", "yes", "on")
            return bool(raw)
    return os.environ.get("IP_POOL_EXPORT_SHARE_INCLUDE_RESIDENTIAL", "0").strip().lower() in (
        "1", "true", "yes", "on"
    )


def is_node_export_shareable(
    node: ProxyNode,
    *,
    exclude_cn: bool = True,
    exclude_residential: bool = True,
    exclude_native: bool = True,
    exclude_warp: bool = False,
) -> bool:
    """Return True if a node passes the Clash export shareability guard."""
    if exclude_cn and is_cn_region(node.region):
        return False
    tags = _normalized_tags(node)
    if SHARE_DENY_TAG in tags:
        return False
    if (tags & PRIVATE_EXCLUDED_TAGS) and SHARE_ALLOW_TAG not in tags:
        return False
    if exclude_residential and is_residential_node(node) and SHARE_ALLOW_TAG not in tags:
        return False
    if exclude_native and node.egress_type in ("native_ipv4", "native_ipv6") and SHARE_ALLOW_TAG not in tags:
        return False
    if exclude_warp and node.egress_type == "warp_ipv6" and SHARE_ALLOW_TAG not in tags:
        return False
    return True


_NAMED_SUB_SOURCES = ("skyward", "teleapisub", "pigeonw", "freebatch", "proxya")
_SUB_SLOT_TAG_RE = re.compile(r"s\d+")
EU_REGION_CODES = frozenset({
    "de", "nl", "gb", "fr", "pl", "it", "es", "se", "ch", "fi", "no", "dk",
    "ie", "at", "be", "pt", "cz", "ro", "hu", "gr", "bg", "lt", "lv", "ee",
    "sk", "si", "hr", "lu", "md", "ua", "is", "al", "rs", "ba", "me", "mk",
})
_MISC_REGIONS = frozenset({"", "misc", "unknown"})


def is_misc_region(region: Optional[str]) -> bool:
    """Return True if a node's canonical region is missing/unclassified."""
    return canonical_region(region) in _MISC_REGIONS


def floor_bucket_of(region: Optional[str], floor_keys: Iterable[str]) -> Optional[str]:
    """Map a node's region to a configured floor bucket key, if any."""
    keys: Set[str] = set(floor_keys)
    if not keys:
        return None
    canon = canonical_region(region)
    if not canon:
        return None
    if canon in keys:
        return canon
    if "us" in keys and (canon == "us" or canon.startswith("us-")):
        return "us"
    if "eu" in keys and (canon == "eu" or canon.startswith("eu-") or canon in EU_REGION_CODES):
        return "eu"
    return None


def _normalize_region_floors(raw_floors: Optional[Dict[str, int]]) -> Dict[str, int]:
    if not raw_floors:
        return {}
    floors: Dict[str, int] = {}
    for raw_key, raw_val in raw_floors.items():
        key = canonical_region(str(raw_key))
        if not key:
            continue
        val = int(raw_val)
        if val > 0:
            floors[key] = floors.get(key, 0) + val
    return floors


def source_bucket_of(node: ProxyNode) -> str:
    """Return upstream source bucket key for per-source diversity capping."""
    tags = [str(t).strip().lower() for t in (node.tags or []) if t]
    for tag in tags:
        if _SUB_SLOT_TAG_RE.fullmatch(tag):
            return f"sub:{tag}"
    for tag in tags:
        if tag in _NAMED_SUB_SOURCES:
            return f"sub:{tag}"
    for tag in tags:
        if tag.startswith(("sub:", "source:")):
            return tag
    return f"fd:{fault_domain_of(node)}"


def diversity_key_of(node: ProxyNode, *, use_source_diversity: bool = False) -> str:
    """Return the grouping key enforced by `fault_domain_cap`."""
    return source_bucket_of(node) if use_source_diversity else fault_domain_of(node)


@dataclass(frozen=True)
class SelectionConfig:
    """Policy knobs. Defaults are the production values from §108/§114."""

    limit: int = 30
    # §114 (2026-12-10, 用户口径): 70 -> 65。export_score 的延迟档位是
    # <=700ms=83 / 700ms~5s=67, 70 卡在两档之间, 海外节点 (RTT 必 >700ms) 一律
    # 不可导出, region 过滤恒空。65 仅放开 67 档, 83 档成员与排序不变。
    min_score: int = 65
    region: Optional[str] = None
    exclude_cn: bool = True
    exclude_residential: bool = True
    exclude_native: bool = False
    fault_domain_cap: int = 8
    region_cap: int = 0
    max_new: int = 5
    upgrade_margin: int = 0
    dedupe_endpoints: bool = True
    dedupe_exit_ip: bool = True
    exclude_warp: bool = False
    use_source_diversity: bool = False
    region_floors: Dict[str, int] = field(default_factory=dict)
    deprioritize_misc: bool = False
    prioritize_share_allow: bool = False
    residential_floor: int = 0
    every_region_min: int = 0
    max_latency_ms: float = 0.0
    residential_max_latency_ms: float = 0.0
    fallback_max_latency_ms: float = 5000.0
    require_exit_ip: bool = False
    max_consecutive_failures: int = -1
    exclude_fault_domains: Tuple[str, ...] = ()
    exclude_node_names: FrozenSet[str] = frozenset()


@dataclass
class Selection:
    """Result of one selection pass (also the cached generation payload)."""

    nodes: List[ProxyNode]
    eligible: int
    qualified: int
    truncated: bool
    newcomers: int
    fd_max: int
    membership_hash: str
    composition: Dict[str, Any] = field(default_factory=dict)

    @property
    def names(self) -> Tuple[str, ...]:
        return tuple(n.name for n in self.nodes)


def effective_latency(node: ProxyNode) -> Optional[float]:
    """Latency the export should rank on: the prober's EWMA when there is one.

    §110 (2026-12-10): a single probe sample swings by hundreds of ms on this
    pool's tail, and `export_score` quantises latency into buckets: the <=700 ms
    bucket scores 83 and the 700 ms~5 s bucket scores 67. At §110 time `min_score`
    was 70, i.e. exactly between those two buckets, so a node could win or lose
    eligibility on one lucky/slow probe. Measured on production: 6 of 30 exported
    members were there only because one probe came back fast (e.g. last 362 ms,
    median 1198 ms), and 55 of 1387 healthy nodes flipped eligibility purely by
    estimator choice. They enter on a lucky sample and leave on the next slow
    one — both a quality defect and the remaining churn engine after §109.

    §114 lowered `min_score` to 65, so both buckets are now admissible and the
    smoothing no longer flips a node in/out of the export at the threshold. It
    still matters: it decides the *rank* inside the payload (score band, then
    latency) and keeps the reported score honest — a node that is normally over
    a second must not be ranked as a sub-400 ms one.

    Falls back to the last sample when the node has no EWMA yet (rows written
    before this column existed, or a node whose first probe has not been
    recorded), so behaviour is unchanged until the prober catches up.
    """
    ewma = node.latency_ewma
    if ewma is not None and ewma > 0:
        return ewma
    return node.latency_ms


def export_score(node: ProxyNode) -> int:
    """Consumer-facing score: latency + stability + exit_ip - fraud, no provenance."""
    return IPQualityEvaluator.export_score(
        latency_ms=effective_latency(node),
        status=node.status,
        consecutive_failures=node.consecutive_failures,
        exit_ip=node.exit_ip,
    )


def quality_key(node: ProxyNode) -> Tuple[int, float, str]:
    """Ranking key: -score, then latency (None sorts last), then name.

    Deterministic for a fixed node set: no dependency on dict order, insertion
    order or wall clock.
    """
    latency = effective_latency(node)
    return (-export_score(node), float("inf") if latency is None else float(latency), node.name)


def _selection_rank_key(
    node: ProxyNode,
    *,
    deprioritize_misc: bool = False,
) -> Tuple[int, int, float, str]:
    misc_rank = 1 if (deprioritize_misc and is_misc_region(node.region)) else 0
    return (misc_rank, *quality_key(node))


def _beats_for_displacement(
    challenger: ProxyNode,
    incumbent: ProxyNode,
    *,
    deprioritize_misc: bool = False,
) -> bool:
    if deprioritize_misc:
        c_misc = is_misc_region(challenger.region)
        i_misc = is_misc_region(incumbent.region)
        if c_misc and not i_misc:
            return False
        if not c_misc and i_misc:
            return True
    return export_score(challenger) > export_score(incumbent)


def fault_domain_of(node: ProxyNode) -> str:
    return node.effective_fault_domain or "unknown"


def is_ipv4_capable(node: ProxyNode) -> bool:
    """Can this exit serve a request that needs an IPv4 egress address?

    2026-12-10 生产口径: egress_type alone is misleading. Clash subscription
    nodes register as `clash_proxy` yet 1109 of 1109+43 healthy ones have an
    IPv4 `exit_ip`; counting only `native_ipv4` reported 1/30 members as
    IPv4-capable when the generation actually carried ~16. The verified exit
    family is what risk-controlled downstreams depend on.
    """
    exit_ip = (node.exit_ip or "").strip()
    if exit_ip:
        return "." in exit_ip          # dotted-quad; v6 literals contain ':'
    return node.egress_type == "native_ipv4"


def membership_hash(names: Iterable[str]) -> str:
    joined = "\n".join(names)
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()[:16] if joined else ""


def summarize_selection(chosen: Sequence[ProxyNode]) -> Tuple[Dict[str, Any], int, str]:
    """Compute (composition, fd_max, membership_hash) for any ordered node list."""
    names = [n.name for n in chosen]
    regions: Counter = Counter(n.region for n in chosen)
    egress_types: Counter = Counter(n.egress_type for n in chosen)
    fault_domains: Counter = Counter(fault_domain_of(n) for n in chosen)
    sources: Counter = Counter(source_bucket_of(n) for n in chosen)
    fd_max = max(fault_domains.values()) if fault_domains else 0
    composition: Dict[str, Any] = {
        "regions": dict(regions),
        "egress_types": dict(egress_types),
        "fault_domains": dict(fault_domains),
        "sources": dict(sources),
        "ipv4_capable": sum(1 for n in chosen if is_ipv4_capable(n)),
        "residential_count": sum(1 for n in chosen if is_residential_node(n)),
    }
    return composition, fd_max, membership_hash(names)


def _eligible(node: ProxyNode, cfg: SelectionConfig) -> bool:
    if node.status not in _SERVABLE_STATUSES:
        return False
    if cfg.region and not regions_match(cfg.region, node.region):
        return False
    if bool(getattr(cfg, "require_exit_ip", False)) and not (node.exit_ip or "").strip():
        return False
    max_failures = int(getattr(cfg, "max_consecutive_failures", -1))
    if max_failures >= 0 and int(node.consecutive_failures or 0) > max_failures:
        return False
    if not is_node_export_shareable(
        node,
        exclude_cn=cfg.exclude_cn,
        exclude_residential=bool(getattr(cfg, "exclude_residential", True)),
        exclude_native=bool(getattr(cfg, "exclude_native", False)),
        exclude_warp=bool(getattr(cfg, "exclude_warp", False)),
    ):
        return False
    excl_fds = getattr(cfg, "exclude_fault_domains", ()) or ()
    if excl_fds and SHARE_ALLOW_TAG not in _normalized_tags(node):
        excl_fd_set = {str(x).strip().lower() for x in excl_fds if str(x).strip()}
        if fault_domain_of(node).strip().lower() in excl_fd_set:
            return False
    excl_names = getattr(cfg, "exclude_node_names", frozenset()) or frozenset()
    if excl_names and node.name in excl_names:
        return False
    return export_score(node) >= cfg.min_score


def _passes_strict_latency(node: ProxyNode, cfg: SelectionConfig) -> bool:
    """Check strict latency ceiling for share mode; share_allow nodes are exempt."""
    max_lat = float(getattr(cfg, "max_latency_ms", 0.0) or 0.0)
    res_max_lat = float(getattr(cfg, "residential_max_latency_ms", 0.0) or 0.0)
    if max_lat <= 0 and res_max_lat <= 0:
        return True
    if SHARE_ALLOW_TAG in _normalized_tags(node):
        return True
    cap = res_max_lat if (is_residential_node(node) and res_max_lat > 0) else max_lat
    if cap <= 0:
        return True
    lat = effective_latency(node)
    return lat is not None and math.isfinite(lat) and lat <= cap


def _dedupe_rank_key(
    node: ProxyNode,
    cfg: SelectionConfig,
    prev_names: frozenset = frozenset(),
) -> Tuple[Any, ...]:
    margin = max(0, int(getattr(cfg, "upgrade_margin", 0)))
    deprio_misc = bool(getattr(cfg, "deprioritize_misc", False))
    prio_allow = bool(getattr(cfg, "prioritize_share_allow", False))
    allow_rank = 0 if (prio_allow and SHARE_ALLOW_TAG in _normalized_tags(node)) else 1
    misc_rank = 1 if (deprio_misc and is_misc_region(node.region)) else 0
    if prev_names:
        inc_bonus = margin if node.name in prev_names else 0
        inc_rank = 0 if node.name in prev_names else 1
        return (allow_rank, misc_rank, -(export_score(node) + inc_bonus), inc_rank, quality_key(node))
    return (allow_rank, misc_rank, *quality_key(node))


def _dedupe(
    ordered: List[ProxyNode],
    cfg: SelectionConfig,
    prev_names: frozenset = frozenset(),
) -> List[ProxyNode]:
    seen_endpoint = set()
    seen_exit_ip = set()
    out: List[ProxyNode] = []
    deprio_misc = bool(getattr(cfg, "deprioritize_misc", False))
    prio_allow = bool(getattr(cfg, "prioritize_share_allow", False))
    if prio_allow or prev_names:
        candidates = sorted(ordered, key=lambda n: _dedupe_rank_key(n, cfg, prev_names))
    else:
        candidates = ordered
    for node in candidates:
        endpoint = (node.host, node.port)
        exit_ip = (node.exit_ip or "").strip()
        if cfg.dedupe_endpoints and endpoint in seen_endpoint:
            continue
        if cfg.dedupe_exit_ip and exit_ip and exit_ip in seen_exit_ip:
            continue
        seen_endpoint.add(endpoint)
        if exit_ip:
            seen_exit_ip.add(exit_ip)
        out.append(node)
    if prio_allow or prev_names:
        out.sort(key=lambda n: _selection_rank_key(n, deprioritize_misc=deprio_misc))
    return out


def _apply_caps(
    qualified: List[ProxyNode],
    cfg: SelectionConfig,
    prev_names: frozenset,
) -> Tuple[List[ProxyNode], int]:
    """Fill slots from quality order under the identity/geography/hysteresis caps.

    `max_new` is a cap on *displacement*, not a quota of newcomers: a challenger
    only takes a slot when its score is strictly better than the weakest member
    it would push out. Same-band rank swaps (latency jitter inside one score
    band) never move membership, so the pool converges instead of rotating.

    Passes, in order:
      0.   when `prioritize_share_allow` is True, reserve eligible `share_allow` nodes
      0.5. when `residential_floor > 0`, reserve residential/static-ISP floor deficit
      0.8. when `every_region_min > 0`, reserve rarest-first per-region minimum floor
      1.   reserve configured per-region floors (incumbents first, then deficit fill)
      2.   non-`misc` incumbents keep remaining slots, then free slots are filled
      3.   when `deprioritize_misc` is True, `misc` incumbents/newcomers backfill unused slots
      4.   material upgrades only, at most `max_new`, displacing the weakest
           floor-safe member

    The budget is consumed only when a newcomer is actually admitted, so a
    challenger blocked by the fault-domain cap cannot burn the budget of a
    genuinely improved one behind it.
    """
    limit = max(0, int(cfg.limit))
    if limit == 0:
        return [], 0
    cap = int(cfg.fault_domain_cap)
    reg_cap = int(getattr(cfg, "region_cap", 0))
    use_src_div = bool(getattr(cfg, "use_source_diversity", False))
    deprio_misc = bool(getattr(cfg, "deprioritize_misc", False))
    prio_allow = bool(getattr(cfg, "prioritize_share_allow", False))
    res_floor = min(limit, max(0, int(getattr(cfg, "residential_floor", 0) or 0)))
    every_region_min = max(0, int(getattr(cfg, "every_region_min", 0) or 0))
    floors = _normalize_region_floors(getattr(cfg, "region_floors", None))
    floor_keys = frozenset(floors)
    budget = int(cfg.max_new) if prev_names and int(cfg.max_new) >= 0 else -1
    chosen: List[ProxyNode] = []
    chosen_names: set = set()
    div_counts: Counter = Counter()
    region_counts: Counter = Counter()
    floor_counts: Counter = Counter()
    seen_exit_ip = set()
    allow_count = 0
    res_count = 0

    def _has_share_allow(node: ProxyNode) -> bool:
        return SHARE_ALLOW_TAG in _normalized_tags(node)

    def _region_key(node: ProxyNode) -> str:
        return canonical_region(node.region) or "unknown"

    def _div_key(node: ProxyNode) -> str:
        return diversity_key_of(node, use_source_diversity=use_src_div)

    def _floor_key(node: ProxyNode) -> Optional[str]:
        return floor_bucket_of(node.region, floor_keys)

    def _is_floor_protected(candidate: ProxyNode, incoming: ProxyNode) -> bool:
        if prio_allow and _has_share_allow(candidate) and not _has_share_allow(incoming):
            return True
        if (
            res_floor > 0
            and is_residential_node(candidate)
            and res_count <= res_floor
            and not is_residential_node(incoming)
        ):
            return True
        if (
            every_region_min > 0
            and not is_misc_region(candidate.region)
            and region_counts[_region_key(candidate)] <= every_region_min
            and _region_key(incoming) != _region_key(candidate)
        ):
            return True
        if not floors:
            return False
        c_fb = _floor_key(candidate)
        if c_fb is None or floor_counts[c_fb] > floors[c_fb]:
            return False
        return _floor_key(incoming) != c_fb

    def _fits(node: ProxyNode) -> bool:
        exit_ip = (node.exit_ip or "").strip()
        if cfg.dedupe_exit_ip and exit_ip and exit_ip in seen_exit_ip:
            return False
        if cap > 0 and div_counts[_div_key(node)] >= cap:
            return False
        if reg_cap > 0 and region_counts[_region_key(node)] >= reg_cap:
            return False
        return True

    def _fits_region_floor(node: ProxyNode) -> bool:
        exit_ip = (node.exit_ip or "").strip()
        if cfg.dedupe_exit_ip and exit_ip and exit_ip in seen_exit_ip:
            return False
        rk = _region_key(node)
        if reg_cap > 0 and region_counts[rk] >= reg_cap:
            return False
        # Never let fault_domain/source cap starve a region's very first slot.
        if region_counts[rk] > 0 and cap > 0 and div_counts[_div_key(node)] >= cap:
            return False
        return True

    def _add(node: ProxyNode) -> None:
        nonlocal allow_count, res_count
        chosen.append(node)
        chosen_names.add(node.name)
        div_counts[_div_key(node)] += 1
        region_counts[_region_key(node)] += 1
        fb = _floor_key(node)
        if fb is not None:
            floor_counts[fb] += 1
        if _has_share_allow(node):
            allow_count += 1
        if is_residential_node(node):
            res_count += 1
        exit_ip = (node.exit_ip or "").strip()
        if exit_ip:
            seen_exit_ip.add(exit_ip)

    def _drop(node: ProxyNode) -> None:
        nonlocal allow_count, res_count
        chosen.remove(node)
        chosen_names.discard(node.name)
        div_counts[_div_key(node)] -= 1
        region_counts[_region_key(node)] -= 1
        fb = _floor_key(node)
        if fb is not None:
            floor_counts[fb] -= 1
        if _has_share_allow(node):
            allow_count -= 1
        if is_residential_node(node):
            res_count -= 1
        exit_ip = (node.exit_ip or "").strip()
        if exit_ip:
            seen_exit_ip.discard(exit_ip)

    def _fill_pass(predicate) -> None:
        for node in qualified:
            if len(chosen) >= limit:
                break
            if node.name in chosen_names:
                continue
            if predicate(node) and _fits(node):
                _add(node)

    # 0) Reserve eligible share_allow nodes first (incumbents first, then newcomers).
    if prio_allow:
        share_allow_cap = max(1, min(limit, max(20, int(limit * 0.25))))
        if prev_names:
            _fill_pass(
                lambda n: (
                    n.name in prev_names
                    and allow_count < share_allow_cap
                    and _has_share_allow(n)
                )
            )
        _fill_pass(lambda n: allow_count < share_allow_cap and _has_share_allow(n))

    # 0.5) Reserve residential floor deficit (Pass 0 residential nodes count in res_count).
    if res_floor > 0:
        if prev_names:
            _fill_pass(
                lambda n: (
                    n.name in prev_names
                    and res_count < res_floor
                    and is_residential_node(n)
                )
            )
        _fill_pass(lambda n: res_count < res_floor and is_residential_node(n))

    # 0.8) Rarest-first universal per-region minimum floor.
    if every_region_min > 0 and len(chosen) < limit:
        avail_by_reg: Counter = Counter(
            _region_key(n) for n in qualified if not is_misc_region(n.region)
        )
        by_reg_nodes: Dict[str, List[ProxyNode]] = {}
        for n in qualified:
            if not is_misc_region(n.region):
                by_reg_nodes.setdefault(_region_key(n), []).append(n)
        for rk, _ in sorted(avail_by_reg.items(), key=lambda kv: (kv[1], kv[0])):
            if len(chosen) >= limit:
                break
            if region_counts[rk] >= every_region_min:
                continue
            reg_nodes = by_reg_nodes.get(rk, [])
            ordered_reg = (
                [n for n in reg_nodes if n.name in prev_names]
                + [n for n in reg_nodes if n.name not in prev_names]
            ) if prev_names else reg_nodes
            for node in ordered_reg:
                if len(chosen) >= limit or region_counts[rk] >= every_region_min:
                    break
                if node.name in chosen_names:
                    continue
                if _fits_region_floor(node):
                    _add(node)

    # 1) Reserve configured region floors (incumbents first, then deficit fill).
    if floors:
        def _needs_floor(node: ProxyNode) -> bool:
            fb = _floor_key(node)
            return fb is not None and floor_counts[fb] < floors[fb]

        if prev_names:
            _fill_pass(lambda n: n.name in prev_names and _needs_floor(n))
        _fill_pass(_needs_floor)

    # 2) Known-geo (or all when deprioritize_misc=False) incumbents, then free slots.
    def _is_primary(node: ProxyNode) -> bool:
        return not deprio_misc or not is_misc_region(node.region)

    if prev_names:
        _fill_pass(lambda n: n.name in prev_names and _is_primary(n))
    _fill_pass(_is_primary)

    # 3) When deprioritize_misc=True, allow misc nodes to backfill unused capacity.
    if deprio_misc and len(chosen) < limit:
        if prev_names:
            _fill_pass(lambda n: n.name in prev_names and is_misc_region(n.region))
        _fill_pass(lambda n: is_misc_region(n.region))

    # 4) Material upgrades (hysteresis displacement): a challenger must beat
    #    the weakest floor-safe member's score outright. Equal band means only
    #    jitter separated them -> keep the incumbent.
    if budget != 0 and len(chosen) >= limit and chosen:
        for node in qualified:
            if budget == 0:
                break
            if node.name in prev_names or node.name in chosen_names:
                continue
            displaceable = [c for c in chosen if not _is_floor_protected(c, node)]
            if not displaceable:
                continue
            weakest = max(
                displaceable,
                key=lambda c: _selection_rank_key(c, deprioritize_misc=deprio_misc),
            )
            if not _beats_for_displacement(node, weakest, deprioritize_misc=deprio_misc):
                if (
                    not floors
                    and not deprio_misc
                    and not prio_allow
                    and res_floor <= 0
                    and every_region_min <= 0
                ):
                    break
                continue
            _drop(weakest)
            if _fits(node):
                _add(node)
                if budget > 0:
                    budget -= 1
                continue
            _add(weakest)
            div_key = _div_key(node)
            rk = _region_key(node)
            div_full = cap > 0 and div_counts[div_key] >= cap
            reg_full = reg_cap > 0 and region_counts[rk] >= reg_cap
            swap_candidate: Optional[ProxyNode] = None
            if div_full and reg_full:
                both = [
                    c for c in displaceable
                    if _div_key(c) == div_key and _region_key(c) == rk
                ]
                if both:
                    swap_candidate = max(
                        both,
                        key=lambda c: _selection_rank_key(c, deprioritize_misc=deprio_misc),
                    )
            elif div_full:
                same_div = [c for c in displaceable if _div_key(c) == div_key]
                if same_div:
                    swap_candidate = max(
                        same_div,
                        key=lambda c: _selection_rank_key(c, deprioritize_misc=deprio_misc),
                    )
            elif reg_full:
                same_reg = [c for c in displaceable if _region_key(c) == rk]
                if same_reg:
                    swap_candidate = max(
                        same_reg,
                        key=lambda c: _selection_rank_key(c, deprioritize_misc=deprio_misc),
                    )
            if swap_candidate is not None and _beats_for_displacement(
                node, swap_candidate, deprioritize_misc=deprio_misc
            ):
                _drop(swap_candidate)
                if _fits(node):
                    _add(node)
                    if budget > 0:
                        budget -= 1
                else:
                    _add(swap_candidate)

    chosen.sort(key=lambda n: _selection_rank_key(n, deprioritize_misc=deprio_misc))
    fd_max = max(div_counts.values()) if div_counts else 0
    return chosen, fd_max


def select_nodes(
    nodes: Sequence[ProxyNode],
    cfg: SelectionConfig,
    prev_names: Sequence[str] = (),
) -> Selection:
    """Select the export generation. Deterministic given (nodes, cfg, prev_names)."""
    prev = frozenset(prev_names)
    deprio_misc = bool(getattr(cfg, "deprioritize_misc", False))
    every_region_min = max(0, int(getattr(cfg, "every_region_min", 0) or 0))
    max_lat = float(getattr(cfg, "max_latency_ms", 0.0) or 0.0)
    res_max_lat = float(getattr(cfg, "residential_max_latency_ms", 0.0) or 0.0)

    eligible_base = [n for n in nodes if _eligible(n, cfg)]
    eligible_count = len(eligible_base)

    if max_lat > 0 or res_max_lat > 0:
        strict_eligible = [n for n in eligible_base if _passes_strict_latency(n, cfg)]
        fallback_eligible = [n for n in eligible_base if not _passes_strict_latency(n, cfg)]
        strict_ordered = sorted(
            strict_eligible,
            key=lambda n: _selection_rank_key(n, deprioritize_misc=deprio_misc),
        )
        strict_qualified = _dedupe(strict_ordered, cfg, prev)
        qualified = list(strict_qualified)

        if every_region_min > 0 and fallback_eligible:
            covered: Counter = Counter(
                canonical_region(n.region)
                for n in strict_qualified
                if not is_misc_region(n.region)
            )
            seen_endpoints = {(n.host, n.port) for n in strict_qualified}
            seen_exit_ips = {
                (n.exit_ip or "").strip()
                for n in strict_qualified
                if (n.exit_ip or "").strip()
            }
            fallback_by_reg: Dict[str, List[ProxyNode]] = {}
            fb_cap = float(getattr(cfg, "fallback_max_latency_ms", 0.0) or 0.0)
            for node in fallback_eligible:
                if is_misc_region(node.region):
                    continue
                if fb_cap > 0 and SHARE_ALLOW_TAG not in _normalized_tags(node):
                    lat = effective_latency(node)
                    if lat is None or not math.isfinite(lat) or lat > fb_cap:
                        continue
                rk = canonical_region(node.region)
                if rk:
                    fallback_by_reg.setdefault(rk, []).append(node)
            added_fallback = False
            for rk in sorted(fallback_by_reg):
                if covered[rk] >= every_region_min:
                    continue
                fb_sorted = sorted(
                    fallback_by_reg[rk],
                    key=lambda n: _dedupe_rank_key(n, cfg, prev),
                )
                for node in fb_sorted:
                    if covered[rk] >= every_region_min:
                        break
                    endpoint = (node.host, node.port)
                    exit_ip = (node.exit_ip or "").strip()
                    if cfg.dedupe_endpoints and endpoint in seen_endpoints:
                        continue
                    if cfg.dedupe_exit_ip and exit_ip and exit_ip in seen_exit_ips:
                        continue
                    seen_endpoints.add(endpoint)
                    if exit_ip:
                        seen_exit_ips.add(exit_ip)
                    qualified.append(node)
                    covered[rk] += 1
                    added_fallback = True
            if added_fallback:
                qualified.sort(
                    key=lambda n: _selection_rank_key(n, deprioritize_misc=deprio_misc),
                )
    else:
        ordered = sorted(
            eligible_base,
            key=lambda n: _selection_rank_key(n, deprioritize_misc=deprio_misc),
        )
        qualified = _dedupe(ordered, cfg, prev)

    chosen, fd_max = _apply_caps(qualified, cfg, prev)

    names = [n.name for n in chosen]
    newcomers = sum(1 for n in names if n not in prev) if prev else 0
    composition, summary_fd_max, mhash = summarize_selection(chosen)

    return Selection(
        nodes=chosen,
        eligible=eligible_count,
        qualified=len(qualified),
        truncated=len(qualified) > len(chosen),
        newcomers=newcomers,
        fd_max=summary_fd_max if chosen else fd_max,
        membership_hash=mhash,
        composition=composition,
    )
