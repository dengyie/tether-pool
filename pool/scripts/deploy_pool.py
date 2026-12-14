#!/usr/bin/env python3
"""Reproducible monorepo-to-host deployer for pool/ (/opt/ip-pool).

Features:
- Packs only git-tracked files under `pool/` (preserves 0755 bits and enforces LF).
- Never touches runtime state/secrets (`data/`, `logs/`, `bin/`, `.venv/`, `.env`,
  `config/nodes.yaml`, `config/node_groups.yaml`).
- Records deployed commit SHA in `<dest>/.DEPLOYED_SHA` and asserts zero CRLF on target.
- Safely restarts `ip-pool-core` via supervisor when requested; refuses to activate
  standby systemd services unless `--allow-standby-start` is explicitly given.
"""

from __future__ import annotations

import argparse
import base64
import io
import os
import subprocess
import sys
import tarfile
from pathlib import Path
from typing import List, Optional, Tuple

PRESERVE_EXACT = frozenset({
    "config/nodes.yaml",
    "config/node_groups.yaml",
    ".env",
})
PRESERVE_PREFIXES = ("data/", "logs/", "bin/", ".venv/")
BINARY_EXTS = frozenset({
    ".png", ".ico", ".jpg", ".jpeg", ".webp", ".woff", ".woff2", ".db", ".gz", ".zip",
})
TEXT_EXTS = frozenset({
    ".py", ".sh", ".yaml", ".yml", ".md", ".txt", ".conf", ".service", ".timer", ".html", ".json", ".toml", "",
})


def _resolve_repo_root(start: Optional[Path] = None) -> Path:
    base = (start or Path(__file__).resolve()).parent
    for cand in (base, *base.parents):
        if (cand / ".git").exists() and (cand / "pool").is_dir():
            return cand
    out = subprocess.check_output(
        ["git", "-C", str(base), "rev-parse", "--show-toplevel"],
        text=True,
    ).strip()
    return Path(out)


def _should_skip(rel: str) -> bool:
    norm = rel.lstrip("./").replace("\\", "/")
    if norm in PRESERVE_EXACT:
        return True
    return any(norm.startswith(pref) for pref in PRESERVE_PREFIXES)


def build_archive(repo_root: Path) -> Tuple[bytes, int, List[str], str]:
    """Build deterministic LF-clean tar.gz bytes from tracked `pool/` files."""
    head_sha = subprocess.check_output(
        ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
        text=True,
    ).strip()
    ls_out = subprocess.check_output(
        ["git", "-C", str(repo_root), "ls-files", "-s", "--", "pool/", "shared/mango_shared/"],
        text=True,
    )
    buf = io.BytesIO()
    count = 0
    skipped: List[str] = []
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for line in ls_out.splitlines():
            parts = line.split(None, 3)
            if len(parts) != 4:
                continue
            mode_str, _, _, git_path = parts
            if git_path.startswith("pool/"):
                rel = git_path[len("pool/"):]
            elif git_path.startswith("shared/mango_shared/"):
                rel = git_path[len("shared/"):]
            else:
                continue
            if _should_skip(rel):
                skipped.append(rel)
                continue
            src = repo_root / git_path
            if not src.is_file():
                continue
            raw = src.read_bytes()
            suf = src.suffix.lower()
            if suf in TEXT_EXTS and suf not in BINARY_EXTS:
                raw = raw.replace(b"\r\n", b"\n")
            ti = tarfile.TarInfo(rel)
            ti.size = len(raw)
            ti.mode = 0o755 if (mode_str == "100755" or suf == ".sh") else 0o644
            ti.uid = 0
            ti.gid = 0
            ti.uname = "root"
            ti.gname = "root"
            tf.addfile(ti, io.BytesIO(raw))
            count += 1
    return buf.getvalue(), count, skipped, head_sha


