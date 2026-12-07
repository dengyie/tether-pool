#!/usr/bin/env python3
"""sub15_snapshot_refresh.py — SUB15 file:// 快照自动续供 (2026-12-05, §62 遗留).

背景: SUB15 (fb.750bet.shop anytls 57口) tebi 直拉被 ESA 按 CN IP 403,
当时 Mac 拉取→scp→SUB15_URL=file:///opt/ip-pool/data/sub15/clash-latest.yaml。
Mac 已退役 → 快照 2026-12-01 陈旧且无续供, 源内容 2026-12-19 到期。

方案 (本脚本): 每日经本机网关 (127.0.0.1:9101, 鉴权 GATEWAY_PASSWORD,
出口非 CN IP 实测 200) 拉取真实订阅源, 校验后原子替换快照。
sub_pool_refresh 照常读 file:// 即可, 无需改动。

源 URL 载体: /etc/ip-pool-sub15.env (0600, root) — 单行 KEY=VALUE:
  SUB15_SOURCE_URL=https://fb.750bet.shop/...
URL 不入 argv/日志/代码。未配置: 保留旧快照并退出 0 ([SUB15_SKIP]); 拉取或校验失败: 保留旧快照, 退出 1 (cron 日志可见)。

用法: python3 /opt/ip-pool/scripts/sub15_snapshot_refresh.py
"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

_REPO_ROOT = str(Path(__file__).resolve().parent.parent)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from core.yaml_util import yaml_safe_load  # noqa: E402

SECRETS = Path("/etc/ip-pool-sub15.env")
SECRETS_MAIN = Path("/etc/ip-pool-secrets.env")
SNAPSHOT = Path("/opt/ip-pool/data/sub15/clash-latest.yaml")
GATEWAY = "http://127.0.0.1:9101"


def read_kv(path: Path, key: str) -> str:
    try:
        text = path.read_text()
    except OSError:
        return ""
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line or line.startswith("#"):
            continue
        k, _, v = line.partition("=")
        if k.strip() != key:
            continue
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"\x27":
            v = v[1:-1]
        return v
    return ""


def main() -> int:
    url = read_kv(SECRETS, "SUB15_SOURCE_URL")
    if not url:
        print("[SUB15_SKIP] SUB15_SOURCE_URL not set in /etc/ip-pool-sub15.env; snapshot kept", file=sys.stderr)
        return 0
    pw = read_kv(SECRETS_MAIN, "GATEWAY_PASSWORD")
    if not pw:
        print("[-] GATEWAY_PASSWORD missing; cannot dial gateway", file=sys.stderr)
        return 1
    gw = GATEWAY[len("http://"):]
    proxy = "http://clash-export:" + pw + "@" + gw

    def _curl_quote(val: str) -> str:
        return val.replace("\\", "\\\\").replace('"', '\\"')

    SNAPSHOT.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "wb", dir=str(SNAPSHOT.parent), prefix=".sub15.", suffix=".tmp", delete=False
    ) as tf:
        tmp = Path(tf.name)
    try:
        # Pass proxy (with GATEWAY_PASSWORD) & token-bearing URL over stdin so neither hits /proc/*/cmdline
        curl_cfg = f'proxy = "{_curl_quote(proxy)}"\nurl = "{_curl_quote(url)}"\n'
        r = subprocess.run(
            ["curl", "-sS", "--max-time", "45", "-K", "-",
             "-A", "clash-verge/1.6.6", "-o", str(tmp)],
            input=curl_cfg, capture_output=True, text=True, timeout=60)
        if r.returncode != 0:
            print(f"[-] curl rc={r.returncode}: {r.stderr[-200:]}", file=sys.stderr)
            return 1
        data = yaml_safe_load(tmp.read_bytes()) or {}
        proxies = data.get("proxies") or []
        if not isinstance(proxies, list) or len(proxies) < 10:
            print(f"[-] fetched doc has {len(proxies)} proxies; refusing to replace snapshot", file=sys.stderr)
            return 1
        os.chmod(tmp, 0o600)
        os.replace(tmp, SNAPSHOT)
        print(f"[+] SUB15 snapshot refreshed: {len(proxies)} proxies -> {SNAPSHOT}")
        return 0
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


if __name__ == "__main__":
    sys.exit(main())
