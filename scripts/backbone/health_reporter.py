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
import os
import socket
import sys
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

DEFAULT_BASE = "http://127.0.0.1:9100"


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


def report(entry: Dict[str, Any], token: str, base: str,
           timeout: float) -> Tuple[str, bool]:
    """Probe one entry and post its health. Returns (health, reported_ok)."""
    health = "healthy" if probe(entry["server"], int(entry["port"]), timeout) else "dead"
    url = f"{base}/v1/entries/{entry['entry_id']}/health"
    try:
        _request(url, token, timeout, {"health": health})
        return health, True
    except (urllib.error.URLError, OSError, ValueError) as exc:
        print(f"[health] {entry['entry_id']}: probe={health} report FAILED: {exc}",
              file=sys.stderr)
        return health, False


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

    failures = 0
    for entry in enabled:
        health, ok = report(entry, token, base, timeout)
        print(f"[health] {entry['entry_id']} -> {health}"
              f"{'' if ok else ' (report failed)'}")
        failures += 0 if ok else 1
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
