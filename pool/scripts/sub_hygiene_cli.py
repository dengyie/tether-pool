#!/usr/bin/env python3
"""CLI wrapper around SubscriptionRegistry.evaluate_and_clean_hygiene()."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, List, Optional

POOL_ROOT = Path(__file__).resolve().parents[1]
if str(POOL_ROOT) not in sys.path:
    sys.path.insert(0, str(POOL_ROOT))

from core.storage import Storage  # noqa: E402
from core.subscription_parser import redact_secrets  # noqa: E402
from core.subscription_registry import SubscriptionRegistry  # noqa: E402


def _redact_obj(val: Any) -> Any:
    if isinstance(val, str):
        return redact_secrets(val)
    if isinstance(val, list):
        return [_redact_obj(v) for v in val]
    if isinstance(val, dict):
        return {str(k): _redact_obj(v) for k, v in val.items()}
    return val


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Evaluate and optionally soft-disable dead/zero-healthy subscription sources.",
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
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--dry-run",
        dest="apply",
        action="store_false",
        help="Evaluate candidates without modifying secrets/meta files (default).",
    )
    mode.add_argument(
        "--apply",
        dest="apply",
        action="store_true",
        help="Soft-disable qualifying sources (commented DISABLED_HYGIENE_YYYYMMDD).",
    )
    parser.set_defaults(apply=False)
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print redacted hygiene report as JSON.",
    )
    parser.add_argument("--min-fail-streak", type=int, default=5)
    parser.add_argument("--min-zero-healthy-streak", type=int, default=3)
    parser.add_argument("--min-age-hours", type=int, default=48)
    parser.add_argument("--min-remaining-enabled", type=int, default=5)
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    secrets_file = Path(
        args.secrets_file
        or os.environ.get("IP_POOL_SECRETS_FILE")
        or "/etc/ip-pool-secrets.env"
    )
    explicit_data_dir = args.data_dir is not None
    data_dir = Path(
        args.data_dir
        or os.environ.get("IP_POOL_DATA_DIR")
        or "/opt/ip-pool/data"
    )

    if explicit_data_dir:
        meta_file = data_dir / "sub_sources_meta.json"
        slots_file = data_dir / "sub_slots.json"
        fails_file = data_dir / "sub_source_fails.json"
        backup_dir = data_dir / "backups"
        db_path = data_dir / "ip_pool.db"
    else:
        meta_file = Path(os.environ.get("IP_POOL_SUB_META_FILE") or (data_dir / "sub_sources_meta.json"))
        slots_file = Path(os.environ.get("IP_POOL_SUB_SLOTS_FILE") or (data_dir / "sub_slots.json"))
        fails_file = Path(os.environ.get("IP_POOL_SUB_FAILS_FILE") or (data_dir / "sub_source_fails.json"))
        backup_dir = Path(os.environ.get("IP_POOL_SUB_BACKUP_DIR") or (data_dir / "backups"))
        db_path = Path(os.environ.get("IP_POOL_DB") or (data_dir / "ip_pool.db"))

    storage: Optional[Storage] = None
    if db_path.is_file():
        prev_qc = os.environ.get("IP_POOL_DB_QUICK_CHECK")
        if prev_qc is None:
            os.environ["IP_POOL_DB_QUICK_CHECK"] = "off"
        try:
            storage = Storage(db_path=str(db_path))
        except Exception as exc:
            print(
                f"[SUB_HYGIENE_WARN] failed opening DB {db_path}: {redact_secrets(exc)}",
                file=sys.stderr,
            )
            storage = None
        finally:
            if prev_qc is None:
                os.environ.pop("IP_POOL_DB_QUICK_CHECK", None)

    try:
        registry = SubscriptionRegistry(
            secrets_file=secrets_file,
            meta_file=meta_file,
            slots_file=slots_file,
            fails_file=fails_file,
            backup_dir=backup_dir,
        )
        raw_report = registry.evaluate_and_clean_hygiene(
            storage,
            dry_run=not args.apply,
            min_fail_streak=max(1, int(args.min_fail_streak)),
            min_zero_healthy_streak=max(1, int(args.min_zero_healthy_streak)),
            min_age_hours=max(0, int(args.min_age_hours)),
            min_remaining_enabled=max(1, int(args.min_remaining_enabled)),
        )
        report = _redact_obj(raw_report)
    finally:
        if storage is not None:
            storage.close()

    if args.json:
        print(redact_secrets(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)))
    else:
        mode_label = "apply" if args.apply else "dry_run"
        summary_line = (
            f"[SUB_HYGIENE] mode={mode_label} evaluated={report['evaluated']} "
            f"candidates={report['candidate_count']} disabled={report['disabled_count']} "
            f"would_disable={report['would_disable_slots']} "
            f"disabled_slots={report['disabled_slots']} "
            f"remaining_enabled={report['remaining_enabled']}"
        )
        print(redact_secrets(summary_line))
        for cand in report.get("candidates") or []:
            detail = (
                f"  - SUB{cand.get('slot')} ({cand.get('label')}) "
                f"action={cand.get('action')} "
                f"reasons={','.join(cand.get('reasons') or [])} "
                f"url={cand.get('url_masked')}"
            )
            print(redact_secrets(detail))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
