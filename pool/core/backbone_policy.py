"""Backbone P2 routing policy evaluation engine."""

from datetime import datetime, timezone
from typing import Dict, List, Optional, Set

from core.backbone_p2_models import (
    LatencyMatrixCell,
    PolicyCandidate,
    PolicyDecisionResponse,
    PolicyEvaluateRequest,
)
from core.ban import build_ban_excluded_networks, ip_in_excluded_nets
from core.models import ProxyNode
from core.region_guard import filter_cn_for_service, is_cn_region
from core.storage_base import canonical_region
from core.target_health import TARGET_CLASS_CANARIES, TargetHealthTracker, classify_target


_SKIPPED_STATUSES = frozenset({"dead", "frozen", "disabled"})


def normalize_region_family(region: str) -> str:
    """Normalize a region label to its canonical family (`cn-*` -> `cn`, `us-*` -> `us`)."""
    r = (region or "").strip().lower()
    if not r:
        return ""
    if is_cn_region(r):
        return "cn"
    c = canonical_region(r)
    if c == "us" or c.startswith("us-") or c.startswith("us_"):
        return "us"
    return c


def is_same_region(entry_region: str, exit_region: str) -> bool:
    """Return True when entry and exit belong to the same non-empty region family."""
    fa = normalize_region_family(entry_region)
    fb = normalize_region_family(exit_region)
    return bool(fa and fb and fa == fb)


def _resolve_target_class(target_service: Optional[str]) -> Optional[str]:
    if not target_service:
        return None
    clean = target_service.strip().lower()
    if not clean:
        return None
    if clean in TARGET_CLASS_CANARIES:
        return clean
    return classify_target(clean)


def _score_candidate(
    node: ProxyNode,
    entry_region: str,
    req: PolicyEvaluateRequest,
    cell: Optional[LatencyMatrixCell],
) -> PolicyCandidate:
    reasons: List[str] = []
    score = 0.0

    # 1. Decision (3): direct vs EasyTier mesh
    same_region = is_same_region(entry_region, node.region)
    if same_region:
        route_via = "direct"
        dialer_hint = "DIRECT"
        score += 15.0
        reasons.append("route_direct_same_region")
    else:
        route_via = "mesh"
        dialer_hint = "EasyTier-mesh-socks"
        reasons.append("route_mesh_cross_region")

    # 2. Tier preference
    node_tier = (node.tier or "standard").strip().lower()
    if req.user_tier == "premium":
        if node_tier == "premium":
            score += 25.0
            reasons.append("tier_match:premium")
        else:
            score -= 10.0
            reasons.append("tier_fallback:standard")
    else:
        if node_tier == "standard":
            score += 10.0
            reasons.append("tier_match:standard")
        else:
            score -= 5.0
            reasons.append("tier_preserve_premium")

    # 3. Target region bonus
    if req.target_region:
        req_reg = req.target_region.strip().lower()
        node_reg = (node.region or "").strip().lower()
        req_canon = canonical_region(req_reg)
        node_canon = canonical_region(node_reg)
        if node_reg == req_reg or (req_canon and node_canon and req_canon == node_canon):
            score += 60.0
            reasons.append(f"target_region_exact:{node.region}")
        elif is_same_region(req.target_region, node.region):
            score += 45.0
            reasons.append(f"target_region_family:{normalize_region_family(node.region)}")
        else:
            score -= 20.0
            reasons.append("target_region_mismatch")

    # 4. Node quality & health status
    q_score = float(node.quality_score if node.quality_score is not None else 50.0)
    score += q_score * 0.4
    reasons.append(f"quality:{int(round(q_score))}")

    status = (node.status or "unprobed").strip().lower()
    if status == "healthy":
        score += 10.0
    elif status == "degraded":
        score -= 15.0
        reasons.append("status_degraded")
    else:
        score -= 5.0
        reasons.append(f"status_{status}")

    # 5. Effective RTT & success rate (fresh matrix preferred, probe latency fallback)
    if cell is not None:
        effective_rtt: Optional[float] = float(cell.rtt_ms)
        success_rate = float(cell.success_rate)
        score += 5.0
        score -= min(effective_rtt, 2000.0) / 25.0
        reasons.append(f"matrix_rtt:{effective_rtt:.1f}ms")
        if success_rate < 1.0:
            score += (success_rate - 1.0) * 50.0
            reasons.append(f"matrix_success_rate:{success_rate:.2f}")
    else:
        if node.latency_ms is not None and node.latency_ms > 0:
            effective_rtt = float(node.latency_ms)
            score -= min(effective_rtt, 2000.0) / 25.0
            reasons.append(f"probe_rtt_fallback:{effective_rtt:.1f}ms")
        else:
            effective_rtt = None
            score -= 15.0
            reasons.append("rtt_unknown")

    return PolicyCandidate(
        node_name=node.name,
        host=node.host,
        port=int(node.port),
        region=node.region,
        egress_type=node.egress_type,
        tier=node_tier,
        route_via=route_via,
        dialer_hint=dialer_hint,
        effective_rtt_ms=effective_rtt,
        quality_score=q_score,
        score=round(score, 4),
        reasons=reasons,
    )


