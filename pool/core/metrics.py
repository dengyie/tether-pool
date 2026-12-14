"""
core/metrics.py - Cloud-native Prometheus / OpenMetrics generator for IP Pool
"""

from typing import Any, Dict, List, Optional
from core.export_selector import SHARE_ALLOW_TAG, SHARE_DENY_TAG
from core.storage import Storage


def _escape_label(value) -> str:
    """Prometheus exposition-format label escaping (2026-11-23 P1)。

    runtime_metrics 的 label 值含客户端可控字段 (X-Service 头 → svc、report.service),
    与 gateway/server.py::_escape_label 同款: 未转义的 \" \\n 可注入任意 metric 行
    毒化抓取。非 str 值 (le 阈值等数值) 先转字符串。"""
    s = value if isinstance(value, str) else str(value)
    return s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


class MetricsCollector:
    def __init__(self, storage: Storage, health_event_store: Optional[Any] = None):
        self.storage = storage
        self.health_event_store = health_event_store

    def generate_metrics(self) -> str:
        """
        Produces Prometheus-compatible text representation with low cardinality.
        Strict rule: Never include node IPs or full proxy URLs as labels.
        """
        lines: List[str] = [
            "# Prometheus Metrics for IP Pool System",
            "# HELP ip_pool_up Operational health status of the IP pool control plane",
            "# TYPE ip_pool_up gauge",
            "ip_pool_up 1",
            ""
        ]

        # 1. Node counts by region, egress_type, and status
        node_dist = self.storage.get_metrics_node_distribution()
        lines.append("# HELP ip_pool_node_count Total proxy nodes grouped by region, egress type, status and tier")
        lines.append("# TYPE ip_pool_node_count gauge")
        for item in node_dist:
            labels = (
                f'region="{_escape_label(item["region"])}",'
                f'egress_type="{_escape_label(item["egress_type"])}",'
                f'status="{_escape_label(item["status"])}",'
                f'tier="{_escape_label(item.get("tier", "standard"))}"'
            )
            lines.append(f"ip_pool_node_count{{{labels}}} {item['count']}")
        lines.append("")

        # 2. Active account bindings by region and egress_type
        leases_dist = self.storage.get_metrics_bindings_distribution()
        lines.append("# HELP ip_pool_account_bindings Active account->exit bindings grouped by region, egress type and tier")
        lines.append("# TYPE ip_pool_account_bindings gauge")
        for item in leases_dist:
            labels = (
                f'region="{_escape_label(item["region"])}",'
                f'egress_type="{_escape_label(item["egress_type"])}",'
                f'tier="{_escape_label(item.get("tier", "standard"))}"'
            )
            lines.append(f"ip_pool_account_bindings{{{labels}}} {item['count']}")
        lines.append("")

        # 3. Probe RTT Latencies (in seconds)
        latencies = self.storage.get_metrics_probe_latencies()
        lines.append("# HELP ip_pool_probe_latency_seconds_avg Average probe RTT in seconds for operational nodes")
        lines.append("# TYPE ip_pool_probe_latency_seconds_avg gauge")
        for item in latencies:
            avg_sec = round(item["avg_latency"] / 1000.0, 4)
            lines.append(
                f'ip_pool_probe_latency_seconds_avg{{region="{_escape_label(item["region"])}",'
                f'egress_type="{_escape_label(item["egress_type"])}"}} {avg_sec}'
            )
        lines.append("")

        lines.append("# HELP ip_pool_probe_latency_seconds_max Maximum probe RTT in seconds for operational nodes")
        lines.append("# TYPE ip_pool_probe_latency_seconds_max gauge")
        for item in latencies:
            max_sec = round(item["max_latency"] / 1000.0, 4)
            lines.append(
                f'ip_pool_probe_latency_seconds_max{{region="{_escape_label(item["region"])}",'
                f'egress_type="{_escape_label(item["egress_type"])}"}} {max_sec}'
            )
        lines.append("")

        # 4. Circuit Breaker transitions
        transitions = self.storage.get_metrics_circuit_transitions()
        lines.append("# HELP ip_pool_circuit_transitions_total Total circuit breaker state transition events")
        lines.append("# TYPE ip_pool_circuit_transitions_total counter")
        for item in transitions:
            labels = (
                f'region="{_escape_label(item["region"])}",'
                f'from_state="{_escape_label(item["from_state"])}",'
                f'to_state="{_escape_label(item["to_state"])}"'
            )
            lines.append(f"ip_pool_circuit_transitions_total{{{labels}}} {item['count']}")
        lines.append("")

        lines.extend(self._runtime_metrics_block())
        lines.extend(self._backbone_metrics_block())
        lines.extend(self._share_governance_metrics_block())
        lines.extend(self._health_events_metrics_block())

        return "\n".join(lines) + "\n"

    def _runtime_metrics_block(self) -> List[str]:
        """
        R7: metrics fed from the in-process runtime_metrics table (bounded cardinality,
        surfaced here so the existing /metrics scrape stays the single entry point).

        Histogram buckets are stored pre-aggregated per `le` (cumulative), plus `_sum` /
        `_count`; the exporter renders the standard Prometheus bucket/sum/count layout.
        """
        lines: List[str] = []
        runtime = self.storage.get_runtime_metrics()

        counters = {
            "ip_pool_retry_exhausted_total": (
                "# HELP ip_pool_retry_exhausted_total Gateway retry budget exhausted per service and reason",
                "# TYPE ip_pool_retry_exhausted_total counter",
            ),
            "ip_pool_rehome_total": (
                "# HELP ip_pool_rehome_total Account binding rehomes per service and trigger",
                "# TYPE ip_pool_rehome_total counter",
            ),
            "ip_pool_rehome_blocked_total": (
                "# HELP ip_pool_rehome_blocked_total Rehome sweeps that kept an account on its (broken) node because the credential's bound constraint set had no healthy candidate in scope",
                "# TYPE ip_pool_rehome_blocked_total counter",
            ),
            "ip_pool_domain_trip_total": (
                "# HELP ip_pool_domain_trip_total Whole failure-domain isolation trips",
                "# TYPE ip_pool_domain_trip_total counter",
            ),
            "ip_pool_ban_events_total": (
                "# HELP ip_pool_ban_events_total Ban reports received per service and reason (ban-aware allocation)",
                "# TYPE ip_pool_ban_events_total counter",
            ),
            "ip_pool_quarantine_gauge_errors_total": (
                "# HELP ip_pool_quarantine_gauge_errors_total Failed scrape-time reads of active quarantines (quarantine gauge unavailable, review F7)",
                "# TYPE ip_pool_quarantine_gauge_errors_total counter",
            ),
            "ip_pool_region_drift_fixed_total": (
                "# HELP ip_pool_region_drift_fixed_total gen node region corrections on probe (exit country vs label drift, us->us-west else ISO)",
                "# TYPE ip_pool_region_drift_fixed_total counter",
            ),
            "ip_pool_bound_region_promise_released_total": (
                "# HELP ip_pool_bound_region_promise_released_total Stale NON-strict bound_region promises released because the bound node's region drifted after bind (2026-12-10 reconcile)",
                "# TYPE ip_pool_bound_region_promise_released_total counter",
            ),
            # /v1/export/clash generation accounting (2026-12-10, §108). Before this,
            # the export path had zero metrics: churn was only observable by diffing
            # the consumer's config. generation_total counts rebuilds by trigger;
            # newcomers_total is the sum of per-generation displacement (churn at
            # the source), which should sit near 0 between real pool changes.
            "ip_pool_export_generation_total": (
                "# HELP ip_pool_export_generation_total /v1/export/clash generation rebuilds per trigger",
                "# TYPE ip_pool_export_generation_total counter",
            ),
            "ip_pool_export_newcomers_total": (
                "# HELP ip_pool_export_newcomers_total Total members newly entering /v1/export/clash generations (source-side churn)",
                "# TYPE ip_pool_export_newcomers_total counter",
            ),
            "ip_pool_gateway_pinned_unavailable_total": (
                "# HELP ip_pool_gateway_pinned_unavailable_total Fail-closed pinned (clash export) refusals per reason",
                "# TYPE ip_pool_gateway_pinned_unavailable_total counter",
            ),
        }
        for name, (help_line, type_line) in counters.items():
            emitted = False
            for item in runtime:
                if item["name"] != name:
                    continue
                if not emitted:
                    lines.append(help_line)
                    lines.append(type_line)
                    emitted = True
                labels = ",".join(f'{k}="{_escape_label(v)}"' for k, v in sorted(item["labels"].items()))
                lines.append(f"{name}{{{labels}}} {item['value']:.0f}" if labels else f"{name} {item['value']:.0f}")
            if emitted:
                lines.append("")

        # Export generation gauges (2026-12-10 §108), written by
        # api.clash_export_cache on each rebuild. Fixed names, no per-node
        # labels (bounded cardinality); the per-region / per-fault-domain
        # breakdown rides in the export payload instead.
        export_gauges = {
            "ip_pool_export_members": "Members in the current /v1/export/clash generation",
            "ip_pool_export_eligible": "Healthy nodes passing region/CN/min_score export filters",
            "ip_pool_export_fault_domain_max": "Largest single fault-domain share in the export generation",
            "ip_pool_export_ipv4_capable": "Export members with a verified IPv4 exit (dotted-quad exit_ip or native IPv4)",
        }
        for name, help_text in export_gauges.items():
            items = [i for i in runtime if i["name"] == name]
            if not items:
                continue
            lines.append(f"# HELP {name} {help_text}")
            lines.append(f"# TYPE {name} gauge")
            for item in items:
                labels = ",".join(f'{k}="{_escape_label(v)}"' for k, v in sorted(item["labels"].items()))
                lines.append(f"{name}{{{labels}}} {item['value']:.0f}" if labels else f"{name} {item['value']:.0f}")
            lines.append("")

        # Histogram: exit nodes attempted per client request (gateway).
        histogram = "ip_pool_gateway_attempts_per_request"
        hist_items = [i for i in runtime if i["name"].startswith(histogram)]
        if hist_items:
            lines.append("# HELP ip_pool_gateway_attempts_per_request Exit nodes attempted per client request")
            lines.append("# TYPE ip_pool_gateway_attempts_per_request histogram")
            def bucket_sort_key(item):
                le = item["labels"].get("le", "+Inf")
                if le == "+Inf":
                    return (1, 0.0)
                try:
                    return (0, float(le))
                except (TypeError, ValueError):
                    # Keep malformed labels observable (and escaped below)
                    # rather than allowing one bad row to break the entire scrape.
                    return (2, 0.0)

            bucket_rows = sorted(
                (i for i in hist_items if "_bucket" in i["name"]),
                key=bucket_sort_key,
            )
            for item in bucket_rows:
                le = item["labels"].get("le", "+Inf")
                lines.append(
                    f'ip_pool_gateway_attempts_per_request_bucket{{le="{_escape_label(le)}"}} '
                    f'{item["value"]:.0f}'
                )
            for item in hist_items:
                if item["name"] == histogram + "_sum":
                    lines.append(f"{histogram}_sum {item['value']:.2f}")
                elif item["name"] == histogram + "_count":
                    lines.append(f"{histogram}_count {item['value']:.0f}")
            lines.append("")

        # Gauge: whole-host unreachable duration (seconds) per fault domain.
        gauge_name = "ip_pool_host_unreachable_seconds"
        gauge_items = [i for i in runtime if i["name"] == gauge_name]
        if gauge_items:
            lines.append("# HELP ip_pool_host_unreachable_seconds How long a host has been unreachable, per fault domain")
            lines.append("# TYPE ip_pool_host_unreachable_seconds gauge")
            for item in gauge_items:
                # 2026-11-23 G1: gauge 标签同款转义 (审计 F1 —— counter 已修,
                # gauge 漏网; host 来自管理面但统一走转义防不一致)
                labels = ",".join(f'{k}="{_escape_label(v)}"' for k, v in sorted(item["labels"].items()))
                lines.append(f'{gauge_name}{{{labels}}} {item["value"]:.3f}')
            lines.append("")

        # Gauge: active quarantines per service (ban-aware allocation, 2026-11-14)。
        # scrape 时从 ban_events 表现算, 不进 runtime_metrics (实时性优先, 量级个位数)。
        # 按节点去重: 同节点多 reason 产生多行, gauge 语义是"被隔离的节点数"(review F7)。
        try:
            active_quarantines = self.storage.get_active_quarantines()
        except Exception:
            # 隔离系统自身故障必须可见, 静默归零会掩盖问题 (review F7):
            # 计数器尽力上报, 失败也不许炸掉整个 /metrics。
            try:
                self.storage.incr_metric("ip_pool_quarantine_gauge_errors_total")
            except Exception:
                pass
            active_quarantines = []
        if active_quarantines:
            per_service: Dict[str, set] = {}
            for q in active_quarantines:
                per_service.setdefault(q.service, set()).add(q.node_name)
            lines.append("# HELP ip_pool_quarantine_active Currently quarantined (banned) nodes per service")
            lines.append("# TYPE ip_pool_quarantine_active gauge")
            for svc in sorted(per_service):
                # 2026-11-23 G1: service 来自客户端可控的 ban 上报 (BanReportRequest
                # 仅 min_length 校验), 未转义可注入毒化 /metrics (审计 F1 实证路径)
                lines.append(f'ip_pool_quarantine_active{{service="{_escape_label(svc)}"}} {len(per_service[svc])}')
            lines.append("")

        return lines

    def _backbone_metrics_block(self) -> List[str]:
        if not hasattr(self.storage, "get_backbone_metrics_summary"):
            return []
        try:
            summary = self.storage.get_backbone_metrics_summary()
        except Exception:
            return []
        if not isinstance(summary, dict):
            return []

        lines: List[str] = [
            "# HELP ip_pool_backbone_entries_total Total registered backbone ingress entries",
            "# TYPE ip_pool_backbone_entries_total gauge",
            f'ip_pool_backbone_entries_total {int(summary.get("entries_total", 0))}',
            "",
            "# HELP ip_pool_backbone_entries_published Currently published backbone ingress entries",
            "# TYPE ip_pool_backbone_entries_published gauge",
            f'ip_pool_backbone_entries_published {int(summary.get("entries_published", 0))}',
            "",
            "# HELP ip_pool_backbone_latency_pairs Recorded (entry_id, exit_node) latency matrix pairs",
            "# TYPE ip_pool_backbone_latency_pairs gauge",
            f'ip_pool_backbone_latency_pairs {int(summary.get("latency_pairs", 0))}',
            "",
        ]
        exit_bytes = summary.get("exit_bytes_by_entry") or []
        if exit_bytes:
            lines.append("# HELP ip_pool_backbone_exit_bytes_total Cumulative backbone traffic bytes by direction and entry_id")
            lines.append("# TYPE ip_pool_backbone_exit_bytes_total counter")
            for item in exit_bytes:
                eid = _escape_label(item.get("entry_id", "unknown"))
                lines.append(
                    f'ip_pool_backbone_exit_bytes_total{{direction="in",entry_id="{eid}"}} {int(item.get("bytes_in", 0))}'
                )
                lines.append(
                    f'ip_pool_backbone_exit_bytes_total{{direction="out",entry_id="{eid}"}} {int(item.get("bytes_out", 0))}'
                )
            lines.append("")
        return lines

    def _share_governance_metrics_block(self) -> List[str]:
        if not hasattr(self.storage, "list_nodes"):
            return []
        try:
            nodes = self.storage.list_nodes()
        except Exception:
            return []
        allow_cnt = 0
        deny_cnt = 0
        for n in nodes:
            tags = getattr(n, "tags", None) or []
            if SHARE_ALLOW_TAG in tags:
                allow_cnt += 1
            if SHARE_DENY_TAG in tags:
                deny_cnt += 1
        return [
            "# HELP ip_pool_share_export_overrides Admin override counts for share-mode Clash export",
            "# TYPE ip_pool_share_export_overrides gauge",
            f'ip_pool_share_export_overrides{{policy="allow"}} {allow_cnt}',
            f'ip_pool_share_export_overrides{{policy="deny"}} {deny_cnt}',
            "",
        ]

    def _health_events_metrics_block(self) -> List[str]:
        store = self.health_event_store
        if store is None or not hasattr(store, "counts_snapshot"):
            return []
        try:
            counts = store.counts_snapshot()
        except Exception:
            return []
        if not counts:
            return []
        lines: List[str] = [
            "# HELP ip_pool_health_events_total Buffered health events normalized by source and mapped share state",
            "# TYPE ip_pool_health_events_total counter",
        ]
        for (src, st), cnt in sorted(counts.items()):
            lines.append(
                f'ip_pool_health_events_total{{source="{_escape_label(src)}",status="{_escape_label(st)}"}} {int(cnt)}'
            )
        lines.append("")
        return lines
