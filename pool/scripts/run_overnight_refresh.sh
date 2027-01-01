#!/usr/bin/env bash
# Sequential overnight dynamic-pool refresh orchestrator.
# Uses secrets_env.py (--scope refresh, zero shell eval) so unquoted '&' in
# subscription URLs is never split by bash.
set -u

SECRETS_FILE="${IP_POOL_SECRETS_FILE:-/etc/ip-pool-secrets.env}"
REPO_DIR="${IP_POOL_DIR:-/opt/ip-pool}"
if [ -n "${IP_POOL_PYTHON:-}" ]; then
  PYTHON_BIN="$IP_POOL_PYTHON"
elif [ -x "${REPO_DIR}/.venv/bin/python3" ]; then
  PYTHON_BIN="${REPO_DIR}/.venv/bin/python3"
else
  PYTHON_BIN="/usr/bin/python3"
fi
LOG_DIR="${IP_POOL_REFRESH_LOG_DIR:-/var/log}"

cd "$REPO_DIR" || exit 1

run_step() {
  local name="$1"
  local script="$2"
  local logfile="$3"
  local rc=0
  printf '[%s] [overnight] starting %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$name" >> "$logfile"
  if [ -f "$REPO_DIR/scripts/secrets_env.py" ]; then
    (
      cd "$REPO_DIR" && "$PYTHON_BIN" "$REPO_DIR/scripts/secrets_env.py" \
        --scope refresh --secrets-file "$SECRETS_FILE" \
        -- "$PYTHON_BIN" "$REPO_DIR/scripts/$script"
    ) >> "$logfile" 2>&1
  else
    (
      cd "$REPO_DIR" && "$PYTHON_BIN" -c '
import os, re, sys
sec, scr = sys.argv[1], sys.argv[2]
env = dict(os.environ)
if os.path.exists(sec):
    for raw in open(sec, encoding="utf-8"):
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip()
        if len(v) >= 2 and ((v[0] == v[-1] == "\"") or (v[0] == v[-1] == chr(39))):
            v = v[1:-1]
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k):
            env.setdefault(k, v)
os.execvpe(sys.executable, [sys.executable, scr], env)
' "$SECRETS_FILE" "$REPO_DIR/scripts/$script"
    ) >> "$logfile" 2>&1
  fi
  rc=$?
  printf '[%s] [overnight] finished %s rc=%d\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$name" "$rc" >> "$logfile"
  return "$rc"
}

rc_sub=0
rc_pigeonw=0
rc_skyward=0
rc_teleapi=0

run_step "sub" "sub_pool_refresh.py" "$LOG_DIR/sub_pool_refresh.log" || rc_sub=$?

SUB_OVERNIGHT_HYGIENE="${SUB_OVERNIGHT_HYGIENE:-dry_run}"
if [ "$SUB_OVERNIGHT_HYGIENE" = "dry_run" ] || [ "$SUB_OVERNIGHT_HYGIENE" = "apply" ]; then
  hygiene_flag="--dry-run"
  if [ "$SUB_OVERNIGHT_HYGIENE" = "apply" ]; then
    hygiene_flag="--apply"
  fi
  hygiene_rc=0
  printf '[%s] [overnight] starting sub_hygiene mode=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$SUB_OVERNIGHT_HYGIENE" >> "$LOG_DIR/sub_pool_refresh.log"
  if [ -f "$REPO_DIR/scripts/secrets_env.py" ]; then
    (
      cd "$REPO_DIR" && "$PYTHON_BIN" "$REPO_DIR/scripts/secrets_env.py" \
        --scope refresh --secrets-file "$SECRETS_FILE" \
        -- "$PYTHON_BIN" "$REPO_DIR/scripts/sub_hygiene_cli.py" \
        --secrets-file "$SECRETS_FILE" "$hygiene_flag"
    ) >> "$LOG_DIR/sub_pool_refresh.log" 2>&1 || hygiene_rc=$?
  else
    (
      cd "$REPO_DIR" && "$PYTHON_BIN" "$REPO_DIR/scripts/sub_hygiene_cli.py" \
        --secrets-file "$SECRETS_FILE" "$hygiene_flag"
    ) >> "$LOG_DIR/sub_pool_refresh.log" 2>&1 || hygiene_rc=$?
  fi
  printf '[%s] [overnight] finished sub_hygiene rc=%d\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$hygiene_rc" >> "$LOG_DIR/sub_pool_refresh.log"
  if [ "$SUB_OVERNIGHT_HYGIENE" = "apply" ] && [ "$hygiene_rc" -ne 0 ] && [ "$rc_sub" -eq 0 ]; then
    rc_sub="$hygiene_rc"
  fi
fi

if [ "${IP_POOL_SKIP_PIGEONW:-0}" = "1" ]; then
  printf '[%s] [overnight] skipping pigeonw (IP_POOL_SKIP_PIGEONW=1)\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" >> "$LOG_DIR/pigeonw_pool_refresh.log"
else
  run_step "pigeonw" "pigeonw_pool_refresh.py" "$LOG_DIR/pigeonw_pool_refresh.log" || rc_pigeonw=$?
fi
if [ "${IP_POOL_SKIP_SKYWARD:-0}" = "1" ]; then
  printf '[%s] [overnight] skipping skyward (IP_POOL_SKIP_SKYWARD=1)\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" >> "$LOG_DIR/skyward_pool_refresh.log"
else
  run_step "skyward" "skyward_pool_refresh.py" "$LOG_DIR/skyward_pool_refresh.log" || rc_skyward=$?
fi
run_step "teleapi" "teleapi_pool_refresh.py" "$LOG_DIR/teleapisub_pool_refresh.log" || rc_teleapi=$?

echo "[overnight] summary: sub=$rc_sub pigeonw=$rc_pigeonw skyward=$rc_skyward teleapi=$rc_teleapi"

if [ "$rc_sub" -eq 0 ] && [ "$rc_pigeonw" -eq 0 ] && [ "$rc_skyward" -eq 0 ] && [ "$rc_teleapi" -eq 0 ]; then
  exit 0
fi
exit 1
