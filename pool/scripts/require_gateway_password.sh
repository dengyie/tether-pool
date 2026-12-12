#!/usr/bin/env bash
# Refuse to start an exposed embedded gateway without a non-blank password.
set -euo pipefail

SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" >/dev/null 2>&1 && pwd )"
password=${GATEWAY_PASSWORD:-}
if [[ -n "${password//[[:space:]]/}" ]]; then
    exit 0
fi

SECRETS_FILE="${IP_POOL_SECRETS_FILE:-/etc/ip-pool-secrets.env}"
if [[ -r "$SECRETS_FILE" ]] && command -v python3 >/dev/null 2>&1; then
    exec python3 "$SCRIPT_DIR/secrets_env.py" --scope core --check-gateway-password --check-only --secrets-file "$SECRETS_FILE"
fi

echo "GATEWAY_PASSWORD must be set and non-blank" >&2
exit 1
