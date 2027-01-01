#!/usr/bin/env python3
"""sub 订阅池每日刷新: 拉取 -> 探活 -> 全量替换 sub-xxx 节点 (桥核 25001+ 端口段复用).

多源 (2026-11-18): 支持 SUB1_URL / SUB2_URL / ... 任意多个订阅源, 按源序号加
s<n>- 前缀 (is_sub 识别依赖); 某源拉取失败时沿用该源上一轮条目, 只有全部源都
失败才保留现状 —— 单源挂掉不再冻结整个池子.

加固 (2026-11-14 深度 review):
- flock 单实例锁 (cron 与手动运行互斥, 探活临时 mihomo 不与主探活/其他刷新打架)
- 换绑悬空清理: 替换后 sub 节点名集变化, 旧节点名上的 account 绑定直接释放
  (sqlite delete), 消费端下次 acquire 自然重绑, 不会指到已不存在的节点
- 失败非零退出 + 明确 stderr 标记 [SUB_REFRESH_FAIL], 日志可 grep 告警
- 备份带时间戳并保留最近 7 份, 不再覆盖固定名
"""
import argparse, base64, json, re, socket, subprocess, sys, time, urllib.request, urllib.error, urllib.parse, os, glob
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows test fallback
    fcntl = None

try:
    from refresh_common import (
        ListenerVerificationError,
        clash_subscription_headers,
        cleanup_dangling_bindings as _common_cleanup_dangling_bindings,
        deploy_bridge_then_core,
        file_snapshot,
        quote_numeric_like_strings,
        restore_file_snapshot_bytes,
        validate_mihomo_staged,
        yaml_safe_dump,
        yaml_safe_load,
    )
except ImportError:  # pragma: no cover
    from scripts.refresh_common import (
        ListenerVerificationError,
        clash_subscription_headers,
        cleanup_dangling_bindings as _common_cleanup_dangling_bindings,
        deploy_bridge_then_core,
        file_snapshot,
        quote_numeric_like_strings,
        restore_file_snapshot_bytes,
        validate_mihomo_staged,
        yaml_safe_dump,
        yaml_safe_load,
    )

from core.subscription_parser import (
    JUNK_SERVERS,
    PERMANENT_HTTP,
    RATE_LIMITED_HTTP,
    DeviceLimitedSubError,
    PermanentSubError,
    RateLimitedSubError,
    _CN_REGION,
    _EN_REGION,
    _EN_REGION_PAT,
    _INFO_ENTRY_RE,
    _b64_decode_loose,
    _decode_base64_uri_subscription,
    _decode_ss_userinfo,
    _flag_cc,
    _looks_like_base64_uri_list,
    _parse_ss_uri,
    _parse_uri_to_clash,
    _raise_on_subscription_error,
    inspect_device_limit_payload,
    parse_subscription_payload,
    redact_secrets,
    region_of,
)

# 订阅侧拒绝的分层 (2026-11-19 review): 410/404 = 链接冻结/失效, 重试只会
# 加重风控或纯浪费; 401/403 = 鉴权/风控拒绝, 重试有害; 429 = 限速, 语义是
# "退避后可再试" —— 读 Retry-After 等一次, 无头时仅重试 1 次 (而非 3 次)。
_SUB_PROXY_RE = re.compile(r"^s\d+-")


def is_sub_proxy_name(name) -> bool:
    """Match all s<N>- proxy names including two-digit/three-digit sources (SUB10+)."""
    return bool(_SUB_PROXY_RE.match(str(name or "")))

# bearer-token 型订阅 URL 即凭据, 仓库不落盘: 从 /etc/ip-pool-secrets.env 读。
def _sub_sources():
    """发现所有 SUB<n>_URL 订阅源, 返回 [(序号, url)] (按序号排序)。"""
    found = []
    for k, v in os.environ.items():
        m = re.fullmatch(r"SUB(\d+)_URL", k)
        if m and v.strip():
            found.append((int(m.group(1)), v.strip()))
    if not found:
        print("[SUB_REFRESH_FAIL] no SUB<n>_URL set (see /etc/ip-pool-secrets.env)", file=sys.stderr)
        sys.exit(1)
    return sorted(found)

CFG = Path("/opt/ip-pool/config/dynamic-sub-bridge.yaml")
CFG_DIR = Path("/opt/ip-pool/config/dynamic-sub-bridge")
NODES = Path("/opt/ip-pool/config/nodes.yaml")
DB = Path("/opt/ip-pool/data/ip_pool.db")
LOCK = Path("/tmp/sub_pool_refresh.lock")
BACKUP_DIR = Path("/opt/ip-pool/config/backups")
BASE_PORT = 25947
MAX_PORT = 28999          # 25947-28999 = 3053 slots; leaves 29000-29700 buffer before teleapisub 29701-30699;
                          # 25501-25946 被本桥 skyward(35)/teleapisub(246) listener 占用, sub 段必须跳过
PROBE_POOL = 61001
KEEP_BACKUPS = 7
_DEFAULT_SUB_META_STATE = Path("/opt/ip-pool/data/sub_sources_meta.json")
SUB_META_STATE = _DEFAULT_SUB_META_STATE
_DEFAULT_SUB_RUNS_STATE = Path("/opt/ip-pool/data/sub_refresh_runs.jsonl")
SUB_RUNS_STATE = _DEFAULT_SUB_RUNS_STATE
_DEFAULT_FAILS_STATE = Path("/opt/ip-pool/data/sub_source_fails.json")
FAILS_STATE = _DEFAULT_FAILS_STATE
_DEFAULT_SECRETS_FILE = Path("/etc/ip-pool-secrets.env")
SECRETS_FILE = _DEFAULT_SECRETS_FILE
_ACTIVE_SUB_URL_RE = re.compile(r"^(?:export\s+)?SUB(\d+)_URL=(.*)$")


def _proxy_slot_id(name):
    """Extract integer slot ID from `s<N>-...` proxy/vendor name, or None."""
    m = re.match(r"^s(\d+)-", str(name or ""))
    return int(m.group(1)) if m else None


def _node_slot_id(node):
    """Extract integer slot ID from a nodes.yaml sub entry, or None."""
    if not isinstance(node, dict) or not SUB_NODE_RE.match(str(node.get("name") or "")):
        return None
    sid = _proxy_slot_id(node.get("vendor_name"))
    if sid is not None:
        return sid
    for tag in (node.get("tags") or []):
        m = re.fullmatch(r"s(\d+)", str(tag or ""))
        if m:
            return int(m.group(1))
    return None


def parse_slots_arg(raw):
    """Parse comma-separated positive integer slot IDs into a sorted unique list."""
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        raise ValueError("empty --slots value")
    parsed = []
    for part in text.split(","):
        tok = part.strip()
        if not tok or not tok.isdigit():
            raise ValueError(f"invalid slot id {part!r}; expected positive integer")
        val = int(tok)
        if val < 1:
            raise ValueError(f"slot id must be >= 1, got {val}")
        parsed.append(val)
    return sorted(set(parsed))


def _resolve_meta_path(meta_path=None):
    if meta_path is not None:
        return Path(meta_path)
    if SUB_META_STATE != _DEFAULT_SUB_META_STATE:
        return Path(SUB_META_STATE)
    env_meta = os.environ.get("IP_POOL_SUB_META_FILE", "").strip()
    if env_meta:
        return Path(env_meta)
    env_data = os.environ.get("IP_POOL_DATA_DIR", "").strip()
    if env_data:
        return Path(env_data) / "sub_sources_meta.json"
    return Path(SUB_META_STATE)


def _resolve_runs_path(runs_path=None):
    if runs_path is not None:
        return Path(runs_path)
    if SUB_RUNS_STATE != _DEFAULT_SUB_RUNS_STATE:
        return Path(SUB_RUNS_STATE)
    env_runs = os.environ.get("IP_POOL_SUB_RUNS_FILE", "").strip()
    if env_runs:
        return Path(env_runs)
    if SUB_META_STATE != _DEFAULT_SUB_META_STATE:
        return Path(SUB_META_STATE).with_name("sub_refresh_runs.jsonl")
    env_data = os.environ.get("IP_POOL_DATA_DIR", "").strip()
    if env_data:
        return Path(env_data) / "sub_refresh_runs.jsonl"
    env_meta = os.environ.get("IP_POOL_SUB_META_FILE", "").strip()
    if env_meta:
        return Path(env_meta).with_name("sub_refresh_runs.jsonl")
    return Path(SUB_RUNS_STATE)


def _resolve_secrets_path(secrets_path=None):
    if secrets_path is not None:
        return Path(secrets_path)
    if SECRETS_FILE != _DEFAULT_SECRETS_FILE:
        return Path(SECRETS_FILE)
    env_sec = os.environ.get("IP_POOL_SECRETS_FILE", "").strip()
    if env_sec:
        return Path(env_sec)
    if FAILS_STATE != _DEFAULT_FAILS_STATE:
        return None
    return Path(SECRETS_FILE)


