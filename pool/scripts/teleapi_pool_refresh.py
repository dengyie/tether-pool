#!/usr/bin/env python3
"""teleapi_sub 订阅池每日刷新 (2026-11-15 接入): 拉取 -> 探活 -> 全量替换 teleapi-xxx 节点.

上游: ai01.teleapi.top 订阅 (~727 节点, 9 协议混装, 家宽 21 + 普通 ~706)。
用户定位: 质量一般, 进普通池 (tier=standard, weight=100, 无 premium 标记)。

与 sub_pool_refresh 同款全量替换机制 (消费者按节点名钉的不多, 替换成本可接受;
727 规模做槽位保号意义不大 —— 上游整列表重排, 保号匹配开销大于收益):
  clash-{6000+idx}-teleapisub-{idx:03d} -> 监听 {BASE_PORT+idx}
  1) 探活门: 活节点 < 30 视为上游故障, 保持现状不部署
  2) mihomo -t 校验失败回滚 / 时间戳备份轮转 7 份 / 部署后 ss -tln 实听校验
  3) 失败 [TELEAPISUB_REFRESH_FAIL] 可 grep 告警
  4) 悬空绑定清理 (旧节点名上的 allocation 直接释放, 消费端下次 acquire 重绑)

安全性: flock 互斥; 探活独立段 31001 (sub 61001 / pigeonw 30001 / skyward 30501
之外且避开 ephemeral 32768-60999); mihomo 一次起 727 listener 探活 (~40s), 不分批。
"""
import fcntl, glob, os, re, subprocess, sys, time
from pathlib import Path

try:
    from refresh_common import yaml_safe_dump, yaml_safe_load
except ImportError:  # pragma: no cover
    from scripts.refresh_common import yaml_safe_dump, yaml_safe_load

sys.path.insert(0, "/opt/ip-pool")

# bearer-token 型订阅 URL 即凭据, 仓库不落盘: 从 /etc/ip-pool-secrets.env 读。
def _sub_url() -> str:
    from refresh_common import sub_url  # 2026-11-23 优化 9
    return sub_url("TELEAPISUB_URL", "TELEAPISUB_REFRESH_FAIL")

CFG = Path("/opt/ip-pool/config/dynamic-sub-bridge.yaml")
CFG_DIR = Path("/opt/ip-pool/config/dynamic-sub-bridge")
NODES = Path("/opt/ip-pool/config/nodes.yaml")
DB = Path("/opt/ip-pool/data/ip_pool.db")
LOCK = Path("/tmp/teleapisub_pool_refresh.lock")
BACKUP_DIR = Path("/opt/ip-pool/config/backups")
BASE_PORT = 29701         # 2026-11-23 P1 根修: 旧段 25701-26699 与 sub 段 25947-26999 重叠
MAX_PORT = 30699          # 753 端口 (生产实证 71 个端口双池争抢, mihomo 静默跳过冲突)。
                          # 搬 29701+ (实测 ss 全空闲, 现有最高 29668), 与 sub/skyward/
                          # s8isp(27xxx)/gen(21-24xxx) 全隔离。消费方按节点名钉, 端口
                          # 换段随全量替换机制天然生效, 无需单独迁移。
PROBE_POOL = 31101        # 临时探活监听段 (31101-32760, 与 sub/pigeonw/skyward、live 29701-30699 及 ephemeral 隔离)
PROBE_DIR = "/tmp/mihomo-probe-teleapisub"
KEEP_BACKUPS = 7
PROXY_PREFIX = "TELEAPISUB-"
# 2026-11-19 可用性根修: 死链接计数 (连续 3 轮 fetch 失败/空订阅 → 淘汰本源全部节点)
from refresh_death_state import bump_failure, clear_failure
DEATH_STATE = "/opt/ip-pool/data/refresh_death_fails.json"
DEATH_KEY = "TELEAPISUB"
DEATH_AFTER = int(os.environ.get("TELEAPISUB_DEATH_AFTER", "3"))
LISTENER_PREFIX = "teleapisub-bridge-"
NODE_RE = re.compile(r"^clash-6\d{3}-teleapisub-\d+$")

