#!/usr/bin/env python3
"""Verify Phase 2 dual-write readiness before disabling the legacy usage bridge.

Checks against both live endpoints:
1. Share `/health`: `ok=true`, `usage_outbox.enabled=true`, `pending <= max_pending`,
   `quarantined <= max_quarantined`, and `uptime_s >= min_uptime_hours * 3600`.
2. Pool `/v1/backbone/reconcile?scope=backbone`: `alert=false` across the most
   recent `--days` UTC dates.

Exit codes:
- 0: All cutover gates satisfied (safe to disable legacy bridge cron; keep --dry-run).
- 2: Gates not yet satisfied (still inside 48h window, pending queue, or reconcile alert).
- 1: Network, auth, or malformed response error prevented evaluation.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

DEFAULT_SHARE_HEALTH_URL = "http://127.0.0.1:2054/health"
DEFAULT_POOL_API_BASE = "http://127.0.0.1:9100"
DEFAULT_SECRETS_FILE = "/etc/ip-pool-secrets.env"


def _load_secrets_env(path: str) -> Dict[str, str]:
    if not path or not os.path.exists(path):
        return {}
    try:
        scripts_dir = Path(__file__).resolve().parents[1]
        if str(scripts_dir) not in sys.path:
            sys.path.insert(0, str(scripts_dir))
        import secrets_env

        return secrets_env.parse_env_file(path)
    except Exception:
        parsed: Dict[str, str] = {}
        try:
            with open(path, "r", encoding="utf-8") as fh:
                for raw in fh:
                    line = raw.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    k, v = line.split("=", 1)
                    k = k.strip()
                    v = v.strip().strip('"').strip("'")
                    if k:
                        parsed[k] = v
        except OSError:
            return {}
        return parsed


def _resolve_pool_token(secrets_file: str) -> str:
    env_tok = (os.environ.get("IP_POOL_API_TOKEN") or "").strip()
    if env_tok:
        return env_tok
    svc_raw = (os.environ.get("IP_POOL_SERVICE_TOKENS") or "").strip()
    for pair in svc_raw.split(","):
        if "=" in pair:
            svc, tok = pair.split("=", 1)
            if svc.strip() == "backbone" and tok.strip():
                return tok.strip()
    sec = _load_secrets_env(secrets_file)
    if sec.get("IP_POOL_API_TOKEN"):
        return sec["IP_POOL_API_TOKEN"].strip()
    for pair in (sec.get("IP_POOL_SERVICE_TOKENS") or "").split(","):
        if "=" in pair:
            svc, tok = pair.split("=", 1)
            if svc.strip() == "backbone" and tok.strip():
                return tok.strip()
    return (os.environ.get("IP_POOL_ADMIN_TOKEN") or sec.get("IP_POOL_ADMIN_TOKEN") or "").strip()


def _http_get_json(url: str, *, token: str = "", timeout: float = 5.0) -> Dict[str, Any]:
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers, method="GET")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object from {url}")
    return data


def evaluate_cutover(
    *,
    share_health_url: str,
    pool_api_base: str,
    token: str = "",
    min_uptime_hours: float = 48.0,
    days: int = 2,
    max_pending: int = 0,
    max_quarantined: int = 0,
    drift_threshold: float = 0.05,
    min_drift_bytes: int = 65536,
    timeout: float = 5.0,
    now_utc: Optional[datetime] = None,
) -> Tuple[int, Dict[str, Any]]:
    blocking_reasons: List[str] = []
    now = now_utc or datetime.now(timezone.utc)
    base = pool_api_base.rstrip("/")

    try:
        health = _http_get_json(share_health_url, timeout=timeout)
    except (OSError, urllib.error.URLError, ValueError) as exc:
        return 1, {
            "ready_to_disable_bridge": False,
            "error": f"share health fetch failed: {exc}",
            "blocking_reasons": ["share_health_unreachable"],
        }

    outbox = health.get("usage_outbox") if isinstance(health.get("usage_outbox"), dict) else {}
    uptime_s = float(health.get("uptime_s") or 0.0)
    elapsed_hours = round(uptime_s / 3600.0, 2)
    remaining_hours = round(max(0.0, float(min_uptime_hours) - elapsed_hours), 2)
    outbox_enabled = bool(outbox.get("enabled"))
    pending = int(outbox.get("pending") or 0)
    quarantined = int(outbox.get("quarantined") or 0)

    if not bool(health.get("ok")):
        blocking_reasons.append("share_health_not_ok")
    if not outbox_enabled:
        blocking_reasons.append("usage_outbox_disabled")
    if pending > max_pending:
        blocking_reasons.append(f"outbox_pending={pending} > max={max_pending}")
    if quarantined > max_quarantined:
        blocking_reasons.append(f"outbox_quarantined={quarantined} > max={max_quarantined}")
    if uptime_s < float(min_uptime_hours) * 3600.0:
        blocking_reasons.append(
            f"uptime_hours={elapsed_hours} < required={min_uptime_hours} (remaining={remaining_hours}h)"
        )

    effective_min_drift_bytes = max(0, int(min_drift_bytes))
    reconcile_days: List[Dict[str, Any]] = []
    for offset in range(max(1, int(days))):
        date_str = (now - timedelta(days=offset)).strftime("%Y-%m-%d")
        qs = urllib.parse.urlencode(
            {
                "scope": "backbone",
                "date_utc": date_str,
                "drift_threshold": f"{float(drift_threshold):.4f}",
                "min_drift_bytes": str(effective_min_drift_bytes),
            }
        )
        url = f"{base}/v1/backbone/reconcile?{qs}"
        try:
            rec = _http_get_json(url, token=token, timeout=timeout)
        except (OSError, urllib.error.URLError, ValueError) as exc:
            return 1, {
                "ready_to_disable_bridge": False,
                "error": f"reconcile fetch failed for {date_str}: {exc}",
                "blocking_reasons": blocking_reasons + [f"reconcile_fetch_error:{date_str}"],
            }
        alert = bool(rec.get("alert"))
        reconcile_days.append(
            {
                "date_utc": date_str,
                "ingress_total_bytes": int(rec.get("ingress_total_bytes") or 0),
                "exit_total_bytes": int(rec.get("exit_total_bytes") or 0),
                "drift_bytes": int(rec.get("drift_bytes") or 0),
                "drift_ratio": float(rec.get("drift_ratio") or 0.0),
                "alert": alert,
            }
        )
        if alert:
            blocking_reasons.append(
                f"reconcile_alert:{date_str} (drift_ratio={rec.get('drift_ratio')})"
            )

    ready = len(blocking_reasons) == 0
    report = {
        "checked_at": now.isoformat().replace("+00:00", "Z"),
        "ready_to_disable_bridge": ready,
        "share_outbox": {
            "enabled": outbox_enabled,
            "pending": pending,
            "quarantined": quarantined,
            "uptime_hours": elapsed_hours,
            "required_uptime_hours": float(min_uptime_hours),
            "remaining_hours": remaining_hours,
        },
        "reconcile_days": reconcile_days,
        "min_drift_bytes": effective_min_drift_bytes,
        "blocking_reasons": blocking_reasons,
        "next_step": (
            "Safe to comment/disable legacy ingress_usage_bridge.py cron (retain --dry-run for audits)."
            if ready
            else "Keep dual-write active (legacy bridge cron + SHARE_USAGE_OUTBOX=1) until all gates pass."
        ),
    }
    return (0 if ready else 2), report


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--share-health-url", default=DEFAULT_SHARE_HEALTH_URL)
    ap.add_argument(
        "--pool-api-base",
        default=os.environ.get("IP_POOL_BACKBONE_API_BASE")
        or os.environ.get("IP_POOL_API_BASE")
        or DEFAULT_POOL_API_BASE,
    )
    ap.add_argument(
        "--secrets-file",
        default=os.environ.get("IP_POOL_SECRETS_FILE") or DEFAULT_SECRETS_FILE,
    )
    ap.add_argument("--min-uptime-hours", type=float, default=48.0)
    ap.add_argument("--days", type=int, default=2)
    ap.add_argument("--max-pending", type=int, default=0)
    ap.add_argument("--max-quarantined", type=int, default=0)
    ap.add_argument("--drift-threshold", type=float, default=0.05)
    ap.add_argument("--min-drift-bytes", type=int, default=65536)
    ap.add_argument("--timeout", type=float, default=5.0)
    ap.add_argument("--json", action="store_true", help="Emit JSON output")
    args = ap.parse_args(argv)

    token = _resolve_pool_token(args.secrets_file)
    code, report = evaluate_cutover(
        share_health_url=args.share_health_url,
        pool_api_base=args.pool_api_base,
        token=token,
        min_uptime_hours=args.min_uptime_hours,
        days=args.days,
        max_pending=args.max_pending,
        max_quarantined=args.max_quarantined,
        drift_threshold=args.drift_threshold,
        min_drift_bytes=args.min_drift_bytes,
        timeout=args.timeout,
    )
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        status_word = "READY" if report.get("ready_to_disable_bridge") else "BLOCKED"
        print(f"[outbox-cutover] status={status_word}")
        if "error" in report:
            print(f"  error: {report['error']}")
        if "share_outbox" in report:
            so = report["share_outbox"]
            print(
                f"  outbox: enabled={so['enabled']} pending={so['pending']} "
                f"quarantined={so['quarantined']} uptime={so['uptime_hours']}h/{so['required_uptime_hours']}h "
                f"(remaining={so['remaining_hours']}h)"
            )
        for day in report.get("reconcile_days", []):
            print(
                f"  reconcile {day['date_utc']}: ingress={day['ingress_total_bytes']} "
                f"exit={day['exit_total_bytes']} drift_ratio={day['drift_ratio']} alert={day['alert']}"
            )
        for reason in report.get("blocking_reasons", []):
            print(f"  blocker: {reason}")
        if "next_step" in report:
            print(f"  next: {report['next_step']}")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
