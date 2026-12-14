"""Opt-in share-to-pool usage outbox.

Share's users.json remains the billing authority.  The outbox is written only
after a local ingest succeeds, and network failures leave the batch on disk for
later retry.  Files are independent durable batches so a process restart cannot
lose an accepted usage report.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional

import store_io

_SHARED_ROOT = Path(__file__).resolve().parents[2] / "shared"
if _SHARED_ROOT.is_dir() and str(_SHARED_ROOT) not in sys.path:
    sys.path.insert(0, str(_SHARED_ROOT))

try:
    from mango_shared.bytes_dir import usage_payload as _shared_usage_payload
except ImportError:
    def _shared_usage_payload(up: int, down: int) -> dict[str, int]:
        if isinstance(up, bool) or isinstance(down, bool):
            raise TypeError("byte counts must be integers")
        if not isinstance(up, int) or not isinstance(down, int):
            raise TypeError("byte counts must be integers")
        if up < 0 or down < 0:
            raise ValueError("byte counts must be non-negative")
        return {"bytes_out": up, "bytes_in": down}

LOGGER = logging.getLogger("mango-share.usage-outbox")
MAX_BATCH_BYTES = 10**13


@dataclass(frozen=True)
class OutboxConfig:
    enabled: bool
    directory: Path
    api_base: str
    token: str
    timeout: float = 5.0


@dataclass(frozen=True)
class FlushResult:
    attempted: int
    delivered: int
    pending: int
    skipped: int = 0


def enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    """Return true only for the explicit opt-in value ``1``."""
    source = os.environ if env is None else env
    return source.get("SHARE_USAGE_OUTBOX", "") == "1"


def config(state_dir: Path, env: Optional[Mapping[str, str]] = None) -> OutboxConfig:
    source = os.environ if env is None else env
    raw_dir = source.get("SHARE_USAGE_OUTBOX_DIR", "").strip()
    directory = Path(raw_dir) if raw_dir else state_dir / "usage-outbox"
    try:
        timeout = max(0.5, min(float(source.get("SHARE_USAGE_OUTBOX_TIMEOUT", "5")), 30.0))
    except (TypeError, ValueError):
        timeout = 5.0
    return OutboxConfig(
        enabled=source.get("SHARE_USAGE_OUTBOX", "") == "1",
        directory=directory,
        api_base=(
            source.get("IP_POOL_BACKBONE_API_BASE", "").strip()
            or source.get("SHARE_BACKBONE_API_BASE", "").strip()
            or "http://127.0.0.1:9100"
        ).rstrip("/"),
        token=(source.get("IP_POOL_BACKBONE_TOKEN", "").strip()
               or source.get("SHARE_BACKBONE_TOKEN", "").strip()),
        timeout=timeout,
    )


def _normalized_updates(updates: Iterable[Mapping[str, Any]]) -> list[dict[str, int | str]]:
    normalized: list[dict[str, int | str]] = []
    for item in updates:
        if not isinstance(item, Mapping):
            continue
        user = str(item.get("user", "")).strip().lower()
        raw_up = item.get("up", 0)
        raw_down = item.get("down", 0)
        if isinstance(raw_up, bool) or isinstance(raw_down, bool):
            continue
        if raw_up is None:
            raw_up = 0
        if raw_down is None:
            raw_down = 0
        if not isinstance(raw_up, int) or not isinstance(raw_down, int):
            continue
        if not user or raw_up < 0 or raw_down < 0 or raw_up > MAX_BATCH_BYTES or raw_down > MAX_BATCH_BYTES:
            continue
        if raw_up or raw_down:
            normalized.append({"user": user, "up": raw_up, "down": raw_down})
    return sorted(normalized, key=lambda row: (str(row["user"]), int(row["up"]), int(row["down"])))


def allowed_backbone_entries(
    state_dir: Path,
    env: Optional[Mapping[str, str]] = None,
) -> Optional[set[str]]:
    """Return known Backbone entry IDs for outbox filtering, or None when unconfigured."""
    source = os.environ if env is None else env
    raw_allowed = str(source.get("SHARE_USAGE_OUTBOX_ALLOWED_ENTRIES") or "").strip()
    if raw_allowed:
        explicit = {item.strip() for item in raw_allowed.split(",") if item.strip()}
        if explicit:
            return explicit
    manifest_path = state_dir / "backbone" / "backbone-ingress.json"
    if manifest_path.is_file():
        try:
            doc = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            doc = None
        entries = doc.get("entries") if isinstance(doc, dict) else None
        if isinstance(entries, list):
            return {
                str(e.get("entry_id")).strip()
                for e in entries
                if isinstance(e, Mapping) and isinstance(e.get("entry_id"), str) and e.get("entry_id").strip()
            }
    if source.get("SHARE_BACKBONE_INGRESS", "") == "1":
        return set()
    return None


def should_enqueue_node(
    state_dir: Path,
    node: str,
    *,
    env: Optional[Mapping[str, str]] = None,
    allowed_entries: Optional[set[str]] = None,
) -> bool:
    clean_node = str(node or "").strip()
    if not clean_node:
        return False
    allowed = allowed_entries if allowed_entries is not None else allowed_backbone_entries(state_dir, env=env)
    if allowed is not None:
        return clean_node in allowed
    return clean_node != "tebi-relay"


def deterministic_batch_id(node: str, updates: Iterable[Mapping[str, Any]], source_batch_id: Optional[str] = None) -> str:
    """Derive a stable id from the source ingest identity and normalized bytes."""
    normalized = _normalized_updates(updates)
    source = str(source_batch_id or "").strip()
    if not source:
        source = "legacy"
    raw = json.dumps(
        {"node": str(node).strip(), "source": source, "updates": normalized},
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return "share-" + hashlib.sha256(raw).hexdigest()[:48]


def _aggregate_record(node: str, updates: list[dict[str, int | str]]) -> Optional[dict[str, Any]]:
    if not updates:
        return None
    total_up = sum(int(row["up"]) for row in updates)
    total_down = sum(int(row["down"]) for row in updates)
    return {
        "exit_node": f"ingress:{str(node).strip()}",
        **_shared_usage_payload(total_up, total_down),
        "connections": len(updates),
        "entry_id": str(node).strip(),
    }


def enqueue(
    directory: Path,
    node: str,
    updates: Iterable[Mapping[str, Any]],
    *,
    source_batch_id: Optional[str] = None,
    now: Optional[int] = None,
) -> Optional[Path]:
    """Atomically persist one aggregate pool batch; return None for no bytes."""
    normalized = _normalized_updates(updates)
    record = _aggregate_record(node, normalized)
    if record is None:
        return None
    batch_id = deterministic_batch_id(node, normalized, source_batch_id)
    payload = {
        "batch_id": batch_id,
        "date_utc": time.strftime("%Y-%m-%d", time.gmtime(int(now or time.time()))),
        "records": [record],
    }
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"{batch_id}.json"
    store_io.atomic_write_text(
        target,
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n",
        mode=0o640,
        preserve_owner=True,
        fsync=True,
        prefix=".usage-outbox-",
    )
    return target


def enqueue_after_ingest(
    state_dir: Path,
    node: str,
    updates: Iterable[Mapping[str, Any]],
    source_batch_id: Optional[str],
    *,
    now: Optional[int] = None,
    allowed_entries: Optional[set[str]] = None,
) -> Optional[Path]:
    """Best-effort enqueue hook; quota writes must never fail because of it."""
    if not enabled():
        return None
    if not should_enqueue_node(state_dir, node, allowed_entries=allowed_entries):
        return None
    try:
        return enqueue(
            config(state_dir).directory,
            node,
            updates,
            source_batch_id=source_batch_id,
            now=now,
        )
    except OSError as exc:
        LOGGER.warning("usage outbox write failed: %s", exc)
        return None


def _post_payload(cfg: OutboxConfig, payload: dict[str, Any]) -> dict[str, Any]:
    if not cfg.token:
        raise ValueError("IP_POOL_BACKBONE_TOKEN is not configured")
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    request = urllib.request.Request(
        f"{cfg.api_base}/v1/backbone/usage/ingest",
        data=body,
        method="POST",
        headers={"Authorization": f"Bearer {cfg.token}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=cfg.timeout) as response:
        if int(getattr(response, "status", 200)) >= 300:
            raise urllib.error.HTTPError(request.full_url, response.status, "pool rejected batch", response.headers, None)
        raw = response.read()
    if not raw:
        return {}
    parsed = json.loads(raw.decode("utf-8"))
    return parsed if isinstance(parsed, dict) else {}


def pending_files(directory: Path) -> list[Path]:
    return sorted(path for path in directory.glob("share-*.json") if path.is_file())


def stats(state_dir: Path, env: Optional[Mapping[str, str]] = None) -> dict[str, Any]:
    """Non-secret /health counters for pending and quarantined usage outbox batches."""
    cfg = config(state_dir, env=env)
    if not cfg.enabled:
        return {"enabled": False, "pending": 0, "quarantined": 0}
    try:
        pending = len(pending_files(cfg.directory))
    except OSError:
        pending = 0
    try:
        qdir = cfg.directory / "quarantine"
        quarantined = sum(1 for p in qdir.glob("share-*.json") if p.is_file()) if qdir.is_dir() else 0
    except OSError:
        quarantined = 0
    return {"enabled": True, "pending": pending, "quarantined": quarantined}


def _quarantine_batch(path: Path, reason: str) -> None:
    try:
        qdir = path.parent / "quarantine"
        qdir.mkdir(parents=True, exist_ok=True)
        path.replace(qdir / path.name)
    except OSError as exc:
        LOGGER.warning("usage outbox quarantine failed for %s (%s): %s", path.name, reason, exc)


def flush(cfg: OutboxConfig, post: Optional[Callable[[OutboxConfig, dict[str, Any]], None]] = None) -> FlushResult:
    """Deliver pending batches; failed files remain for the next attempt."""
    if not cfg.enabled:
        return FlushResult(0, 0, 0)
    try:
        files = pending_files(cfg.directory)
    except OSError:
        return FlushResult(0, 0, 0)
    delivered = 0
    skipped = 0
    sender = _post_payload if post is None else post
    for path in files:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            LOGGER.warning("usage outbox quarantined unreadable batch %s: %s", path.name, exc)
            _quarantine_batch(path, "unreadable")
            skipped += 1
            continue
        if not isinstance(payload, dict) or not isinstance(payload.get("batch_id"), str):
            LOGGER.warning("usage outbox quarantined malformed batch %s", path.name)
            _quarantine_batch(path, "malformed")
            skipped += 1
            continue
        try:
            response = sender(cfg, payload)
            path.unlink()
            if isinstance(response, Mapping) and response.get("duplicate") is True:
                skipped += 1
            else:
                delivered += 1
        except urllib.error.HTTPError as exc:
            if 400 <= int(exc.code) < 500 and int(exc.code) not in (408, 429):
                LOGGER.warning("usage outbox quarantined permanent HTTP %s for %s", exc.code, path.name)
                _quarantine_batch(path, f"http-{exc.code}")
                skipped += 1
            else:
                LOGGER.warning("usage outbox delivery deferred for %s: HTTP %s", path.name, exc.code)
        except (OSError, ValueError, TypeError, urllib.error.URLError) as exc:
            LOGGER.warning("usage outbox delivery deferred for %s: %s", path.name, exc)
    return FlushResult(len(files), delivered, max(0, len(files) - delivered - skipped), skipped)