# 订阅节点名中文国家前缀 -> 池内 region 约定 (小写 ISO / us-west 桶名)
CN_REGION = {
    "美国": "us-west", "荷兰": "nl", "德国": "de", "法国": "fr", "加拿大": "ca",
    "新加坡": "sg", "罗马尼亚": "ro", "英国": "gb", "意大利": "it", "韩国": "kr",
    "香港": "hk", "瑞士": "ch", "西班牙": "es", "日本": "jp", "台湾": "tw",
    "印度": "in", "土耳其": "tr", "墨西哥": "mx", "保加利亚": "bg", "以色列": "il",
    "澳大利亚": "au", "巴西": "br", "阿根廷": "ar", "波兰": "pl", "瑞典": "se",
    "捷克": "cz", "奥地利": "at", "爱尔兰": "ie", "丹麦": "dk", "挪威": "no",
    "芬兰": "fi", "比利时": "be", "葡萄牙": "pt", "乌克兰": "ua", "俄罗斯": "ru",
    "泰国": "th", "越南": "vn", "菲律宾": "ph", "马来西亚": "my", "印尼": "id",
    "印度尼西亚": "id", "南非": "za", "阿联酋": "ae", "沙特": "sa", "埃及": "eg",
    "智利": "cl", "哥伦比亚": "co", "秘鲁": "pe", "拉脱维亚": "lv", "立陶宛": "lt",
    "爱沙尼亚": "ee", "白俄罗斯": "by", "阿尔巴尼亚": "al", "喀麦隆": "cm",
    "库拉索": "cw", "中国": "cn",
}


def cleanup_retired_bindings(db_path, retired_nodes):
    """释放退役节点绑定，并在同一 SQLite 事务内更新镜像与增量账本。"""
    from refresh_common import cleanup_dangling_bindings
    return cleanup_dangling_bindings(retired_nodes, db_path)


def write_config_pair(cfg_text, nodes_text=None, cfg_path=None, nodes_path=None):
    """Atomically snapshot CFG/NODES and replace CFG (plus NODES if provided).

    Resolve module paths when called so tests and operators can override the
    refresh targets without leaving the helper pointed at the production path.
    """
    from atomic_yaml import atomic_write_text
    from refresh_common import file_snapshot, restore_file_snapshot_bytes

    cfg_path = CFG if cfg_path is None else cfg_path
    nodes_path = NODES if nodes_path is None else nodes_path
    cfg_path, nodes_path = Path(cfg_path), Path(nodes_path)
    cfg_before = file_snapshot(cfg_path)
    nodes_before = file_snapshot(nodes_path)
    try:
        atomic_write_text(cfg_path, cfg_text)
        if nodes_text is not None:
            atomic_write_text(nodes_path, nodes_text)
    except Exception:
        restore_file_snapshot_bytes(cfg_path, cfg_before)
        restore_file_snapshot_bytes(nodes_path, nodes_before)
        raise
    return cfg_before, nodes_before


def restore_config_pair(cfg_before, nodes_before, cfg_path=None, nodes_path=None):
    """Restore refresh targets and surface rollback failures to the caller."""
    from refresh_common import restore_file_snapshot_bytes

    cfg_path = CFG if cfg_path is None else cfg_path
    nodes_path = NODES if nodes_path is None else nodes_path

    def _to_snap(val):
        return val if isinstance(val, tuple) else (True, bytes(val))

    try:
        restore_file_snapshot_bytes(cfg_path, _to_snap(cfg_before))
        restore_file_snapshot_bytes(nodes_path, _to_snap(nodes_before))
    except Exception as e:
        print("[TELEAPISUB_ROLLBACK_FAIL] restore_config_pair failed: %r — config may be "
              "left in unverified new state, inspect %s" % (e, cfg_path), file=sys.stderr)
        raise


def backup_with_rotation():
    from refresh_common import backup_with_rotation as _bwr  # 2026-11-23 优化 9
    _bwr(BACKUP_DIR, (CFG, NODES), KEEP_BACKUPS, suffix="-teleapisub")


def _unbool_proxies(proxies):
    from refresh_common import unbool_proxies
    return unbool_proxies(proxies)


def region_of(name):
    n = re.sub(r"^TELEAPISUB-", "", str(name))
    m = re.match(r"^([^-【]+)", n)
    return CN_REGION.get(m.group(1) if m else "", "misc")


def fetch_and_parse():
    """curl 子进程拉取 (python urllib 对部分订阅域 TLS 握手易超时); 0700 临时目录。"""
    import shutil, tempfile, yaml
    work = Path(tempfile.mkdtemp(prefix="teleapisub-refresh-"))
    try:
        os.chmod(work, 0o700)
        fetch_file = work / "fetch.yaml"
        last_err = None
        for attempt in range(3):
            r = subprocess.run(["curl", "-sS", "--max-time", "60", "-A", "clash-verge/1.6.6",
                                _sub_url(), "-o", str(fetch_file)],
                               capture_output=True, text=True, timeout=70)
            if r.returncode == 0 and fetch_file.exists() and fetch_file.stat().st_size > 1000:
                break
            last_err = (r.returncode, r.stderr[-200:])
            time.sleep(3)
        else:
            raise RuntimeError(f"fetch failed after 3 attempts: {last_err}")
        d = yaml_safe_load(fetch_file.read_text())
        return _unbool_proxies(d.get("proxies", []))
    finally:
        shutil.rmtree(work, ignore_errors=True)


