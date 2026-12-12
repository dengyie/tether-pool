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
import base64, fcntl, json, re, socket, subprocess, sys, time, urllib.request, urllib.error, urllib.parse, os, glob
from pathlib import Path

try:
    from refresh_common import clash_subscription_headers, yaml_safe_dump, yaml_safe_load
except ImportError:  # pragma: no cover
    from scripts.refresh_common import clash_subscription_headers, yaml_safe_dump, yaml_safe_load

# 订阅侧拒绝的分层 (2026-11-19 review): 410/404 = 链接冻结/失效, 重试只会
# 加重风控或纯浪费; 401/403 = 鉴权/风控拒绝, 重试有害; 429 = 限速, 语义是
# "退避后可再试" —— 读 Retry-After 等一次, 无头时仅重试 1 次 (而非 3 次)。
_SUB_PROXY_RE = re.compile(r"^s\d+-")


def is_sub_proxy_name(name) -> bool:
    """Match all s<N>- proxy names including two-digit/three-digit sources (SUB10+)."""
    return bool(_SUB_PROXY_RE.match(str(name or "")))


PERMANENT_HTTP = {401, 403, 404, 410}
RATE_LIMITED_HTTP = {429}


class PermanentSubError(Exception):
    """源侧永久性拒绝 (冻结/失效/鉴权), 不做重试, 直接 carry-over。"""


class RateLimitedSubError(Exception):
    """429 限速: 语义与永久拒绝不同 —— Retry-After 内退避一次, 超时交回主流程
    (走 [SUB_SOURCE_FAIL] carry-over, 次日 cron 自然重试)。"""

    def __init__(self, code, retry_after=None):
        self.retry_after = retry_after
        super().__init__(f"HTTP {code}" + (f" (Retry-After {retry_after}s)" if retry_after else ""))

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
MAX_PORT = 26999          # 25947-27000 为 huawei-bridge 空闲连续段 (2026-11-22 扩容 499→1053 slots);
                          # 25501-25946 被本桥 skyward(35)/teleapisub(246) listener 占用, sub 段必须跳过
PROBE_POOL = 61001
KEEP_BACKUPS = 7
JUNK_SERVERS = {"127.0.0.1", "localhost", "::1", "0.0.0.0"}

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
        for key, val in (raw.get("slots") or {}).items():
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
    target = Path(path)
    try:
        return True, target.read_bytes()
    except FileNotFoundError:
        return False, b""


def _restore_file_snapshot(path, snapshot):
    """Restore a UTF-8 artifact atomically, including the absent-file state."""
    from atomic_yaml import atomic_write_text

    target = Path(path)
    exists, data = snapshot
    if exists:
        atomic_write_text(target, data.decode("utf-8"))
        return
    try:
        target.unlink()
    except FileNotFoundError:
        pass


def write_config_pair(cfg_text, nodes_text, cfg_path=CFG, nodes_path=NODES):
    """Atomically write CFG/NODES as a pair, restoring both on write failure."""
    cfg_before = _file_snapshot(cfg_path)
    nodes_before = _file_snapshot(nodes_path)
    try:
        from atomic_yaml import atomic_write_text
        atomic_write_text(cfg_path, cfg_text)
        atomic_write_text(nodes_path, nodes_text)
    except Exception:
        _restore_file_snapshot(cfg_path, cfg_before)
        _restore_file_snapshot(nodes_path, nodes_before)
        raise
    return cfg_before, nodes_before


def _restore_backup_pair():
    """Restore the newest complete sub CFG/NODES backup pair with checked copies."""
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
    subprocess.run(["cp", cfg_by_stamp[stamp], str(CFG)], check=True, timeout=30)
    subprocess.run(["cp", nodes_by_stamp[stamp], str(NODES)], check=True, timeout=30)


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
    _restore_file_snapshot(SLOTS_STATE, slots_before)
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
            f"WHERE node_name IN ({placeholders})", names).fetchall()
        conn.execute(
            f"DELETE FROM account_allocations WHERE node_name IN ({placeholders})", names)
        n_alloc = conn.execute("SELECT changes()").fetchone()[0]
        now_str = _dt.now().isoformat()
        for svc in sorted({row[0] for row in orphaned}):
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
                [(svc, epoch, account_id, node_name, now_str)
                 for service, account_id, node_name in orphaned if service == svc],
            )
        conn.commit()
        return n_alloc
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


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


