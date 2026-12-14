#!/usr/bin/env python3
"""Safe, zero-shell-eval secret loader & scoped launcher for IP-Pool services.

Reads /etc/ip-pool-secrets.env (systemd EnvironmentFile syntax) as literal
key/value pairs without shell evaluation — preventing unquoted '&' in
subscription URLs from splitting commands in bash `.` and preventing secret
leakage into unrelated processes (e.g. SUB*_URL leaking into ip-pool-core or
ip-pool-mesh-chain).
"""

from __future__ import annotations

import argparse
import ipaddress
import os
import re
import sys
from typing import Dict, Iterable, List, Optional, Tuple

DEFAULT_SECRETS_FILE = "/etc/ip-pool-secrets.env"

_CORE_ALLOW_EXACT = frozenset({"GATEWAY_PASSWORD", "GATEWAY_EXPORT_SECRET"})
_CORE_ALLOW_PREFIXES = ("IP_POOL_", "BACKBONE_")
_BACKBONE_ALLOW_EXACT = frozenset({
    "IP_POOL_API_TOKEN",
    "IP_POOL_ADMIN_TOKEN",
    "IP_POOL_SERVICE_TOKENS",
    "IP_POOL_API_BASE",
    "INGRESS_TRAFFIC_LOG",
    "INGRESS_BRIDGE_STATE_FILE",
})
_BACKBONE_ALLOW_PREFIXES = ("IP_POOL_BACKBONE_", "BACKBONE_")
_BACKBONE_SERVICE_TOKEN_ALLOW = frozenset({"backbone"})

_SUB_URL_RE = re.compile(r"^SUB\d+_(?:URL|RELAY)$")
_REFRESH_EXTRA_EXACT = frozenset({
    "PIGEONW_SUB_URL",
    "SKYWARD_SUB_URL",
    "TELEAPISUB_URL",
    "SUB_SOURCE_DEATH_AFTER",
    "PIGEONW_DEATH_AFTER",
    "SKYWARD_DEATH_AFTER",
    "TELEAPISUB_DEATH_AFTER",
})
_REFRESH_DENY_EXACT = frozenset({"IP_POOL_SERVICE_TOKENS"})


def _filter_service_tokens(raw: str, allowed_services: frozenset) -> str:
    """Keep only comma-separated ``service=token`` entries for allowed_services."""
    kept: List[str] = []
    for pair in (raw or "").split(","):
        if "=" not in pair:
            continue
        svc, tok = pair.split("=", 1)
        svc_s = svc.strip()
        tok_s = tok.strip()
        if svc_s and tok_s and svc_s in allowed_services:
            kept.append(f"{svc_s}={tok_s}")
    return ",".join(kept)


def is_loopback_host(host: str) -> bool:
    """Return True iff host resolves syntactically to a loopback address."""
    cleaned = (host or "").strip()
    if cleaned.startswith("[") and cleaned.endswith("]"):
        cleaned = cleaned[1:-1]
    if cleaned.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(cleaned).is_loopback
    except ValueError:
        return False


def parse_env_file(path: str) -> Dict[str, str]:
    """Parse KEY=VAL lines literally without shell expansion or command splitting."""
    parsed: Dict[str, str] = {}
    with open(path, "r", encoding="utf-8") as fh:
        for raw_line in fh:
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export ") or line.startswith("export\t"):
                line = line[6:].lstrip()
            if "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
                continue
            val = val.strip()
            if len(val) >= 2 and (
                (val[0] == '"' and val[-1] == '"')
                or (val[0] == "'" and val[-1] == "'")
            ):
                val = val[1:-1]
            parsed[key] = val
    return parsed