def probe_via_listeners(proxies):
    """临时 mihomo 核 + 明文 ip-api 探活, 返回 [(idx, proxy, exit_ip, cc)] (仅活节点).
    实现与 sub/pigeonw/skyward 共享 (scripts/bridge_probe.py)。"""
    from bridge_probe import probe_via_listeners as _shared
    return _shared(proxies, probe_pool=PROBE_POOL, probe_dir=PROBE_DIR,
                   mode="global", external_controller="", allow_lan=False, max_workers=50)


def main():
    import yaml
    from atomic_yaml import acquire_bridge_writer_lock, release_bridge_writer_lock
    from refresh_common import (  # 2026-12-06 SKIP 兜底
        SKIP_STATE_DIR, clear_skip_state, note_skip_and_maybe_escalate)
    lock_fd = open(LOCK, "w")
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("[TELEAPISUB_REFRESH_SKIP] another refresh is running", file=sys.stderr)
        return 0
    # 跨脚本写锁 (2026-11-23): sub/skyward/teleapi 都 read-modify-write 同一份
    # huawei-bridge.yaml, 独立 flock 防不了互相丢更新。
    # 2026-12-05 临界区收缩 (对齐 sub_pool_refresh 模板): 抓取 + 探活 (40s+, 727
    # listener 一次全起) 移到锁外, 读 CFG 改本命名空间前才取 bridge-writer 写锁
    # —— 原实现抓取前取锁, 同窗口其它池刷新 busy>600s 被饿死 (生产 pigeonw/
    # skyward 多轮 SKIP 实证)。
    bridge_wlock = None
    try:
        force_drop = False
        try:
            fetched = fetch_and_parse()
            clear_failure(DEATH_STATE, DEATH_KEY)
        except Exception as e:
            fails = bump_failure(DEATH_STATE, DEATH_KEY)
            if fails >= DEATH_AFTER:
                fetched = []
                force_drop = True
                print(f"[TELEAPISUB_SOURCE_DEAD] {e}; 连续 {fails}/{DEATH_AFTER} 轮失效 "
                      f"→ 淘汰本源全部节点 (listeners/nodes.yaml/绑定随重建链路逐级回收)",
                      file=sys.stderr)
            else:
                print(f"[TELEAPISUB_REFRESH_FAIL] {e}; 连续失效 {fails}/{DEATH_AFTER} 轮, "
                      f"keep current state", file=sys.stderr)
                return 1
        if not fetched:
            # 2026-11-19 review 自查根修: 上游清空订阅与 fetch 失败同为死亡形态 ——
            # 旧版在此恒 return 1, 计数器无限累积但永不淘汰 (死代码分支)
            fails = bump_failure(DEATH_STATE, DEATH_KEY)
            if fails >= DEATH_AFTER:
                force_drop = True
                print(f"[TELEAPISUB_SOURCE_DEAD] fetch empty 连续 {fails}/{DEATH_AFTER} 轮 "
                      f"→ 淘汰本源全部节点 (listeners/nodes.yaml/绑定随重建链路逐级回收)",
                      file=sys.stderr)
                # 不 return: 带空 fetched 走重建链, force_drop 已绕过 alive 守卫
            else:
                print(f"[TELEAPISUB_REFRESH_FAIL] fetch empty (连续 {fails}/{DEATH_AFTER} 轮), "
                      f"keep current state", file=sys.stderr)
                return 1
        # 订阅内部重名去重 (重名会硬失败 mihomo -t)
        seen = set()
        for p in fetched:
            base, n, i = p["name"], p["name"], 2
            while n in seen:
                n = f"{base}-{i}"; i += 2
            seen.add(n)
            p["name"] = n
        # 命名空间隔离: 原始订阅名 (如 美国-Los Angeles-01) 在共享桥核配置里
        # 无法与其它来源条目区分, 下次刷新就替换不掉旧条目 -> 统一加前缀
        # (PROXY_PREFIX), region_of/kind 判断时再剥掉。
        for p in fetched:
            p["name"] = PROXY_PREFIX + p["name"]
        # 容量门: 超出端段容量的部分丢弃 (按原顺序保前 capacity 个)
        capacity = MAX_PORT - BASE_PORT + 1
        if len(fetched) > capacity:
            print(f"[TELEAPISUB_REFRESH_WARN] {len(fetched)} entries > capacity {capacity}, truncating", file=sys.stderr)
            fetched = fetched[:capacity]
        print(f"fetched {len(fetched)} proxies from teleapisub")
        alive = probe_via_listeners(fetched)
        print(f"alive {len(alive)}/{len(fetched)}")
        if len(alive) < 30 and not force_drop:
            print("[TELEAPISUB_REFRESH_FAIL] alive too few (%d/%d), keep current state" % (
                len(alive), len(fetched)), file=sys.stderr)
            return 1
        # ---- 写锁 (落盘前一刻, 对齐 sub_pool_refresh 模板) ----
        # 默认带 600s 超时阻塞; busy-SKIP 时记连续 SKIP, 连续 3 轮升级为 900s
        # 阻塞兜底 (SKIP_ESCALATE), 拿到锁继续正常刷新, 超时照旧 SKIP 退出。
        bridge_wlock = acquire_bridge_writer_lock()
        if bridge_wlock is None:
            print("[TELEAPISUB_REFRESH_SKIP] bridge writer lock busy at write phase",
                  file=sys.stderr)
            # 2026-12-06 SKIP 兜底: busy 也是失败 (exit 1), 连续 3 轮 → 阻塞等锁
            if not note_skip_and_maybe_escalate("teleapisub", SKIP_STATE_DIR):
                return 1
            bridge_wlock = acquire_bridge_writer_lock(timeout_s=900)
            if bridge_wlock is None:
                print("[TELEAPISUB_REFRESH_SKIP] bridge writer lock busy >900s after escalate",
                      file=sys.stderr)
                return 1
        backup_with_rotation()

        # ---- 替换桥核 (teleapisub 前缀条目) ----
        # 锁内读 CFG: 探活期间其它池可能已写入 huawei-bridge.yaml/nodes.yaml,
        # 用最新快照改本命名空间, 避免整份覆盖别人的部署 (丢更新)。
        main_cfg = yaml_safe_load(CFG.read_text())
        old_ports = [
            int(l["port"])
            for l in main_cfg.get("listeners", [])
            if str(l.get("name", "")).startswith(LISTENER_PREFIX)
            and str(l.get("port", "")).isdigit()
        ]
        is_teleapisub = lambda name: str(name or "").startswith(PROXY_PREFIX)
        main_cfg["proxies"] = [p for p in main_cfg["proxies"] if not is_teleapisub(p["name"])]
        main_cfg["listeners"] = [l for l in main_cfg["listeners"] if not str(l.get("name", "")).startswith(LISTENER_PREFIX)]
        new_proxies, new_listeners, new_nodes = [], [], []
        for i, (_, p, ip, cc) in enumerate(alive):
            p["udp"] = False
            new_proxies.append(p)
            new_listeners.append({"name": f"{LISTENER_PREFIX}{i:03d}", "type": "socks",
                                  "port": BASE_PORT + i, "listen": "127.0.0.1", "proxy": p["name"], "udp": False})
            reg = region_of(p["name"])
            # 探活拿到的真实出口国优先 (与 skyward 同款): 名字前缀只是兜底。
            # hk 名字保留 (ip-api 对部分 HK 出口返回 CN 的地理库偏差, skyward 实测教训)。
            c = str(cc or "").strip().lower()
            true_region = ("us-west" if c == "us" else c) if len(c) == 2 and c.isalpha() else None
            if true_region and reg != "hk":
                reg = true_region
            kind = "residential" if "【家宽】" in p["name"] else ""
            tags = ["clash", "bridge", "http", "teleapisub"]
            if kind:
                tags.append(kind)
            new_nodes.append({"name": f"clash-{6000 + i}-teleapisub-{i:03d}", "host": "127.0.0.1",
                              "port": BASE_PORT + i, "protocol": "socks5h", "region": reg,
                              "egress_type": "clash_proxy", "tags": tags, "weight": 100,
                              "tier": "standard", "relay_mode": "direct_only",
                              "fault_domain": "huawei-teleapisub-bridge",
                              "exit_ip": ip, "vendor_name": p["name"]})
        main_cfg["proxies"] += new_proxies
        main_cfg["listeners"] += new_listeners

        # ---- nodes.yaml 替换 (clash-6xxx-teleapisub- 前缀) ----
        nodes_d = yaml_safe_load(NODES.read_text())
        nl = nodes_d if isinstance(nodes_d, list) else nodes_d.get("nodes")
        old_node_names = {n["name"] for n in nl if NODE_RE.match(str(n["name"]))}
        nl[:] = [n for n in nl if n["name"] not in old_node_names]
        nl.extend(new_nodes)
        if isinstance(nodes_d, dict):
            nodes_d["nodes"] = nl
        new_names = {n["name"] for n in new_nodes}

        # ---- 隔离 staging mihomo -t 校验 → 写入 CFG → 桥核就绪 → 再写 NODES + core 重载 ----
        from atomic_yaml import atomic_write_text
        from refresh_common import (
            ListenerVerificationError,
            apply_dynamic_refresh,
            deploy_bridge_then_core,
            quote_numeric_like_strings,
            validate_mihomo_staged,
            wait_for_listeners,
        )

        cfg_text = yaml_safe_dump(
            quote_numeric_like_strings(main_cfg), allow_unicode=True, sort_keys=False
        )
        nodes_text = yaml_safe_dump(
            quote_numeric_like_strings(nodes_d), allow_unicode=True, sort_keys=False
        )
        try:
            t = validate_mihomo_staged(cfg_text, CFG_DIR, runner=subprocess.run)
        except subprocess.TimeoutExpired:
            print("[TELEAPISUB_REFRESH_FAIL] mihomo -t timed out (180s) -> aborted before live write", file=sys.stderr)
            raise
        if "successful" not in t.stdout + t.stderr:
            print("[TELEAPISUB_REFRESH_FAIL] mihomo -t failed: rc=%s out=%r err=%r" % (
                t.returncode, t.stdout[-300:], t.stderr[-300:]), file=sys.stderr)
            return 1

        refresh_written = False
        rollback_attempted = False
        cfg_before, nodes_before = write_config_pair(cfg_text, None)
        refresh_written = True

        def _rollback_teleapi():
            restore_config_pair(cfg_before, nodes_before)
            apply_dynamic_refresh()
            if old_ports:
                expected = max(0, len(old_ports) - 5)
                listening2 = wait_for_listeners(old_ports, expected, timeout_s=30.0)
                print("[TELEAPISUB_REFRESH_ROLLBACK] restored pre-refresh state, listeners=%d/%d" % (
                    listening2, len(old_ports)), file=sys.stderr)
                if listening2 < expected:
                    print("[TELEAPISUB_REFRESH_ROLLBACK_FAIL] old listeners incomplete %d/%d" % (
                        listening2, expected), file=sys.stderr)
                    raise RuntimeError(f"rollback listeners missing: {listening2}/{expected}")
            else:
                print("[TELEAPISUB_REFRESH_ROLLBACK] restored pre-refresh state", file=sys.stderr)

        try:
            ports = [l["port"] for l in new_listeners]
            min_up = max(0, len(new_listeners) - 5)
            try:
                listening, _ = deploy_bridge_then_core(
                    ports,
                    min_up,
                    lambda: atomic_write_text(NODES, nodes_text),
                    timeout_s=30.0,
                )
            except ListenerVerificationError as err:
                print("[TELEAPISUB_REFRESH_FAIL] listeners missing: %d/%d up -> rolling back" % (
                    err.listening, len(new_listeners)), file=sys.stderr)
                rollback_attempted = True
                _rollback_teleapi()
                refresh_written = False
                return 1
        except Exception:
            if refresh_written and not rollback_attempted:
                rollback_attempted = True
                _rollback_teleapi()
            raise
        refresh_written = False

        # ---- 悬空绑定清理 (部署验证通过后) ----
        dangling = old_node_names - new_names
        if dangling:
            n_alloc = cleanup_retired_bindings(DB, dangling)
            print(f"dangling bindings cleaned: {n_alloc} allocations over {len(dangling)} retired nodes")

        print("deployed: %d teleapisub nodes, bridge listeners=%d, nodes=%d, verified listening=%d" % (
            len(alive), len(main_cfg["listeners"]), len(nl), listening))
        # 2026-12-06 SKIP 兜底: 成功落盘 → 连续 SKIP 计数清零 (成功即新一轮)
        clear_skip_state("teleapisub", SKIP_STATE_DIR)
        return 0
    except Exception as e:
        import traceback
        print("[TELEAPISUB_REFRESH_FAIL] unexpected:", e, file=sys.stderr)
        traceback.print_exc()
        return 1
    finally:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        if bridge_wlock is not None:
            release_bridge_writer_lock(bridge_wlock)


if __name__ == "__main__":
    sys.exit(main())
