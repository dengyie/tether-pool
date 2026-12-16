"""Backbone P2 SQLite store mixin (latency matrix, exit usage metering & reconcile)."""

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from core.backbone_p2_models import (
    ExitUsageRow,
    LatencyMatrixCell,
    LatencySampleInput,
    ReconcileEntrySummary,
    ReconcileExitSummary,
    ReconcileResponse,
    UsageRecordInput,
    UsageSummaryResponse,
    validate_date_utc,
)
from core.store_entries import publish_ttl_seconds


_BATCH_RETENTION_DAYS = 7
_USAGE_UPSERT_SQL = """
    INSERT INTO backbone_exit_usage
        (date_utc, exit_node, entry_id, bytes_in, bytes_out, connections, updated_at)
    VALUES (?, ?, ?, ?, ?, ?, ?)
    ON CONFLICT(date_utc, exit_node, entry_id) DO UPDATE SET
        bytes_in = bytes_in + excluded.bytes_in,
        bytes_out = bytes_out + excluded.bytes_out,
        connections = connections + excluded.connections,
        updated_at = excluded.updated_at
"""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _resolve_date_utc(date_utc: Optional[str]) -> str:
    if date_utc is None:
        return _utc_now().strftime("%Y-%m-%d")
    validated = validate_date_utc(date_utc)
    if not validated:
        raise ValueError("date_utc must match YYYY-MM-DD")
    return validated


