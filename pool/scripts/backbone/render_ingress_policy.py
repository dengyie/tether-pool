#!/usr/bin/env python3
"""Render Clash/Mihomo ingress proxy-group YAML from /v1/backbone/policy.

Works on /usr/bin/python3 (Python 3.9+ stdlib fallback if PyYAML is absent).

Env config:
  IP_POOL_BACKBONE_API_BASE   default http://127.0.0.1:9100
  IP_POOL_BACKBONE_TOKEN      preferred backbone credential
  IP_POOL_API_TOKEN           global API credential
  IP_POOL_ADMIN_TOKEN         admin credential
  IP_POOL_SERVICE_TOKENS      comma-separated service=token pairs (uses 'backbone')
  IP_POOL_BACKBONE_TIMEOUT    HTTP timeout seconds, default 3.0

Exit codes:
  0  rendered (and validated / atomically written if requested)
  1  mihomo validation failed or output write failed
  2  configuration / API fetch error
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from typing import Any, Dict, List, Optional, Tuple
import urllib.error
import urllib.parse
import urllib.request

try:
    import yaml  # type: ignore
except ImportError:
    yaml = None  # pragma: no cover

DEFAULT_BASE = "http://127.0.0.1:9100"
DEFAULT_TIMEOUT = 3.0
DEFAULT_TEST_URL = "https://www.gstatic.com/generate_204"
DEFAULT_INTERVAL = 300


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


def _request_json(url: str, token: str, timeout: float) -> Any:
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    req = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    return json.loads(raw.decode("utf-8")) if raw else None


def _extract_candidates(payload: Any) -> List[Dict[str, Any]]:
    raw_items: List[Any] = []
    if isinstance(payload, list):
        raw_items = payload
    elif isinstance(payload, dict):
        for key in ("candidates", "nodes", "proxies", "items", "routes"):
            val = payload.get(key)
            if isinstance(val, list):
                raw_items = val
                break

    candidates: List[Dict[str, Any]] = []
    for item in raw_items:
        if isinstance(item, str):
            name = item.strip()
            if name:
                candidates.append({"name": name})
        elif isinstance(item, dict):
            name = (
                item.get("node_name")
                or item.get("exit_node")
                or item.get("node")
                or item.get("name")
                or item.get("proxy")
                or ""
            )
            name = str(name).strip()
            if not name:
                continue
            candidates.append(
                {
                    "name": name,
                    "route_via": item.get("route_via") or item.get("via") or "-",
                    "dialer_hint": item.get("dialer_hint") or "-",
                    "effective_rtt_ms": (
                        item.get("effective_rtt_ms")
                        if item.get("effective_rtt_ms") is not None
                        else item.get("rtt_ms", "-")
                    ),
                }
            )
    return candidates


def _yaml_scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    text = str(value)
    if (
        text == ""
        or text.lower() in {"true", "false", "null", "~", "yes", "no", "on", "off"}
        or any(ch in text for ch in ":#{}[]&*!|>'\"%@`\n\r")
        or text[0] in "-? "
        or text[-1] == " "
    ):
        escaped = text.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return text


def _dump_yaml(doc: Dict[str, Any]) -> str:
    if yaml is not None:
        return yaml.safe_dump(
            doc, sort_keys=False, allow_unicode=True, default_flow_style=False
        )

    lines: List[str] = []
    for key, val in doc.items():
        if isinstance(val, list):
            if not val:
                lines.append(f"{key}: []")
                continue
            lines.append(f"{key}:")
            for item in val:
                if isinstance(item, dict):
                    first = True
                    for k2, v2 in item.items():
                        prefix = "  - " if first else "    "
                        first = False
                        if isinstance(v2, list):
                            if not v2:
                                lines.append(f"{prefix}{k2}: []")
                            else:
                                lines.append(f"{prefix}{k2}:")
                                for elem in v2:
                                    lines.append(f"      - {_yaml_scalar(elem)}")
                        else:
                            lines.append(f"{prefix}{k2}: {_yaml_scalar(v2)}")
                else:
                    lines.append(f"  - {_yaml_scalar(item)}")
        else:
            lines.append(f"{key}: {_yaml_scalar(val)}")
    return "\n".join(lines) + "\n"


def render_policy_yaml(
    entry_id: str,
    user_tier: str,
    candidates: List[Dict[str, Any]],
    group_type: str = "fallback",
    target_region: Optional[str] = None,
    target_service: Optional[str] = None,
) -> str:
    group_name = f"backbone-{entry_id}-{user_tier}"
    proxy_names = [c["name"] for c in candidates]
    header = [
        "# Backbone ingress policy fragment (generated by render_ingress_policy.py)",
        f"# entry_id: {entry_id}  user_tier: {user_tier}  group: {group_name}",
    ]
    if target_region or target_service:
        header.append(
            f"# target_region: {target_region or '*'}  target_service: {target_service or '*'}"
        )
    header.append(f"# candidates ({len(candidates)}):")
    for c in candidates:
        header.append(
            f"#   - {c['name']}: route_via={c.get('route_via', '-')} "
            f"dialer_hint={c.get('dialer_hint', '-')} "
            f"effective_rtt_ms={c.get('effective_rtt_ms', '-')}"
        )

    doc = {
        "proxy-groups": [
            {
                "name": group_name,
                "type": group_type,
                "url": DEFAULT_TEST_URL,
                "interval": DEFAULT_INTERVAL,
                "proxies": proxy_names if proxy_names else ["REJECT"],
            }
        ]
    }
    return "\n".join(header) + "\n" + _dump_yaml(doc)


def validate_with_mihomo(
    mihomo_bin: str,
    entry_id: str,
    user_tier: str,
    candidates: List[Dict[str, Any]],
    group_type: str = "fallback",
) -> Tuple[bool, str]:
    """Validate generated proxy-group inside a minimal Mihomo config using `mihomo -t`."""
    proxy_names = [c["name"] for c in candidates]
    stub_proxies = [
        {"name": name, "type": "socks5", "server": "127.0.0.1", "port": 1080}
        for name in proxy_names
    ]
    group_name = f"backbone-{entry_id}-{user_tier}"
    wrapper = {
        "mixed-port": 0,
        "mode": "rule",
        "proxies": stub_proxies,
        "proxy-groups": [
            {
                "name": group_name,
                "type": group_type,
                "url": DEFAULT_TEST_URL,
                "interval": DEFAULT_INTERVAL,
                "proxies": proxy_names if proxy_names else ["REJECT"],
            }
        ],
        "rules": ["MATCH,DIRECT"],
    }
    wrapper_yaml = _dump_yaml(wrapper)
    try:
        with tempfile.TemporaryDirectory(prefix="mihomo_val_") as tmpdir:
            cfg_path = os.path.join(tmpdir, "config.yaml")
            with open(cfg_path, "w", encoding="utf-8") as fh:
                fh.write(wrapper_yaml)
            proc = subprocess.run(
                [mihomo_bin, "-t", "-f", cfg_path],
                capture_output=True,
                text=True,
                timeout=15,
            )
            if proc.returncode != 0:
                detail = (proc.stderr or proc.stdout or f"exit code {proc.returncode}").strip()
                return False, detail
            return True, (proc.stdout or "ok").strip()
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)


def atomic_write(output_path: str, content: str) -> None:
    abs_path = os.path.abspath(output_path)
    parent = os.path.dirname(abs_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp_path: Optional[str] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=parent or ".",
            prefix=".render_policy_",
            suffix=".tmp",
            delete=False,
        ) as fh:
            tmp_path = fh.name
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, abs_path)
        tmp_path = None
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Render Clash/Mihomo ingress proxy-groups from /v1/backbone/policy."
    )
    parser.add_argument("--entry-id", required=True, help="Backbone entry_id.")
    parser.add_argument(
        "--user-tier",
        choices=("premium", "standard"),
        default="standard",
        help="User tier (default: standard).",
    )
    parser.add_argument("--target-region", default=None, help="Optional target region.")
    parser.add_argument("--target-service", default=None, help="Optional target service.")
    parser.add_argument(
        "--limit",
        type=int,
        default=10,
        help="Maximum candidate exit nodes to request (default: 10).",
    )
    parser.add_argument(
        "--group-type",
        default="fallback",
        help="Clash proxy-group type (default: fallback).",
    )
    parser.add_argument(
        "--output",
        default=None,
        help="Output YAML path (written atomically via same-dir tempfile + os.replace).",
    )
    parser.add_argument(
        "--validate-mihomo",
        default=None,
        help="Optional path to mihomo binary; runs `mihomo -t` before writing --output.",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=None,
        help="HTTP timeout in seconds (default: IP_POOL_BACKBONE_TIMEOUT or 3.0).",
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

    params: Dict[str, str] = {
        "entry_id": args.entry_id.strip(),
        "user_tier": args.user_tier,
        "limit": str(max(1, int(args.limit))),
    }
    if args.target_region:
        params["target_region"] = args.target_region.strip()
    if args.target_service:
        params["target_service"] = args.target_service.strip()

    url = f"{base}/v1/backbone/policy?{urllib.parse.urlencode(params)}"
    try:
        payload = _request_json(url, token, timeout)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        print(f"Error: cannot fetch policy from {base}: {exc}", file=sys.stderr)
        return 2

    candidates = _extract_candidates(payload)
    if not candidates:
        print(
            f"Error: no candidates available for entry_id={args.entry_id.strip()} "
            f"user_tier={args.user_tier}; refusing to write empty/fail-open policy",
            file=sys.stderr,
        )
        return 1
    rendered = render_policy_yaml(
        entry_id=args.entry_id.strip(),
        user_tier=args.user_tier,
        candidates=candidates,
        group_type=args.group_type,
        target_region=args.target_region,
        target_service=args.target_service,
    )

    if args.validate_mihomo:
        ok, detail = validate_with_mihomo(
            args.validate_mihomo,
            entry_id=args.entry_id.strip(),
            user_tier=args.user_tier,
            candidates=candidates,
            group_type=args.group_type,
        )
        if not ok:
            print(f"Error: mihomo validation failed: {detail}", file=sys.stderr)
            return 1

    if args.output:
        try:
            atomic_write(args.output, rendered)
        except OSError as exc:
            print(f"Error: failed to write {args.output}: {exc}", file=sys.stderr)
            return 1
        print(f"[policy] wrote {len(candidates)} candidates to {args.output}")
    else:
        sys.stdout.write(rendered)

    return 0


if __name__ == "__main__":
    sys.exit(main())
