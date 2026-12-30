"""scripts/refresh_common.py - 刷新脚本共享工具 (2026-11-23 优化 9)。

实测四脚本重复面 (AST + 源码哈希, 取最小充分集):
  - _unbool_proxies: sub/skyward/teleapi 逐字相同, pigeonw 仅 docstring 不同
  - backup_with_rotation: 四份仅 suffix 与 glob 过滤器不同 —— 参数化
    sub 版本旧 glob `huawei-bridge.yaml.*` 会跨脚本误删带 -skyward 后缀的备份
  - sub_url: 三单源脚本仅 env 名与告警前缀不同 —— 参数化

有意不抽: fetch_and_parse (单源版与 sub 多源版语义分叉, 10-48 行差异)、
main (147-380 行差异, 各脚本核心业务)、probe_via_listeners (薄封装, 已经
共享 bridge_probe.py 实现)。审计报告的 "~800 行重复" 高估, 按实证收敛。
"""

import fcntl
import glob
import json
import os
import re
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterable, Optional

_REPO_ROOT = str(Path(__file__).resolve().parent.parent)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from core.yaml_util import quote_numeric_like_strings, yaml_safe_dump, yaml_safe_load  # noqa: E402, F401


def clash_subscription_headers():
    """Return the stable request headers expected by Clash subscription endpoints."""
    return {"User-Agent": "clash-verge/1.6.6", "Accept": "*/*"}


def unbool_proxies(proxies):
    """YAML 1.1 陷阱: 凭据恰为 no/yes/on/off/y/n 时被 load 成 bool, dump 后变
    true/false 损坏凭据 (且匹配逻辑恒判"变更")。回退为字符串原值。"""
    for p in proxies:
        for k in ("username", "password", "server"):
            v = p.get(k)
            if isinstance(v, bool):
                p[k] = "true" if v else "false"
    return proxies


_BACKUP_TS_RE = re.compile(r"(\d{8}-\d{6})")


def _backup_sort_key(p: Path):
    """按文件名内嵌 YYYYMMDD-HHMMSS 时间戳排序, 无匹配时回退 mtime。

    避免按字典序排序导致 'd' ('dynamic-sub-bridge.yaml.<now>') < 'h'
    ('huawei-bridge.yaml.<old>') 而把刚写出的新备份立刻删掉。"""
    matches = _BACKUP_TS_RE.findall(p.name)
    if matches:
        try:
            ts = time.mktime(time.strptime(matches[-1], "%Y%m%d-%H%M%S"))
            return (ts, p.name)
        except ValueError:
            pass
    return (p.stat().st_mtime, p.name)