def assign_slots(names, prev_slots, next_seq, base_port=None, max_port=None):
    """按 vendor_name 粘性分配端口/序号, 返回 (assign, next_seq, stats)。

    - 活着的上游沿用上一轮端口 (顺序/存活数变化不再影响别人的端口);
    - 新上游取最小空闲端口 (端口可回收, 名字因序号单调递增而永不复用);
    - 消失的上游其端口释放 (stats["released"] 仅审计用);
    - 端口不够时多余名字进 stats["dropped"], 调用方按既有的截断告警处理。
    """
    base = BASE_PORT if base_port is None else int(base_port)
    top = MAX_PORT if max_port is None else int(max_port)
    prev = prev_slots if isinstance(prev_slots, dict) else {}
    assign, used = {}, {}
    for key in names:
        entry = prev.get(key)
        if not isinstance(entry, dict):
            continue
        try:
            port, seq = int(entry.get("port")), int(entry.get("seq"))
        except (TypeError, ValueError):
            continue
        # 端口越界 / 台账内自撞: 视为无记录, 交给新分配
        if not base <= port <= top or seq < 0 or port in used:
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
    free = [p for p in range(base, top + 1) if p not in used]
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

def _count_listeners(ports):
    # 2026-11-28 P0: /proc 直读代替 ss 命令 (容器无 iproute2), 统一实现
    from refresh_common import count_listeners
    return count_listeners(ports)

def _unbool_proxies(proxies):
    from refresh_common import unbool_proxies
    return unbool_proxies(proxies)


def _classify_http_error(e):
    """HTTPError -> (异常实例, 剩余重试次数)。分类是唯一的, fetch 只按它循环。"""
    detail = ""
    try:
        detail = redact_secrets(e.read()[:200].decode("utf-8", "replace").strip())
    except Exception:
        pass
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


# URL 即凭据铁律 (2026-12-10 二轮复盘): 错误串可能内嵌订阅 URL (库异常 / 机场
# 错误页回显 / 自定义异常 detail)。日志只保留 scheme+host 便于定位是哪个机场,
# path 与 query (token 都在这里) 一律打码 —— 现网 0 泄漏, 但不要依赖运气。
_URL_RE = re.compile(r"https?://[^\s'\"<>),]+", re.I)
_SECRET_KV_RE = re.compile(
    r"(?i)\b(token|access_token|api_key|apikey|key|auth|sign|uuid|password|secret)"
    r"=([^&\s'\",;]+)")


def _mask_url(m):
    u = str(m.group(0))
    try:
        parts = urllib.parse.urlsplit(u)
    except Exception:
        return "https://***"
    if not parts.netloc:
        return "https://***"
    return f"{parts.scheme}://{parts.netloc}/***" + ("?***" if parts.query else "")


def redact_secrets(text):
    """把错误/日志串里的订阅 URL 与凭据参数打码 (用于所有回显异常的 print)。"""
    s = _SECRET_KV_RE.sub(r"\1=***", str(text))
    return _URL_RE.sub(_mask_url, s)


def _raise_on_subscription_error(raw):
    """Reject provider error payloads before Base64/YAML parsing can hide them."""
    text = str(raw or "")
    compact = re.sub(r"\s+", " ", text).strip()
    if not compact:
        return
    lower = compact.lower()
    markers = ("token is error", "token error", "invalid token", "token expired")
    if any(marker in lower for marker in markers):
        raise PermanentSubError(redact_secrets(compact[:240]))
    try:
        payload = json.loads(compact)
    except (TypeError, ValueError):
        return
    if not isinstance(payload, dict):
        return
    status = str(payload.get("status") or "").lower()
    message = str(payload.get("message") or payload.get("error") or "")
    if status in {"fail", "error", "failed"} and message:
        raise PermanentSubError(redact_secrets(message[:240]))


