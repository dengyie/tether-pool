#!/usr/bin/env python3
"""Backbone ingress traffic JSONL -> /v1/backbone/usage/ingest bridge (Mango Backbone P2).

Tails a JSONL traffic ingest log incrementally using atomic (inode, offset) state
persistence, filters records to registered backbone entry IDs, aggregates per
(date_utc, entry_id) within each slice, and submits deterministic idempotent batches
to POST /v1/backbone/usage/ingest.

Pure Python stdlib (compatible with /usr/bin/python3 3.9+).

Env config:
  INGRESS_TRAFFIC_LOG         default /personal/sub-share/traffic-ingest.log
  INGRESS_BRIDGE_STATE_FILE   default /opt/ip-pool/data/ingress_bridge_state.json
  IP_POOL_BACKBONE_API_BASE   default http://127.0.0.1:9100
  IP_POOL_API_TOKEN           global API credential (preferred so /v1/entries works)
  IP_POOL_ADMIN_TOKEN         admin credential (works on /v1/entries & usage ingest)
  IP_POOL_BACKBONE_TOKEN      backbone credential (usable with --entries override)
  IP_POOL_SERVICE_TOKENS      comma-separated service=token pairs (uses 'backbone')
  IP_POOL_BACKBONE_TIMEOUT    HTTP timeout seconds, default 3.0

Exit codes:
  0  ingested cleanly (or no new complete lines / dry-run)
  1  usage ingest POST failed (cursor NOT advanced)
  2  configuration / entry-lookup / I/O error
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import errno
try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None  # type: ignore[assignment]
import hashlib
import json
import math
import os
from pathlib import Path
import sys
import tempfile
from typing import Any, Dict, List, Optional, Set, Tuple
import urllib.error
import urllib.request

DEFAULT_BASE = "http://127.0.0.1:9100"
DEFAULT_TIMEOUT = 3.0
DEFAULT_LOG_PATH = "/personal/sub-share/traffic-ingest.log"
DEFAULT_STATE_FILE = "/opt/ip-pool/data/ingress_bridge_state.json"
MAX_BATCH_SIZE = 500

_SHARED_ROOT = Path(__file__).resolve().parents[3] / "shared"
if _SHARED_ROOT.is_dir() and str(_SHARED_ROOT) not in sys.path:
    sys.path.insert(0, str(_SHARED_ROOT))

try:
    from mango_shared.bytes_dir import usage_payload as _shared_usage_payload
except ImportError:
    def _shared_usage_payload(up: int, down: int) -> Dict[str, int]:
        return {"bytes_out": int(up), "bytes_in": int(down)}


def _parse_service_tokens(raw: str) -> Dict[str, str]:
    tokens: Dict[str, str] = {}
    for pair in (raw or "").split(","):
        if "=" in pair:
            svc, tok = pair.split("=", 1)
            svc_s = svc.strip()
            tok_s = tok.strip()
            if svc_s and tok_s:
                tokens[svc_s] = tok_s
    return tokens


def resolve_token() -> str:
    """Discover bearer token from env without ever logging its value.

    Prefers API/ADMIN tokens so GET /v1/entries?limit=500 succeeds alongside
    POST /v1/backbone/usage/ingest, falling back to backbone service tokens
    (usable when --entries overrides entry discovery).
    """
    for key in ("IP_POOL_API_TOKEN", "IP_POOL_ADMIN_TOKEN", "IP_POOL_BACKBONE_TOKEN"):
        val = (os.environ.get(key) or "").strip()
        if val:
            return val
    svc_tokens = _parse_service_tokens(os.environ.get("IP_POOL_SERVICE_TOKENS", ""))
    return (svc_tokens.get("backbone") or "").strip()


def resolve_timeout(cli_timeout: Optional[float] = None) -> float:
    if cli_timeout is not None:
        return max(0.2, min(30.0, float(cli_timeout)))
    raw = os.environ.get("IP_POOL_BACKBONE_TIMEOUT", str(DEFAULT_TIMEOUT))
    try:
        val = float(raw)
    except ValueError:
        return DEFAULT_TIMEOUT
    return max(0.2, min(30.0, val))


def _request(
    url: str,
    token: str,
    timeout: float,
    payload: Optional[Dict[str, Any]] = None,
) -> Any:
    data = None
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(
        url,
        data=data,
        headers=headers,
        method="POST" if payload is not None else "GET",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        status = getattr(resp, "status", 200)
        if status < 200 or status >= 300:
            raise urllib.error.HTTPError(
                url, status, f"unexpected HTTP status {status}", resp.headers, None
            )
        raw = resp.read()
    return json.loads(raw.decode("utf-8")) if raw else None


def _resolve_allowed_entries(
    base: str, token: str, timeout: float, entries_arg: Optional[str]
) -> Set[str]:
    if entries_arg is not None:
        parsed = {item.strip() for item in entries_arg.split(",") if item.strip()}
        if not parsed:
            raise ValueError("--entries must contain at least one non-empty entry_id")
        return parsed

    entries = _request(f"{base}/v1/entries?limit=500", token, timeout)
    if not isinstance(entries, list):
        raise ValueError("unexpected response shape from /v1/entries")
    allowed: Set[str] = set()
    for item in entries:
        if not isinstance(item, dict):
            continue
        eid = str(item.get("entry_id") or "").strip()
        if eid:
            allowed.add(eid)
    return allowed


def _load_state(state_path: Path) -> Tuple[Optional[int], int]:
    if not state_path.exists():
        return None, 0
    try:
        raw = state_path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, ValueError) as exc:
        print(
            f"[bridge] warning: unreadable state file {state_path} ({exc}); resetting offset",
            file=sys.stderr,
        )
        return None, 0
    if not isinstance(data, dict):
        print(
            f"[bridge] warning: invalid state file {state_path}; resetting offset",
            file=sys.stderr,
        )
        return None, 0
    inode = data.get("inode")
    offset = data.get("offset")
    if (
        isinstance(inode, bool)
        or isinstance(offset, bool)
        or not isinstance(inode, int)
        or not isinstance(offset, int)
        or inode < 0
        or offset < 0
    ):
        print(
            f"[bridge] warning: invalid cursor fields in {state_path}; resetting offset",
            file=sys.stderr,
        )
        return None, 0
    return inode, offset


def _save_state_atomic(state_path: Path, inode: int, offset: int) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"inode": int(inode), "offset": int(offset)}, sort_keys=True) + "\n"
    fd, tmp_name = tempfile.mkstemp(
        prefix=".ingress_bridge_state_",
        suffix=".tmp",
        dir=str(state_path.parent),
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, state_path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _bridge_lock_path(state_path: Path) -> Path:
    return state_path.with_name(state_path.name + ".lock")


def _acquire_bridge_lock(state_path: Path) -> Optional[Any]:
    lock_path = _bridge_lock_path(state_path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_file = open(lock_path, "a+", encoding="utf-8")
    if fcntl is None:
        return lock_file
    try:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock_file.close()
        return None
    except OSError as exc:
        lock_file.close()
        if exc.errno in (errno.EAGAIN, errno.EACCES):
            return None
        raise
    return lock_file


def _parse_nonneg_int(value: Any) -> Optional[int]:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if value < 0:
        return None
    return value


def _parse_date_utc(value: Any) -> Optional[str]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    ts = float(value)
    if not math.isfinite(ts) or ts < 0:
        return None
    try:
        dt = datetime.fromtimestamp(ts, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None
    if dt.year < 1970 or dt.year > 9999:
        return None
    return dt.strftime("%Y-%m-%d")


def _read_complete_slice(
    log_path: Path, saved_inode: Optional[int], saved_offset: int
) -> Tuple[int, int, int, bytes, bool]:
    """Read complete newline-terminated bytes from log_path.

    Returns (inode, start_offset, end_offset, complete_bytes, was_reset).
    """
    with open(log_path, "rb") as handle:
        st = os.fstat(handle.fileno())
        current_inode = int(st.st_ino)
        file_size = int(st.st_size)

        was_reset = (
            saved_inode is None
            or saved_inode != current_inode
            or saved_offset < 0
            or file_size < saved_offset
        )
        start_offset = 0 if was_reset else saved_offset

        if file_size <= start_offset:
            return current_inode, start_offset, start_offset, b"", was_reset

        handle.seek(start_offset)
        raw_chunk = handle.read()

    last_nl = raw_chunk.rfind(b"\n")
    if last_nl < 0:
        return current_inode, start_offset, start_offset, b"", was_reset

    complete_bytes = raw_chunk[: last_nl + 1]
    end_offset = start_offset + len(complete_bytes)
    return current_inode, start_offset, end_offset, complete_bytes, was_reset


def _aggregate_slice(
    complete_bytes: bytes,
    allowed_entries: Set[str],
    start_offset: int,
) -> Tuple[Dict[str, Dict[str, Dict[str, int]]], int, int, int, Dict[str, str], Dict[str, Dict[str, Any]]]:
    """Parse complete lines and aggregate usage per (date_utc, entry_id).

    Returns (grouped_by_date, matched_lines, skipped_non_backbone, malformed_lines, day_digests).
    """
    grouped: Dict[str, Dict[str, Dict[str, int]]] = {}
    day_hashers: Dict[str, Any] = {}
    matched_lines = 0
    skipped_non_backbone = 0
    malformed_lines = 0
    identified_batches: Dict[str, Dict[str, Any]] = {}

    cursor = start_offset
    for raw_line in complete_bytes.splitlines(keepends=True):
        line_offset = cursor
        cursor += len(raw_line)
        try:
            text = raw_line.decode("utf-8").strip()
        except UnicodeDecodeError:
            malformed_lines += 1
            print(
                f"[bridge] warning: skipping non-UTF-8 line at byte offset {line_offset}",
                file=sys.stderr,
            )
            continue
        if not text:
            continue

        try:
            obj = json.loads(text)
        except ValueError:
            malformed_lines += 1
            print(
                f"[bridge] warning: skipping malformed JSON line at byte offset {line_offset}",
                file=sys.stderr,
            )
            continue

        if not isinstance(obj, dict):
            malformed_lines += 1
            print(
                f"[bridge] warning: skipping non-object JSON line at byte offset {line_offset}",
                file=sys.stderr,
            )
            continue

        raw_node = obj.get("node")
        if not isinstance(raw_node, str) or not raw_node.strip():
            malformed_lines += 1
            print(
                f"[bridge] warning: skipping line missing valid 'node' at byte offset {line_offset}",
                file=sys.stderr,
            )
            continue

        entry_id = raw_node.strip()
        if entry_id not in allowed_entries:
            skipped_non_backbone += 1
            continue

        up = _parse_nonneg_int(obj.get("up"))
        down = _parse_nonneg_int(obj.get("down"))
        date_utc = _parse_date_utc(obj.get("at"))
        if up is None or down is None or date_utc is None:
            malformed_lines += 1
            print(
                f"[bridge] warning: skipping invalid metrics/timestamp at byte offset {line_offset}",
                file=sys.stderr,
            )
            continue

        raw_batch_id = obj.get("batch_id")
        if isinstance(raw_batch_id, str) and raw_batch_id.strip().startswith("share-"):
            batch_id = raw_batch_id.strip()
            batch = identified_batches.setdefault(
                batch_id,
                {"date_utc": date_utc, "records": {}},
            )
            batch["date_utc"] = date_utc
            batch_record = batch["records"].setdefault(
                entry_id,
                {"exit_node": f"ingress:{entry_id}", **_shared_usage_payload(0, 0),
                 "connections": 0, "entry_id": entry_id},
            )
            merged = _shared_usage_payload(up, down)
            batch_record["bytes_in"] += merged["bytes_in"]
            batch_record["bytes_out"] += merged["bytes_out"]
            batch_record["connections"] += 1
        else:
            day_bucket = grouped.setdefault(date_utc, {})
            rec = day_bucket.setdefault(
                entry_id, {"bytes_in": 0, "bytes_out": 0, "connections": 0}
            )
            # Match gateway/relay.py direction semantics: bytes_in=downlink, bytes_out=uplink.
            rec["bytes_in"] += down
            rec["bytes_out"] += up
            rec["connections"] += 1
        if not (isinstance(raw_batch_id, str) and raw_batch_id.strip().startswith("share-")):
            day_hashers.setdefault(date_utc, hashlib.sha256()).update(
                f"{line_offset}:".encode("ascii") + raw_line
            )
        matched_lines += 1

    day_digests: Dict[str, str] = {
        d: h.hexdigest() for d, h in day_hashers.items()
    }
    return grouped, matched_lines, skipped_non_backbone, malformed_lines, day_digests, identified_batches


def _build_batch_payloads(
    grouped: Dict[str, Dict[str, Dict[str, int]]],
    inode: int,
    start_offset: int,
    end_offset: int,
    complete_bytes: bytes,
    day_digests: Optional[Dict[str, str]] = None,
    identified_batches: Optional[Dict[str, Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    payloads: List[Dict[str, Any]] = []
    if identified_batches:
        payloads.extend([
            {
                "batch_id": batch_id,
                "date_utc": batch["date_utc"],
                "records": [batch["records"][key] for key in sorted(batch["records"])],
            }
            for batch_id, batch in sorted(identified_batches.items())
        ])
    if not grouped:
        return payloads

    fallback_sha: Optional[str] = None
    for date_utc in sorted(grouped.keys()):
        if day_digests is not None and date_utc in day_digests:
            day_sha = day_digests[date_utc]
        else:
            if fallback_sha is None:
                fallback_sha = hashlib.sha256(complete_bytes).hexdigest()
            day_sha = fallback_sha
        digest = hashlib.sha256(
            f"{inode}:{start_offset}:{date_utc}:{day_sha}".encode("utf-8")
        ).hexdigest()[:24]
        day_bucket = grouped[date_utc]
        records = [
            {
                "exit_node": f"ingress:{entry_id}",
                **_shared_usage_payload(vals["bytes_out"], vals["bytes_in"]),
                "connections": vals["connections"],
                "entry_id": entry_id,
            }
            for entry_id, vals in sorted(day_bucket.items())
        ]
        base_batch_id = f"bridge-{date_utc}-{digest}"
        for chunk_idx, pos in enumerate(range(0, len(records), MAX_BATCH_SIZE)):
            chunk = records[pos : pos + MAX_BATCH_SIZE]
            batch_id = base_batch_id if chunk_idx == 0 else f"{base_batch_id}-c{chunk_idx}"
            payloads.append(
                {
                    "batch_id": batch_id,
                    "date_utc": date_utc,
                    "records": chunk,
                }
            )
    return payloads


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Bridge ingress traffic JSONL logs to /v1/backbone/usage/ingest."
    )
    parser.add_argument(
        "--log-path",
        default=None,
        help=f"JSONL traffic log path (default: INGRESS_TRAFFIC_LOG or {DEFAULT_LOG_PATH}).",
    )
    parser.add_argument(
        "--state-file",
        default=None,
        help=f"Cursor state JSON path (default: INGRESS_BRIDGE_STATE_FILE or {DEFAULT_STATE_FILE}).",
    )
    parser.add_argument(
        "--entries",
        default=None,
        help="Comma-separated allowed backbone entry_ids (overrides GET /v1/entries?limit=500).",
    )
    parser.add_argument(
        "--api-base",
        default=None,
        help=f"Control plane base URL (default: IP_POOL_BACKBONE_API_BASE or {DEFAULT_BASE}).",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=None,
        help="HTTP timeout in seconds (default: IP_POOL_BACKBONE_TIMEOUT or 3.0).",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Execute a single pass and exit (default behavior).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Parse and print batches without posting or advancing state.",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    if os.environ.get("IP_POOL_BRIDGE_QUIET_DEPRECATION", "").strip() != "1":
        print(
            "[bridge] DEPRECATED: share usage outbox is the preferred push path; "
            "keep this bridge during the Phase 2 transition and disable it before "
            "enabling outbox delivery unless both paths share the same batch IDs.",
            file=sys.stderr,
        )
    parser = build_parser()
    args = parser.parse_args(argv)

    log_path = Path(
        args.log_path or os.environ.get("INGRESS_TRAFFIC_LOG") or DEFAULT_LOG_PATH
    )
    state_path = Path(
        args.state_file or os.environ.get("INGRESS_BRIDGE_STATE_FILE") or DEFAULT_STATE_FILE
    )
    base = (
        args.api_base or os.environ.get("IP_POOL_BACKBONE_API_BASE") or DEFAULT_BASE
    ).rstrip("/")
    timeout = resolve_timeout(args.timeout)

    token = resolve_token()
    needs_http = not (args.dry_run and args.entries is not None)
    if needs_http and not token:
        print(
            "Error: set IP_POOL_API_TOKEN, IP_POOL_ADMIN_TOKEN, "
            "IP_POOL_BACKBONE_TOKEN, or IP_POOL_SERVICE_TOKENS=backbone=...",
            file=sys.stderr,
        )
        return 2

    lock_file: Optional[Any] = None
    if not args.dry_run:
        lock_path = _bridge_lock_path(state_path)
        try:
            lock_file = _acquire_bridge_lock(state_path)
        except OSError as exc:
            print(f"Error: cannot acquire bridge lock {lock_path}: {exc}", file=sys.stderr)
            return 2
        if lock_file is None:
            print(f"[bridge] another instance holds lock ({lock_path}); skipping")
            return 0

    try:
        try:
            allowed_entries = _resolve_allowed_entries(base, token, timeout, args.entries)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            print(f"Error: cannot resolve allowed entries from {base}: {exc}", file=sys.stderr)
            return 2

        if not log_path.exists():
            print(f"[bridge] log file missing ({log_path}); nothing to ingest")
            return 0

        saved_inode, saved_offset = _load_state(state_path)
        try:
            current_inode, start_offset, end_offset, complete_bytes, was_reset = _read_complete_slice(
                log_path, saved_inode, saved_offset
            )
        except OSError as exc:
            print(f"Error: cannot read traffic log {log_path}: {exc}", file=sys.stderr)
            return 2

        if end_offset == start_offset:
            if args.dry_run:
                print(
                    json.dumps(
                        {
                            "dry_run": True,
                            "log_path": str(log_path),
                            "inode": current_inode,
                            "start_offset": start_offset,
                            "end_offset": end_offset,
                            "batches": [],
                        },
                        indent=2,
                    )
                )
                return 0
            if was_reset and saved_inode is not None:
                _save_state_atomic(state_path, current_inode, start_offset)
            print(
                f"[bridge] no new complete lines (inode={current_inode}, offset={start_offset})"
            )
            return 0

        grouped, matched_lines, skipped_non_backbone, malformed_lines, day_digests, identified_batches = _aggregate_slice(
            complete_bytes, allowed_entries, start_offset
        )
        payloads = _build_batch_payloads(
            grouped,
            current_inode,
            start_offset,
            end_offset,
            complete_bytes,
            day_digests=day_digests,
            identified_batches=identified_batches,
        )

        if args.dry_run:
            print(
                json.dumps(
                    {
                        "dry_run": True,
                        "log_path": str(log_path),
                        "inode": current_inode,
                        "start_offset": start_offset,
                        "end_offset": end_offset,
                        "matched_lines": matched_lines,
                        "skipped_non_backbone": skipped_non_backbone,
                        "malformed_lines": malformed_lines,
                        "batches": payloads,
                    },
                    indent=2,
                )
            )
            return 0

        ingest_url = f"{base}/v1/backbone/usage/ingest"
        posted_batches = 0
        for payload in payloads:
            try:
                _request(ingest_url, token, timeout, payload)
            except urllib.error.HTTPError as exc:
                print(
                    f"[bridge] ingest FAILED for batch {payload['batch_id']} "
                    f"(HTTP {exc.code}: {exc.reason}); cursor kept at offset={start_offset}",
                    file=sys.stderr,
                )
                return 1
            except (urllib.error.URLError, OSError, ValueError) as exc:
                print(
                    f"[bridge] ingest FAILED for batch {payload['batch_id']} "
                    f"({exc}); cursor kept at offset={start_offset}",
                    file=sys.stderr,
                )
                return 1
            posted_batches += 1

        _save_state_atomic(state_path, current_inode, end_offset)
        print(
            f"[bridge] advanced cursor {start_offset}->{end_offset} (inode={current_inode}): "
            f"matched={matched_lines}, skipped_other={skipped_non_backbone}, "
            f"malformed={malformed_lines}, batches={posted_batches}"
        )
        return 0
    finally:
        if lock_file is not None:
            try:
                if fcntl is not None:
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
            finally:
                lock_file.close()


if __name__ == "__main__":
    sys.exit(main())