def key_allowed_for_scope(key: str, scope: str) -> bool:
    """Allowlist predicate per service role."""
    if scope == "all":
        return True
    if scope == "mesh-chain":
        return False
    is_core_key = key in _CORE_ALLOW_EXACT or key.startswith(_CORE_ALLOW_PREFIXES)
    if scope in ("core", "api"):
        return is_core_key
    if scope == "backbone":
        return key in _BACKBONE_ALLOW_EXACT or key.startswith(_BACKBONE_ALLOW_PREFIXES)
    if scope == "refresh":
        if key in _REFRESH_DENY_EXACT:
            return False
        return (
            key.startswith(_CORE_ALLOW_PREFIXES)
            or key in _REFRESH_EXTRA_EXACT
            or bool(_SUB_URL_RE.match(key))
        )
    raise ValueError(f"Unknown secrets scope: {scope!r}")


def build_scoped_env(
    base_env: Dict[str, str],
    secrets: Dict[str, str],
    scope: str,
    *,
    override: bool = False,
) -> Dict[str, str]:
    """Return a copy of base_env with only scope-approved keys populated."""
    env = dict(base_env)
    for key, val in secrets.items():
        if not key_allowed_for_scope(key, scope):
            continue
        effective_val = val
        if scope == "backbone" and key == "IP_POOL_SERVICE_TOKENS":
            effective_val = _filter_service_tokens(val, _BACKBONE_SERVICE_TOKEN_ALLOW)
            if not effective_val:
                continue
        if override or key not in env:
            env[key] = effective_val
    if scope in ("core", "api", "mesh-chain"):
        env.setdefault("MALLOC_ARENA_MAX", "2")
    return env


def validate_embedded_gateway_password(env: Dict[str, str], *, force_check: bool = False) -> Optional[str]:
    """Return error message if exposed embedded/standalone gateway lacks a password."""
    embed = (env.get("IP_POOL_EMBED_GATEWAY") or "0").strip().lower() in ("1", "true", "yes")
    gw_host = (env.get("GATEWAY_HOST") or "127.0.0.1").strip()
    must_require = force_check or (embed and not is_loopback_host(gw_host))
    if not must_require:
        return None
    pw = (env.get("GATEWAY_PASSWORD") or "").strip()
    if not pw:
        return "GATEWAY_PASSWORD must be set and non-blank"
    return None


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Scoped secret loader for IP-Pool processes")
    parser.add_argument(
        "--scope",
        required=True,
        choices=("core", "api", "mesh-chain", "refresh", "backbone", "all"),
        help="Service secret allowlist scope",
    )
    parser.add_argument(
        "--secrets-file",
        default=os.environ.get("IP_POOL_SECRETS_FILE") or DEFAULT_SECRETS_FILE,
        help="Path to root-only secrets env file",
    )
    parser.add_argument(
        "--override",
        action="store_true",
        help="Allow secrets file values to overwrite already-set env vars",
    )
    parser.add_argument(
        "--check-gateway-password",
        action="store_true",
        help="Always enforce non-blank GATEWAY_PASSWORD",
    )
    parser.add_argument(
        "--check-only",
        action="store_true",
        help="Validate scoped env/secrets and exit without executing a command",
    )
    parser.add_argument("cmd", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)

    cmd = list(args.cmd)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]

    secrets: Dict[str, str] = {}
    if args.secrets_file and os.path.exists(args.secrets_file):
        try:
            secrets = parse_env_file(args.secrets_file)
        except OSError as exc:
            print(f"[secrets_env] failed reading {args.secrets_file}: {exc}", file=sys.stderr)
            return 1

    env = build_scoped_env(os.environ, secrets, args.scope, override=args.override)

    enforce_pw = args.check_gateway_password or args.scope in ("core", "api")
    if enforce_pw:
        err = validate_embedded_gateway_password(
            env,
            force_check=args.check_gateway_password,
        )
        if err:
            print(f"[secrets_env] {err}", file=sys.stderr)
            return 1

    if args.check_only:
        return 0
    if not cmd:
        print("[secrets_env] missing command after --", file=sys.stderr)
        return 2
    os.execvpe(cmd[0], cmd, env)
    return 127


if __name__ == "__main__":
    raise SystemExit(main())
