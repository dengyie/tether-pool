"""
core/quality.py - Lightweight Multi-Factor IP Quality Evaluation Engine

Evaluates proxy IP quality and assigns a tier (premium vs standard).
Standards synthesize industry practices (Scamalytics, IPQS, Cloudflare Radar,
AbuseIPDB, ping0.cc) tailored for production proxy pool operations:
1. Node Provenance: self-hosted / native datacenter vs third-party aggregated.
2. Latency & Jitter: RTT response time benchmarks.
3. Circuit Stability: Health status and historical consecutive failures.
4. Exit IP Authenticity: Verified public egress IP.
5. Extensible Hooks: External fraud score API enrichment.
"""

from typing import Dict, Any, Tuple, Optional, List


class QualityTier:
    PREMIUM = "premium"
    STANDARD = "standard"


class IPQualityEvaluator:
    """
    Evaluates proxy nodes and yields a composite score (0-100) and tier classification.
    """

    @classmethod
    def evaluate_node(
        cls,
        tags: Optional[List[str]] = None,
        egress_type: Optional[str] = None,
        latency_ms: Optional[float] = None,
        status: Optional[str] = None,
        consecutive_failures: int = 0,
        exit_ip: Optional[str] = None,
        configured_tier: Optional[str] = None,
        external_fraud_score: Optional[int] = None,  # 0 (clean) to 100 (high risk)
    ) -> Tuple[int, str, Dict[str, Any]]:
        """
        Calculates quality score (0-100) and returns (score, tier, factors_breakdown).
        """
        tags_set = set(t.lower() for t in (tags or []))
        factors: Dict[str, Any] = {}

        # 1. Provenance Score (max 40 pts)
        # Self-hosted VPS or native datacenter IP has clean dedicated routing
        is_self_hosted = bool({"self_hosted", "native", "aws", "azure", "huawei", "leaseweb"} & tags_set)
        is_native = bool(egress_type and "native" in egress_type.lower())

        if is_self_hosted or is_native:
            provenance_score = 40
            provenance_desc = "self_hosted_dedicated"
        elif egress_type == "warp_ipv6":
            provenance_score = 25
            provenance_desc = "cloudflare_warp"
        else:
            provenance_score = 15
            provenance_desc = "third_party_or_aggregated"
        factors["provenance"] = {"score": provenance_score, "type": provenance_desc}

        # 2. Latency / RTT Score (max 30 pts)
        # 2026-11-21 放宽: 跨国探测 RTT 普遍 0.9-6s (生产 pigeonw/skyward 实测),
        # 旧档 >=700ms 一律 0 分 + 动态晋级卡 <350ms, 导致动态 premium 恒为空集。
        # 业务语义: 5s 内可用即给分, 超过 5s 才视为高延迟零分。
        latency_score = cls._latency_score(latency_ms)
        latency_desc = {
            10: "acceptable" if (latency_ms or 0) > 0 else "unprobed",
            30: "ultra_low", 25: "low", 20: "moderate", 0: "high_latency",
        }[latency_score] if latency_score != 10 or not (latency_ms and latency_ms > 0) else "acceptable"
        factors["latency"] = {"score": latency_score, "rtt_ms": latency_ms, "rating": latency_desc}

        # 3. Stability & Circuit State (max 20 pts)
        status_lower = (status or "").lower()
        stability_score = cls._stability_score(status, consecutive_failures)
        factors["stability"] = {"score": stability_score, "status": status, "failures": consecutive_failures}

        # 4. Exit IP Authenticity (max 10 pts)
        has_exit_ip = bool(exit_ip and exit_ip.strip())
        exit_score = cls._exit_score(exit_ip)
        factors["exit_ip"] = {"score": exit_score, "verified": has_exit_ip}

        # 5. External Threat/Fraud Score penalty (if provided)
        fraud_penalty = cls._fraud_penalty(external_fraud_score)
        if external_fraud_score is not None:
            # 0-100 fraud score (Scamalytics / IPQS)
            factors["fraud_penalty"] = {"penalty": fraud_penalty, "raw_score": external_fraud_score}

        total_score = max(0, min(100, provenance_score + latency_score + stability_score + exit_score - fraud_penalty))

        # 6. Tier Classification Decision
        # Explicit configuration takes strict precedence:
        # - Configured standard is strictly locked (cannot be promoted dynamically).
        # - Configured premium is preserved unless the node is completely dead.
        # - Unconfigured nodes are dynamically tiered based on quality score and latency.
        req_tier = configured_tier.strip().lower() if configured_tier else None
        if req_tier == QualityTier.STANDARD:
            tier = QualityTier.STANDARD
        elif req_tier == QualityTier.PREMIUM:
            tier = QualityTier.PREMIUM if status_lower != "dead" else QualityTier.STANDARD
        else:
            # Dynamic Classification (2026-11-21 放宽): score >= 75 且 healthy,
            # 延迟门槛放宽到 5s 内 (见 latency 档位注释)。超 5s 一律 standard。
            if total_score >= 75 and (latency_ms is not None and latency_ms < 5000) and status_lower != "dead":
                tier = QualityTier.PREMIUM
            else:
                tier = QualityTier.STANDARD

        return total_score, tier, factors

    @classmethod
    def export_score(
        cls,
        latency_ms: Optional[float] = None,
        status: Optional[str] = None,
        consecutive_failures: int = 0,
        exit_ip: Optional[str] = None,
        external_fraud_score: Optional[int] = None,
    ) -> int:
        """Provenance-free score (0-100) for consumer-side export ranking.

        2026-12-04 clash 订阅导出口径 (用户裁定): 自建/原生节点用户自己维护,
        导出排序不应偏向来源 —— 只看 延迟 + 稳定性 + 出口验真 - 欺诈分,
        归一化到 0-100 (原始满分 60) 使 min_score 门槛语义不变。
        与 evaluate_node 的延迟/稳定性/验真/欺诈档位严格一致, 改档位两处同步。
        """
        raw = cls._latency_score(latency_ms) + cls._stability_score(status, consecutive_failures) \
            + cls._exit_score(exit_ip) - cls._fraud_penalty(external_fraud_score)
        return max(0, min(100, round(raw / 60 * 100)))

    # --- 档位单源 (evaluate_node 与 export_score 共用, 严禁两处漂移) ---
    @classmethod
    def _latency_score(cls, latency_ms: Optional[float]) -> int:
        if latency_ms is None or latency_ms <= 0:
            return 10  # unprobed baseline
        if latency_ms < 150:
            return 30
        if latency_ms < 350:
            return 25
        if latency_ms < 700:
            return 20
        if latency_ms < 5000:
            return 10
        return 0

    @classmethod
    def _stability_score(cls, status: Optional[str], consecutive_failures: int) -> int:
        status_lower = (status or "").lower()
        if status_lower == "healthy" and consecutive_failures == 0:
            return 20
        if status_lower == "degraded" or consecutive_failures == 1:
            return 5
        if status_lower == "dead" or consecutive_failures >= 2:
            return -20
        return 10

    @classmethod
    def _exit_score(cls, exit_ip: Optional[str]) -> int:
        return 10 if bool(exit_ip and exit_ip.strip()) else 0

    @classmethod
    def _fraud_penalty(cls, external_fraud_score: Optional[int]) -> int:
        if external_fraud_score is None:
            return 0
        return int(min(100, max(0, external_fraud_score)) * 0.3)
