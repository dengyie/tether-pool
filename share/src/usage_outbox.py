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
import secrets
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional

import store_io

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
        api_base=(source.get("IP_POOL_BACKBONE_API_BASE", "http://127.0.0.1:9100").strip().rstrip("/")),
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
        try:
            up = int(item.get("up", 0) or 0)
            down = int(item.get("down", 0) or 0)
        except (TypeError, ValueError):
            continue
        if not user or up < 0 or down < 0 or up > MAX_BATCH_BYTES or down > MAX_BATCH_BYTES:
            continue
        if up or down:
            normalized.append({"user": user, "up": up, "down": down})
    return sorted(normalized, key=lambda row: (str(row["user"]), int(row["up"]), int(row["down"])))


def deterministic_batch_id(node: str, updates: Iterable[Mapping[str, Any]], source_batch_id: Optional[str] = None) -> str:
    """Derive a stable id from the source ingest identity and normalized bytes."""
    normalized = _normalized_updates(updates)
    source = str(source_batch_id or "").strip()
    if not source:
        # Optional upstream batch IDs must not collapse distinct valid reports.
        # This generated identity is persisted with the outbox file and reused
        # for every retry of that file.
        source = "generated-" + secrets.token_hex(16)
    raw = json.dumps(
        {"node": str(node).strip(), "source": source, "updates": normalized},
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return "share-" + hashlib.sha256(raw).hexdigest()[:48]


def _aggregate_record(node: str, updates: list[dict[str, int | str]]) -> Optional[dict[str, Any]]:
    if not updates:
        return None
    bytes_out = sum(int(row["up"]) for row in updates)
    bytes_in = sum(int(row["down"]) for row in updates)
    return {
        "exit_node": f"ingress:{str(node).strip()}",
        "bytes_in": bytes_in,
        "bytes_out": bytes_out,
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
) -> Optional[Path]:
    """Best-effort enqueue hook; quota writes must never fail because of it."""
    if not enabled():
        return None
    try:
        return enqueue(config(state_dir).directory, node, updates, source_batch_id=source_batch_id)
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
            if not isinstance(payload, dict) or not isinstance(payload.get("batch_id"), str):
                skipped += 1
                continue
            response = sender(cfg, payload)
            path.unlink()
            if isinstance(response, Mapping) and response.get("duplicate") is True:
                skipped += 1
            else:
                delivered += 1
        except (OSError, ValueError, TypeError, urllib.error.URLError) as exc:
            LOGGER.warning("usage outbox delivery deferred for %s: %s", path.name, exc)
    return FlushResult(len(files), delivered, max(0, len(files) - delivered - skipped), skipped)
