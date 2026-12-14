#!/usr/bin/env bash
# Trigger or pull the gateway's Clash client-export (GET /sub/clash?token=...).
# Supports ETag / If-None-Match (HTTP 304 no-op) and optional decoupled output
# via SHARE_GATEWAY_SYNC_DEST while preserving co-located default behavior.
# Run with root or gateway-token read access. Cron: */10.
set -euo pipefail

STATE=${SHARE_STATE_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}
CLASH_DIR=${SHARE_CLASH_DIR:-$(dirname "$STATE")/clash}
TOKEN_FILE=${SHARE_GATEWAY_EXPORT_TOKEN:-$CLASH_DIR/subscriptions/client-export.token}
GATEWAY=${SHARE_GATEWAY_BASE:-http://127.0.0.1:2053}
ETAG_FILE=${SHARE_GATEWAY_ETAG_FILE:-$STATE/.gateway-export.etag}
SYNC_DEST=${SHARE_GATEWAY_SYNC_DEST:-}

TOKEN=$(tr -d '\r\n' < "$TOKEN_FILE")

TMP_HDR=$(mktemp)
TMP_BODY=$(mktemp)
TMP_CFG=$(mktemp)
cleanup() {
  rm -f "$TMP_HDR" "$TMP_BODY" "$TMP_CFG"
}
trap cleanup EXIT

# Token goes exclusively via stdin config, not argv, so it never appears in `ps`.
# -q/--noproxy: curlrc on deployment hosts may configure an external proxy.
chmod 600 "$TMP_CFG"
printf 'url = "%s/sub/clash?token=%s"\n' "$GATEWAY" "$TOKEN" > "$TMP_CFG"

CURL_ARGS=(-q --noproxy '*' -sS --max-time 20 -K "$TMP_CFG" -D "$TMP_HDR" -o "$TMP_BODY" -w '%{http_code}')
if [ -s "$ETAG_FILE" ]; then
  OLD_ETAG=$(tr -d '\r\n' < "$ETAG_FILE")
  if [ -n "$OLD_ETAG" ]; then
    # Pass If-None-Match as direct argv rather than -K so quoted ETags ("...") are preserved verbatim.
    CURL_ARGS+=(-H "If-None-Match: $OLD_ETAG")
  fi
fi

HTTP_CODE=$(curl "${CURL_ARGS[@]}" || true)

if [ "$HTTP_CODE" = "304" ]; then
  exit 0
fi

if [ "$HTTP_CODE" != "200" ]; then
  echo "sync-from-gateway: unexpected HTTP ${HTTP_CODE:-error}" >&2
  exit 1
fi

if [ -n "$SYNC_DEST" ]; then
  if [ ! -s "$TMP_BODY" ]; then
    echo "sync-from-gateway: empty YAML body on 200" >&2
    exit 1
  fi
  mkdir -p "$(dirname "$SYNC_DEST")"
  TMP_OUT=$(mktemp "$(dirname "$SYNC_DEST")/.mango-clash.XXXXXX")
  chmod 644 "$TMP_OUT"
  cat "$TMP_BODY" > "$TMP_OUT"
  mv -f "$TMP_OUT" "$SYNC_DEST"
fi

NEW_ETAG=$(awk 'tolower($0) ~ /^etag:/ {sub(/^[^:]+:[[:space:]]*/, ""); sub(/\r$/, ""); print; exit}' "$TMP_HDR")
if [ -n "$NEW_ETAG" ]; then
  mkdir -p "$(dirname "$ETAG_FILE")"
  TMP_ETAG=$(mktemp "$(dirname "$ETAG_FILE")/.etag.XXXXXX")
  chmod 600 "$TMP_ETAG"
  printf '%s\n' "$NEW_ETAG" > "$TMP_ETAG"
  mv -f "$TMP_ETAG" "$ETAG_FILE"
fi
