"""Backbone ingress registry; uses StorageBase connections and write transactions."""

from datetime import datetime, timedelta, timezone

from core.backbone_models import BackboneEntry, EntryCreate, EntryHealthReport, PublicBackboneEntry

PUBLISH_TTL_SECONDS = 300
MAX_ENTRY_LIST_LIMIT = 500
_CONFIG_FIELDS = ("region", "mesh_ip", "protocol", "server", "port", "sni", "public_key", "short_id")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _bounded_limit(limit: int) -> int:
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_ENTRY_LIST_LIMIT:
        raise ValueError(f"limit must be between 1 and {MAX_ENTRY_LIST_LIMIT}")
    return limit


class EntryStore:
    @staticmethod
    def _row_to_entry(row) -> BackboneEntry:
        data = dict(row)
        data["enabled"] = bool(data["enabled"])
        return BackboneEntry.model_validate(data)

    def upsert_entry(self, entry: EntryCreate | dict) -> BackboneEntry:
        # Revalidate the configuration boundary even if handed a response model or
        # an unchecked model_construct instance. Health is never caller-controlled.
        payload = entry if isinstance(entry, dict) else entry.model_dump(include=set(EntryCreate.model_fields))
        config = EntryCreate.model_validate(payload)
        data = config.model_dump()
        with self._get_conn() as conn:
            with self._immediate_txn(conn):
                old = conn.execute("SELECT * FROM backbone_entries WHERE entry_id = ?", (config.entry_id,)).fetchone()
                now = utc_now().isoformat()
                changed = old is None or any(old[key] != data[key] for key in _CONFIG_FIELDS)
                health = "unprobed" if changed else old["health"]
                checked_at = None if changed else old["health_checked_at"]
                created_at = old["created_at"] if old else now
                conn.execute("""
                    INSERT INTO backbone_entries
                        (entry_id, region, mesh_ip, protocol, server, port, sni, public_key,
                         short_id, enabled, health, health_checked_at, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(entry_id) DO UPDATE SET
                        region=excluded.region, mesh_ip=excluded.mesh_ip, protocol=excluded.protocol,
                        server=excluded.server, port=excluded.port, sni=excluded.sni,
                        public_key=excluded.public_key, short_id=excluded.short_id,
                        enabled=excluded.enabled, health=excluded.health,
                        health_checked_at=excluded.health_checked_at, updated_at=excluded.updated_at
                """, (config.entry_id, *[data[key] for key in _CONFIG_FIELDS], int(config.enabled),
                      health, checked_at, created_at, now))
                row = conn.execute("SELECT * FROM backbone_entries WHERE entry_id = ?", (config.entry_id,)).fetchone()
        return self._row_to_entry(row)

    def get_entry(self, entry_id: str) -> BackboneEntry | None:
        with self._get_conn() as conn:
            row = conn.execute("SELECT * FROM backbone_entries WHERE entry_id = ?", (entry_id,)).fetchone()
        return self._row_to_entry(row) if row else None

    def list_entries(self, limit: int = 100) -> list[BackboneEntry]:
        with self._get_conn() as conn:
            rows = conn.execute("SELECT * FROM backbone_entries ORDER BY entry_id LIMIT ?", (_bounded_limit(limit),)).fetchall()
        return [self._row_to_entry(row) for row in rows]

    def delete_entry(self, entry_id: str) -> bool:
        with self._get_conn() as conn:
            return conn.execute("DELETE FROM backbone_entries WHERE entry_id = ?", (entry_id,)).rowcount > 0

    def report_entry_health(self, entry_id: str, report: EntryHealthReport | dict) -> BackboneEntry | None:
        payload = report if isinstance(report, dict) else report.model_dump()
        report = EntryHealthReport.model_validate(payload)
        with self._get_conn() as conn:
            with self._immediate_txn(conn):
                now = utc_now().isoformat()
                changed = conn.execute("""
                    UPDATE backbone_entries SET health=?, health_checked_at=?, updated_at=?
                    WHERE entry_id=?
                """, (report.health, now, now, entry_id)).rowcount
                row = conn.execute("SELECT * FROM backbone_entries WHERE entry_id=?", (entry_id,)).fetchone() if changed else None
        return self._row_to_entry(row) if row else None

    def list_public_entries(self, limit: int = 100) -> list[PublicBackboneEntry]:
        now = utc_now()
        cutoff = (now - timedelta(seconds=PUBLISH_TTL_SECONDS)).isoformat()
        with self._get_conn() as conn:
            rows = conn.execute("""
                SELECT entry_id, region, protocol, server, port, sni, public_key, short_id
                FROM backbone_entries
                WHERE enabled=1 AND health IN ('healthy', 'degraded')
                  AND health_checked_at > ? AND health_checked_at <= ?
                ORDER BY entry_id LIMIT ?
            """, (cutoff, now.isoformat(), _bounded_limit(limit))).fetchall()
        return [PublicBackboneEntry.model_validate(dict(row)) for row in rows]
