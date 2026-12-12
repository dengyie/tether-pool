#!/usr/bin/env python3
"""Backbone entry health reporter: L4 reachability probe -> control-plane POST.

The publish gate on ``/v1/backbone/entries`` only serves entries whose health
was reported inside ``IP_POOL_BACKBONE_PUBLISH_TTL`` (default 300s). Nothing in
the API process probes entries itself, so this script is the missing half: run
it from a timer/cron more often than the TTL.

    # every 2 minutes, on the control-plane host
    */2 * * * * IP_POOL_API_TOKEN=... /opt/ip-pool/venv/bin/python \
        /opt/ip-pool/scripts/backbone/health_reporter.py >> /var/log/ip-pool/backbone-health.log 2>&1

Probe semantics: a TCP connect to ``server:port`` proves the entry's listener
is up. It deliberately does NOT do a TLS/REALITY handshake — REALITY mimics a
real site and a naive handshake would report false negatives; end-to-end
verification belongs to the pilot client, not this gate.

Config (all env, no args needed):
  IP_POOL_BACKBONE_API_BASE   default http://127.0.0.1:9100
  IP_POOL_API_TOKEN           preferred credential (admin scope)
  IP_POOL_ADMIN_TOKEN         alternative admin credential
  IP_POOL_BACKBONE_TIMEOUT    probe/HTTP timeout seconds, default 3

Exit codes: 0 all probes + reports succeeded, 1 at least one failure,
2 config error (no credential / unreachable control plane).
"""

from __future__ import annotations

import json
import math
import os
import socket
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

DEFAULT_BASE = "http://127.0.0.1:9100"
DEFAULT_STATE_FILE = "/opt/ip-pool/data/backbone_health_probe_cache.json"


def _token() -> str:
    for key in ("IP_POOL_API_TOKEN", "IP_POOL_ADMIN_TOKEN"):
        value = (os.environ.get(key) or "").strip()
        if value:
            return value
    return ""


def _timeout() -> float:
    try:
        value = float(os.environ.get("IP_POOL_BACKBONE_TIMEOUT", "3"))
    except ValueError:
        return 3.0
    return max(0.5, min(30.0, value))


def _probe_cache_seconds() -> float:
    raw = (os.environ.get("IP_POOL_BACKBONE_PROBE_CACHE_SECONDS") or "0").strip()
    try:
        value = float(raw)
    except ValueError:
        return 0.0
    if not math.isfinite(value):
        return 0.0
    return max(0.0, min(3600.0, value))


def _cache_state_path() -> Path:
    raw = (os.environ.get("IP_POOL_BACKBONE_HEALTH_STATE_FILE") or "").strip()
    return Path(raw or DEFAULT_STATE_FILE)


def _load_probe_cache(path: Path) -> Dict[str, Dict[str, Any]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_probe_cache_atomic(path: Path, state: Dict[str, Dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent),
        prefix="." + path.name + ".",
        suffix=".tmp",
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(state, handle, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, str(path))
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _is_cached_healthy(
    cached: Any, endpoint: str, now: float, cache_seconds: float
) -> bool:
    if cache_seconds <= 0 or not isinstance(cached, dict):
        return False
    if cached.get("health") != "healthy" or cached.get("endpoint") != endpoint:
        return False
    raw_probed_at = cached.get("probed_at")
    if isinstance(raw_probed_at, bool) or not isinstance(raw_probed_at, (int, float)):
        return False
    probed_at = float(raw_probed_at)
    if not math.isfinite(probed_at):
        return False
    age = now - probed_at
    return 0.0 <= age < cache_seconds


def _request(url: str, token: str, timeout: float,
             payload: Optional[Dict[str, Any]] = None) -> Any:
    data = None
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers,
                                 method="POST" if payload is not None else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    return json.loads(raw.decode("utf-8")) if raw else None


def probe(host: str, port: int, timeout: float) -> bool:
    """True when a TCP connection to host:port completes within timeout."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _post_health(
    entry_id: str, health: str, token: str, base: str, timeout: float
) -> bool:
    url = f"{base}/v1/entries/{entry_id}/health"
    try:
        _request(url, token, timeout, {"health": health})
        return True
    except (urllib.error.URLError, OSError, ValueError) as exc:
        print(f"[health] {entry_id}: probe={health} report FAILED: {exc}",
              file=sys.stderr)
        return False


def report(entry: Dict[str, Any], token: str, base: str,
           timeout: float) -> Tuple[str, bool]:
    """Probe one entry and post its health. Returns (health, reported_ok)."""
    health = "healthy" if probe(entry["server"], int(entry["port"]), timeout) else "dead"
    return health, _post_health(entry["entry_id"], health, token, base, timeout)


def main() -> int:
    token = _token()
    if not token:
        print("Error: set IP_POOL_API_TOKEN or IP_POOL_ADMIN_TOKEN", file=sys.stderr)
        return 2
    base = (os.environ.get("IP_POOL_BACKBONE_API_BASE") or DEFAULT_BASE).rstrip("/")
    timeout = _timeout()

    try:
        entries: List[Dict[str, Any]] = _request(
            f"{base}/v1/entries?limit=500", token, timeout)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        print(f"Error: cannot list entries from {base}: {exc}", file=sys.stderr)
        return 2

    enabled = [e for e in entries if isinstance(e, dict) and e.get("enabled")]
    if not enabled:
        print("[health] no enabled entries; nothing to report")
        return 0

    cache_seconds = _probe_cache_seconds()
    state_path = _cache_state_path()
    cache_state = _load_probe_cache(state_path) if cache_seconds > 0 else {}
    state_dirty = False

    failures = 0
    for entry in enabled:
        eid = entry["entry_id"]
        endpoint = f"{entry['server']}:{int(entry['port'])}"
        now = time.time()
        if cache_seconds > 0 and _is_cached_healthy(
            cache_state.get(eid), endpoint, now, cache_seconds
        ):
            health = "healthy"
            ok = _post_health(eid, health, token, base, timeout)
            print(f"[health] {eid} -> {health} (cached)"
                  f"{'' if ok else ' (report failed)'}")
            failures += 0 if ok else 1
            continue

        health, ok = report(entry, token, base, timeout)
        print(f"[health] {eid} -> {health}"
              f"{'' if ok else ' (report failed)'}")
        if cache_seconds > 0:
            if health == "healthy":
                cache_state[eid] = {
                    "health": "healthy",
                    "probed_at": now,
                    "endpoint": endpoint,
                }
                state_dirty = True
            else:
                if cache_state.pop(eid, None) is not None:
                    state_dirty = True
        failures += 0 if ok else 1
    if cache_seconds > 0 and state_dirty:
        _save_probe_cache_atomic(state_path, cache_state)
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
