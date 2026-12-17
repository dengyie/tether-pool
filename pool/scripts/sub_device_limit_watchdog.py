#!/usr/bin/env python3
"""Scheduled recovery watchdog for device-limited Clash subscription slots.

Designed to run under ``secrets_env.py --scope refresh`` (e.g. ``5 */2 * * *``):
1. Scans ``SubscriptionRegistry`` for enabled slots marked ``device_limited``.
2. Exits 0 immediately with zero network calls if none exist.
3. Polls each device-limited slot via ``preflight_subscription`` and persists
   updated ``last_probe`` / ``device_limited`` telemetry without auto-disabling.
4. When any slot recovers (``ok=True`` and ``valid_count > 0``), invokes
   ``sub_pool_refresh.py --slots <csv>`` immediately to probe and hot-reload nodes.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

POOL_ROOT = Path(__file__).resolve().parents[1]
if str(POOL_ROOT) not in sys.path:
    sys.path.insert(0, str(POOL_ROOT))

from core.subscription_parser import redact_secrets  # noqa: E402
from core.subscription_registry import (  # noqa: E402
    SubscriptionError,
    SubscriptionRegistry,
    _probe_summary_from_result,
    preflight_subscription,
)

_RESOLVE_DNS = True


def _redact_obj(val: Any) -> Any:
    if isinstance(val, str):
        return redact_secrets(val)
    if isinstance(val, list):
        return [_redact_obj(v) for v in val]
    if isinstance(val, dict):
        return {str(k): _redact_obj(v) for k, v in val.items()}
    return val


def _default_refresh_script() -> Path:
    prod_path = Path("/opt/ip-pool/scripts/sub_pool_refresh.py")
    if prod_path.is_file():
        return prod_path
    return POOL_ROOT / "scripts" / "sub_pool_refresh.py"


def _decode_stream_text(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, (bytes, bytearray)):
        return val.decode("utf-8", "replace")
    return str(val)


def _default_runner(
    cmd: List[str],
    env: Dict[str, str],
    *,
    timeout: Optional[float] = 900.0,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=str(POOL_ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )


def _resolve_paths(
    *,
    secrets_file: Optional[str],
    data_dir: Optional[str],
    bridge_cfg: Optional[str],
) -> Tuple[Path, Path, Path, Path, Path, Path, Path]:
    resolved_secrets = Path(
        secrets_file
        or os.environ.get("IP_POOL_SECRETS_FILE")
        or "/etc/ip-pool-secrets.env"
    )
    explicit_data_dir = data_dir is not None
    resolved_data = Path(
        data_dir
        or os.environ.get("IP_POOL_DATA_DIR")
        or "/opt/ip-pool/data"
    )
    if explicit_data_dir:
        meta_file = resolved_data / "sub_sources_meta.json"
        slots_file = resolved_data / "sub_slots.json"
        fails_file = resolved_data / "sub_source_fails.json"
        backup_dir = resolved_data / "backups"
    else:
        meta_file = Path(
            os.environ.get("IP_POOL_SUB_META_FILE") or (resolved_data / "sub_sources_meta.json")
        )
        slots_file = Path(
            os.environ.get("IP_POOL_SUB_SLOTS_FILE") or (resolved_data / "sub_slots.json")
        )
        fails_file = Path(
            os.environ.get("IP_POOL_SUB_FAILS_FILE") or (resolved_data / "sub_source_fails.json")
        )
        backup_dir = Path(
            os.environ.get("IP_POOL_SUB_BACKUP_DIR") or (resolved_data / "backups")
        )
    resolved_bridge = Path(
        bridge_cfg
        or os.environ.get("IP_POOL_BRIDGE_CFG")
        or "/opt/ip-pool/config/dynamic-sub-bridge.yaml"
    )
    return (
        resolved_secrets,
        resolved_data,
        meta_file,
        slots_file,
        fails_file,
        backup_dir,
        resolved_bridge,
    )


def run_watchdog(
    *,
    secrets_file: Optional[str] = None,
    data_dir: Optional[str] = None,
    bridge_cfg: Optional[str] = None,
    dry_run: bool = False,
    timeout: float = 20.0,
    refresh_timeout: float = 900.0,
    refresh_script: Optional[str] = None,
    resolve_dns: Optional[bool] = None,
    fetcher: Optional[Callable[[str], Tuple[int, Dict[str, str], bytes]]] = None,
    runner: Optional[Callable[[List[str], Dict[str, str]], Any]] = None,
) -> Tuple[int, Dict[str, Any]]:
    """Inspect device-limited slots, poll upstream availability, and refresh recovered slots."""
    (
        sec_path,
        data_path,
        meta_file,
        slots_file,
        fails_file,
        backup_dir,
        bridge_path,
    ) = _resolve_paths(
        secrets_file=secrets_file,
        data_dir=data_dir,
        bridge_cfg=bridge_cfg,
    )

    registry = SubscriptionRegistry(
        secrets_file=sec_path,
        meta_file=meta_file,
        slots_file=slots_file,
        fails_file=fails_file,
        bridge_cfg=bridge_path,
        backup_dir=backup_dir,
    )

    listed = registry.list_sources(None)
    candidate_sources = [
        src
        for src in (listed.get("sources") or [])
        if src.get("enabled") and bool(src.get("device_limited"))
    ]
    candidate_slots = [int(src["slot"]) for src in candidate_sources]

    report: Dict[str, Any] = {
        "checked": 0,
        "device_limited_slots": candidate_slots,
        "still_limited_slots": [],
        "recovered_slots": [],
        "failed_slots": [],
        "refresh_ran": False,
        "refresh_rc": None,
        "dry_run": bool(dry_run),
        "results": [],
    }
    if not candidate_slots:
        return 0, report

    with registry._locked():
        _, entries = registry._parse_env_state()

    dns_flag = _RESOLVE_DNS if resolve_dns is None else bool(resolve_dns)
    still_limited: List[int] = []
    recovered: List[int] = []
    failed: List[int] = []
    slot_results: List[Dict[str, Any]] = []

    for src in candidate_sources:
        slot = int(src["slot"])
        label = str(src.get("label") or f"SUB{slot}")
        env_rec = entries.get(slot) or {}
        raw_url = str(env_rec.get("url") or "").strip()
        if not raw_url:
            continue

        report["checked"] += 1
        try:
            res = preflight_subscription(
                raw_url,
                timeout=float(timeout),
                resolve_dns=dns_flag,
                fetcher=fetcher,
            )
            res["duplicate_of"] = None
        except (SubscriptionError, Exception) as exc:
            err_msg = redact_secrets(str(exc))
            failed.append(slot)
            print(
                f"[SUB_WATCHDOG_PROBE_WARN] SUB{slot} ({label}): {err_msg}",
                file=sys.stderr,
            )
            slot_results.append({
                "slot": slot,
                "label": label,
                "url_masked": src.get("url_masked"),
                "ok": False,
                "valid_count": 0,
                "device_limited": bool(src.get("device_limited")),
                "device_limit_reason": src.get("device_limit_reason"),
                "error": err_msg,
            })
            continue

        if not dry_run:
            probe_summary = _probe_summary_from_result(res)
            registry.update_source(None, slot, last_probe=probe_summary)

        valid_count = int(res.get("valid_count") or 0)
        is_ok = bool(res.get("ok")) and valid_count > 0
        is_dev_lim = bool(res.get("device_limited"))
        reason_clean = redact_secrets(res.get("device_limit_reason") or res.get("error") or "")

        if is_ok:
            recovered.append(slot)
            print(
                f"[SUB_WATCHDOG_RECOVERED] SUB{slot} ({label}): valid_count={valid_count} url={res.get('url_masked')}",
                file=sys.stderr,
            )
        elif is_dev_lim:
            still_limited.append(slot)
            print(
                f"[SUB_WATCHDOG_STILL_LIMITED] SUB{slot} ({label}): {reason_clean}",
                file=sys.stderr,
            )
        else:
            failed.append(slot)
            print(
                f"[SUB_WATCHDOG_PROBE_WARN] SUB{slot} ({label}): valid_count={valid_count} err={reason_clean}",
                file=sys.stderr,
            )

        slot_results.append({
            "slot": slot,
            "label": label,
            "url_masked": res.get("url_masked"),
            "ok": is_ok,
            "valid_count": valid_count,
            "device_limited": is_dev_lim,
            "device_limit_reason": res.get("device_limit_reason"),
            "error": res.get("error"),
        })

    report["still_limited_slots"] = still_limited
    report["recovered_slots"] = recovered
    report["failed_slots"] = failed
    report["results"] = slot_results

    exit_code = 0
    if recovered and not dry_run:
        script_path = Path(refresh_script) if refresh_script else _default_refresh_script()
        slots_csv = ",".join(str(s) for s in sorted(recovered))
        cmd = [sys.executable, "-u", str(script_path), "--slots", slots_csv]

        child_env = dict(os.environ)
        child_env["PYTHONUNBUFFERED"] = "1"
        child_env["IP_POOL_SECRETS_FILE"] = str(sec_path)
        child_env["IP_POOL_DATA_DIR"] = str(data_path)
        child_env["IP_POOL_SUB_META_FILE"] = str(meta_file)
        child_env["IP_POOL_SUB_SLOTS_FILE"] = str(slots_file)
        child_env["IP_POOL_SUB_FAILS_FILE"] = str(fails_file)
        child_env["IP_POOL_BRIDGE_CFG"] = str(bridge_path)
        for slot_id, env_rec in entries.items():
            if env_rec.get("enabled") and env_rec.get("url"):
                child_env[f"SUB{slot_id}_URL"] = str(env_rec["url"])
                if env_rec.get("relay"):
                    child_env[f"SUB{slot_id}_RELAY"] = str(env_rec["relay"])
                else:
                    child_env.pop(f"SUB{slot_id}_RELAY", None)

        effective_refresh_timeout = max(1.0, float(refresh_timeout))
        report["refresh_ran"] = True
        try:
            if runner is not None:
                proc_res = runner(cmd, child_env)
            else:
                proc_res = _default_runner(cmd, child_env, timeout=effective_refresh_timeout)
            if isinstance(proc_res, int):
                rc = proc_res
                out_txt, err_txt = "", ""
            else:
                rc = int(getattr(proc_res, "returncode", 0))
                out_txt = _decode_stream_text(getattr(proc_res, "stdout", ""))
                err_txt = _decode_stream_text(getattr(proc_res, "stderr", ""))
            report["refresh_rc"] = rc
            if out_txt.strip():
                for line in out_txt.splitlines():
                    print(redact_secrets(line), file=sys.stderr)
            if err_txt.strip():
                for line in err_txt.splitlines():
                    print(redact_secrets(line), file=sys.stderr)
            if rc != 0:
                print(
                    f"[SUB_WATCHDOG_FAIL] refresh for slots {slots_csv} exited with rc={rc}",
                    file=sys.stderr,
                )
                exit_code = rc
        except subprocess.TimeoutExpired as exc:
            report["refresh_rc"] = 124
            partial_out = _decode_stream_text(getattr(exc, "stdout", None))
            partial_err = _decode_stream_text(getattr(exc, "stderr", None))
            for line in (partial_out + "\n" + partial_err).splitlines():
                if line.strip():
                    print(redact_secrets(line), file=sys.stderr)
            print(
                f"[SUB_WATCHDOG_FAIL] refresh for slots {slots_csv} timed out after {effective_refresh_timeout}s",
                file=sys.stderr,
            )
            exit_code = 124
        except Exception as exc:
            report["refresh_rc"] = 1
            print(
                f"[SUB_WATCHDOG_FAIL] refresh execution error: {redact_secrets(exc)}",
                file=sys.stderr,
            )
            exit_code = 1

    return exit_code, _redact_obj(report)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Watchdog that polls device-limited subscription slots and triggers targeted refresh on recovery.",
    )
    parser.add_argument(
        "--secrets-file",
        default=None,
        help="Path to ip-pool-secrets.env (default: IP_POOL_SECRETS_FILE or /etc/ip-pool-secrets.env).",
    )
    parser.add_argument(
        "--data-dir",
        default=None,
        help="Path to pool data directory (default: IP_POOL_DATA_DIR or /opt/ip-pool/data).",
    )
    parser.add_argument(
        "--bridge-cfg",
        default=None,
        help="Path to dynamic-sub-bridge.yaml (default: IP_POOL_BRIDGE_CFG or /opt/ip-pool/config/dynamic-sub-bridge.yaml).",
    )
    parser.add_argument(
        "--refresh-script",
        default=None,
        help="Optional override path for sub_pool_refresh.py.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Poll device-limited slots without updating meta or running sub_pool_refresh.py.",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=20.0,
        help="Preflight HTTP fetch timeout in seconds (default: 20.0).",
    )
    parser.add_argument(
        "--refresh-timeout",
        type=float,
        default=900.0,
        help="Subprocess timeout in seconds for sub_pool_refresh.py (default: 900.0).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print redacted watchdog report as JSON.",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    rc, report = run_watchdog(
        secrets_file=args.secrets_file,
        data_dir=args.data_dir,
        bridge_cfg=args.bridge_cfg,
        dry_run=args.dry_run,
        timeout=max(2.0, float(args.timeout)),
        refresh_timeout=max(1.0, float(args.refresh_timeout)),
        refresh_script=args.refresh_script,
    )

    if args.json:
        print(redact_secrets(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)))
    elif not report["device_limited_slots"]:
        print("[SUB_WATCHDOG] no device-limited slots")
    else:
        summary = (
            f"[SUB_WATCHDOG] checked={report['checked']} "
            f"recovered={report['recovered_slots']} "
            f"still_limited={report['still_limited_slots']} "
            f"failed={report['failed_slots']} "
            f"refresh_ran={report['refresh_ran']} "
            f"refresh_rc={report['refresh_rc']}"
        )
        print(redact_secrets(summary))

    return rc


if __name__ == "__main__":
    raise SystemExit(main())