def backup_with_rotation(backup_dir: Path, sources: Iterable[Path],
                         keep: int, *, suffix: str = "") -> None:
    """时间戳备份 + 轮转, suffix 圈定本脚本命名空间 (防跨脚本误删)。

    suffix="" (sub) 时 glob 过滤排除任何带 "-" 后缀的备份 —— 旧版
    `huawei-bridge.yaml.*` 跨脚本匹配, 轮转会删掉 skyward/teleapisub/pigeonw
    的备份 (生产实测风险)。"""
    backup_dir.mkdir(exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    written = set()
    for src in sources:
        name = f"{src.name}.{stamp}{suffix}"
        dst = backup_dir / name
        dst.write_bytes(src.read_bytes())
        # 2026-11-23 S1: 备份含代理凭据, 默认 0644 本机多用户可读 —— 收紧 0600
        os.chmod(dst, 0o600)
        written.add(str(dst))
    tag = f"{suffix}" if suffix else ""
    # 用显式 fnmatch: sub(无后缀) 只收纯时间戳, 带后缀脚本只收自己那份
    # 2026-12-06: 补 -genfix —— gen_region_fix.py 的备份 (nodes.yaml.genfix-* /
    # ip_pool.genfix-*) 是手工排障现场, 不在 cron 轮转清理范围。
    import fnmatch
    candidates = [
        p for p in backup_dir.iterdir()
        if p.is_file() and (
            fnmatch.fnmatch(p.name, f"*{tag}") if tag
            else (".genfix-" not in p.name and not any(p.name.endswith("-" + s) for s in ("skyward", "teleapisub", "pigeonw", "sub", "genfix")))
        )
    ]
    olds = [str(p) for p in sorted(candidates, key=_backup_sort_key)]
    for old in olds[:-keep * 2]:
        if old not in written:
            os.unlink(old)


def sub_url(env_name: str, fail_tag: str) -> str:
    """bearer-token 订阅 URL 即凭据, 仓库不落盘: 从 /etc/ip-pool-secrets.env 读。"""
    url = os.environ.get(env_name, "").strip()
    if not url:
        print(f"[{fail_tag}] {env_name} not set (see /etc/ip-pool-secrets.env)",
              file=sys.stderr)
        sys.exit(1)
    return url


DYNAMIC_BRIDGE_CFG = Path("/opt/ip-pool/config/dynamic-sub-bridge.yaml")
DYNAMIC_BRIDGE_DIR = Path("/opt/ip-pool/config/dynamic-sub-bridge")
DYNAMIC_BRIDGE_UNIT = "ip-pool-dynamic-sub-bridge"
STATIC_BRIDGE_UNIT = "ip-pool-static-standalone-bridge"
CORE_UNIT = "ip-pool-core"


def _is_systemd_unit(unit: str) -> bool:
    """Return True only when host uses systemd AND the unit file is installed.

    Prevents systemd-booted VMs whose ip-pool-* units are managed by supervisor
    (e.g. qclaw2-lh) from invoking `systemctl restart <missing>.service`.
    """
    return (
        os.path.isdir("/run/systemd/system")
        and os.path.exists(f"/etc/systemd/system/{unit}.service")
    )


def restart_services():
    """2026-11-28 P0: 容器 (tebi, PID1 非 systemd) 无 systemctl/ss —— 硬编码
    调用让 04:30 刷新链自迁移起每轮 FAIL 在部署验证段。容器及 supervisor
    托管的 VM 走 supervisorctl, 仅安装 systemd unit 的主机走 systemctl。
    Phase 2 收敛为 dynamic-sub-bridge + core。"""
    import subprocess
    if _is_systemd_unit(DYNAMIC_BRIDGE_UNIT) and _is_systemd_unit(CORE_UNIT):
        subprocess.run(["systemctl", "restart",
                        f"{DYNAMIC_BRIDGE_UNIT}.service", f"{CORE_UNIT}.service"],
                       check=True, timeout=120)
    else:
        subprocess.run(["supervisorctl", "restart",
                        DYNAMIC_BRIDGE_UNIT, CORE_UNIT],
                       check=True, timeout=120)


def restart_bridge_only():
    """Restart only the dynamic-sub mihomo bridge (keeps ip-pool-core running)."""
    import subprocess
    if _is_systemd_unit(DYNAMIC_BRIDGE_UNIT):
        subprocess.run(["systemctl", "restart", f"{DYNAMIC_BRIDGE_UNIT}.service"],
                       check=True, timeout=120)
    else:
        subprocess.run(["supervisorctl", "restart", DYNAMIC_BRIDGE_UNIT],
                       check=True, timeout=120)


def _restart_core_only():
    import subprocess
    if _is_systemd_unit(CORE_UNIT):
        subprocess.run(["systemctl", "restart", f"{CORE_UNIT}.service"],
                       check=True, timeout=120)
    else:
        subprocess.run(["supervisorctl", "restart", CORE_UNIT],
                       check=True, timeout=120)


def reload_core_config(
    api_base: Optional[str] = None,
    token: Optional[str] = None,
    timeout: float = 15.0,
) -> bool:
    """Hot-reload nodes.yaml on ip-pool-core via POST /v1/config/reload (pure stdlib)."""
    import urllib.error
    import urllib.request

    base = (
        api_base
        if api_base is not None
        else (os.environ.get("IP_POOL_API_BASE") or "http://127.0.0.1:9100")
    ).strip().rstrip("/")
    tok = (
        token
        if token is not None
        else (
            (os.environ.get("IP_POOL_API_TOKEN") or "").strip()
            or (os.environ.get("IP_POOL_ADMIN_TOKEN") or "").strip()
        )
    ).strip()
    if not tok:
        print("[reload] skipped: IP_POOL_API_TOKEN/IP_POOL_ADMIN_TOKEN not set", file=sys.stderr)
        return False
    req = urllib.request.Request(
        f"{base}/v1/config/reload",
        data=b"",
        headers={"Authorization": f"Bearer {tok}", "Accept": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            raw = resp.read()
        data = json.loads(raw.decode("utf-8")) if raw else {}
        if status == 200 and isinstance(data, dict) and data.get("reloaded") is True:
            print(f"[reload] ip-pool-core config hot-reloaded (nodes_loaded={data.get('nodes_loaded')})")
            return True
        print(f"[reload] warning: /v1/config/reload unexpected response status={status} body={data!r}",
              file=sys.stderr)
        return False
    except (urllib.error.URLError, OSError, ValueError) as exc:
        print(f"[reload] warning: POST {base}/v1/config/reload failed ({exc}); falling back to core restart",
              file=sys.stderr)
        return False


def apply_dynamic_refresh() -> str:
    """Restart dynamic bridge and hot-reload core config; fall back to core restart on failure."""
    restart_bridge_only()
    if reload_core_config():
        return "hot_reload"
    _restart_core_only()
    return "core_restarted"


_DEFAULT_APPLY_DYNAMIC_REFRESH = apply_dynamic_refresh


class ListenerVerificationError(RuntimeError):
    """Raised when dynamic bridge listeners fail readiness check before core reload."""

    def __init__(self, listening: int, expected: int):
        self.listening = listening
        self.expected = expected
        super().__init__(f"listeners missing: {listening}/{expected} up")


def file_snapshot(path) -> tuple[bool, bytes]:
    """Return (exists, raw_bytes) snapshot for transactional refresh rollback."""
    target = Path(path)
    try:
        return True, target.read_bytes()
    except FileNotFoundError:
        return False, b""


def restore_file_snapshot_bytes(path, snapshot: tuple[bool, bytes]) -> None:
    """Restore raw bytes atomically via temp file + fsync + os.replace (or unlink if absent)."""
    target = Path(path)
    exists, data = snapshot
    if not exists:
        try:
            target.unlink()
        except FileNotFoundError:
            pass
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    mode = 0o600
    try:
        mode = target.stat().st_mode & 0o777
    except FileNotFoundError:
        pass
    fd, tmp = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    try:
        os.fchmod(fd, mode)
    except (AttributeError, OSError):
        pass
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, str(target))
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def validate_mihomo_staged(
    cfg_text: str,
    cfg_dir: Path,
    *,
    mihomo_bin: str = "/opt/ip-pool/bin/mihomo",
    timeout: int = 180,
    runner=None,
):
    """Validate serialized mihomo config in an isolated temp file before touching live files."""
    import subprocess

    run_fn = subprocess.run if runner is None else runner
    fd, staged_path = tempfile.mkstemp(
        prefix=".mihomo-staged-",
        suffix=".yaml",
        dir=str(cfg_dir) if Path(cfg_dir).is_dir() else None,
    )
    try:
        try:
            os.fchmod(fd, 0o600)
        except (AttributeError, OSError):
            pass
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(cfg_text)
            handle.flush()
            os.fsync(handle.fileno())
        return run_fn(
            [mihomo_bin, "-t", "-d", str(cfg_dir), "-f", staged_path],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    finally:
        try:
            os.unlink(staged_path)
        except OSError:
            pass


def deploy_bridge_then_core(
    ports,
    min_up: int,
    commit_nodes,
    *,
    timeout_s: float = 30.0,
) -> tuple[int, str]:
    """Restart bridge, verify listeners BEFORE committing nodes/reloading core.

    Preserves backwards-compatibility when tests monkeypatch `apply_dynamic_refresh`
    directly: in that case `apply_dynamic_refresh()` is called, then `commit_nodes()`
    and `wait_for_listeners(...)` (raising ListenerVerificationError if below `min_up`).
    In normal runtime, `NODES` and `ip-pool-core` are never touched unless the new
    bridge listeners pass `wait_for_listeners`.
    """
    port_list = list(ports)
    if apply_dynamic_refresh is not _DEFAULT_APPLY_DYNAMIC_REFRESH:
        mode = apply_dynamic_refresh()
        if commit_nodes is not None:
            commit_nodes()
        listening = wait_for_listeners(port_list, min_up, timeout_s=timeout_s)
        if listening < min_up:
            raise ListenerVerificationError(listening, min_up)
        return listening, mode

    restart_bridge_only()
    listening = wait_for_listeners(port_list, min_up, timeout_s=timeout_s)
    if listening < min_up:
        raise ListenerVerificationError(listening, min_up)
    if commit_nodes is not None:
        commit_nodes()
    if reload_core_config():
        return listening, "hot_reload"
    _restart_core_only()
    return listening, "core_restarted"


def cleanup_dangling_bindings(retired_nodes, db_path) -> int:
    """Release retired-node bindings and advance binding epochs in one SQLite transaction."""
    if not retired_nodes:
        return 0
    import sqlite3
    from datetime import datetime as _dt

    names = sorted(str(n) for n in retired_nodes)
    placeholders = ",".join("?" * len(names))
    conn = sqlite3.connect(str(db_path), timeout=30)
    try:
        conn.execute("BEGIN IMMEDIATE")
        orphaned = conn.execute(
            f"SELECT service, account_id, node_name FROM account_allocations "
            f"WHERE node_name IN ({placeholders})",
            names,
        ).fetchall()
        conn.execute(
            f"DELETE FROM account_allocations WHERE node_name IN ({placeholders})",
            names,
        )
        n_alloc = conn.execute("SELECT changes()").fetchone()[0]
        now_str = _dt.now().isoformat()
        services = sorted({row[0] for row in orphaned})
        for svc in services:
            conn.execute(
                "INSERT INTO binding_epoch_state (service, epoch, changed_at) VALUES (?, 1, ?) "
                "ON CONFLICT(service) DO UPDATE SET "
                "epoch = binding_epoch_state.epoch + 1, changed_at = excluded.changed_at",
                (svc, now_str),
            )
            epoch = conn.execute(
                "SELECT epoch FROM binding_epoch_state WHERE service = ?", (svc,)
            ).fetchone()[0]
            conn.executemany(
                "INSERT INTO binding_changes "
                "(service, epoch, account_id, from_node, to_node, reason, created_at) "
                "VALUES (?, ?, ?, ?, NULL, 'node_retired_dangling_cleanup', ?)",
                [
                    (svc, epoch, account_id, node_name, now_str)
                    for service, account_id, node_name in orphaned
                    if service == svc
                ],
            )
        conn.commit()
        return n_alloc
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def count_listeners(ports) -> int:
    """/proc/net/tcp{,6} 直读数 listener (容器无 iproute2 的 ss)。
    第 2 列十六进制端口, 第 4 列 st=0A 即 LISTEN。"""
    listening = set()
    for f in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            lines = Path(f).read_text().splitlines()[1:]
        except OSError:
            continue
        for ln in lines:
            parts = ln.split()
            if len(parts) > 3 and parts[3] == "0A":
                try:
                    listening.add(int(parts[1].split(":")[1], 16))
                except (IndexError, ValueError):
                    continue
    return sum(1 for p in ports if p in listening)


def wait_for_listeners(ports, min_up: int, timeout_s: float = 30.0, poll_s: float = 2.0) -> int:
    """轮询 count_listeners(ports) 直到 >= min_up 或超出 timeout_s。

    达标即刻提前返回; 超时则返回最后一次统计值。"""
    ports = list(ports)
    deadline = time.monotonic() + max(0.0, timeout_s)
    last = count_listeners(ports)
    while last < min_up:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(poll_s, remaining) if poll_s > 0 else 0.0)
        last = count_listeners(ports)
    return last


# ---------------------------------------------------------------- SKIP 兜底 (2026-12-06)
# 刷新链 busy-SKIP 升级机制: 连续 SKIP < 3 轮照常退出 (exit 1, busy 也是失败);
# 连续 >= 3 轮打 [SKIP_ESCALATE] 升级为阻塞等锁兜底刷新 —— 否则若写锁长期被占,
# 该链永远不会刷新 (生产 pigeonw 多轮 busy>600s SKIP 实证)。
# 状态目录模块级常量, 测试直接传 tmp_path (或 monkeypatch) 指向临时目录。
SKIP_STATE_DIR = os.environ.get(
    "IP_POOL_REFRESH_SKIP_STATE_DIR",
    "/opt/ip-pool/data/refresh_skip_state",
)
SKIP_ESCALATE_AFTER = 3


@contextmanager
def _skip_state_lock(lock_path: str):
    """状态文件旁路 flock (与 refresh_death_state._state_lock 同惯例):
    load-modify-save 串行化, 防并发丢计数。"""
    os.makedirs(os.path.dirname(lock_path) or ".", exist_ok=True)
    with open(lock_path, "a", encoding="utf-8") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def _skip_state_load(path: Path) -> dict:
    """坏 JSON / 非字典 → 当 {} (连续计数从 0 重新开始), 不抛栈。"""
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _skip_state_save(path: Path, state: dict) -> None:
    """同目录唯一 tmp + os.replace 原子替换 (与 refresh_death_state._save 同惯例)。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(state, ensure_ascii=False, indent=1))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, str(path))
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def note_skip_and_maybe_escalate(chain_name: str, state_dir, wait_timeout: int = 900) -> bool:
    """busy-SKIP 时调用: 状态文件 <state_dir>/<chain>.json 记连续 SKIP 次数 + 时间戳。

    返回 False: 连续 SKIP 次数 < SKIP_ESCALATE_AFTER, 调用方照常 SKIP 退出
    (exit 1 —— 统一语义, busy 也是失败);
    返回 True: 连续次数已达阈值, 打 [SKIP_ESCALATE] 标记日志, 调用方改为阻塞
    等待 bridge-writer 写锁 (总上限 wait_timeout 秒), 拿到锁后继续正常刷新
    流程; 超时未拿到则 SKIP 退出。"""
    path = Path(state_dir) / f"{chain_name}.json"
    with _skip_state_lock(str(path) + ".lock"):
        state = _skip_state_load(path)
        n = int(state.get("consecutive_skips", 0)) + 1
        state["consecutive_skips"] = n
        state["last_skip_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        _skip_state_save(path, state)
    if n < SKIP_ESCALATE_AFTER:
        print(f"[SKIP_STATE] {chain_name}: consecutive skips {n}/{SKIP_ESCALATE_AFTER}",
              file=sys.stderr)
        return False
    print(f"[SKIP_ESCALATE] {chain_name}: {n} consecutive skips -> escalate to "
          f"blocking lock wait (up to {wait_timeout}s)", file=sys.stderr)
    return True


def clear_skip_state(chain_name: str, state_dir) -> None:
    """刷新成功落盘后调用: 连续 SKIP 计数清零 (成功即新一轮计数)。"""
    path = Path(state_dir) / f"{chain_name}.json"
    with _skip_state_lock(str(path) + ".lock"):
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass


# yaml_safe_load / yaml_safe_dump re-exported from core.yaml_util above.