def _b64_decode_loose(s: str) -> bytes:
    """宽松 Base64 解码: 允许末尾无 padding / 夹带换行空白。生产订阅是纯
    b64 字符串, 但测试样本与部分机场会在 JSON 里插 \\n, 统一归一化。"""
    s = "".join(s.split())
    pad = "=" * (-len(s) % 4)
    try:
        return base64.b64decode(s + pad, validate=True)
    except Exception:
        # 有非 b64 杂字符 (极少数机场塞注释): 退到忽略非字母表字符
        return base64.b64decode("".join(c for c in s if c in _B64_CHARS) + pad)


def _looks_like_base64_uri_list(raw: str) -> bool:
    """识别 Base64 编码的 URI 订阅 (2026-11-23 SUB11/12 接入): 整体可解码且
    解码后含 <scheme>:// 行。机场按 UA 返回不同格式——clash-verge UA 有时仍
    给 base64 URI 列表而非 Clash yaml。"""
    s = "".join(raw.split())
    if not s or any(c not in _B64_CHARS for c in s):
        return False
    try:
        decoded = _b64_decode_loose(s).decode("utf-8", "replace")
    except Exception:
        return False
    return bool(re.search(r"^\s*\w+://", decoded, re.M))


_B64_CHARS = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/=")

# 信息条目 (剩余流量/套餐到期/官网广告) 常伪装成 trojan 节点: 全部指向同一
# server:port 且名字含信息词。按名字过滤, 与 normalize_source_proxies 的
# 伪节点剔除互补。
# 2026-12-10: 词表由裸词收紧为词组 —— 裸「订阅/重置/刷新」会误杀真实线路名
# (如「HK-03 商宽 订阅专线」「原生IP 重置版」); 词组对 SUB35 现网 16 条订阅
# 的剔除集合与裸词完全一致 (仍剔 4 条信息行), 只是不再有误杀面。
_INFO_ENTRY_RE = re.compile(
    r"剩余流量|套餐到期|官网|放丢失|建议|到期|重置剩余|重置流量"
    r"|订阅地址|订阅链接|流量：|过期|刷新订阅|每次连接")


def _decode_ss_userinfo(userinfo: str):
    """SIP002 userinfo -> (method, password)。SIP002 允许 base64url(method:password)
    (无 padding) 或明文 method:password。base64 字母表含 '/'/'_' 会干扰 urlsplit,
    故由调用方在 raw URI 上手工切分后再传入。解码失败返回 None (宁缺勿错)。"""
    s = urllib.parse.unquote(userinfo)
    if ":" in s:
        method, _, password = s.partition(":")
        return (method, password) if method and password else None
    pad = "=" * (-len(s) % 4)
    for cand in (s + pad, s.replace("-", "+").replace("_", "/") + pad):
        try:
            dec = base64.b64decode(cand, validate=True).decode("utf-8")
        except Exception:
            continue
        if ":" in dec:
            method, _, password = dec.partition(":")
            return (method, password) if method and password else None
    return None