class BackboneP2Store:
    """Mixin for Backbone P2 latency matrix (hot DB) and usage/reconcile (telemetry DB)."""

    def upsert_latency_samples(self, samples: List[LatencySampleInput | dict]) -> int:
        if not samples:
            return 0
        validated = [
            s if isinstance(s, LatencySampleInput) else LatencySampleInput.model_validate(s)
            for s in samples
        ]
        now_iso = _utc_now().isoformat()
        params = [
            (s.entry_id, s.exit_node, float(s.rtt_ms), float(s.success_rate), now_iso)
            for s in validated
        ]
        with self._get_conn() as conn:
            with self._immediate_txn(conn):
                conn.executemany(
                    """
                    INSERT INTO backbone_latency_matrix
                        (entry_id, exit_node, rtt_ms, success_rate, measured_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(entry_id, exit_node) DO UPDATE SET
                        rtt_ms = excluded.rtt_ms,
                        success_rate = excluded.success_rate,
                        measured_at = excluded.measured_at
                    """,
                    params,
                )
        return len(validated)

    def list_latency_matrix(
        self,
        entry_id: Optional[str] = None,
        exit_node: Optional[str] = None,
        max_age_seconds: Optional[int] = None,
        limit: int = 500,
    ) -> List[LatencyMatrixCell]:
        bounded_limit = max(1, min(int(limit), 2000))
        clauses = ["1=1"]
        params: List[Any] = []
        if entry_id:
            clauses.append("entry_id = ?")
            params.append(entry_id.strip())
        if exit_node:
            clauses.append("exit_node = ?")
            params.append(exit_node.strip())
        if max_age_seconds is not None:
            cutoff = (_utc_now() - timedelta(seconds=max(1, int(max_age_seconds)))).isoformat()
            clauses.append("measured_at >= ?")
            params.append(cutoff)
        sql = (
            "SELECT entry_id, exit_node, rtt_ms, success_rate, measured_at "
            f"FROM backbone_latency_matrix WHERE {' AND '.join(clauses)} "
            "ORDER BY entry_id ASC, exit_node ASC LIMIT ?"
        )
        params.append(bounded_limit)
        with self._get_conn() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [LatencyMatrixCell.model_validate(dict(r)) for r in rows]

    def prune_stale_latency(self, max_age_seconds: int = 86400) -> int:
        cutoff = (_utc_now() - timedelta(seconds=max(1, int(max_age_seconds)))).isoformat()
        with self._get_conn() as conn:
            with self._immediate_txn(conn):
                cur = conn.execute(
                    "DELETE FROM backbone_latency_matrix WHERE measured_at < ?",
                    (cutoff,),
                )
                return int(cur.rowcount or 0)

    def ingest_exit_usage(
        self,
        batch_id: str,
        records: List[UsageRecordInput | dict],
        date_utc: Optional[str] = None,
    ) -> Tuple[int, bool]:
        clean_batch_id = (batch_id or "").strip()
        if not clean_batch_id:
            raise ValueError("batch_id must be a non-empty string")
        resolved_date = _resolve_date_utc(date_utc)
        validated = [
            r if isinstance(r, UsageRecordInput) else UsageRecordInput.model_validate(r)
            for r in records
        ]
        now = _utc_now()
        now_iso = now.isoformat()
        prune_cutoff = (now - timedelta(days=_BATCH_RETENTION_DAYS)).isoformat()

        with self._get_telemetry_conn() as tconn:
            with self._immediate_txn(tconn):
                existing = tconn.execute(
                    "SELECT 1 FROM backbone_usage_batches WHERE batch_id = ?",
                    (clean_batch_id,),
                ).fetchone()
                if existing is not None:
                    return (0, True)

                tconn.execute(
                    "INSERT INTO backbone_usage_batches (batch_id, ingested_at, record_count) VALUES (?, ?, ?)",
                    (clean_batch_id, now_iso, len(validated)),
                )
                tconn.execute(
                    "DELETE FROM backbone_usage_batches WHERE ingested_at < ?",
                    (prune_cutoff,),
                )
                if validated:
                    params = [
                        (
                            resolved_date,
                            rec.exit_node,
                            rec.entry_id,
                            int(rec.bytes_in),
                            int(rec.bytes_out),
                            int(rec.connections),
                            now_iso,
                        )
                        for rec in validated
                    ]
                    tconn.executemany(_USAGE_UPSERT_SQL, params)
        return (len(validated), False)

    def record_gateway_exit_usage(
        self,
        rows: List[Tuple[Any, ...]],
        date_utc: Optional[str] = None,
    ) -> int:
        if not rows:
            return 0
        resolved_date = _resolve_date_utc(date_utc)
        now_iso = _utc_now().isoformat()
        params: List[Tuple[str, str, str, int, int, int, str]] = []
        for row in rows:
            if len(row) == 4:
                exit_node, bytes_in, bytes_out, connections = row
                entry_id = "gateway"
            elif len(row) == 5:
                exit_node, bytes_in, bytes_out, connections, raw_entry_id = row
                entry_id = str(raw_entry_id or "").strip()
                if not entry_id:
                    raise ValueError("entry_id must be non-empty")
            else:
                raise ValueError("gateway exit usage row must have 4 or 5 elements")
            clean_exit = str(exit_node or "").strip()
            if not clean_exit:
                raise ValueError("exit_node must be non-empty")
            b_in = int(bytes_in)
            b_out = int(bytes_out)
            conns = int(connections)
            if b_in < 0 or b_out < 0 or conns < 0:
                raise ValueError("usage counters must be non-negative")
            params.append((resolved_date, clean_exit, entry_id, b_in, b_out, conns, now_iso))

        with self._get_telemetry_conn() as tconn:
            with self._immediate_txn(tconn):
                tconn.executemany(_USAGE_UPSERT_SQL, params)
        return len(params)

    def get_exit_usage_summary(
        self,
        date_utc: Optional[str] = None,
        entry_id: Optional[str] = None,
        exit_node: Optional[str] = None,
        limit: int = 200,
    ) -> UsageSummaryResponse:
        resolved_date = _resolve_date_utc(date_utc)
        bounded_limit = max(1, min(int(limit), 2000))
        clauses = ["date_utc = ?"]
        params: List[Any] = [resolved_date]
        if entry_id:
            clauses.append("entry_id = ?")
            params.append(entry_id.strip())
        if exit_node:
            clauses.append("exit_node = ?")
            params.append(exit_node.strip())
        where_sql = " AND ".join(clauses)

        with self._get_telemetry_conn() as tconn:
            totals = tconn.execute(
                f"""
                SELECT
                    COALESCE(SUM(bytes_in), 0) AS total_bytes_in,
                    COALESCE(SUM(bytes_out), 0) AS total_bytes_out,
                    COALESCE(SUM(connections), 0) AS total_connections
                FROM backbone_exit_usage
                WHERE {where_sql}
                """,
                params,
            ).fetchone()
            row_items = tconn.execute(
                f"""
                SELECT date_utc, exit_node, entry_id, bytes_in, bytes_out, connections, updated_at
                FROM backbone_exit_usage
                WHERE {where_sql}
                ORDER BY (bytes_in + bytes_out) DESC, exit_node ASC, entry_id ASC
                LIMIT ?
                """,
                [*params, bounded_limit],
            ).fetchall()

        return UsageSummaryResponse(
            date_utc=resolved_date,
            total_bytes_in=int(totals["total_bytes_in"]),
            total_bytes_out=int(totals["total_bytes_out"]),
            total_connections=int(totals["total_connections"]),
            rows=[ExitUsageRow.model_validate(dict(r)) for r in row_items],
        )

    def get_backbone_reconcile(
        self,
        date_utc: Optional[str] = None,
        drift_threshold: float = 0.05,
        scope: str = "backbone",
        min_drift_bytes: int = 0,
    ) -> ReconcileResponse:
        if scope not in ("backbone", "all"):
            raise ValueError("scope must be 'backbone' or 'all'")
        resolved_date = _resolve_date_utc(date_utc)
        threshold = float(drift_threshold)
        with self._get_telemetry_conn() as tconn:
            rows = tconn.execute(
                """
                SELECT exit_node, entry_id, bytes_in, bytes_out, connections
                FROM backbone_exit_usage
                WHERE date_utc = ?
                """,
                (resolved_date,),
            ).fetchall()

        entry_agg: Dict[str, Dict[str, int]] = {}
        for row in rows:
            eid = row["entry_id"]
            b_in = int(row["bytes_in"])
            b_out = int(row["bytes_out"])
            conns = int(row["connections"])
            e_bucket = entry_agg.setdefault(
                eid, {"bytes_in": 0, "bytes_out": 0, "connections": 0}
            )
            e_bucket["bytes_in"] += b_in
            e_bucket["bytes_out"] += b_out
            e_bucket["connections"] += conns

        has_attributed_gateway = any(eid.startswith("gateway:") for eid in entry_agg)
        reconcile_scope = "all" if scope == "all" else "backbone"

        if has_attributed_gateway:
            gateway_matched_entries = {
                eid[len("gateway:"):]
                for eid in entry_agg
                if eid.startswith("gateway:") and eid != "gateway:api"
            }
            non_backbone_gateway_bytes = sum(
                vals["bytes_in"] + vals["bytes_out"]
                for eid, vals in entry_agg.items()
                if eid in ("gateway:api", "gateway")
            )
            direct_exit_ingress_bytes = sum(
                vals["bytes_in"] + vals["bytes_out"]
                for eid, vals in entry_agg.items()
                if not (eid == "gateway" or eid.startswith("gateway:"))
                and eid not in gateway_matched_entries
            )
        else:
            gateway_matched_entries = set()
            non_backbone_gateway_bytes = 0
            direct_exit_ingress_bytes = 0

        ingress_in = 0
        ingress_out = 0
        exit_in = 0
        exit_out = 0
        exit_agg: Dict[str, Dict[str, int]] = {}

        def _exit_bucket(enode: str) -> Dict[str, int]:
            return exit_agg.setdefault(
                enode,
                {
                    "ingress_bytes_in": 0,
                    "ingress_bytes_out": 0,
                    "exit_bytes_in": 0,
                    "exit_bytes_out": 0,
                },
            )

        paired_only = (scope == "backbone") and has_attributed_gateway
        for row in rows:
            eid = row["entry_id"]
            enode = row["exit_node"]
            b_in = int(row["bytes_in"])
            b_out = int(row["bytes_out"])

            if not paired_only:
                x_bucket = _exit_bucket(enode)
                if eid == "gateway" or eid.startswith("gateway:"):
                    exit_in += b_in
                    exit_out += b_out
                    x_bucket["exit_bytes_in"] += b_in
                    x_bucket["exit_bytes_out"] += b_out
                else:
                    ingress_in += b_in
                    ingress_out += b_out
                    x_bucket["ingress_bytes_in"] += b_in
                    x_bucket["ingress_bytes_out"] += b_out
            else:
                if eid.startswith("gateway:") and eid != "gateway:api":
                    exit_in += b_in
                    exit_out += b_out
                    x_bucket = _exit_bucket(enode)
                    x_bucket["exit_bytes_in"] += b_in
                    x_bucket["exit_bytes_out"] += b_out
                elif eid in gateway_matched_entries:
                    ingress_in += b_in
                    ingress_out += b_out
                    x_bucket = _exit_bucket(enode)
                    x_bucket["ingress_bytes_in"] += b_in
                    x_bucket["ingress_bytes_out"] += b_out

        ingress_total = ingress_in + ingress_out
        exit_total = exit_in + exit_out
        drift_bytes = ingress_total - exit_total
        max_total = max(ingress_total, exit_total)
        drift_ratio = 0.0 if max_total == 0 else round(abs(drift_bytes) / max(max_total, 1), 6)
        alert = max_total > 0 and abs(drift_bytes) >= max(0, int(min_drift_bytes)) and drift_ratio > threshold

        by_entry = [
            ReconcileEntrySummary(
                entry_id=eid,
                bytes_in=vals["bytes_in"],
                bytes_out=vals["bytes_out"],
                total_bytes=vals["bytes_in"] + vals["bytes_out"],
                connections=vals["connections"],
            )
            for eid, vals in entry_agg.items()
        ]
        by_entry.sort(key=lambda item: (-item.total_bytes, item.entry_id))

        by_exit: List[ReconcileExitSummary] = []
        for enode, vals in exit_agg.items():
            ing_tot = vals["ingress_bytes_in"] + vals["ingress_bytes_out"]
            ext_tot = vals["exit_bytes_in"] + vals["exit_bytes_out"]
            node_drift = ing_tot - ext_tot
            node_max = max(ing_tot, ext_tot)
            node_ratio = 0.0 if node_max == 0 else round(abs(node_drift) / max(node_max, 1), 6)
            by_exit.append(
                ReconcileExitSummary(
                    exit_node=enode,
                    ingress_bytes_in=vals["ingress_bytes_in"],
                    ingress_bytes_out=vals["ingress_bytes_out"],
                    ingress_total_bytes=ing_tot,
                    exit_bytes_in=vals["exit_bytes_in"],
                    exit_bytes_out=vals["exit_bytes_out"],
                    exit_total_bytes=ext_tot,
                    drift_bytes=node_drift,
                    drift_ratio=node_ratio,
                )
            )
        by_exit.sort(key=lambda item: (-max(item.ingress_total_bytes, item.exit_total_bytes), item.exit_node))

        return ReconcileResponse(
            date_utc=resolved_date,
            reconcile_scope=reconcile_scope,
            ingress_bytes_in=ingress_in,
            ingress_bytes_out=ingress_out,
            ingress_total_bytes=ingress_total,
            exit_bytes_in=exit_in,
            exit_bytes_out=exit_out,
            exit_total_bytes=exit_total,
            non_backbone_gateway_bytes=non_backbone_gateway_bytes,
            direct_exit_ingress_bytes=direct_exit_ingress_bytes,
            drift_bytes=drift_bytes,
            drift_ratio=drift_ratio,
            drift_threshold=threshold,
            alert=alert,
            by_entry=by_entry,
            by_exit=by_exit,
        )

    def get_backbone_metrics_summary(self) -> Dict[str, Any]:
        now = _utc_now()
        cutoff = (now - timedelta(seconds=publish_ttl_seconds())).isoformat()
        now_iso = now.isoformat()
        with self._get_conn() as conn:
            entries_total = int(conn.execute("SELECT COUNT(*) FROM backbone_entries").fetchone()[0])
            entries_published = int(
                conn.execute(
                    """
                    SELECT COUNT(*) FROM backbone_entries
                    WHERE enabled = 1
                      AND health IN ('healthy', 'degraded')
                      AND health_checked_at > ?
                      AND health_checked_at <= ?
                    """,
                    (cutoff, now_iso),
                ).fetchone()[0]
            )
            latency_pairs = int(
                conn.execute("SELECT COUNT(*) FROM backbone_latency_matrix").fetchone()[0]
            )

        with self._get_telemetry_conn() as tconn:
            usage_rows = tconn.execute(
                """
                SELECT
                    entry_id,
                    COALESCE(SUM(bytes_in), 0) AS bytes_in,
                    COALESCE(SUM(bytes_out), 0) AS bytes_out
                FROM backbone_exit_usage
                GROUP BY entry_id
                ORDER BY entry_id ASC
                """
            ).fetchall()

        return {
            "entries_total": entries_total,
            "entries_published": entries_published,
            "latency_pairs": latency_pairs,
            "exit_bytes_by_entry": [
                {
                    "entry_id": r["entry_id"],
                    "bytes_in": int(r["bytes_in"]),
                    "bytes_out": int(r["bytes_out"]),
                }
                for r in usage_rows
            ],
        }
