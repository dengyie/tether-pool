#!/usr/bin/env python3
"""pigeonw 订阅池每日刷新: 拉取 -> 探活 -> 槽位保号更新 pigeonw-bridge 核.

与 sub_pool_refresh.py 的关键差异: pigeonw 的消费者 (zcode-hub agent) 按节点编号
钉节点 (clash-301~320-pigeonw-XX -> 监听 12053~12072), 因此本脚本绝不重建节点,
只在固定槽位上原位更新 server/port/凭据/exit_ip, 编号与监听端口永不变。

槽位匹配算法 (保号优先):
  1. 新条目 (server+port+user+pass) 与旧槽位完全一致 -> 原槽位, 无变化
  2. 新条目 server+port 与旧槽位一致但凭据变了 -> 原槽位原地换凭据 (同出口轮换)
  3. 剩余新条目按顺序填剩余空闲槽位; 旧槽位无新条目匹配 -> 淘汰 (悬空绑定清理)
  4. 上游条目多于槽位容量 -> 扩容, 监听端口顺延 (12053 起最大到 12099)

安全性: flock 互斥 / 探活门 (全死不部署) / mihomo -t 失败回滚 / 时间戳备份轮转 7 份 /
部署后 ss -tln 实听校验 / 失败 [PIGEONW_REFRESH_FAIL] 可 grep 告警。
"""
import fcntl, glob, json, os, re, socket, subprocess, sys, time
from pathlib import Path

try:
    from refresh_common import yaml_safe_dump, yaml_safe_load
except ImportError:  # pragma: no cover
    from scripts.refresh_common import yaml_safe_dump, yaml_safe_load

# bearer-token 型订阅 URL 即凭据, 仓库不落盘: 从 /etc/ip-pool-secrets.env 读。
def _sub_url() -> str:
    from refresh_common import sub_url  # 2026-11-23 优化 9
    return sub_url("PIGEONW_SUB_URL", "PIGEONW_REFRESH_FAIL")

CFG = Path("/opt/ip-pool/config/dynamic-sub-bridge.yaml")
CFG_DIR = Path("/opt/ip-pool/config/dynamic-sub-bridge")
NODES = Path("/opt/ip-pool/config/nodes.yaml")
DB = Path("/opt/ip-pool/data/ip_pool.db")
LOCK = Path("/tmp/pigeonw_pool_refresh.lock")
BACKUP_DIR = Path("/opt/ip-pool/config/backups")
BASE_PORT = 12053
MAX_PORT = 12099          # 槽位扩容上限
PROBE_POOL = 30001        # 临时探活监听段 (30001-30499, 避开业务桥与 ephemeral 32768-60999)
KEEP_BACKUPS = 7
PROXY_PREFIX = "PIGEONW-"
# 2026-11-19 可用性根修: 死链接计数 (连续 3 轮 fetch 失败/空订阅 → 淘汰本源全部节点)
from refresh_death_state import bump_failure, clear_failure
DEATH_STATE = "/opt/ip-pool/data/refresh_death_fails.json"
DEATH_KEY = "PIGEONW"
DEATH_AFTER = int(os.environ.get("PIGEONW_DEATH_AFTER", "3"))
LISTENER_PREFIX = "pigeonw-bridge-"
NODE_RE = re.compile(r"^clash-(3\d\d)-pigeonw-(\d+)$")


def backup_with_rotation():
    from refresh_common import backup_with_rotation as _bwr  # 2026-11-23 优化 9
    _bwr(BACKUP_DIR, (CFG, NODES), KEEP_BACKUPS, suffix="-pigeonw")


def _unbool_proxies(proxies):
    from refresh_common import unbool_proxies
    return unbool_proxies(proxies)