def _parse_ss_uri(uri: str):
    """ss:// SIP002 URI -> Clash (mihomo) ss proxy dict。不支持的 plugin / 缺
    字段返回 None。手工切 fragment/query/userinfo@host:port, 避开 urlsplit 对
    base64 中 '/' 的截断与对 IPv6 的歧义。"""
    rest = uri.strip()[len("ss://"):]
    name = ""
    if "#" in rest:
        rest, frag = rest.split("#", 1)
        name = urllib.parse.unquote(frag).strip()
    plugin = None
    if "?" in rest:
        rest, query = rest.split("?", 1)
        q = urllib.parse.parse_qs(query, keep_blank_values=True)
        plugin = (q.get("plugin") or [None])[0]
    if "@" not in rest:
        return None
    userinfo, hostport = rest.rsplit("@", 1)
    if hostport.startswith("["):
        m = re.match(r"\[([^\]]+)\]:(\d+)$", hostport)
        if not m:
            return None
        server, port = m.group(1), int(m.group(2))
    else:
        if ":" not in hostport:
            return None
        server, port_s = hostport.rsplit(":", 1)
        if not port_s.isdigit():
            return None
        port = int(port_s)
    if not server or port <= 1 or not name:
        return None
    cred = _decode_ss_userinfo(userinfo)
    if not cred:
        return None
    method, password = cred
    p = {"name": name, "type": "ss", "server": server, "port": port,
         "cipher": method, "password": password, "udp": True}
    if plugin:
        # plugin=obfs-local;obfs=http;obfs-host=x  /  v2ray-plugin;mode=websocket;...
        parts = urllib.parse.unquote(plugin).split(";")
        kind = parts[0]
        opts = {}
        for kv in parts[1:]:
            k, _, v = kv.partition("=")
            opts[k] = v
        if kind in ("obfs-local", "simple-obfs", "obfs"):
            p["plugin"] = "obfs"
            p["plugin-opts"] = {"mode": opts.get("obfs", "")}
            if opts.get("obfs-host"):
                p["plugin-opts"]["host"] = opts["obfs-host"]
        elif kind == "v2ray-plugin":
            p["plugin"] = "v2ray-plugin"
            po = {}
            for src, dst in (("mode", "mode"), ("host", "host"), ("path", "path")):
                if opts.get(src):
                    po[dst] = opts[src]
            if "tls" in opts and opts["tls"].lower() not in ("0", "false", "none"):
                po["tls"] = True
            p["plugin-opts"] = po
        else:
            return None  # 未知 plugin 宁缺勿错, 不进池
    return p


def _parse_uri_to_clash(uri: str):
    """单条 trojan/hysteria2/vless/ss URI -> Clash (mihomo) proxy dict; 不支持
    的 scheme/字段缺失返回 None (宁缺勿错)。字段映射按 mihomo 配置 schema:

    - trojan: password + sni/peer + allowInsecure -> skip-cert-verify
    - hysteria2: password(可含 auth 或 uri userinfo) + sni + insecure + mport -> ports
    - vless: uuid + sni + flow/fp/security -> reality-opts 仅当 pbk 参数在
    - ss: SIP002 base64/明文 userinfo -> cipher/password, plugin -> plugin-opts
    """
    u = urllib.parse.urlsplit(uri.strip())
    scheme = (u.scheme or "").lower()
    if scheme == "ss":
        return _parse_ss_uri(uri)
    try:
        port = u.port
    except ValueError:
        return None
    if not u.hostname or not port or port <= 1:
        return None
    q = urllib.parse.parse_qs(u.query, keep_blank_values=True)
    q1 = {k: v[0] for k, v in q.items()}
    name = urllib.parse.unquote(u.fragment or "").strip()
    server = u.hostname
    userinfo = urllib.parse.unquote(u.username or "")

    insecure = (q1.get("allowInsecure") or q1.get("insecure") or "") in ("1", "true")
    sni = q1.get("sni") or q1.get("peer") or ""

    if scheme == "trojan":
        if not userinfo or not name:
            return None
        p = {"name": name, "type": "trojan", "server": server, "port": port,
             "password": userinfo, "udp": True}
        if sni:
            p["sni"] = sni
        if insecure:
            p["skip-cert-verify"] = True
        net = q1.get("type") or ""
        if net and net != "tcp":
            p["network"] = net  # grpc/ws 等; tcp 是默认省略
        return p

    if scheme == "hysteria2":
        if not userinfo:
            return None
        p = {"name": name, "type": "hysteria2", "server": server, "port": port,
             "password": userinfo}
        if sni:
            p["sni"] = sni
        if insecure:
            p["skip-cert-verify"] = True
        if q1.get("mport"):
            p["ports"] = q1["mport"]
        return p

    if scheme == "vless":
        if not userinfo or (q1.get("encryption") or "none") != "none":
            return None
        p = {"name": name, "type": "vless", "server": server, "port": port,
             "uuid": userinfo, "udp": True}
        flow = q1.get("flow") or ""
        if flow:
            p["flow"] = flow
        fp = q1.get("fp") or ""
        if fp:
            p["client-fingerprint"] = fp
        security = (q1.get("security") or "").lower()
        if security == "tls":
            p["tls"] = True
            if sni:
                p["servername"] = sni
            if insecure:
                p["skip-cert-verify"] = True
        elif security == "reality":
            pbk = q1.get("pbk") or ""
            if not pbk:
                return None  # reality 必须有 public-key
            p["tls"] = True
            if sni:
                p["servername"] = sni
            p["reality-opts"] = {"public-key": pbk}
            if q1.get("sid"):
                p["reality-opts"]["short-id"] = q1["sid"]
        net = (q1.get("type") or "").lower()
        if net and net != "tcp":
            p["network"] = net
            if q1.get("serviceName"):
                p["grpc-opts"] = {"grpc-service-name": q1["serviceName"]}
            if q1.get("path"):
                # xhttp 的 path 走 xhttp-opts (mihomo schema); 塞进 ws-opts 会
                # 让内核按 ws transport 拨号, 对 xhttp 上游握手必失败
                if net == "xhttp":
                    p["xhttp-opts"] = {"path": q1["path"], "method": "GET"}
                else:
                    p["ws-opts"] = {"path": q1["path"]}
        return p
    return None


