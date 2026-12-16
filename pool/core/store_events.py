"""
core/storage.py - SQLite storage engine for IP Pool System with Circuit Breaker support
"""

import sqlite3
import math
from typing import List, Optional, Dict, Tuple, Any, Iterable
from datetime import datetime, timedelta
from core.models import CircuitEvent, BatteryEventReport


def finite_latency_ms(raw: Any, *, non_negative: bool = False) -> Optional[float]:
    """Parse raw latency into a finite float, returning None for NaN/Inf/invalid values."""
    if raw is None or isinstance(raw, bool):
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(val):
        return None
    if non_negative and val < 0.0:
        return None
    return val


def finite_percentile(
    values: Iterable[Any],
    quantile: float,
    *,
    non_negative: bool = True,
    decimals: int = 1,
) -> Optional[float]:
    """Compute linear-interpolated percentile over finite values, or None when empty."""
    q = float(quantile)
    if not 0.0 <= q <= 1.0:
        raise ValueError(f"quantile must be in [0.0, 1.0], got {quantile!r}")
    cleaned = sorted(
        v
        for item in values
        if (v := finite_latency_ms(item, non_negative=non_negative)) is not None
    )
    if not cleaned:
        return None
    if len(cleaned) == 1:
        return round(cleaned[0], decimals)
    pos = q * (len(cleaned) - 1)
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return round(cleaned[lo], decimals)
    return round(cleaned[lo] + (cleaned[hi] - cleaned[lo]) * (pos - lo), decimals)


def summarize_latencies(
    values: Iterable[Any],
    *,
    non_negative: bool = True,
    decimals: int = 1,
) -> Tuple[Optional[float], Optional[float], Optional[float]]:
    """Return (avg_ms, p50_ms, p90_ms) over finite valid values, or (None, None, None)."""
    cleaned = sorted(
        v
        for item in values
        if (v := finite_latency_ms(item, non_negative=non_negative)) is not None
    )
    if not cleaned:
        return None, None, None
    avg_ms = round(sum(cleaned) / len(cleaned), decimals)
    return (
        avg_ms,
        finite_percentile(cleaned, 0.50, non_negative=non_negative, decimals=decimals),
        finite_percentile(cleaned, 0.90, non_negative=non_negative, decimals=decimals),
    )


