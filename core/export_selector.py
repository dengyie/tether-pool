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
                 (a cap on displacement, not a quota): incumbents keep their slot
                 while still eligible, so a stable pool exports a stable list.
                 Bounded displacement instead of sticky-forever.
"""

import hashlib
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from core.models import ProxyNode
from core.quality import IPQualityEvaluator
from core.region_guard import is_cn_region

_SERVABLE_STATUSES = frozenset({"healthy"})


@dataclass(frozen=True)
class SelectionConfig:
    """Policy knobs. Defaults are the production values from §108."""

    limit: int = 30
    min_score: int = 70
    region: Optional[str] = None
    exclude_cn: bool = True
    fault_domain_cap: int = 8
    max_new: int = 5
    dedupe_endpoints: bool = True
    dedupe_exit_ip: bool = True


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


def export_score(node: ProxyNode) -> int:
    """Consumer-facing score: latency + stability + exit_ip - fraud, no provenance."""
    return IPQualityEvaluator.export_score(
        latency_ms=node.latency_ms,
        status=node.status,
        consecutive_failures=node.consecutive_failures,
        exit_ip=node.exit_ip,
    )


def quality_key(node: ProxyNode) -> Tuple[int, float, str]:
    """Ranking key: -score, then latency (None sorts last), then name.

    Deterministic for a fixed node set: no dependency on dict order, insertion
    order or wall clock.
    """
    latency = node.latency_ms
    return (-export_score(node), float("inf") if latency is None else float(latency), node.name)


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


def _eligible(node: ProxyNode, cfg: SelectionConfig) -> bool:
    if node.status not in _SERVABLE_STATUSES:
        return False
    if cfg.region and node.region != cfg.region:
        return False
    if cfg.exclude_cn and is_cn_region(node.region):
        return False
    return export_score(node) >= cfg.min_score


def _dedupe(ordered: List[ProxyNode], cfg: SelectionConfig) -> List[ProxyNode]:
    seen_endpoint = set()
    seen_exit_ip = set()
    out: List[ProxyNode] = []
    for node in ordered:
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
    return out


def _apply_caps(
    qualified: List[ProxyNode],
    cfg: SelectionConfig,
    prev_names: frozenset,
) -> Tuple[List[ProxyNode], int]:
    """Fill slots from quality order under the identity/geography/hysteresis caps.

    `max_new` is a cap on *displacement*, not a quota of newcomers: a challenger
    only takes a slot when its quality rank puts it ahead of incumbents that are
    still eligible. That is what stops 5 nodes from swapping every sweep even
    though nothing changed. The budget itself is consumed only when a newcomer
    is actually admitted, so a challenger blocked by the fault-domain cap cannot
    burn the budget of a genuinely improved one behind it.

    Challengers skipped by the exhausted budget are retried afterwards only to
    fill slots that are still *free* (e.g. incumbents went unhealthy). That never
    displaces anybody, so it does not count against the budget and it avoids
    shipping a half-empty subscription.
    """
    limit = max(0, int(cfg.limit))
    cap = int(cfg.fault_domain_cap)
    budget = int(cfg.max_new) if prev_names and int(cfg.max_new) >= 0 else -1
    chosen: List[ProxyNode] = []
    skipped_new: List[ProxyNode] = []
    fd_counts: Counter = Counter()
    seen_exit_ip = set()

    def _take(node: ProxyNode) -> bool:
        if len(chosen) >= limit:
            return False
        exit_ip = (node.exit_ip or "").strip()
        if cfg.dedupe_exit_ip and exit_ip and exit_ip in seen_exit_ip:
            return False
        fd = fault_domain_of(node)
        if cap > 0 and fd_counts[fd] >= cap:
            return False
        chosen.append(node)
        fd_counts[fd] += 1
        if exit_ip:
            seen_exit_ip.add(exit_ip)
        return True

    for node in qualified:
        if len(chosen) >= limit:
            break
        if node.name in prev_names:
            _take(node)
            continue
        if budget == 0:
            skipped_new.append(node)
            continue
        if _take(node) and budget > 0:
            budget -= 1

    # Free slots only: nothing here can displace an incumbent.
    for node in skipped_new:
        if len(chosen) >= limit:
            break
        _take(node)

    fd_max = max(fd_counts.values()) if fd_counts else 0
    return chosen, fd_max


def select_nodes(
    nodes: Sequence[ProxyNode],
    cfg: SelectionConfig,
    prev_names: Sequence[str] = (),
) -> Selection:
    """Select the export generation. Deterministic given (nodes, cfg, prev_names)."""
    prev = frozenset(prev_names)
    eligible = [n for n in nodes if _eligible(n, cfg)]
    ordered = sorted(eligible, key=quality_key)
    qualified = _dedupe(ordered, cfg)
    chosen, fd_max = _apply_caps(qualified, cfg, prev)

    names = [n.name for n in chosen]
    newcomers = sum(1 for n in names if n not in prev) if prev else 0

    regions: Counter = Counter(n.region for n in chosen)
    egress_types: Counter = Counter(n.egress_type for n in chosen)
    fault_domains: Counter = Counter(fault_domain_of(n) for n in chosen)
    composition: Dict[str, Any] = {
        "regions": dict(regions),
        "egress_types": dict(egress_types),
        "fault_domains": dict(fault_domains),
        "ipv4_capable": sum(1 for n in chosen if is_ipv4_capable(n)),
    }

    return Selection(
        nodes=chosen,
        eligible=len(eligible),
        qualified=len(qualified),
        truncated=len(qualified) > len(chosen),
        newcomers=newcomers,
        fd_max=fd_max,
        membership_hash=membership_hash(names),
        composition=composition,
    )