def _decode_base64_uri_subscription(raw: str):
    """Base64 URI 订阅整包解析: 返回 Clash proxies 列表 (过滤信息条目与
    伪节点已由 normalize_source_proxies 兜底)。"""
    decoded = _b64_decode_loose(raw).decode("utf-8", "replace")
    out = []
    for line in decoded.splitlines():
        line = line.strip()
        if not line or "://" not in line:
            continue
        name_part = urllib.parse.unquote(line.split("#", 1)[1]) if "#" in line else ""
        if _INFO_ENTRY_RE.search(name_part):
            continue
        p = _parse_uri_to_clash(line)
        if p:
            out.append(p)
    return out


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
            _raise_on_subscription_error(raw)
            # 2026-11-23 SUB11/12: 机场按 UA 也可能返回 Base64 URI 列表 (实测
            # clash-verge UA 仍给 base64) —— yaml 解析前先嗅探, URI 格式走专用
            # 解析器 (trojan/hysteria2/vless -> Clash proxies)。
            if _looks_like_base64_uri_list(raw):
                return _unbool_proxies(_decode_base64_uri_subscription(raw))
            d = yaml_safe_load(raw) or {}
            # 2026-12-09 SUB35 实证: YAML 订阅同样会塞信息行 (剩余流量/套餐到期/
            # 重置剩余/每次连接先刷新…), 且常伪装成真实 server:port 节点 —— 此前
            # 只有 base64 URI 路径过滤 (_INFO_ENTRY_RE), YAML 路径漏网, 会入池成
            # sN-剩余流量：… 这类垃圾节点。与 base64 路径对齐, 按名字剔除。
            return _unbool_proxies([
                p for p in (d.get("proxies") or [])
                if isinstance(p, dict)
                and not _INFO_ENTRY_RE.search(str(p.get("name") or ""))])
        except urllib.error.HTTPError as e:
            err, retries = _classify_http_error(e)
            if retries == 0:
                raise err from e
            remaining = min(remaining, retries)
        except PermanentSubError:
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