def evaluate_backbone_policy(
    storage,
    req: PolicyEvaluateRequest,
    target_health: Optional[TargetHealthTracker] = None,
) -> PolicyDecisionResponse:
    """Evaluate and rank exit candidates for a backbone ingress entry."""
    entry = storage.get_entry(req.entry_id)
    if entry is None:
        raise KeyError(req.entry_id)

    nodes: List[ProxyNode] = storage.list_nodes()

    # Basic eligibility: alive, not frozen/disabled, optional egress filter
    eligible: List[ProxyNode] = []
    for node in nodes:
        status = (node.status or "").strip().lower()
        tags = [str(t).strip().lower() for t in (node.tags or [])]
        if status in _SKIPPED_STATUSES or "frozen" in tags:
            continue
        if req.egress_type and node.egress_type != req.egress_type:
            continue
        eligible.append(node)

    # Region guard (e.g. muse2api never exits via CN)
    if req.target_service:
        eligible = filter_cn_for_service(req.target_service, eligible)

        # Service-level active quarantines on Storage (node name + /24 or /64 exit_ip)
        if hasattr(storage, "get_active_quarantines"):
            quarantines = storage.get_active_quarantines(service=req.target_service)
            if quarantines:
                ban_names: Set[str] = {q.node_name for q in quarantines}
                ban_nets = build_ban_excluded_networks(quarantines, None)
                eligible = [
                    n for n in eligible
                    if n.name not in ban_names and not ip_in_excluded_nets(n.exit_ip, ban_nets)
                ]

        # Optional in-memory TargetHealthTracker exclusion (google/openai/claude)
        if target_health is not None:
            target_cls = _resolve_target_class(req.target_service)
            if target_cls:
                eligible = [n for n in eligible if not target_health.is_bad(n.name, target_cls)]

    matrix_rows: List[LatencyMatrixCell] = storage.list_latency_matrix(
        entry_id=req.entry_id,
        max_age_seconds=req.max_latency_age_seconds,
        limit=2000,
    )
    cell_by_node: Dict[str, LatencyMatrixCell] = {c.exit_node: c for c in matrix_rows}

    candidates: List[PolicyCandidate] = []
    for node in eligible:
        cell = cell_by_node.get(node.name)
        if cell is not None and cell.success_rate <= 0.0:
            continue
        candidates.append(_score_candidate(node, entry.region, req, cell))

    candidates.sort(
        key=lambda c: (
            -c.score,
            c.effective_rtt_ms if c.effective_rtt_ms is not None else float("inf"),
            c.node_name,
        )
    )

    return PolicyDecisionResponse(
        entry_id=entry.entry_id,
        entry_region=entry.region,
        user_tier=req.user_tier,
        target_region=req.target_region,
        target_service=req.target_service,
        generated_at=datetime.now(timezone.utc),
        candidates=candidates[: req.limit],
    )