class EventStore:
    """事件域: 断路事件与 battery 事件流水。"""

    def record_circuit_event(self, node_name: str, from_state: str, to_state: str, reason: str) -> CircuitEvent:
        now_str = datetime.now().isoformat()
        with self._get_conn() as conn:
            row = conn.execute("SELECT region FROM nodes WHERE name = ?", (node_name,)).fetchone()
            if row is not None:
                self._incr_circuit_transition(conn, row["region"] or "unknown", from_state, to_state)
        with self._get_telemetry_conn() as tconn:
            cur = tconn.execute("""
                INSERT INTO circuit_events (node_name, from_state, to_state, reason, created_at)
                VALUES (?, ?, ?, ?, ?)
            """, (node_name, from_state, to_state, reason, now_str))
            return CircuitEvent(
                id=cur.lastrowid,
                node_name=node_name,
                from_state=from_state,
                to_state=to_state,
                reason=reason,
                created_at=now_str
            )

    def list_circuit_events(self, limit: int = 50) -> List[CircuitEvent]:
        with self._get_telemetry_conn() as conn:
            rows = conn.execute("""
                SELECT id, node_name, from_state, to_state, reason, created_at
                FROM circuit_events
                ORDER BY id DESC LIMIT ?
            """, (limit,)).fetchall()
            return [
                CircuitEvent(
                    id=r["id"],
                    node_name=r["node_name"],
                    from_state=r["from_state"],
                    to_state=r["to_state"],
                    reason=r["reason"],
                    created_at=r["created_at"]
                )
                for r in rows
            ]

    def record_battery_event(self, report: BatteryEventReport) -> int:
        now_str = datetime.now().isoformat()
        with self._get_conn() as conn:
            cur = conn.execute("""
                INSERT INTO battery_events (account_id, node_name, event_type, target_service, created_at)
                VALUES (?, ?, ?, ?, ?)
            """, (report.account_id, report.node_name, report.event_type, report.target_service, now_str))
            return cur.lastrowid

    def list_battery_events(self, account_id: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
        query = "SELECT * FROM battery_events"
        params = []
        if account_id:
            query += " WHERE account_id = ?"
            params.append(account_id)
        query += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        with self._get_conn() as conn:
            rows = conn.execute(query, params).fetchall()
            return [dict(r) for r in rows]

    def prune_circuit_events(self, keep_days: int = 7) -> int:
        """Deletes circuit_events rows older than keep_days from cold telemetry DB."""
        cutoff = (datetime.now() - timedelta(days=keep_days)).isoformat()
        return self._chunked_prune_telemetry("circuit_events", "created_at", cutoff)

    def prune_battery_events(self, keep_days: int = 7) -> int:
        """Deletes battery_events rows older than keep_days (append-only table)."""
        cutoff = (datetime.now() - timedelta(days=keep_days)).isoformat()
        return self._chunked_prune("battery_events", "created_at", cutoff)

    def prune_event_tables(self, keep_days: int = 7) -> Dict[str, int]:
        """Applies the same retention window to every append-only event table.

        ban_events 固定 30 天窗 (归因审计数据, 不随 keep_days 收窄), 但始终在
        返回值里出现, 便于监控核对。
        """
        counts = {
            "probe_history": self.prune_probe_history(keep_days),
            "circuit_events": self.prune_circuit_events(keep_days),
            "battery_events": self.prune_battery_events(keep_days),
            "binding_changes": self.prune_binding_changes(keep_days),
            "ban_events": self.prune_ban_events(keep_days=30),
            "ip_cooldowns": self.prune_expired_cooldowns(),
        }
        if (counts["circuit_events"] + counts["probe_history"]) > 0:
            try:
                with self._get_telemetry_conn() as tconn:
                    row = tconn.execute("PRAGMA auto_vacuum;").fetchone()
                    if row is not None and int(row[0]) == 2:
                        tconn.execute("PRAGMA incremental_vacuum(2000);").fetchall()
                        tconn.execute("PRAGMA wal_checkpoint(PASSIVE);").fetchall()
            except sqlite3.OperationalError:
                pass
        return counts

    def get_telemetry_trends(
        self,
        hours: int = 24,
        bucket_minutes: int = 60,
        *,
        now: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """Aggregate probe_history & circuit_events into continuous local-time buckets."""
        h = max(1, min(168, int(hours)))
        bm = max(15, min(360, int(bucket_minutes)))
        ref_now = now if now is not None else datetime.now()
        if ref_now.tzinfo is not None:
            ref_now = ref_now.astimezone().replace(tzinfo=None)

        def _floor_to_bucket(dt: datetime) -> datetime:
            midnight = dt.replace(hour=0, minute=0, second=0, microsecond=0)
            total_mins = dt.hour * 60 + dt.minute
            return midnight + timedelta(minutes=(total_mins // bm) * bm)

        end_bucket = _floor_to_bucket(ref_now)
        start_dt = _floor_to_bucket(ref_now - timedelta(hours=h))
        bucket_delta = timedelta(minutes=bm)
        bucket_starts: List[datetime] = []
        cur = start_dt
        while cur <= end_bucket:
            bucket_starts.append(cur)
            cur += bucket_delta
        if not bucket_starts:
            bucket_starts = [end_bucket]

        n_buckets = len(bucket_starts)
        bucket_seconds = bm * 60
        sql_cutoff = start_dt.strftime("%Y-%m-%d")

        probe_total = [0] * n_buckets
        probe_ok = [0] * n_buckets
        bucket_lats: List[List[float]] = [[] for _ in range(n_buckets)]
        circuit_transitions = [0] * n_buckets
        circuit_opens = [0] * n_buckets

        def _parse_bucket_index(raw_ts: Any) -> Optional[int]:
            if not raw_ts:
                return None
            text = str(raw_ts).strip()
            if len(text) < 10:
                return None
            try:
                dt = datetime.fromisoformat(text[:19])
            except ValueError:
                return None
            if dt > ref_now:
                return None
            idx = int((dt - start_dt).total_seconds() // bucket_seconds)
            if 0 <= idx < n_buckets:
                return idx
            return None

        with self._get_telemetry_conn() as tconn:
            probe_rows = tconn.execute(
                "SELECT probed_at, success, latency_ms FROM probe_history WHERE probed_at >= ?",
                (sql_cutoff,),
            ).fetchall()
            circuit_rows = tconn.execute(
                "SELECT created_at, to_state FROM circuit_events WHERE created_at >= ?",
                (sql_cutoff,),
            ).fetchall()

        for row in probe_rows:
            idx = _parse_bucket_index(row["probed_at"])
            if idx is None:
                continue
            probe_total[idx] += 1
            if row["success"]:
                probe_ok[idx] += 1
                lat_f = finite_latency_ms(row["latency_ms"], non_negative=True)
                if lat_f is not None:
                    bucket_lats[idx].append(lat_f)

        for row in circuit_rows:
            idx = _parse_bucket_index(row["created_at"])
            if idx is None:
                continue
            circuit_transitions[idx] += 1
            if str(row["to_state"] or "").strip().lower() == "dead":
                circuit_opens[idx] += 1

        label_fmt = "%H:%M" if h <= 24 else "%m-%d %H:%M"
        labels = [dt.strftime(label_fmt) for dt in bucket_starts]
        health_rate_pct = [
            round((probe_ok[i] * 100.0) / probe_total[i], 1) if probe_total[i] > 0 else 0.0
            for i in range(n_buckets)
        ]
        avg_latency_ms = [
            round(sum(bucket_lats[i]) / len(bucket_lats[i]), 1) if bucket_lats[i] else 0.0
            for i in range(n_buckets)
        ]
        p50_latency_ms = [
            finite_percentile(bucket_lats[i], 0.50)
            for i in range(n_buckets)
        ]
        p90_latency_ms = [
            finite_percentile(bucket_lats[i], 0.90)
            for i in range(n_buckets)
        ]

        non_empty_health = [i for i in range(n_buckets) if probe_total[i] > 0]
        non_empty_lat = [i for i in range(n_buckets) if bucket_lats[i]]
        current_health = health_rate_pct[non_empty_health[-1]] if non_empty_health else 0.0
        delta_health = (
            round(health_rate_pct[non_empty_health[-1]] - health_rate_pct[non_empty_health[0]], 1)
            if non_empty_health
            else 0.0
        )
        current_lat = avg_latency_ms[non_empty_lat[-1]] if non_empty_lat else 0.0
        current_p50_lat = p50_latency_ms[non_empty_lat[-1]] if non_empty_lat else None
        current_p90_lat = p90_latency_ms[non_empty_lat[-1]] if non_empty_lat else None

        return {
            "labels": labels,
            "probe_total": probe_total,
            "probe_ok": probe_ok,
            "health_rate_pct": health_rate_pct,
            "avg_latency_ms": avg_latency_ms,
            "p50_latency_ms": p50_latency_ms,
            "p90_latency_ms": p90_latency_ms,
            "circuit_transitions": circuit_transitions,
            "circuit_opens": circuit_opens,
            "summary": {
                "hours": h,
                "bucket_minutes": bm,
                "current_health_rate_pct": current_health,
                "delta_health_rate_pct": delta_health,
                "current_avg_latency_ms": current_lat,
                "current_p50_latency_ms": current_p50_lat,
                "current_p90_latency_ms": current_p90_lat,
                "total_probes": sum(probe_total),
                "total_circuit_transitions": sum(circuit_transitions),
                "total_circuit_opens": sum(circuit_opens),
            },
        }