_CN_REGION = {
    "新加坡": "sg", "香港": "hk", "台湾": "tw", "日本": "jp", "韩国": "kr",
    "美国": "us", "加拿大": "ca", "英国": "gb", "德国": "de", "法国": "fr",
    "荷兰": "nl", "瑞士": "ch", "俄罗斯": "ru", "越南": "vn",
    "马来西亚": "my", "泰国": "th", "菲律宾": "ph",
    "澳大利亚": "au", "土耳其": "tr", "阿联酋": "ae", "巴西": "br",
    # 与 teleapi_pool_refresh.CN_REGION 对齐 (2026-11-22 SUB9 接入: 家宽源
    # 覆盖 mx/it/ee/cm/cn 等)。顺序约束: "印度尼西亚" 必须在 "印度" 之前
    # (region_of 按插入序子串匹配, 否则 in 前缀误标)。
    "印度尼西亚": "id", "印度": "in", "印尼": "id",
    "罗马尼亚": "ro", "意大利": "it", "西班牙": "es", "墨西哥": "mx",
    "保加利亚": "bg", "以色列": "il", "波兰": "pl", "瑞典": "se",
    "捷克": "cz", "奥地利": "at", "爱尔兰": "ie", "丹麦": "dk", "挪威": "no",
    "芬兰": "fi", "比利时": "be", "葡萄牙": "pt", "乌克兰": "ua",
    "南非": "za", "沙特": "sa", "埃及": "eg",
    "智利": "cl", "哥伦比亚": "co", "秘鲁": "pe", "拉脱维亚": "lv", "立陶宛": "lt",
    "爱沙尼亚": "ee", "白俄罗斯": "by", "阿尔巴尼亚": "al", "喀麦隆": "cm",
    "库拉索": "cw", "中国": "cn",
}

# 英文城市/国家名兜底: 机场常用 "[vless]Tokyo1 - B Group" 这类无国家码命名。
# 交集词 (india/indiana 类) 用词边界规避子串误报 (Indianapolis 不再命中 india);
# 边界右侧把数字也算进来 (Tokyo1/HongKong3 是机场高频命名), 左侧保持 \b 防前缀粘连。
_EN_REGION = {
    "tokyo": "jp", "osaka": "jp", "japan": "jp",
    "singapore": "sg",
    "hongkong": "hk", "hong kong": "hk",
    "taiwan": "tw", "taipei": "tw",
    "frankfurt": "de", "germany": "de", "berlin": "de",
    "california": "us-west", "los angeles": "us-west", "seattle": "us-west",
    "london": "gb", "united kingdom": "gb",
    "amsterdam": "nl", "netherlands": "nl",
    "paris": "fr", "france": "fr",
    "seoul": "kr", "korea": "kr",
    "sydney": "au", "australia": "au",
    "mumbai": "in", "india": "in",
}
_EN_REGION_PAT = re.compile(
    r"\b(?:" + "|".join(sorted(_EN_REGION, key=len, reverse=True)) + r")\d?\b",
    re.IGNORECASE)

def _flag_cc(name):
    """国旗 emoji (两个区域指示符) -> ISO 国家码小写; 非国旗开头的名字返回 None。"""
    ri = [ord(ch) - 0x1F1E6 for ch in name if 0x1F1E6 <= ord(ch) <= 0x1F1FF]
    if len(ri) >= 2:
        return chr(ord("a") + ri[0]) + chr(ord("a") + ri[1])
    return None

def region_of(name):
    # 优先级: 国旗 emoji > "US ..."/"s1-HK_11" 国家码 > 中文国名 > 英文城市名
    cc = _flag_cc(name)
    if not cc:
        m = re.search(r"(?:^|s\d-)([A-Z]{2})(?:[\s_-]|$)", name)
        cc = m.group(1).lower() if m else None
    if not cc:
        cc = next((v for k, v in _CN_REGION.items() if k in name), None)
    if not cc:
        m = _EN_REGION_PAT.search(name)
        cc = _EN_REGION[m.group(0).rstrip("0123456789").lower()] if m else None
    return "us-west" if cc == "us" else (cc or "misc")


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


def deploy_region(name):
    """部署用 region: 源级实测纠偏优先 (SOURCE_REGION_OVERRIDE), 否则名字派生。"""
    src = str(name).split("-", 1)[0]
    override = SOURCE_REGION_OVERRIDE.get(src)
    return override or region_of(name)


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