def _unquote_env_value(val):
    s = str(val or "").strip()
    if len(s) >= 2 and ((s[0] == '"' and s[-1] == '"') or (s[0] == "'" and s[-1] == "'")):
        return s[1:-1]
    return s


def _read_live_sub_urls(secrets_path=None):
    """Read active SUB<N>_URL values from secrets.env if configured and readable."""
    target = _resolve_secrets_path(secrets_path)
    if target is None or not target.is_file():
        return None
    try:
        lines = target.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    urls = {}
    for raw in lines:
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        m = _ACTIVE_SUB_URL_RE.match(s)
        if m:
            urls[int(m.group(1))] = _unquote_env_value(m.group(2)).strip()
    return urls


@contextmanager
def _sub_registry_lock(meta_path=None):
    target = _resolve_meta_path(meta_path)
    if meta_path is None and target == _DEFAULT_SUB_META_STATE and FAILS_STATE != _DEFAULT_FAILS_STATE:
        lock_path = Path(FAILS_STATE).with_name(".sub_registry.lock")
    else:
        lock_path = target.with_name(".sub_registry.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(lock_path, "a+", encoding="utf-8")
    try:
        if fcntl is not None:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        if fcntl is not None:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        fh.close()


def _atomic_write_json_0600(target, payload):
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.tmp.{os.getpid()}")
    text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    fd = os.open(tmp, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass
        os.replace(tmp, target)
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def update_meta_after_refresh(
    alive_counts, *, device_limited_slots=None, meta_path=None, now_iso=None
):
    """Persist per-slot alive counts, device-limit state, and zero_healthy_streak under .sub_registry.lock."""
    target = _resolve_meta_path(meta_path)
    ts = now_iso or datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    dl_slots = {
        int(k): redact_secrets(str(v or ""))[:200]
        for k, v in (device_limited_slots or {}).items()
    }
    with _sub_registry_lock(meta_path):
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            raw = {}
        if isinstance(raw, dict) and isinstance(raw.get("sources"), dict):
            meta = {"version": int(raw.get("version") or 1), "sources": dict(raw["sources"])}
        elif isinstance(raw, dict):
            meta = {
                "version": 1,
                "sources": {str(k): v for k, v in raw.items() if str(k).isdigit() and isinstance(v, dict)},
            }
        else:
            meta = {"version": 1, "sources": {}}

        sources_meta = meta["sources"]
        all_slots = sorted({int(s) for s in alive_counts} | set(dl_slots))
        for slot in all_slots:
            key = str(slot)
            rec = dict(sources_meta.get(key) or {})
            rec.setdefault("label", f"SUB{slot}")
            alive_n = max(0, int(alive_counts.get(slot, 0)))
            rec["last_alive_count"] = alive_n
            if slot in dl_slots:
                rec["device_limited"] = True
                rec["device_limit_reason"] = dl_slots[slot]
                rec["last_device_limit_at"] = ts
            elif alive_n == 0:
                rec["zero_healthy_streak"] = int(rec.get("zero_healthy_streak") or 0) + 1
            else:
                rec["zero_healthy_streak"] = 0
                rec["last_healthy_at"] = ts
                rec["device_limited"] = False
                rec["device_limit_reason"] = ""
                if isinstance(rec.get("last_probe"), dict) and rec["last_probe"].get("device_limited"):
                    lp = dict(rec["last_probe"])
                    lp["device_limited"] = False
                    lp["device_limit_reason"] = None
                    rec["last_probe"] = lp
            rec["updated_at"] = ts
            sources_meta[key] = rec

        _atomic_write_json_0600(target, meta)
        return meta


def _best_effort_update_meta(alive_counts, *, device_limited_slots=None):
    try:
        update_meta_after_refresh(alive_counts, device_limited_slots=device_limited_slots)
    except Exception as meta_err:
        print(f"[SUB_META_WARN] failed updating sub_sources_meta: {redact_secrets(meta_err)}", file=sys.stderr)


def _redact_json_value(val):
    if isinstance(val, str):
        return redact_secrets(val)
    if isinstance(val, list):
        return [_redact_json_value(v) for v in val]
    if isinstance(val, dict):
        return {str(k): _redact_json_value(v) for k, v in val.items()}
    return val


def record_refresh_run_summary(summary, *, runs_path=None, max_entries=50):
    """Append 1 redacted JSON summary line under _sub_registry_lock(), capped to newest 50 lines."""
    target = _resolve_runs_path(runs_path)
    lock_hint = (
        target.with_name("sub_sources_meta.json")
        if (runs_path is not None or target != _DEFAULT_SUB_RUNS_STATE)
        else None
    )
    clean = _redact_json_value(dict(summary or {}))
    line = redact_secrets(json.dumps(clean, ensure_ascii=False, sort_keys=True))
    cap = max(1, int(max_entries))

    with _sub_registry_lock(lock_hint):
        existing = []
        if target.is_file():
            try:
                existing = [
                    ln for ln in target.read_text(encoding="utf-8", errors="replace").splitlines()
                    if ln.strip()
                ]
            except OSError:
                existing = []
        kept = (existing + [line])[-cap:]
        text = "\n".join(kept) + "\n"
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(f".{target.name}.tmp.{os.getpid()}")
        fd = os.open(tmp, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(text)
                handle.flush()
                try:
                    os.fsync(handle.fileno())
                except OSError:
                    pass
            os.replace(tmp, target)
            try:
                os.chmod(target, 0o600)
            except OSError:
                pass
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    return clean


def _best_effort_record_run_summary(summary):
    try:
        record_refresh_run_summary(summary)
    except Exception as run_err:
        print(f"[SUB_RUN_WARN] failed recording sub_refresh_runs.jsonl: {redact_secrets(run_err)}", file=sys.stderr)

# --- 粘性槽位台账 (2026-12-10 F9 根修) -------------------------------------
# 旧实现在 alive 顺序上编号 (port=BASE+i, name=clash-<port>-sub-<i>): 某个上游
# 掉线/恢复会让其后所有 i 顺移, 于是「同一个名字」下一轮指向另一条上游 ——
# 线上 16 条订阅一轮 456 个槽位的 region 静默翻转 (2026-12-10 02:10→03:22
# yaml 实测), 绑在这些名字上的账号 (158 个) 被无审计地换到别的国家, 且不推进
# epoch, 下游缓存永远不知道。槽位改按 vendor_name 粘性分配: 活着的上游保留
# 上一轮端口, 新上游取最小空闲端口, 死掉的上游端口释放 —— 名字与上游一一
# 绑定, 名字消失即真实退役 (既有 dangling 清理路径接管, 带 epoch/审计)。
SLOTS_STATE = Path("/opt/ip-pool/data/sub_slots.json")
SUB_NODE_RE = re.compile(r"^clash-\d+-sub-\d+$")


def load_slot_state(path=None):
    """读槽位台账 {"version":1,"next_seq":N,"slots":{vendor:{"port","seq"}}}。

    损坏/缺失一律回退空台账 (调用方再从 nodes.yaml bootstrap), 绝不因台账
    异常阻断刷新。只存 vendor_name/port/seq —— 不含任何凭据。
    """
    try:
        raw = json.loads(Path(path or SLOTS_STATE).read_text())
        if not isinstance(raw, dict) or int(raw.get("version", 0)) != 1:
            return {"version": 1, "next_seq": 0, "slots": {}}
        slots = {}
        raw_slots = raw.get("slots")
        if isinstance(raw_slots, dict):
            for key, val in raw_slots.items():
                if not isinstance(val, dict):
                    continue
                try:
                    port, seq = int(val["port"]), int(val["seq"])
                except (KeyError, TypeError, ValueError):
                    continue
                if BASE_PORT <= port <= MAX_PORT and seq >= 0:
                    slots[str(key)] = {"port": port, "seq": seq}
        return {"version": 1, "next_seq": max(int(raw.get("next_seq") or 0), 0), "slots": slots}
    except (OSError, ValueError, TypeError):
        return {"version": 1, "next_seq": 0, "slots": {}}


def save_slot_state(state, path=None):
    """原子写 0600 (tmp+replace), 并清理失败留下的临时文件。"""
    target = Path(path or SLOTS_STATE)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    fd = os.open(tmp, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w") as handle:
            json.dump(state, handle, ensure_ascii=False, indent=1, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, target)
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _file_snapshot(path):
    """Return (exists, bytes) for an artifact that must be recoverable."""
    return file_snapshot(path)


def _restore_file_snapshot(path, snapshot):
    """Restore raw artifact bytes atomically, including the absent-file state."""
    restore_file_snapshot_bytes(path, snapshot)


def write_config_pair(cfg_text, nodes_text=None, cfg_path=CFG, nodes_path=NODES):
    """Atomically snapshot CFG/NODES and write CFG (plus NODES if provided)."""
    cfg_before = _file_snapshot(cfg_path)
    nodes_before = _file_snapshot(nodes_path)
    try:
        from atomic_yaml import atomic_write_text
        atomic_write_text(cfg_path, cfg_text)
        if nodes_text is not None:
            atomic_write_text(nodes_path, nodes_text)
    except Exception:
        _restore_file_snapshot(cfg_path, cfg_before)
        _restore_file_snapshot(nodes_path, nodes_before)
        raise
    return cfg_before, nodes_before


def _restore_backup_pair():
    """Restore the newest complete sub CFG/NODES backup pair atomically."""
    own_suffixes = ("-skyward", "-teleapisub", "-pigeonw", "-sub", "-genfix")
    cfg_baks = [p for p in sorted(glob.glob(str(BACKUP_DIR / f"{CFG.name}.*")))
                if not any(p.endswith(s) for s in own_suffixes)]
    nodes_baks = [p for p in sorted(glob.glob(str(BACKUP_DIR / f"{NODES.name}.*")))
                  if not any(p.endswith(s) for s in own_suffixes)]
    cfg_by_stamp = {p.rsplit(".", 1)[-1]: p for p in cfg_baks}
    nodes_by_stamp = {p.rsplit(".", 1)[-1]: p for p in nodes_baks}
    common = sorted(set(cfg_by_stamp) & set(nodes_by_stamp))
    if not common:
        raise RuntimeError("no complete matching CFG/NODES backup pair")
    stamp = common[-1]
    restore_file_snapshot_bytes(CFG, (True, Path(cfg_by_stamp[stamp]).read_bytes()))
    restore_file_snapshot_bytes(NODES, (True, Path(nodes_by_stamp[stamp]).read_bytes()))


def _restore_refresh_state(cfg_before, nodes_before, slots_before, old_ports=(), *, restart=True):
    """Restore all refresh artifacts and re-activate old config, failing closed."""
    try:
        _restore_file_snapshot(CFG, cfg_before)
        _restore_file_snapshot(NODES, nodes_before)
    except Exception as primary_error:
        print("[SUB_REFRESH_ROLLBACK] in-memory restore failed; trying matched backup pair",
              file=sys.stderr)
        try:
            _restore_backup_pair()
        except Exception as backup_error:
            print("[SUB_REFRESH_ROLLBACK_FAIL] config restore failed: %s; backup restore failed: %s"
                  % (redact_secrets(primary_error), redact_secrets(backup_error)), file=sys.stderr)
            raise
    try:
        _restore_file_snapshot(SLOTS_STATE, slots_before)
    except Exception as slot_err:
        print("[SUB_REFRESH_ROLLBACK_WARN] slot state restore failed: %s"
              % redact_secrets(slot_err), file=sys.stderr)
    if restart:
        _restart_services()
        if old_ports:
            from refresh_common import wait_for_listeners
            expected = max(0, len(old_ports) - 2)
            listening = wait_for_listeners(old_ports, expected, timeout_s=30.0)
            if listening < expected:
                raise RuntimeError(f"rollback listeners missing: {listening}/{expected}")


def cleanup_dangling_bindings(retired_nodes, db_path=DB):
    """Release retired-node bindings in one rollback-safe SQLite transaction."""
    return _common_cleanup_dangling_bindings(retired_nodes, db_path)


def seed_slots_from_nodes(nodes):
    """从现有 nodes.yaml 的 sub 条目 bootstrap 台账 (vendor_name -> 端口/序号)。

    首次启用粘性槽位时用它继承当前映射, 避免全池改名 (改名会把所有存量
    绑定打成悬空, 一次性清空 158 个账号的绑定)。
    """
    out = {}
    for node in nodes or []:
        name = str(node.get("name") or "")
        vendor = node.get("vendor_name")
        if not SUB_NODE_RE.match(name) or not vendor:
            continue
        try:
            port = int(node.get("port"))
        except (TypeError, ValueError):
            continue
        if not BASE_PORT <= port <= MAX_PORT:
            continue
        match = re.search(r"-sub-(\d+)$", name)
        seq = int(match.group(1)) if match else port - BASE_PORT
        out[str(vendor)] = {"port": port, "seq": seq}
    return out


def assign_slots(names, prev_slots, next_seq, base_port=None, max_port=None, occupied_ports=None):
    """按 vendor_name 粘性分配端口/序号, 返回 (assign, next_seq, stats)。

    - 活着的上游沿用上一轮端口 (顺序/存活数变化不再影响别人的端口);
    - 新上游取最小空闲端口 (端口可回收, 名字因序号单调递增而永不复用);
    - 消失的上游其端口释放 (stats["released"] 仅审计用);
    - 端口不够时多余名字进 stats["dropped"], 调用方按既有的截断告警处理。
    """
    base = BASE_PORT if base_port is None else int(base_port)
    top = MAX_PORT if max_port is None else int(max_port)
    prev = prev_slots if isinstance(prev_slots, dict) else {}
    reserved = {int(p) for p in (occupied_ports or ())}
    assign, used = {}, {}
    for key in names:
        entry = prev.get(key)
        if not isinstance(entry, dict):
            continue
        try:
            port, seq = int(entry.get("port")), int(entry.get("seq"))
        except (TypeError, ValueError):
            continue
        # 端口越界 / 台账内自撞 / 外部占用 (targeted refresh 保留槽位): 视为无记录, 交给新分配
        if not base <= port <= top or seq < 0 or port in used or port in reserved:
            continue
        assign[key] = {"port": port, "seq": seq}
        used[port] = key

    stats = {
        "reused": len(assign),
        "new": 0,
        "dropped": 0,
        "released": len({str(k) for k in prev} - set(names)),
    }
    nxt = max(int(next_seq or 0), 0)
    # 序号必须超过台账里已用过的最大值, 否则新名字会与仍在别处的旧名字撞车
    for entry in prev.values():
        if isinstance(entry, dict):
            try:
                nxt = max(nxt, int(entry.get("seq", -1)) + 1)
            except (TypeError, ValueError):
                continue
    free = [p for p in range(base, top + 1) if p not in used and p not in reserved]
    for key in names:
        if key in assign:
            continue
        if not free:
            stats["dropped"] += 1
            continue
        port = free.pop(0)
        assign[key] = {"port": port, "seq": nxt}
        used[port] = key
        nxt += 1
        stats["new"] += 1
    return assign, nxt, stats

def backup_with_rotation():
    # 2026-11-23 优化 9: 抽 refresh_common.backup_with_rotation; suffix="" 时
    # glob 只收纯时间戳备份 —— 旧版 `huawei-bridge.yaml.*` 跨脚本匹配会误删
    # skyward/teleapisub/pigeonw 的带后缀备份 (轮转最老位时)。
    from refresh_common import backup_with_rotation as _bwr
    _bwr(BACKUP_DIR, (CFG, NODES), KEEP_BACKUPS)

def _restart_services():
    # 2026-12-09: 仅重启 dynamic-sub-bridge + 热重载 core 配置, 避免断开 :9101 活跃连接
    from refresh_common import apply_dynamic_refresh
    return apply_dynamic_refresh()


_DEFAULT_RESTART_SERVICES = _restart_services

def _count_listeners(ports):
    # 2026-11-28 P0: /proc 直读代替 ss 命令 (容器无 iproute2), 统一实现
    from refresh_common import count_listeners
    return count_listeners(ports)

def _unbool_proxies(proxies):
    from refresh_common import unbool_proxies
    return unbool_proxies(proxies)


def _safe_port(val):
    try:
        return int(val or 0)
    except (TypeError, ValueError):
        return 0


def _classify_http_error(e):
    """HTTPError -> (异常实例, 剩余重试次数)。分类是唯一的, fetch 只按它循环。"""
    raw_detail = ""
    detail = ""
    try:
        raw_detail = e.read()[:512].decode("utf-8", "replace")
        detail = redact_secrets(raw_detail[:200].strip())
    except Exception:
        pass
    notice = inspect_device_limit_payload(raw_detail) or inspect_device_limit_payload(detail)
    if notice:
        msg_part = detail or notice
        return DeviceLimitedSubError(f"HTTP {e.code} {msg_part}".strip()), 0
    if e.code in PERMANENT_HTTP:
        return PermanentSubError(f"HTTP {e.code} {detail}".strip()), 0
    if e.code in RATE_LIMITED_HTTP:
        ra = e.headers.get("Retry-After") if e.headers else None
        try:
            wait = int(ra) if ra else None
        except (TypeError, ValueError):
            wait = None
        if wait is not None and wait <= 60:
            # Retry-After 可等且不长: 等这一次, 之后按预算耗尽处理 (不再连打)
            time.sleep(wait)
            return RateLimitedSubError(e.code, wait), 0
        # 无头或等待过长: 傻等不如低频再试, 给 1 次重试预算
        return RateLimitedSubError(e.code), 1
    return e, 2  # 瞬时错误: 保持原 3 次全量重试


def fetch_and_parse(url):
    import yaml
    # 部分机场订阅拒默认 python-urllib UA (403): 与 pigeonw 刷新同款 curl 身份;
    # VPS 直连偶发握手超时, 3 次重试后才交回主流程 (触发该源 carry-over)。
    # 但 4xx 明确拒绝不重试: 机场风控把连续拉取算作"异常拉取", 越重试越封。
    remaining = 2  # 首次之外的重试预算
    while True:
        try:
            req = urllib.request.Request(url, headers=clash_subscription_headers())
            raw = urllib.request.urlopen(req, timeout=30).read().decode("utf-8", "replace")
            # 2026-11-23 SUB11/12 & 2026-12-09 SUB35: 统一复用 parse_subscription_payload
            # (包含 JSON/文本错误校验、Base64 URI 嗅探解码、YAML 解析及 info/notice 名称过滤)
            parsed, _, _ = parse_subscription_payload(raw)
            has_usable = any(
                str(p.get("name") or "").strip()
                and str(p.get("server") or "").strip()
                and str(p.get("server") or "").strip() not in JUNK_SERVERS
                and _safe_port(p.get("port")) > 1
                for p in parsed
            )
            if not has_usable:
                notice = inspect_device_limit_payload(raw)
                if notice:
                    raise DeviceLimitedSubError(notice)
            return parsed
        except urllib.error.HTTPError as e:
            err, retries = _classify_http_error(e)
            if retries == 0:
                raise err from e
            remaining = min(remaining, retries)
        except (PermanentSubError, DeviceLimitedSubError):
            raise
        except Exception as e:
            err = e
        if remaining <= 0:
            raise err
        remaining -= 1
        time.sleep(2)


def normalize_source_proxies(proxies, src_idx):
    """源内规范: 统一 s<n>- 前缀 + 剔除伪节点 (到期提示 socks5 127.0.0.1:1 之类)。"""
    out = []
    for p in proxies:
        name = re.sub(r"^s\d+-", "", str(p.get("name") or ""))
        server = str(p.get("server") or "")
        try:
            port = int(p.get("port") or 0)
        except (TypeError, ValueError):
            port = 0
        if not name or not server or port <= 1 or server in JUNK_SERVERS:
            continue
        # 2026-12-03 SUB28 实证: 链式订阅 (dialer-proxy 指向源内 proxy-group,
        # 如 Bright Data 静态 ISP 单网关 pinned-IP 型) 的 inline dialer 引用
        # 在桥核/探活配置里不存在, mihomo -t 直接拒载整份配置 → 全池刷新失败。
        # 摘除 inline dialer, 链式需求统一走 SUB<n>_RELAY (桥核已有代理名)。
        p.pop("dialer-proxy", None)
        p["name"], p["server"], p["port"] = f"s{src_idx}-" + name, server, port
        out.append(p)
    return out


def upstream_key(p):
    """跨源上游去重键: 同一条线路在多个订阅里重复出现时只留一份。

    2026-11-22 SUB10 实证: yuetong 22 条 vless 同 server/port/uuid 只差
    reality SNI (servername: www.infineon.com / www.westerndigital.com / ...),
    是上游刻意分发的 22 条独立线路 (不同 SNI = 不同握手目标), 旧六元组键把
    21 条误当重复吞掉。SNI 入键后 SUB8 107 个重复组 sni 全相同、零影响。
    也纳入 reality public-key: 同 server 不同 pk 同理是不同线路。
    """
    ro = p.get("reality-opts") or {}
    return (str(p.get("type")), str(p.get("server")).lower(), p.get("port"),
            str(p.get("username") or ""), str(p.get("password") or ""), str(p.get("uuid") or ""),
            str(p.get("servername") or ""), str(ro.get("public-key") or ""))

def probe_via_listeners(proxies, extra_proxies=None):
    # F9 (二轮 review): 与 pigeonw 刷新共享的探活实现抽到 scripts/bridge_probe.py
    from bridge_probe import probe_via_listeners as _shared
    return _shared(proxies, probe_pool=PROBE_POOL, probe_dir="/tmp/mihomo-probe-sub",
                   mode="direct", external_controller="127.0.0.1:65000", max_workers=50,
                   extra_proxies=extra_proxies)


# 源级地理纠偏 (2026-12-10 SUB35 实证): 该机场把 12 个入口标成 香港/韩国/
# 新加坡, 实测出口统一 JP (探活 ip-api c=JP 12/12 + CF trace `loc=JP` 双源一致)。
# 只按源重标, 不做全局「实测 cc 优先」——cc 有两类已实证的噪声:
#   ① HTTP 型固定 IP 代理 (brd `-ip-<pin>` 凭据) 的明文 HTTP 探活走轮换池、
#      HTTPS CONNECT 才走 pin 出口: s28 300 口 probe 观测 141.164.x/KR, CF trace
#      实拨仍是 31.204.22.11/US —— 全局纠偏会把美国静态节点错标成 kr。
#   ② 不同 geo 库对同一 IP 判国不一致: 203.25.108.72 ip-api=GB / CF=NL。
# ⚠️ 槽位复用风险: 本表按订阅槽位 (s<N>) 键控。若某源死亡后槽位被新机场占用
# (SUB30-34 三天即死有先例), 必须先更新/删除本条 —— 否则新源节点会被静默错标 jp。
# main 内用实测 cc 打 [SUB_REGION_OVERRIDE_SUSPECT] 兜底告警 (只提醒, 不改 region)。
SOURCE_REGION_OVERRIDE = {"s35": "jp"}
OVERRIDE_CC_MIN_AGREE = 0.6


def merge_meta_region_overrides(meta_path=None):
    """Overlay non-empty region_override entries from sub_sources_meta.json onto SOURCE_REGION_OVERRIDE."""
    path = _resolve_meta_path(meta_path)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return dict(SOURCE_REGION_OVERRIDE)
    sources = raw.get("sources") if isinstance(raw, dict) and isinstance(raw.get("sources"), dict) else raw
    if not isinstance(sources, dict):
        return dict(SOURCE_REGION_OVERRIDE)
    for slot_key, entry in sources.items():
        if not str(slot_key).isdigit() or not isinstance(entry, dict):
            continue
        override = str(entry.get("region_override") or "").strip().lower()
        src_key = f"s{int(slot_key)}"
        if override == "-":
            SOURCE_REGION_OVERRIDE.pop(src_key, None)
        elif override:
            SOURCE_REGION_OVERRIDE[src_key] = override
    return dict(SOURCE_REGION_OVERRIDE)


def deploy_region(name):
    """部署用 region: 源级实测纠偏优先 (SOURCE_REGION_OVERRIDE), 否则名字派生。"""
    src = str(name).split("-", 1)[0]
    override = SOURCE_REGION_OVERRIDE.get(src)
    return override or region_of(name)


_RESIDENTIAL_ISP_GATEWAY_HOSTS = ("brd.superproxy.io", "disp.oxylabs.io", "isp.oxylabs.io")
_RESIDENTIAL_ISP_GATEWAY_SUFFIXES = (".brd.superproxy.io", ".oxylabs.io")


def classify_node_kind(name: str, server: str = "") -> str:
    """Classify vendor proxy display name / known ISP gateway into residential / datacenter / ''."""
    s = str(name or "")
    if "商宽" in s or "家宽" in s:
        return "residential"
    if "机房" in s:
        return "datacenter"
    srv = str(server or "").strip().lower()
    if srv and (srv in _RESIDENTIAL_ISP_GATEWAY_HOSTS or srv.endswith(_RESIDENTIAL_ISP_GATEWAY_SUFFIXES)):
        return "residential"
    return ""


def override_cc_disagrees(src, ccs, min_agree=OVERRIDE_CC_MIN_AGREE):
    """源级重标的实测校验: 实测 cc 与白名单吻合率 < min_agree 时返回 True。

    用途是槽位复用 / 上游整体迁移的早期告警 (2026-12-10 SUB35 复盘): 一旦重标
    表与真实出口脱节, [SUB_GEO_FIX] 仍会静默生效, 只有实测 cc 能揭穿。cc 不可信
    的两类情形 (见上方注释 ①②) 由调用方过滤 —— http 型 pin 代理不计入。
    """
    want = SOURCE_REGION_OVERRIDE.get(src)
    vals = [str(c).lower() for c in (ccs or []) if c]
    if not want or not vals:
        return False
    agree = sum(1 for c in vals if c == want)
    return agree / len(vals) < min_agree


def track_override(name, cc, ptype, geo_fixed, cc_by_src):
    """记录单个节点的部署 region, 并按源采样实测出口 cc (SUSPECT 兜底素材)。

    2026-12-10 二轮复盘补洞: 旧实现只在 `reg != region_of(name)` 时才收 cc ——
    若槽位复用后新机场恰好也把节点标成「日本-*」(与 override 同值, 不会触发
    重标), 采样集为空 → SUSPECT 护栏静默跳过, 正是它要防的静默错标。采样必须
    覆盖该源全部节点, 与是否重标无关。

    http 型 pin 代理的明文探活 cc 走轮换池不可信 (见上方 ①), 调用方传 ptype。
    """
    src = str(name).split("-", 1)[0]
    reg = deploy_region(name)
    if reg != region_of(name):
        geo_fixed.append((name, reg))
    if src in SOURCE_REGION_OVERRIDE and cc and str(ptype or "http").lower() != "http":
        cc_by_src.setdefault(src, []).append(cc)
    return reg


def apply_source_failure(src_fails: dict, src_idx: int, error: Exception,
                         carried: list, death_after: int) -> tuple[list, str]:
    """失效计数与淘汰判定 (2026-11-19 review 根修, 纯函数便于测试)。

    PermanentSubError (410/404/401 = 链接冻结/失效) 累计计数; 连续 death_after 轮
    → 判源死亡: 返回空节点集 (该源全部节点随重建链路逐级回收: listeners/
    nodes.yaml/悬空绑定清理/PRUNE_MISSING_NODES)。RateLimitedSubError (429
    = 瞬时) 不计数, 沿用 carry-over。返回 (本轮节点集, 日志行)。
    error 串统一 redact_secrets: 机场错误页/库异常可能回显带 token 的订阅 URL。"""
    err_s = redact_secrets(error)
    if isinstance(error, PermanentSubError):
        n_fail = src_fails.get(str(src_idx), 0) + 1
        src_fails[str(src_idx)] = n_fail
        if n_fail >= death_after:
            return [], (f"[SUB_SOURCE_DEAD] SUB{src_idx}: {err_s}; 连续 {n_fail} 轮永久失效 "
                        f"→ 淘汰该源全部节点 (本轮移除 carried {len(carried)} 条, "
                        f"listeners/nodes.yaml/绑定随重建链路逐级回收)")
        return carried, (f"[SUB_SOURCE_FROZEN] SUB{src_idx}: {err_s}; 永久失效 {n_fail}/{death_after} 轮, "
                         f"暂 carry {len(carried)} previous nodes")
    return carried, (f"[SUB_SOURCE_THROTTLED] SUB{src_idx}: {err_s}; carrying {len(carried)} previous nodes")


def main(argv=None):
    import yaml
    parser = argparse.ArgumentParser(description="Refresh dynamic Clash subscription proxies.")
    parser.add_argument(
        "--slots",
        default=None,
        help="Comma-separated positive subscription slot IDs to refresh selectively (e.g. 43,44).",
    )
    args = parser.parse_args(argv)
    target_slots = None
    if args.slots is not None:
        try:
            target_slots = parse_slots_arg(args.slots)
        except ValueError as exc:
            print(f"[SUB_REFRESH_FAIL] invalid --slots {args.slots!r}: {exc}", file=sys.stderr)
            return 1

    lock_fd = open(LOCK, "w")
    try:
        if fcntl is not None:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("[SUB_REFRESH_SKIP] another refresh is running", file=sys.stderr)
        lock_fd.close()
        return 0
    # 跨脚本写锁 (2026-11-23): sub/skyward/teleapi 都 read-modify-write 同一份
    # huawei-bridge.yaml, 独立 flock 防不了互相丢更新。finally 释放。
    # 2026-12-05 临界区收缩: 以前在抓取前就取锁 -> 1300+ listener 探活(单轮
    # 10~20min)全在锁内, 同窗口其它池刷新 busy>600s 被饿死。现在锁推到落盘前
    # 才取(见 backup_with_rotation 之前), 网络/探活全程锁外。
    from atomic_yaml import acquire_bridge_writer_lock, release_bridge_writer_lock
    bridge_wlock = None
    # 初始化异常补偿状态，确保抓取/探活阶段失败时不会被未绑定局部变量掩盖。
    cfg_before = nodes_before = slots_before = None
    old_ports = []
    refresh_written = False
    run_t0 = time.perf_counter()
    run_rc = 1
    run_summary = {
        "mode": "targeted" if target_slots is not None else "full",
        "target_slots": list(target_slots) if target_slots is not None else None,
        "sources_count": 0,
        "proxies_merged": 0,
        "alive_count": 0,
        "deployed_count": 0,
        "reused": 0,
        "new": 0,
        "released": 0,
        "geo_fixed": 0,
        "dangling_cleaned": 0,
        "zero_alive_slots": list(target_slots) if target_slots is not None else [],
    }
    try:
        merge_meta_region_overrides()
        sources = _sub_sources()
        if target_slots is not None:
            target_set = set(target_slots)
            env_slot_ids = {idx for idx, _ in sources}
            missing_slots = sorted(target_set - env_slot_ids)
            if missing_slots:
                print(
                    "[SUB_REFRESH_NOTICE] requested slot(s) not present in SUB*_URL env: %s"
                    % ",".join(str(s) for s in missing_slots),
                    file=sys.stderr,
                )
            sources = [(idx, url) for idx, url in sources if idx in target_set]
            if not sources:
                print(
                    "[SUB_REFRESH_FAIL] none of requested --slots (%s) exist in env"
                    % ",".join(str(s) for s in target_slots),
                    file=sys.stderr,
                )
                return 1
            print("[SUB_REFRESH_TARGETED] refreshing slot(s): %s" % ",".join(str(s) for s, _ in sources))

        run_summary["sources_count"] = len(sources)
        run_summary["zero_alive_slots"] = sorted(s for s, _ in sources)

        main = yaml_safe_load(CFG.read_text())
        old_sub = [p for p in main.get("proxies", []) if is_sub_proxy_name(p.get("name"))]

        # 源级中转: SUB<n>_RELAY=<桥核已有代理名>, 给该源每条代理接 dialer-proxy。
        # 用于上游屏蔽中国大陆直连的机场 (实测 SUB3 直拨 0 活, 经 SKYWARD 中转 2 活)。
        by_name = {str(p.get("name")): p for p in main.get("proxies", [])}
        relay_for, extra_relays = {}, {}
        for src_idx, _ in sources:
            relay = os.environ.get(f"SUB{src_idx}_RELAY", "").strip()
            if not relay:
                continue
            if relay in by_name:
                relay_for[src_idx] = relay
                extra_relays[relay] = dict(by_name[relay])
            else:
                print(f"[SUB_RELAY_FAIL] SUB{src_idx}_RELAY={relay} not in bridge config; "
                      f"this source stays direct", file=sys.stderr)

        # 2026-11-19 review 根修: 死链接节点淘汰。PermanentSubError (410/404/401
        # = 链接冻结/失效) 连续 SUB_SOURCE_DEATH_AFTER 轮后, 该源视为死亡:
        # 不再 carry-over, 其节点随本轮重建链路整体消失 (listeners/nodes.yaml/
        # 悬空绑定清理/PRUNE_MISSING_NODES 逐级回收)。瞬时失败 (超时/限速) 不计数。
        DEATH_AFTER = int(os.environ.get("SUB_SOURCE_DEATH_AFTER", "3"))
        with _sub_registry_lock():
            try:
                raw_fails = json.loads(FAILS_STATE.read_text(encoding="utf-8")) if FAILS_STATE.exists() else {}
                src_fails = {
                    str(k): int(v) for k, v in raw_fails.items() if str(k).isdigit()
                } if isinstance(raw_fails, dict) else {}
            except Exception:
                src_fails = {}

        proxies, seen_names, seen_up, ok_any, dropped = [], set(), set(), False, 0
        fail_ops = {}
        candidate_disabled_slots = set()
        device_limited_slots = {}
        non_device_limit_failures = set()
        for src_idx, url in sources:
            try:
                got = fetch_and_parse(url)
                ok_any = True
                fail_ops[str(src_idx)] = ("clear", url)
                if src_fails.pop(str(src_idx), None) is not None:
                    print(f"[SUB_SOURCE_REVIVED] SUB{src_idx}: 重新可用, 失效计数清零",
                          file=sys.stderr)
                print(f"SUB{src_idx}: fetched {len(got)} proxies")
            except DeviceLimitedSubError as e:
                reason = redact_secrets(str(e))[:200]
                carried = [dict(p) for p in old_sub if str(p.get("name", "")).startswith(f"s{src_idx}-")]
                got = carried
                fail_ops[str(src_idx)] = ("clear", url)
                src_fails.pop(str(src_idx), None)
                device_limited_slots[src_idx] = reason
                print(
                    f"[SUB_SOURCE_DEVICE_LIMIT] SUB{src_idx}: {reason}; "
                    f"retained for scheduled retry (carrying {len(carried)} previous nodes)",
                    file=sys.stderr,
                )
            except (PermanentSubError, RateLimitedSubError) as e:
                non_device_limit_failures.add(src_idx)
                carried = [dict(p) for p in old_sub if str(p.get("name", "")).startswith(f"s{src_idx}-")]
                got, msg = apply_source_failure(src_fails, src_idx, e, carried, DEATH_AFTER)
                print(msg, file=sys.stderr)
                if isinstance(e, PermanentSubError):
                    fail_ops[str(src_idx)] = ("inc", url)
                    if int(src_fails.get(str(src_idx), 0)) >= DEATH_AFTER:
                        candidate_disabled_slots.add(src_idx)
            except Exception as e:
                non_device_limit_failures.add(src_idx)
                # 单源失败不中止: 沿用该源上一轮条目, 其余源照常刷新
                got = [dict(p) for p in old_sub if str(p.get("name", "")).startswith(f"s{src_idx}-")]
                print(f"[SUB_SOURCE_FAIL] SUB{src_idx}: {redact_secrets(e)}; "
                      f"carrying {len(got)} previous nodes", file=sys.stderr)
            for p in normalize_source_proxies(got, src_idx):
                if src_idx in relay_for:
                    p["dialer-proxy"] = relay_for[src_idx]
                up = upstream_key(p)
                if up in seen_up:
                    dropped += 1
                    continue
                seen_up.add(up)
                base, n, i = p["name"], p["name"], 2
                while n in seen_names:
                    n, i = f"{base}-{i}", i + 1
                seen_names.add(n)
                p["name"] = n
                proxies.append(p)

        # 失效计数持久化 (在 .sub_registry.lock 下重读并校验 URL 未被轮转后原子落盘)
        disabled_slots_now = set()
        try:
            with _sub_registry_lock():
                try:
                    raw_live = json.loads(FAILS_STATE.read_text(encoding="utf-8")) if FAILS_STATE.exists() else {}
                    live_fails = {
                        str(k): int(v) for k, v in raw_live.items() if str(k).isdigit()
                    } if isinstance(raw_live, dict) else {}
                except Exception:
                    live_fails = {}
                live_urls = _read_live_sub_urls()
                for slot_key, (action, fetched_url) in fail_ops.items():
                    slot_int = int(slot_key)
                    if live_urls is not None and live_urls.get(slot_int) != fetched_url:
                        print(
                            f"[SUB_SOURCE_STATE] SUB{slot_int}: URL rotated or cleared mid-run; skipping fail_count update",
                            file=sys.stderr,
                        )
                        continue
                    if action == "clear":
                        live_fails.pop(slot_key, None)
                    elif action == "inc":
                        new_count = int(live_fails.get(slot_key, 0)) + 1
                        live_fails[slot_key] = new_count
                        if slot_int in candidate_disabled_slots and new_count >= DEATH_AFTER:
                            disabled_slots_now.add(slot_int)
                _atomic_write_json_0600(FAILS_STATE, live_fails)
        except Exception as e:
            print(f"[SUB_SOURCE_STATE] 失效计数落盘失败: {redact_secrets(e)}", file=sys.stderr)

        run_summary["proxies_merged"] = len(proxies)
        targeted_slot_ids = {s for s, _ in sources} if target_slots is not None else set()
        targeted_device_limit_only = bool(
            target_slots is not None
            and device_limited_slots
            and set(device_limited_slots.keys()) == targeted_slot_ids
            and not non_device_limit_failures
            and (not proxies or not ok_any)
        )
        if targeted_device_limit_only:
            _best_effort_update_meta(
                {s: 0 for s in device_limited_slots},
                device_limited_slots=device_limited_slots,
            )
            run_summary["zero_alive_slots"] = sorted(device_limited_slots)
            run_rc = 0
            print(
                "[SUB_REFRESH_DEVICE_LIMIT_WAIT] targeted slot(s) %s retained due to device limit"
                % ",".join(str(s) for s in sorted(device_limited_slots)),
                file=sys.stderr,
            )
            return 0

        retire_disabled_only = bool(
            target_slots is not None
            and disabled_slots_now
            and disabled_slots_now == targeted_slot_ids
            and (not ok_any or not proxies)
        )

        if retire_disabled_only:
            alive = []
        else:
            if not ok_any:
                if target_slots is not None:
                    _best_effort_update_meta(
                        {s: 0 for s, _ in sources},
                        device_limited_slots=device_limited_slots,
                    )
                print("[SUB_REFRESH_FAIL] all sources failed, keep current state", file=sys.stderr)
                return 1
            if not proxies:
                if target_slots is not None:
                    _best_effort_update_meta(
                        {s: 0 for s, _ in sources},
                        device_limited_slots=device_limited_slots,
                    )
                print("[SUB_REFRESH_FAIL] no usable proxies from any source, keep current state",
                      file=sys.stderr)
                return 1
            print(f"merged {len(proxies)} proxies from {len(sources)} source(s), "
                  f"upstream dups dropped={dropped}")
            alive = probe_via_listeners(proxies, extra_proxies=list(extra_relays.values()))
            # 主探活崩溃防御 (2026-11-22 SUB10 接入实证): probe config invalid 时
            # 返回 [] —— 若无此守卫, relay retry 会把"配置非法全灭"续命成"只活
            # 中继节点"的部分存活集 (285/881 实测), 部署残缺池踢掉 366 个健康节点。
            # 主探活 0 活 = 探活机制本身故障, 本轮立即放弃, 保持现状。
            if not alive:
                if target_slots is not None:
                    _best_effort_update_meta(
                        {s: 0 for s, _ in sources},
                        device_limited_slots=device_limited_slots,
                    )
                print("[SUB_REFRESH_FAIL] probe_via_listeners returned empty "
                      "(probe config invalid or all dead), keep current state", file=sys.stderr)
                return 1
            # 失败补探: 主探活 1300+ listener 一次全起, mihomo 资源竞争下尾部源
            # 单轮波动大 (2026-11-22 SUB10 实证: 主探活 0/17, 单独复测 5/17)。
            # 失败的全部节点 (不限 relay) 补探一次, 显著降低单轮误杀。
            # 补探分批 (≤200/批): 单轮 800 listener 的 retry 与主探活同样拥挤,
            # 尾部重握手型节点 (reality) 依旧被挤 — s10 混 802 条 retry 仍 0/17,
            # 200 批实测 6/17。批间天然错开 mihomo 资源高峰。
            alive_names = {p["name"] for _, p, _, _ in alive}
            retry = [p for p in proxies if p["name"] not in alive_names]
            RETRY_BATCH = 200
            for bi in range(0, len(retry), RETRY_BATCH):
                batch = retry[bi:bi + RETRY_BATCH]
                more = probe_via_listeners(batch, extra_proxies=list(extra_relays.values()))
                print(f"retry[{bi // RETRY_BATCH + 1}]: {len(more)}/{len(batch)} recovered")
                alive.extend(more)
            print(f"alive {len(alive)}/{len(proxies)}")
            # 部署前按名字去重 (2026-11-23 SUB13 接入实证): 主探活 + 分批 retry
            # 可能把同一节点各收一次 (21 组 s11- 同名同 server:port:cred 实证),
            # mihomo -t 会因 duplicate name 拒载整份配置 →  refreshing 全池失败。
            # 合并阶段 seen_names 只防不同源撞名, 防不住探活重复回报, 故此处兜底。
            _alive_by_name = {}
            for item in alive:
                _alive_by_name.setdefault(item[1]["name"], item)
            alive = list(_alive_by_name.values())
            run_summary["alive_count"] = len(alive)
            _alive_by_slot = {src_idx: 0 for src_idx, _ in sources}
            for _, _p, _, _ in alive:
                _sid = _proxy_slot_id(_p.get("name"))
                if _sid is not None and _sid in _alive_by_slot:
                    _alive_by_slot[_sid] += 1
            run_summary["zero_alive_slots"] = sorted(s for s, cnt in _alive_by_slot.items() if cnt == 0)
            min_alive = 1 if target_slots is not None else 5
            if len(alive) < min_alive:
                if target_slots is not None:
                    _best_effort_update_meta(
                        {s: 0 for s, _ in sources},
                        device_limited_slots=device_limited_slots,
                    )
                print("[SUB_REFRESH_FAIL] alive too few, keep current state", file=sys.stderr)
                return 1
        import time as _t_lock        # 2026-12-05 临界区收缩: 抓取 + 探活(1300+ listener, 单轮 10~20min)已在
        # 锁外完成; 这里才取 bridge-writer 写锁, 只覆盖「读 CFG -> 改 -> 写 ->
        # mihomo -t -> 重启校验」(~20s)。原实现抓取前取锁, 同窗口其它池刷新
        # busy>600s 被饿死(实测 pigeonw/skyward 被 SKIP)。
        bridge_wlock = acquire_bridge_writer_lock()
        if bridge_wlock is None:
            print("[SUB_REFRESH_SKIP] bridge writer lock busy >600s at write phase", file=sys.stderr)
            return 1
        print("[LOCK] bridge writer acquired at %s (write phase)" % _t_lock.strftime("%H:%M:%S"))
        # 锁内重读: 抓取/探活期间其它池可能已写入 huawei-bridge.yaml,
        # 用最新快照改本命名空间, 避免整份覆盖别人的部署(丢更新)。
        main = yaml_safe_load(CFG.read_text())
        # 这些快照是本轮刷新自己的恢复源。备份目录只作为灾难恢复辅助手段，
        # 不能用它决定回滚到哪一代 (CFG/NODES 可能来自不同时间戳)。
        cfg_before = _file_snapshot(CFG)
        nodes_before = _file_snapshot(NODES)
        slots_before = _file_snapshot(SLOTS_STATE)
        old_ports = [int(listener["port"]) for listener in main.get("listeners", [])
                     if str(listener.get("name", "")).startswith("sub-bridge-")
                     and str(listener.get("port", "")).isdigit()]
        refresh_written = False
        backup_with_rotation()

        # 替换桥核 (sub 前缀条目)
        # 2026-11-23 review P3: 谓词收窄为 sub 命名空间 (fetch_and_parse 统一加
        # s<n>- 前缀)。生产实证 778 个 sub listener 的 proxy 100% 带 sN- 前缀,
        # 中文标签只出现在 s1 命名空间 —— "【机房】/【商宽】" 裸匹配会误删其它
        # 池将来引入同名标签的代理 (另两池是本桥核共写者)。
        is_sub = is_sub_proxy_name
        # nodes.yaml 先读: 槽位台账 bootstrap / 旧名集合 / 替换都要它
        nodes_d = yaml_safe_load(NODES.read_text())
        nl = nodes_d if isinstance(nodes_d, list) else nodes_d.get("nodes")

        # 粘性槽位分配 (F9): 端口跟着 vendor_name 走, 不再跟着 alive 顺序走
        slot_state = load_slot_state()
        if not slot_state["slots"]:
            seeded = seed_slots_from_nodes(nl)
            slot_state["slots"] = seeded
            slot_state["next_seq"] = max(
                int(slot_state.get("next_seq") or 0),
                max((v["seq"] for v in seeded.values()), default=-1) + 1,
            )
            if seeded:
                print("[SUB_SLOT] bootstrapped %d sticky slot(s) from nodes.yaml" % len(seeded))

        other_listeners = [l for l in main.get("listeners", []) if not str(l.get("name", "")).startswith("sub-bridge-")]
        orig_proxy_len = len(main.get("proxies", []))
        orig_sub_listeners_len = sum(1 for l in main.get("listeners", []) if str(l.get("name", "")).startswith("sub-bridge-"))
        if target_slots is None:
            main["proxies"] = [p for p in main["proxies"] if not is_sub(p["name"])]
            preserved_sub_listeners = []
            old_node_names = {n["name"] for n in nl if SUB_NODE_RE.match(str(n.get("name", "")))}
            preserved_slot_entries = {}
            target_prev_slots = slot_state["slots"]
            occupied_ports = set()
            base_next_seq = slot_state["next_seq"]
        else:
            target_set = set(target_slots)
            main["proxies"] = [p for p in main.get("proxies", []) if _proxy_slot_id(p.get("name")) not in target_set]
            preserved_sub_listeners = [
                dict(l)
                for l in main.get("listeners", [])
                if str(l.get("name", "")).startswith("sub-bridge-")
                and _proxy_slot_id(l.get("proxy")) not in target_set
            ]
            old_node_names = {n["name"] for n in nl if _node_slot_id(n) in target_set}
            preserved_slot_entries = {
                k: dict(v) for k, v in slot_state["slots"].items() if _proxy_slot_id(k) not in target_set
            }
            target_prev_slots = {
                k: dict(v) for k, v in slot_state["slots"].items() if _proxy_slot_id(k) in target_set
            }
            occupied_ports = {int(v["port"]) for v in preserved_slot_entries.values()}
            for l in preserved_sub_listeners:
                if str(l.get("port", "")).isdigit():
                    occupied_ports.add(int(l["port"]))
            for n in nl:
                if SUB_NODE_RE.match(str(n.get("name", ""))) and n.get("name") not in old_node_names:
                    try:
                        occupied_ports.add(int(n["port"]))
                    except (TypeError, ValueError):
                        pass
            max_existing_seq = max(
                (int(v.get("seq", -1)) for v in slot_state["slots"].values() if isinstance(v, dict)),
                default=-1,
            )
            for n in nl:
                nm = str(n.get("name") or "")
                if SUB_NODE_RE.match(nm):
                    m_seq = re.search(r"-sub-(\d+)$", nm)
                    if m_seq:
                        max_existing_seq = max(max_existing_seq, int(m_seq.group(1)))
            base_next_seq = max(int(slot_state.get("next_seq") or 0), max_existing_seq + 1)

        if retire_disabled_only:
            had_stale = (
                len(main["proxies"]) != orig_proxy_len
                or len(preserved_sub_listeners) != orig_sub_listeners_len
                or bool(old_node_names)
                or len(preserved_slot_entries) != len(slot_state["slots"])
            )
            if not had_stale:
                _best_effort_update_meta(
                    {s: 0 for s, _ in sources},
                    device_limited_slots=device_limited_slots,
                )
                print(
                    "[SUB_REFRESH_FAIL] targeted slot(s) permanently disabled and no stale nodes remain",
                    file=sys.stderr,
                )
                return 1
            assign, next_seq = {}, int(slot_state.get("next_seq") or 0)
            deploy = []
            run_summary["released"] = len(old_node_names)
            print(
                "[SUB_SOURCE_RETIRE] retiring stale nodes for permanently disabled slot(s): %s"
                % ",".join(str(s) for s in sorted(disabled_slots_now)),
                file=sys.stderr,
            )
        else:
            assign, next_seq, slot_stats = assign_slots(
                [item[1]["name"] for item in alive],
                target_prev_slots,
                base_next_seq,
                occupied_ports=occupied_ports,
            )
            run_summary["reused"] = int(slot_stats.get("reused") or 0)
            run_summary["new"] = int(slot_stats.get("new") or 0)
            run_summary["released"] = int(slot_stats.get("released") or 0)
            if slot_stats["dropped"]:
                print("[SUB_REFRESH_WARN] %d alive node(s) dropped (all %d slots occupied)"
                      % (slot_stats["dropped"], MAX_PORT - BASE_PORT + 1), file=sys.stderr)
                print("[SUB_SLOT] no free port for %d node(s), dropping them" % slot_stats["dropped"],
                      file=sys.stderr)
            deploy = sorted(((assign[item[1]["name"]], item) for item in alive
                             if item[1]["name"] in assign), key=lambda x: x[0]["port"])
            print("[SUB_SLOT] reused=%d new=%d released=%d deploying=%d"
                  % (slot_stats["reused"], slot_stats["new"], slot_stats["released"], len(deploy)))
            if not deploy:
                print("[SUB_REFRESH_FAIL] zero slots assigned after assign_slots; keep current state", file=sys.stderr)
                return 1

        new_proxies, new_listeners, new_nodes = [], [], []
        geo_fixed = []          # (name, region) 实测出口 vs 名字标签不一致的节点 (审计用)
        cc_by_src = {}          # src -> [cc, ...] 供源级重标与实测的一致性校验
        for i, (slot, (_, p, ip, _cc)) in enumerate(deploy):
            p["udp"] = False
            new_proxies.append(p)
            new_listeners.append({"name": f"sub-bridge-{i:03d}", "type": "socks",
                                  "port": slot["port"], "listen": "127.0.0.1", "proxy": p["name"], "udp": False})
            src_tag = p["name"].split("-", 1)[0]
            reg = track_override(p["name"], _cc, p.get("type", "http"), geo_fixed, cc_by_src)
            kind = classify_node_kind(p["name"], p.get("server", ""))
            tags = ["clash", "bridge", "sub", src_tag, str(p.get("type", "http"))]
            if kind: tags.append(kind)
            if reg == "us-west" and kind == "residential": tags.append("us-residential")
            # 名字 = 槽位身份 (port 唯一 + 序号单调不复用): 同一 vendor 在存活期间
            # 名字/端口不变, 绑定不会被"同名换上游"静默迁移; 名字消失即真退役。
            new_nodes.append({"name": f"clash-{slot['port']}-sub-{slot['seq']:03d}", "host": "127.0.0.1",
                              "port": slot["port"], "protocol": "socks5h", "region": reg,
                              "egress_type": "clash_proxy", "tags": tags, "tier": "standard",
                              "relay_mode": "direct_only", "fault_domain": "huawei-sub-bridge",
                              "exit_ip": ip, "vendor_name": p["name"]})
        all_sub_listeners = preserved_sub_listeners + new_listeners
        if target_slots is not None:
            all_sub_listeners.sort(key=lambda l: int(l.get("port") or 0))
        for i, listener in enumerate(all_sub_listeners):
            listener["name"] = f"sub-bridge-{i:03d}"
        main["proxies"] += new_proxies
        main["listeners"] = other_listeners + all_sub_listeners
        if geo_fixed:
            sample = ", ".join(f"{n}->{r}" for n, r in geo_fixed[:5])
            print("[SUB_GEO_FIX] %d node(s) region corrected by measured exit (%s%s)"
                  % (len(geo_fixed), sample, ", ..." if len(geo_fixed) > 5 else ""))
        run_summary["geo_fixed"] = len(geo_fixed)
        for _src in sorted(cc_by_src):
            if override_cc_disagrees(_src, cc_by_src[_src]):
                _want = SOURCE_REGION_OVERRIDE[_src]
                _agree = sum(1 for c in cc_by_src[_src] if str(c).lower() == _want)
                print("[SUB_REGION_OVERRIDE_SUSPECT] %s override=%s but measured cc agrees %d/%d"
                      " —— 复核是否槽位复用/上游迁移 (本轮不改 region)"
                      % (_src, _want, _agree, len(cc_by_src[_src])))

        # nodes.yaml 替换 (-sub- 是本脚本独占命名空间, teleapisub/skyward/pigeonw
        # 后缀不同不会误伤)。正则必须匹配全代次: 节点名 clash-{500+i}-sub-{i}
        # 的 i 上不封顶 (曾用 ^clash-5 只够到 i<100, 6xx/7xx/8xx 历史代次永不
        # 清理, nodes.yaml 积到 1557 条陈旧条目 2026-11-22 实证)。
        nl[:] = [n for n in nl if n["name"] not in old_node_names]
        nl.extend(new_nodes)
        if isinstance(nodes_d, dict): nodes_d["nodes"] = nl
        new_names = {n["name"] for n in new_nodes}

        # 落盘前先在隔离 staging 文件校验 (通过后才原子替换 CFG；listeners 就绪后再写 NODES 并重载 core)
        cfg_text = yaml_safe_dump(
            quote_numeric_like_strings(main), allow_unicode=True, sort_keys=False
        )
        nodes_text = yaml_safe_dump(
            quote_numeric_like_strings(nodes_d), allow_unicode=True, sort_keys=False
        )
        rollback_attempted = False
        try:
            t = validate_mihomo_staged(cfg_text, CFG_DIR, runner=subprocess.run)
        except subprocess.TimeoutExpired:
            print("[SUB_REFRESH_FAIL] mihomo -t timed out (180s) -> aborted before live write", file=sys.stderr)
            raise
        if "successful" not in t.stdout + t.stderr:
            print("[SUB_REFRESH_FAIL] mihomo -t failed: rc=%s out=%r err=%r" % (
                t.returncode, t.stdout[-300:], t.stderr[-300:]), file=sys.stderr)
            # 失败配置含全部订阅凭据 (URL 即凭据铁律): 0600 落盘, finally 清理
            _fc = "/tmp/sub-refresh-failed-cfg.yaml"
            _fd = os.open(_fc, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
            with os.fdopen(_fd, "w") as _ff:
                _ff.write(cfg_text)
            return 1

        from atomic_yaml import atomic_write_text
        from refresh_common import wait_for_listeners
        atomic_write_text(CFG, cfg_text)
        refresh_written = True

        _ports = [l["port"] for l in all_sub_listeners]
        _min_up = max(1 if (target_slots is not None and all_sub_listeners) else 0, len(all_sub_listeners) - 2)
        _target_ports = [l["port"] for l in new_listeners] if (target_slots is not None and new_listeners) else []
        _target_min_up = (
            len(_target_ports) if len(_target_ports) <= 2 else max(1, len(_target_ports) - 1)
        ) if _target_ports else 0
        if _restart_services is not _DEFAULT_RESTART_SERVICES:
            _restart_services()
            atomic_write_text(NODES, nodes_text)
            listening = wait_for_listeners(_ports, _min_up, timeout_s=30.0)
            if listening < _min_up:
                print("[SUB_REFRESH_FAIL] listeners missing: %d/%d up -> rolling back" % (
                    listening, len(all_sub_listeners)), file=sys.stderr)
                rollback_attempted = True
                _restore_refresh_state(cfg_before, nodes_before, slots_before, old_ports)
                refresh_written = False
                return 1
            if _target_ports:
                target_listening = wait_for_listeners(_target_ports, _target_min_up, timeout_s=15.0)
                if target_listening < _target_min_up:
                    print("[SUB_REFRESH_FAIL] target slot listeners missing: %d/%d up -> rolling back" % (
                        target_listening, len(_target_ports)), file=sys.stderr)
                    rollback_attempted = True
                    _restore_refresh_state(cfg_before, nodes_before, slots_before, old_ports)
                    refresh_written = False
                    return 1
        else:
            _target_verified = False

            def _commit_nodes():
                nonlocal _target_verified
                if _target_ports:
                    target_listening = wait_for_listeners(_target_ports, _target_min_up, timeout_s=15.0)
                    _target_verified = True
                    if target_listening < _target_min_up:
                        raise ListenerVerificationError(target_listening, _target_min_up)
                atomic_write_text(NODES, nodes_text)

            try:
                listening, _ = deploy_bridge_then_core(
                    _ports,
                    _min_up,
                    _commit_nodes,
                    timeout_s=30.0,
                )
                if _target_ports and not _target_verified:
                    target_listening = wait_for_listeners(_target_ports, _target_min_up, timeout_s=15.0)
                    if target_listening < _target_min_up:
                        raise ListenerVerificationError(target_listening, _target_min_up)
            except ListenerVerificationError as err:
                print("[SUB_REFRESH_FAIL] listeners missing: %d/%d up -> rolling back" % (
                    err.listening, err.expected), file=sys.stderr)
                rollback_attempted = True
                _restore_refresh_state(cfg_before, nodes_before, slots_before, old_ports)
                refresh_written = False
                return 1

        # 槽位台账只在部署验证通过后落盘: 回滚轮保留旧映射, 下一轮自然延续
        # (台账若在失败轮先写, 端口/序号会与现场 nodes.yaml 对不上)。
        merged_slots = {k: dict(v) for k, v in preserved_slot_entries.items()}
        for k, v in assign.items():
            merged_slots[k] = dict(v)
        save_slot_state({"version": 1, "next_seq": next_seq,
                         "slots": merged_slots})

        # 悬空绑定清理 (移到部署验证通过后: 旧桥核活着时先清理, 请求可能重新绑到已退役节点)
        dangling = old_node_names - new_names
        n_alloc = cleanup_dangling_bindings(dangling, DB)
        if dangling:
            print(f"dangling bindings cleaned: {n_alloc} allocations over {len(dangling)} retired nodes")

        alive_counts = {src_idx: 0 for src_idx, _ in sources}
        for _, p, _, _ in alive:
            sid = _proxy_slot_id(p.get("name"))
            if sid is not None and sid in alive_counts:
                alive_counts[sid] += 1
        _best_effort_update_meta(alive_counts, device_limited_slots=device_limited_slots)

        # 到这里 CFG/NODES/runtime/slots 与 dangling DB 清理均已提交；后续只做
        # best-effort 日志/临时文件清理，不能因清理失败把已提交部署误判成可回滚事务。
        refresh_written = False
        run_summary["deployed_count"] = len(new_nodes)
        run_summary["dangling_cleaned"] = int(n_alloc)
        run_rc = 0
        print("deployed: %d sub nodes, bridge listeners=%d, nodes=%d, verified listening=%d" % (len(alive), len(main["listeners"]), len(nl), listening))
        # 2026-11-23 S2: 部署成功后清理失败转储 (转储含全部订阅凭据, URL 即凭据
        # 铁律 —— 只在排障窗口期保留, 成功即删; 上次失败后不再留凭据在 /tmp)
        try:
            os.unlink("/tmp/sub-refresh-failed-cfg.yaml")
        except OSError:
            pass
        return 0
    except Exception as e:
        import traceback
        # 所有写入后的异常都从同一份内存快照补偿，避免 CFG/NODES/slots
        # 或运行态停在不同代次。补偿失败必须显式暴露给值班人员。
        if refresh_written and not rollback_attempted:
            rollback_attempted = True
            try:
                _restore_refresh_state(cfg_before, nodes_before, slots_before, old_ports)
                refresh_written = False
                print("[SUB_REFRESH_ROLLBACK] restored pre-refresh state", file=sys.stderr)
            except Exception as rollback_error:
                print("[SUB_REFRESH_ROLLBACK_FAIL] %s" % redact_secrets(rollback_error), file=sys.stderr)
        # 二轮复盘: traceback 原文含异常串, 同样过 redact (URL 即凭据铁律)
        print("[SUB_REFRESH_FAIL] unexpected:", redact_secrets(e), file=sys.stderr)
        print(redact_secrets(traceback.format_exc()), file=sys.stderr)
        return 1
    finally:
        run_summary["rc"] = run_rc
        run_summary["duration_s"] = round(max(0.0, time.perf_counter() - run_t0), 2)
        run_summary["finished_at"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        _best_effort_record_run_summary(run_summary)
        # 2026-11-28 review P1: 异常路径也清理失败转储 —— 旧版只在成功路径
        # (:770) unlink, raise/回滚路径凭据会永久留在 /tmp。best-effort。
        try:
            os.unlink("/tmp/sub-refresh-failed-cfg.yaml")
        except OSError:
            pass
        if fcntl is not None:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        lock_fd.close()
        if bridge_wlock is not None:
            release_bridge_writer_lock(bridge_wlock)
            import time as _t_rel
            print("[LOCK] bridge writer released at %s" % _t_rel.strftime("%H:%M:%S"))

if __name__ == "__main__":
    sys.exit(main())
