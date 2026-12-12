#!/usr/bin/env bash
# Refuse to start an exposed embedded gateway without a non-blank password.
set -euo pipefail

password=${GATEWAY_PASSWORD:-}
if [[ -z "${password//[[:space:]]/}" ]]; then
    echo "GATEWAY_PASSWORD must be set and non-blank" >&2
    exit 1
fi