def main():
    import yaml
    lock_fd = open(LOCK, "w")
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("[SUB_REFRESH_SKIP] another refresh is running", file=sys.stderr)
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
    try:
        sources = _sub_sources()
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
        FAILS_STATE = Path("/opt/ip-pool/data/sub_source_fails.json")
        DEATH_AFTER = int(os.environ.get("SUB_SOURCE_DEATH_AFTER", "3"))
        try:
            src_fails = json.loads(FAILS_STATE.read_text()) if FAILS_STATE.exists() else {}
        except Exception:
            src_fails = {}

        proxies, seen_names, seen_up, ok_any, dropped = [], set(), set(), False, 0
        for src_idx, url in sources:
            try:
                got = fetch_and_parse(url)
                ok_any = True
                if src_fails.pop(str(src_idx), None) is not None:
                    print(f"[SUB_SOURCE_REVIVED] SUB{src_idx}: 重新可用, 失效计数清零",
                          file=sys.stderr)
                print(f"SUB{src_idx}: fetched {len(got)} proxies")
            except (PermanentSubError, RateLimitedSubError) as e:
                carried = [dict(p) for p in old_sub if str(p.get("name", "")).startswith(f"s{src_idx}-")]
                got, msg = apply_source_failure(src_fails, src_idx, e, carried, DEATH_AFTER)
                print(msg, file=sys.stderr)
            except Exception as e:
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

        # 失效计数持久化 (原子写; 成功/复活已在循环内清零) —— 跨轮累计是
        # 死亡判定的基础, 状态丢失会让死链接永不淘汰
        try:
            from atomic_yaml import atomic_write_text
            atomic_write_text(FAILS_STATE, json.dumps(src_fails, ensure_ascii=False, indent=1))
        except Exception as e:
            print(f"[SUB_SOURCE_STATE] 失效计数落盘失败: {redact_secrets(e)}", file=sys.stderr)

        if not ok_any:
            print("[SUB_REFRESH_FAIL] all sources failed, keep current state", file=sys.stderr)
            return 1
        if not proxies:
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
        if len(alive) < 5:
            print("[SUB_REFRESH_FAIL] alive too few, keep current state", file=sys.stderr)
            return 1
        slots = MAX_PORT - BASE_PORT + 1
        if len(alive) > slots:
            print(f"[SUB_REFRESH_WARN] {len(alive)} alive > {slots} slots ({BASE_PORT}-{MAX_PORT}), "
                  f"truncating", file=sys.stderr)
            alive = alive[:slots]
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
        main["proxies"] = [p for p in main["proxies"] if not is_sub(p["name"])]
        main["listeners"] = [l for l in main["listeners"] if not str(l.get("name", "")).startswith("sub-bridge-")]
        # nodes.yaml 先读: 槽位台账 bootstrap / 旧名集合 / 替换都要它
        nodes_d = yaml_safe_load(NODES.read_text())
        nl = nodes_d if isinstance(nodes_d, list) else nodes_d.get("nodes")
        old_node_names = {n["name"] for n in nl if SUB_NODE_RE.match(str(n.get("name", "")))}

        # 粘性槽位分配 (F9): 端口跟着 vendor_name 走, 不再跟着 alive 顺序走
        slot_state = load_slot_state()
        if not slot_state["slots"]:
            seeded = seed_slots_from_nodes(nl)
            slot_state["slots"] = seeded
            slot_state["next_seq"] = max((v["seq"] for v in seeded.values()), default=-1) + 1
            if seeded:
                print("[SUB_SLOT] bootstrapped %d sticky slot(s) from nodes.yaml" % len(seeded))
        assign, next_seq, slot_stats = assign_slots(
            [item[1]["name"] for item in alive], slot_state["slots"], slot_state["next_seq"])
        if slot_stats["dropped"]:
            print("[SUB_SLOT] no free port for %d node(s), dropping them" % slot_stats["dropped"],
                  file=sys.stderr)
        deploy = sorted(((assign[item[1]["name"]], item) for item in alive
                         if item[1]["name"] in assign), key=lambda x: x[0]["port"])
        print("[SUB_SLOT] reused=%d new=%d released=%d deploying=%d"
              % (slot_stats["reused"], slot_stats["new"], slot_stats["released"], len(deploy)))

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
            kind = "residential" if "商宽" in p["name"] else ("datacenter" if "机房" in p["name"] else "")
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
        main["proxies"] += new_proxies
        main["listeners"] += new_listeners
        if geo_fixed:
            sample = ", ".join(f"{n}->{r}" for n, r in geo_fixed[:5])
            print("[SUB_GEO_FIX] %d node(s) region corrected by measured exit (%s%s)"
                  % (len(geo_fixed), sample, ", ..." if len(geo_fixed) > 5 else ""))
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

        # 落盘前先校验 (2026-11-15 review P2: 原子写, 崩溃不留半截 yaml)
        # 成对写入并保留内存快照，后续任何阶段失败都由统一补偿路径恢复。
        write_config_pair(
            yaml_safe_dump(main, allow_unicode=True, sort_keys=False),
            yaml_safe_dump(nodes_d, allow_unicode=True, sort_keys=False),
            cfg_path=CFG,
            nodes_path=NODES,
        )
        refresh_written = True
        try:
            t = subprocess.run(["/opt/ip-pool/bin/mihomo", "-t", "-d", str(CFG_DIR),
                                "-f", str(CFG)], capture_output=True, text=True, timeout=180)
        except subprocess.TimeoutExpired:
            print("[SUB_REFRESH_FAIL] mihomo -t timed out (180s) -> rolling back", file=sys.stderr)
            _restore_refresh_state(cfg_before, nodes_before, slots_before,
                                   restart=False)
            refresh_written = False
            raise
        if "successful" not in t.stdout + t.stderr:
            print("[SUB_REFRESH_FAIL] mihomo -t failed: rc=%s out=%r err=%r" % (
                t.returncode, t.stdout[-300:], t.stderr[-300:]), file=sys.stderr)
            # 失败配置含全部订阅凭据 (URL 即凭据铁律): 0600 落盘, 部署成功后清理
            _fc = "/tmp/sub-refresh-failed-cfg.yaml"
            _fd = os.open(_fc, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
            with os.fdopen(_fd, "w") as _ff:
                _ff.write(Path(str(CFG)).read_text())
            _restore_refresh_state(cfg_before, nodes_before, slots_before,
                                   restart=False)
            refresh_written = False
            return 1

        from refresh_common import wait_for_listeners
        _restart_services()
        # 部署后验证: 桥核 listener 实际在位数 (mihomo 静默跳过冲突端口教训)
        _ports = [l["port"] for l in new_listeners]
        listening = wait_for_listeners(_ports, len(new_listeners) - 2, timeout_s=30.0)
        if listening < len(new_listeners) - 2:
            print("[SUB_REFRESH_FAIL] listeners missing: %d/%d up -> rolling back" % (
                listening, len(new_listeners)), file=sys.stderr)
            _restore_refresh_state(cfg_before, nodes_before, slots_before, old_ports)
            refresh_written = False
            return 1

        # 槽位台账只在部署验证通过后落盘: 回滚轮保留旧映射, 下一轮自然延续
        # (台账若在失败轮先写, 端口/序号会与现场 nodes.yaml 对不上)。
        save_slot_state({"version": 1, "next_seq": next_seq,
                         "slots": {k: dict(v) for k, v in assign.items()}})

        # 悬空绑定清理 (移到部署验证通过后: 旧桥核活着时先清理, 请求可能重新绑到已退役节点)
        dangling = old_node_names - new_names
        n_alloc = cleanup_dangling_bindings(dangling, DB)
        if dangling:
            print(f"dangling bindings cleaned: {n_alloc} allocations over {len(dangling)} retired nodes")

        # 到这里 CFG/NODES/runtime/slots 与 dangling DB 清理均已提交；后续只做
        # best-effort 日志/临时文件清理，不能因清理失败把已提交部署误判成可回滚事务。
        refresh_written = False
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
        if refresh_written:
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
        # 2026-11-28 review P1: 异常路径也清理失败转储 —— 旧版只在成功路径
        # (:770) unlink, raise/回滚路径凭据会永久留在 /tmp。best-effort。
        try:
            os.unlink("/tmp/sub-refresh-failed-cfg.yaml")
        except OSError:
            pass
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        if bridge_wlock is not None:
            release_bridge_writer_lock(bridge_wlock)
            import time as _t_rel
            print("[LOCK] bridge writer released at %s" % _t_rel.strftime("%H:%M:%S"))

if __name__ == "__main__":
    sys.exit(main())