def _remote_script(
    archive_b64: str,
    dest: str,
    sha: str,
    *,
    restart: bool,
    allow_standby_start: bool,
    skip_health: bool,
    use_sudo: bool,
) -> str:
    sudo_prefix = "sudo -n " if use_sudo else ""
    return f"""
set -euo pipefail
{sudo_prefix}bash -s << 'EOSU'
set -euo pipefail
DEST={dest!r}
SHA={sha!r}
mkdir -p "$DEST"
python3 - << 'PY'
import base64, io, tarfile
from pathlib import Path
raw = base64.b64decode("{archive_b64}")
dst = Path("{dest}")
skip_exact = {{"config/nodes.yaml", "config/node_groups.yaml", ".env"}}
with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as tf:
    for m in tf.getmembers():
        norm = m.name.lstrip("./")
        if norm in skip_exact or norm.startswith(("data/", "logs/", "bin/", ".venv/")):
            continue
        tf.extract(m, dst)
bad = []
for p in dst.rglob("*"):
    if any(part in (".venv", "data", "logs", "bin") for part in p.parts):
        continue
    if p.is_file() and p.suffix in {{".py", ".sh", ".yaml", ".yml", ".md", ".conf", ".service", ".timer", ""}}:
        if b"\\r" in p.read_bytes():
            bad.append(str(p))
print("CRLF_COUNT:", len(bad), bad[:5])
assert not bad, bad
PY
printf '%s' "$SHA" > "$DEST/.DEPLOYED_SHA"
chmod 644 "$DEST/.DEPLOYED_SHA"
echo "DEPLOYED_SHA: $SHA"

if {"true" if restart else "false"}; then
    if command -v supervisorctl >/dev/null 2>&1 && supervisorctl status ip-pool-core >/dev/null 2>&1; then
        supervisorctl restart ip-pool-core
        for _ in 1 2 3 4 5; do
            if curl -q --noproxy '*' -fsS http://127.0.0.1:9100/health >/dev/null 2>&1; then
                break
            fi
            sleep 2
        done
        supervisorctl status | grep '^ip-pool-' || true
    elif [ -f /etc/systemd/system/ip-pool-standby-watchdog.timer ]; then
        if {"true" if allow_standby_start else "false"}; then
            systemctl restart ip-pool-core || true
        else
            echo "STANDBY_HOST_GUARD: refused to start inactive standby units"
        fi
    fi
fi

if {"false" if skip_health else "true"}; then
    if command -v supervisorctl >/dev/null 2>&1 && supervisorctl status ip-pool-core >/dev/null 2>&1; then
        curl -q --noproxy '*' -fsS -w '\\nHEALTH_HTTP:%{{http_code}}\\n' http://127.0.0.1:9100/health
    fi
fi
EOSU
""".lstrip()


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--host", required=True, help="SSH host alias (e.g. tebi, aws-oregon)")
    ap.add_argument("--dest", default="/opt/ip-pool", help="Target directory on host")
    ap.add_argument("--sudo", action="store_true", help="Escalate with sudo -n on remote host")
    ap.add_argument("--restart", action="store_true", help="Restart ip-pool-core after deploy")
    ap.add_argument("--allow-standby-start", action="store_true", help="Override standby guard on DR hosts")
    ap.add_argument("--skip-health", action="store_true", help="Skip /health verification")
    ap.add_argument("--dry-run", action="store_true", help="Build archive and print summary without SSH")
    args = ap.parse_args(argv)

    repo_root = _resolve_repo_root()
    archive_bytes, count, skipped, sha = build_archive(repo_root)
    print(f"repo={repo_root} sha={sha[:12]} files={count} archive_bytes={len(archive_bytes)} skipped={skipped}")
    if args.dry_run:
        return 0

    b64 = base64.b64encode(archive_bytes).decode("ascii")
    remote = _remote_script(
        b64,
        args.dest,
        sha,
        restart=args.restart,
        allow_standby_start=args.allow_standby_start,
        skip_health=args.skip_health,
        use_sudo=args.sudo,
    ).replace("\r\n", "\n")

    proc = subprocess.run(
        ["ssh", args.host, "tr -d '\\r' | bash -s"],
        input=remote.encode("utf-8"),
        check=False,
    )
    return int(proc.returncode)


if __name__ == "__main__":
    sys.exit(main())