def fetch_and_parse():
    """curl 子进程拉取 (python urllib 直连该域 TLS 握手易超时, curl 复用系统 TLS 稳定).

    凭据文件落在 0700 私有临时目录, 解析后即删 (订阅含上游账密, /tmp 默认 0644)."""
    import shutil, tempfile, yaml
    work = Path(tempfile.mkdtemp(prefix="pigeonw-refresh-"))
    try:
        os.chmod(work, 0o700)
        fetch_file = work / "fetch.yaml"
        last_err = None
        for attempt in range(3):
            r = subprocess.run(["curl", "-sS", "--max-time", "40", "-A", "clash-verge/1.6.6",
                                _sub_url(), "-o", str(fetch_file)],
                               capture_output=True, text=True, timeout=70)
            if r.returncode == 0 and fetch_file.exists() and fetch_file.stat().st_size > 100:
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

    F9 (二轮 review): 实现与 sub 刷新共享, 抽到 scripts/bridge_probe.py。
    datadir 独立 (共享 /tmp/mihomo-probe 曾有并发写坏 geo 缓存风险)。"""
    from bridge_probe import probe_via_listeners as _shared
    return _shared(proxies, probe_pool=PROBE_POOL, probe_dir="/tmp/mihomo-probe-pigeonw",
                   mode="global", external_controller="", allow_lan=False, max_workers=20)


def slot_key(idx):
    return {"name": f"{PROXY_PREFIX}{idx:03d}", "listener": f"{LISTENER_PREFIX}{idx:03d}",
            "port": BASE_PORT + idx - 1, "node": f"clash-{300 + idx}-pigeonw-{idx:02d}"}


def build_pigeonw_nodes(assign, nl, old_node_names, changed):
    new_nodes = []
    for idx in sorted(assign):
        e = assign[idx]
        k = slot_key(idx)
        ex = [n for n in nl if n["name"] == k["node"]]
        node = dict(ex[0]) if ex else {
            "name": k["node"], "host": "127.0.0.1", "protocol": "socks5h",
            "region": "us-west", "egress_type": "clash_proxy",
            "tags": ["clash", "bridge", "http", "pigeonw", "residential", "us-residential"],
            "weight": 100, "tier": "premium", "relay_mode": "direct_only",
            "fault_domain": "huawei-pigeonw-bridge", "provider_region": "us-west"}
        node["port"] = k["port"]
        ip, cc = e["geo"] if e["geo"] else (None, None)
        if idx in changed or k["node"] not in old_node_names:
            # 换宿/新扩容槽位: 旧 exit_ip 属于上一任上游, 必须丢弃 ——
            # 探活瞬断时宁可缺值 (下次探活回填), 不能带错值进分配。
            if ip:
                node["exit_ip"] = ip
            else:
                node.pop("exit_ip", None)
        elif ip:
            # 未变槽位: 探活成功才刷新 (瞬断不覆盖旧值)
            node["exit_ip"] = ip
        c = str(cc or "").strip().lower()
        true_region = ("us-west" if c == "us" else c) if len(c) == 2 and c.isalpha() else None
        if true_region:
            node["region"] = true_region
            node["provider_region"] = true_region
        else:
            node["region"] = ex[0].get("region", "us-west") if ex else "us-west"
            if "provider_region" not in node:
                node["provider_region"] = node["region"]
        tags = list(node.get("tags") or ["clash", "bridge", "http", "pigeonw"])
        if "residential" not in tags:
            tags.append("residential")
        if node["region"] == "us-west":
            if "us-residential" not in tags:
                tags.append("us-residential")
        else:
            tags = [t for t in tags if t != "us-residential"]
        node["tags"] = tags
        node["vendor_name"] = f"{PROXY_PREFIX}{idx:03d}"
        new_nodes.append(node)
    return new_nodes


def _latest_backup_or_fail(pattern):
    """回滚备份 glob (2026-12-06 P1): 空 glob 旧版 `sorted(...)[-1]` 直接 IndexError
    抛栈 (备份目录被清/首轮即失败时必现)。空时打 [PIGEONW_REFRESH_ROLLBACK_FAIL]
    日志返回 None, 调用方不抛栈直接 exit 1。"""
    baks = sorted(glob.glob(pattern))
    if not baks:
        print("[PIGEONW_REFRESH_ROLLBACK_FAIL] no backup matches %s — cannot roll back, "
              "config may be left in failed state, MANUAL INTERVENTION REQUIRED" % pattern,
              file=sys.stderr)
        return None
    return baks[-1]


def main():
    import yaml
    from atomic_yaml import acquire_bridge_writer_lock, release_bridge_writer_lock
    from refresh_common import (  # 2026-12-06 SKIP 兜底
        SKIP_STATE_DIR, clear_skip_state, note_skip_and_maybe_escalate)
    # 2026-11-23 S4: 读-改-写 huawei-bridge.yaml/nodes.yaml 的 span 与其它刷新脚本
    # 互斥 (sub/skyward/teleapi 已持此锁) —— 后写者整份覆盖先写者部署的丢更新竞态。
    # 2026-12-05 临界区收缩 (对齐 sub_pool_refresh 模板): 抓取 + 探活 (20s+) 移到
    # 锁外, 读 CFG 改本命名空间前才取 bridge-writer 写锁 —— 原实现抓取前取锁,
    # 同窗口其它池刷新 busy>600s 被饿死 (生产 pigeonw/skyward 多轮 SKIP 实证)。
    # 先拿自身重入锁 (非阻塞, 拿不到立即退出), 与 sub/skyward/teleapi 顺序一致。
    lock_fd = open(LOCK, "w")
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("[PIGEONW_REFRESH_SKIP] another refresh is running", file=sys.stderr)
        return 0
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
                print(f"[PIGEONW_SOURCE_DEAD] {e}; 连续 {fails}/{DEATH_AFTER} 轮失效 "
                      f"→ 淘汰本源全部节点 (listeners/nodes.yaml/绑定随重建链路逐级回收)",
                      file=sys.stderr)
            else:
                print(f"[PIGEONW_REFRESH_FAIL] {e}; 连续失效 {fails}/{DEATH_AFTER} 轮, "
                      f"keep current state", file=sys.stderr)
                return 1
        if not fetched:
            # 2026-11-19 review 自查根修: 上游清空订阅与 fetch 失败同为死亡形态 ——
            # 旧版在此恒 return 1, 计数器无限累积但永不淘汰 (死代码分支)
            fails = bump_failure(DEATH_STATE, DEATH_KEY)
            if fails >= DEATH_AFTER:
                force_drop = True
                print(f"[PIGEONW_SOURCE_DEAD] fetch empty 连续 {fails}/{DEATH_AFTER} 轮 "
                      f"→ 淘汰本源全部节点 (listeners/nodes.yaml/绑定随重建链路逐级回收)",
                      file=sys.stderr)
                # 不 return: 带空 fetched 走重建链, force_drop 已绕过 alive 守卫
            else:
                print(f"[PIGEONW_REFRESH_FAIL] fetch empty (连续 {fails}/{DEATH_AFTER} 轮), "
                      f"keep current state", file=sys.stderr)
                return 1
        # 订阅条目统一改名 PIGEONW-NNN 在匹配后再定; 先去重 (重名会硬失败 mihomo -t)
        seen = set()
        for p in fetched:
            base, n, i = p["name"], p["name"], 2
            while n in seen:
                n = f"{base}-{i}"; i += 1
            seen.add(n)
            p["name"] = n
        print(f"fetched {len(fetched)} proxies from pigeonw")
        alive = probe_via_listeners(fetched)
        print(f"alive {len(alive)}/{len(fetched)}")
        if len(alive) < 3 and not force_drop:
            print("[PIGEONW_REFRESH_FAIL] alive too few (%d/%d), keep current state" % (
                len(alive), len(fetched)), file=sys.stderr)
            return 1
        exit_ip_by_entry = {(p["server"], int(p.get("port", 0)), p.get("username"), p.get("password")): (ip, cc)
                            for (_, p, ip, cc) in alive}

        # ---- 写锁 (落盘前一刻, 对齐 sub_pool_refresh 模板) ----
        # 默认带 600s 超时阻塞; busy-SKIP 时记连续 SKIP, 连续 3 轮升级为 900s
        # 阻塞兜底 (SKIP_ESCALATE), 拿到锁继续正常刷新, 超时照旧 SKIP 退出。
        bridge_wlock = acquire_bridge_writer_lock()
        if bridge_wlock is None:
            print("[PIGEONW_REFRESH_SKIP] bridge writer lock busy at write phase",
                  file=sys.stderr)
            # 2026-12-06 SKIP 兜底: busy 也是失败 (exit 1), 连续 3 轮 → 阻塞等锁
            if not note_skip_and_maybe_escalate("pigeonw", SKIP_STATE_DIR):
                return 1
            bridge_wlock = acquire_bridge_writer_lock(timeout_s=900)
            if bridge_wlock is None:
                print("[PIGEONW_REFRESH_SKIP] bridge writer lock busy >900s after escalate",
                      file=sys.stderr)
                return 1

        # ---- 读取现状 ----
        # 锁内重读 CFG: 探活期间其它池可能已写入 huawei-bridge.yaml/nodes.yaml,
        # 用最新快照改本命名空间, 避免整份覆盖别人的部署 (丢更新)。
        main_cfg = yaml_safe_load(CFG.read_text())
        old_proxies = {p["name"]: p for p in main_cfg["proxies"] if p["name"].startswith(PROXY_PREFIX)}
        old_listeners = {l["name"]: l for l in main_cfg["listeners"] if l["name"].startswith(LISTENER_PREFIX)}
        # listener pigeonw-bridge-NNN -> 槽位号; proxy PIGEONW-NNN -> 槽位号
        def idx_of_listener(lname):
            m = re.match(r"^pigeonw-bridge-(\d+)$", lname)
            return int(m.group(1)) if m else None
        slot_by_idx = {}   # idx -> {"proxy": {...}, "listener_port": int}
        for lname, l in old_listeners.items():
            idx = idx_of_listener(lname)
            if idx is None:
                continue
            target = l.get("proxy", "")
            slot_by_idx[idx] = {"proxy": old_proxies.get(target), "port": l["port"]}
        capacity = MAX_PORT - BASE_PORT + 1

        # ---- 匹配: 保号优先 ----
        # 用全部上游条目匹配 (探活瞬断不淘汰槽位); 探活结果只用于刷新 exit_ip。
        # quality gate: 存活 < 3 已在上游门拦截, 这里即便个别槽位探活失败也保留条目。
        entries = [{"p": p, "geo": exit_ip_by_entry.get(
            (p["server"], int(p.get("port", 0)), p.get("username"), p.get("password")))}
            for p in fetched]
        assign = {}      # idx -> entry
        used = set()
        # 1) 完全一致
        for e in entries:
            p = e["p"]
            for idx, s in slot_by_idx.items():
                o = s["proxy"]
                if o and o["server"] == p["server"] and int(o.get("port", 0)) == int(p.get("port", 0)) \
                   and o.get("username") == p.get("username") and o.get("password") == p.get("password"):
                    if idx not in assign:
                        assign[idx] = e; used.add(id(e))
                        break
        # 2) 同出口 (server+port) 换凭据
        for e in entries:
            if id(e) in used:
                continue
            p = e["p"]
            for idx, s in slot_by_idx.items():
                if idx in assign:
                    continue
                o = s["proxy"]
                if o and o["server"] == p["server"] and int(o.get("port", 0)) == int(p.get("port", 0)):
                    assign[idx] = e; used.add(id(e))
                    break
        # 3) 剩余新条目按顺序填空闲槽位
        leftover = [e for e in entries if id(e) not in used]
        free = [idx for idx in range(1, capacity + 1) if idx not in assign]
        for idx, e in zip(free, leftover):
            assign[idx] = e; used.add(id(e))
        unplaced = [e for e in entries if id(e) not in used]
        retired = [idx for idx in slot_by_idx if idx not in assign]
        changed = [idx for idx, e in assign.items()
                   if not slot_by_idx.get(idx, {}).get("proxy") or
                   slot_by_idx[idx]["proxy"]["server"] != e["p"]["server"] or
                   int(slot_by_idx[idx]["proxy"].get("port", 0)) != int(e["p"].get("port", 0)) or
                   slot_by_idx[idx]["proxy"].get("username") != e["p"].get("username") or
                   slot_by_idx[idx]["proxy"].get("password") != e["p"].get("password")]
        print(f"slots: kept={len(assign) - len(changed)} changed={len(changed)} "
              f"retired={retired} expanded={sorted(set(assign) - set(slot_by_idx))} unplaced={len(unplaced)}")
        if unplaced:
            print(f"[PIGEONW_REFRESH_WARN] {len(unplaced)} alive entries beyond capacity {capacity}, dropped", file=sys.stderr)

        backup_with_rotation()

        # ---- 重建桥核配置 (编号/端口不变) ----
        new_proxies, new_listeners = [], []
        for idx in sorted(assign):
            e = assign[idx]
            k = slot_key(idx)
            p = dict(e["p"])
            p["name"] = k["name"]
            p["udp"] = False
            new_proxies.append(p)
            new_listeners.append({"name": k["listener"], "type": "socks", "port": k["port"],
                                  "listen": "127.0.0.1", "proxy": k["name"], "udp": False})
        main_cfg["proxies"] = [p for p in main_cfg["proxies"] if not p["name"].startswith(PROXY_PREFIX)]
        main_cfg["listeners"] = [l for l in main_cfg["listeners"] if not l["name"].startswith(LISTENER_PREFIX)]
        main_cfg["proxies"] += new_proxies
        main_cfg["listeners"] += new_listeners

        # ---- nodes.yaml 原位更新 ----
        nodes_d = yaml_safe_load(NODES.read_text())
        nl = nodes_d if isinstance(nodes_d, list) else nodes_d["nodes"]
        old_node_names = {n["name"] for n in nl if NODE_RE.match(str(n["name"]))}
        keep = [n for n in nl if n["name"] not in old_node_names]
        new_nodes = build_pigeonw_nodes(assign, nl, old_node_names, changed)
        keep.extend(new_nodes)
        if isinstance(nodes_d, dict):
            nodes_d["nodes"] = keep
        new_names = {n["name"] for n in new_nodes}

        # ---- 落盘 + 校验门 (2026-11-15 review P2: 原子写) ----
        from atomic_yaml import atomic_write_text
        cfg_before = CFG.read_bytes()
        nodes_before = NODES.read_bytes()
        atomic_write_text(CFG, yaml_safe_dump(main_cfg, allow_unicode=True, sort_keys=False))
        try:
            t = subprocess.run(["/opt/ip-pool/bin/mihomo", "-t", "-d", str(CFG_DIR), "-f", str(CFG)],
                               capture_output=True, text=True, timeout=180)
        except subprocess.TimeoutExpired:
            # 校验挂死: 新 CFG 已落盘但未验证, 必须回滚旧配置
            print("[PIGEONW_REFRESH_FAIL] mihomo -t timed out (180s) -> rolling back", file=sys.stderr)
            latest = _latest_backup_or_fail(str(BACKUP_DIR / f"{CFG.name}.*-pigeonw"))
            if latest is not None:
                subprocess.run(["cp", latest, str(CFG)], timeout=30)
            else:
                atomic_write_text(CFG, cfg_before.decode("utf-8"))
            raise
        if "successful" not in t.stdout + t.stderr:
            print("[PIGEONW_REFRESH_FAIL] mihomo -t failed: rc=%s out=%r err=%r" % (
                t.returncode, t.stdout[-300:], t.stderr[-300:]), file=sys.stderr)
            latest = _latest_backup_or_fail(str(BACKUP_DIR / f"{CFG.name}.*-pigeonw"))
            if latest is not None:
                subprocess.run(["cp", latest, str(CFG)], timeout=30)
            else:
                atomic_write_text(CFG, cfg_before.decode("utf-8"))
            return 1
        atomic_write_text(NODES, yaml_safe_dump(nodes_d, allow_unicode=True, sort_keys=False))

        # 2026-11-28 P0: systemctl/ss 硬编码在 tebi 容器必炸, 走 refresh_common。
        # pigeonw 桥核拓扑 (tebi 实证): 无独立 pigeonw-bridge 进程, 其 slots 由
        # huawei-bridge 主桥核承载 —— 容器侧只重启共用 api/gateway。
        from refresh_common import apply_dynamic_refresh, wait_for_listeners
        apply_dynamic_refresh()
        ports = [slot_key(idx)["port"] for idx in assign]
        listening = wait_for_listeners(ports, len(assign) - 2, timeout_s=30.0)
        if listening < len(assign) - 2:
            # 新状态已生效, 报 FAIL 会误导 (以为旧状态还在) —— 真回滚到部署前备份再重启。
            print("[PIGEONW_REFRESH_FAIL] listeners missing: %d/%d up -> rolling back" % (
                listening, len(assign)), file=sys.stderr)
            cfg_bak = _latest_backup_or_fail(str(BACKUP_DIR / f"{CFG.name}.*-pigeonw"))
            nodes_bak = _latest_backup_or_fail(str(BACKUP_DIR / "nodes.yaml.*-pigeonw"))
            if cfg_bak is not None:
                subprocess.run(["cp", cfg_bak, str(CFG)], check=False, timeout=30)
            else:
                atomic_write_text(CFG, cfg_before.decode("utf-8"))
            if nodes_bak is not None:
                subprocess.run(["cp", nodes_bak, str(NODES)], check=False, timeout=30)
            else:
                atomic_write_text(NODES, nodes_before.decode("utf-8"))
            apply_dynamic_refresh()
            listening2 = wait_for_listeners(ports, len(assign) - 2, timeout_s=30.0)
            print("[PIGEONW_REFRESH_ROLLBACK] restored pre-refresh state, listeners=%d/%d" % (
                listening2, len(assign)), file=sys.stderr)
            return 1

        # ---- 悬空绑定清理 (部署验证通过后执行: 旧桥核活着时先清理, 请求可能重绑到已退役节点) ----
        dangling = old_node_names - new_names
        if dangling:
            import sqlite3
            from datetime import datetime as _dt
            conn = sqlite3.connect(str(DB))
            cur = conn.cursor()
            ph = ",".join("?" * len(dangling))
            # 2026-11-15 review P1: epoch 推进 + change 行 (to_node=NULL),
            # 不删 binding_changes 历史 (保留窗由 prune_binding_changes 管)。
            orphaned = cur.execute(
                f"SELECT service, account_id, node_name FROM account_allocations "
                f"WHERE node_name IN ({ph})", tuple(dangling)).fetchall()
            cur.execute(f"DELETE FROM account_allocations WHERE node_name IN ({ph})", tuple(dangling))
            n_alloc = cur.rowcount
            now_str = _dt.now().isoformat()
            services = sorted({r[0] for r in orphaned})
            for svc in services:
                cur.execute("""
                    INSERT INTO binding_epoch_state (service, epoch, changed_at)
                    VALUES (?, 1, ?)
                    ON CONFLICT(service) DO UPDATE SET
                        epoch = binding_epoch_state.epoch + 1, changed_at = excluded.changed_at
                """, (svc, now_str))
                epoch = cur.execute(
                    "SELECT epoch FROM binding_epoch_state WHERE service = ?", (svc,)).fetchone()[0]
                for s, acct, node in orphaned:
                    if s != svc:
                        continue
                    cur.execute("""
                        INSERT INTO binding_changes (service, epoch, account_id, from_node, to_node, reason, created_at)
                        VALUES (?, ?, ?, ?, NULL, 'node_retired_dangling_cleanup', ?)
                    """, (svc, epoch, acct, node, now_str))
            conn.commit()
            conn.close()
            print(f"dangling bindings cleaned: {n_alloc} allocations over {len(dangling)} retired nodes "
                  f"(epoch advanced for {services or 'no services'})")

        print("deployed: %d slots (kept=%d changed=%d retired=%d), verified listening=%d, nodes=%d" % (
            len(assign), len(assign) - len(changed), len(changed), len(retired), listening, len(keep)))
        # 2026-12-06 SKIP 兜底: 成功落盘 → 连续 SKIP 计数清零 (成功即新一轮)
        clear_skip_state("pigeonw", SKIP_STATE_DIR)
        return 0
    except Exception as e:
        import traceback
        print("[PIGEONW_REFRESH_FAIL] unexpected:", e, file=sys.stderr)
        traceback.print_exc()
        return 1
    finally:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        if bridge_wlock is not None:
            release_bridge_writer_lock(bridge_wlock)  # 2026-11-23 S4: 全 span 互斥


if __name__ == "__main__":
    sys.exit(main())
