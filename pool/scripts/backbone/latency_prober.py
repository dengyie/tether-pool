#!/usr/bin/env python3
"""Backbone ingress-to-exit latency prober (Mango Backbone P2).

Measures TCP connect RTT from this ingress/prober host to healthy exit nodes
and submits aggregated samples in batches to POST /v1/backbone/latency.

Pure Python stdlib (compatible with /usr/bin/python3 3.9+).

Env config:
  IP_POOL_BACKBONE_API_BASE   default http://127.0.0.1:9100
  IP_POOL_BACKBONE_TOKEN      preferred backbone credential
  IP_POOL_API_TOKEN           global API credential
  IP_POOL_ADMIN_TOKEN         admin credential
  IP_POOL_SERVICE_TOKENS      comma-separated service=token pairs (uses 'backbone')
  IP_POOL_BACKBONE_TIMEOUT    probe/HTTP timeout seconds, default 3.0

Exit codes:
  0  all probes & reports succeeded (or dry-run / nothing to probe)
  1  at least one batch upload failed
  2  configuration error (missing credential / invalid args / unreachable API)
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import ipaddress
import json
import os
import socket
import sys
import time
from typing import Any, Dict, List, Optional, Tuple
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_BASE = "http://127.0.0.1:9100"
DEFAULT_TIMEOUT = 3.0
MAX_BATCH_SIZE = 500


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
    """Discover bearer token from env without ever logging its value."""
    for key in ("IP_POOL_BACKBONE_TOKEN", "IP_POOL_API_TOKEN", "IP_POOL_ADMIN_TOKEN"):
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
        raw = resp.read()
    return json.loads(raw.decode("utf-8")) if raw else None


def is_loopback_host(host: str) -> bool:
    cleaned = (host or "").strip().strip("[]")
    if not cleaned:
        return True
    if cleaned.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(cleaned).is_loopback
    except ValueError:
        return False


def probe_tcp_rtt(
    host: str, port: int, timeout: float, samples: int = 1
) -> Tuple[float, float]:
    """Measure TCP connect RTT in ms over `samples` attempts.

    Returns (avg_rtt_ms, success_rate).
    """
    attempts = max(1, int(samples))
    rtts: List[float] = []
    for _ in range(attempts):
        t0 = time.perf_counter()
        try:
            with socket.create_connection((host, int(port)), timeout=timeout):
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                rtts.append(max(0.01, elapsed_ms))
        except OSError:
            continue
    if rtts:
        return round(sum(rtts) / len(rtts), 2), round(len(rtts) / attempts, 4)
    return round(timeout * 1000.0, 2), 0.0


def _resolve_entry_ids(
    base: str, token: str, timeout: float, entry_id: Optional[str], all_entries: bool
) -> List[str]:
    if entry_id:
        cleaned = entry_id.strip()
        return [cleaned] if cleaned else []
    from_public = False
    try:
        entries = _request(f"{base}/v1/entries?limit=500", token, timeout)
    except urllib.error.HTTPError as exc:
        if exc.code not in (401, 403):
            raise
        entries = _request(f"{base}/v1/backbone/entries?limit=500", token, timeout)
        from_public = True
    if not isinstance(entries, list):
        return []
    result: List[str] = []
    for item in entries:
        if not isinstance(item, dict):
            continue
        eid = (item.get("entry_id") or "").strip()
        if not eid:
            continue
        if all_entries or item.get("enabled", from_public):
            result.append(eid)
    return result


def _fetch_exit_nodes(
    base: str, token: str, timeout: float, limit: int, include_loopback: bool
) -> List[Dict[str, Any]]:
    query = urllib.parse.urlencode(
        {"status": "healthy", "limit": "0"}
    )
    nodes = _request(f"{base}/v1/nodes?{query}", token, timeout)
    if not isinstance(nodes, list):
        return []
    filtered: List[Dict[str, Any]] = []
    for node in nodes:
        if not isinstance(node, dict):
            continue
        name = (node.get("name") or "").strip()
        host = (node.get("host") or "").strip()
        port = node.get("port")
        if not name or not host or port is None:
            continue
        try:
            port_int = int(port)
        except (TypeError, ValueError):
            continue
        if port_int <= 0 or port_int > 65535:
            continue
        if not include_loopback and is_loopback_host(host):
            continue
        filtered.append({"name": name, "host": host, "port": port_int})
        if limit > 0 and len(filtered) >= limit:
            break
    return filtered


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Probe healthy exit nodes via TCP RTT and submit backbone latency samples."
    )
    parser.add_argument(
        "--entry-id",
        default=None,
        help="Target backbone entry_id. If omitted, fetches entries from /v1/entries?limit=500.",
    )
    parser.add_argument(
        "--all-entries",
        action="store_true",
        help="When --entry-id is omitted, include disabled entries as well.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=50,
        help="Maximum number of healthy exit nodes to probe (default: 50).",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=None,
        help="TCP probe & HTTP timeout in seconds (default: IP_POOL_BACKBONE_TIMEOUT or 3.0).",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=20,
        help="Concurrent TCP probe workers (default: 20).",
    )
    parser.add_argument(
        "--probe-samples",
        type=int,
        default=1,
        help="TCP connect attempts per exit node for averaging RTT & success_rate (default: 1).",
    )
    parser.add_argument(
        "--include-loopback",
        action="store_true",
        help="Include loopback (127.*/::1/localhost) exit hosts instead of skipping them.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Probe and print samples without posting to /v1/backbone/latency.",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    token = resolve_token()
    if not token:
        print(
            "Error: set IP_POOL_BACKBONE_TOKEN, IP_POOL_API_TOKEN, "
            "IP_POOL_ADMIN_TOKEN, or IP_POOL_SERVICE_TOKENS=backbone=...",
            file=sys.stderr,
        )
        return 2

    base = (os.environ.get("IP_POOL_BACKBONE_API_BASE") or DEFAULT_BASE).rstrip("/")
    timeout = resolve_timeout(args.timeout)
    workers = max(1, int(args.workers))
    probe_samples = max(1, int(args.probe_samples))
    limit = max(0, int(args.limit))

    try:
        entry_ids = _resolve_entry_ids(
            base, token, timeout, args.entry_id, args.all_entries
        )
    except (urllib.error.URLError, OSError, ValueError) as exc:
        print(f"Error: cannot list entries from {base}: {exc}", file=sys.stderr)
        return 2

    if not entry_ids:
        print("[latency] no target entries found; nothing to probe")
        return 0

    try:
        exit_nodes = _fetch_exit_nodes(
            base, token, timeout, limit, args.include_loopback
        )
    except (urllib.error.URLError, OSError, ValueError) as exc:
        print(f"Error: cannot list healthy nodes from {base}: {exc}", file=sys.stderr)
        return 2

    if not exit_nodes:
        print("[latency] no probeable healthy exit nodes; nothing to report")
        return 0

    node_results: Dict[str, Tuple[float, float]] = {}
    with ThreadPoolExecutor(max_workers=min(workers, len(exit_nodes))) as pool:
        future_map = {
            pool.submit(
                probe_tcp_rtt, n["host"], n["port"], timeout, probe_samples
            ): n["name"]
            for n in exit_nodes
        }
        for fut in as_completed(future_map):
            name = future_map[fut]
            try:
                node_results[name] = fut.result()
            except Exception:
                node_results[name] = (round(timeout * 1000.0, 2), 0.0)

    samples: List[Dict[str, Any]] = []
    for eid in entry_ids:
        for node in exit_nodes:
            name = node["name"]
            rtt_ms, success_rate = node_results[name]
            samples.append(
                {
                    "entry_id": eid,
                    "exit_node": name,
                    "rtt_ms": rtt_ms,
                    "success_rate": success_rate,
                }
            )

    if args.dry_run:
        print(
            json.dumps(
                {"dry_run": True, "count": len(samples), "samples": samples},
                indent=2,
            )
        )
        return 0

    failures = 0
    url = f"{base}/v1/backbone/latency"
    for offset in range(0, len(samples), MAX_BATCH_SIZE):
        batch = samples[offset : offset + MAX_BATCH_SIZE]
        try:
            _request(url, token, timeout, {"samples": batch})
        except (urllib.error.URLError, OSError, ValueError) as exc:
            print(
                f"[latency] batch {offset // MAX_BATCH_SIZE + 1} "
                f"({len(batch)} samples) FAILED: {exc}",
                file=sys.stderr,
            )
            failures += 1

    print(
        f"[latency] probed {len(exit_nodes)} nodes across {len(entry_ids)} "
        f"entries -> {len(samples)} samples (batch_failures={failures})"
    )
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
