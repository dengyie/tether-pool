#!/usr/bin/env python3
"""import_standalone.py — standalone 桥核组导入器 (仅入 TetherPool, 绝不写 Clash Verge).

沉淀 2026-11-12 teleapi 批次的手工流程 (docs/NODE_ONBOARDING.md §六), 供后续
"vendor 分享只要求入池" 批次复用。与 node_pipeline.py 的 Verge 注入型 import
互不影响; manifest 组带 bridge_core.type=standalone-mihomo, check 自动分流。

用法 (两阶段):
  # 阶段 1: 解析订阅/文件 → 写 manifest + nodes.yaml + 桥核配置 (不动运行时)
  import_standalone.py import <订阅url|本地clash.yaml> --group NAME [--region us-west]
      [--filter-type http] [--filter-server brd.superproxy.io] [--port-base 11101]
      [--fault-domain mac-NAME] [--dry-run]

  # 阶段 2: start.sh restart 拉起桥核后, 探活回写 realized_map + import_audit
  import_standalone.py realize --group NAME [--workers 10]

realize 探活为三级阶梯 (node_pipeline.LIVENESS_LADDER, 2026-12-06 落实 §92):
cf_trace 解析 ip= → ip-api → ipify, 任一级探得合法 IPv4/IPv6 即判活,
全部失败 (含格式非法) 视为死端口。

桥核生命周期: start.sh (keeper 守护) 自动接管 config/<group>-bridge.yaml。
"""
import argparse
import collections
import os
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Optional, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent))
import node_pipeline as np  # noqa: E402  (复用 load_manifest/save_manifest/端口规划/探活)
sys.path.insert(0, str(REPO := Path(__file__).resolve().parent.parent))
from core.clash_importer import detect_region  # noqa: E402  (复用区域推导, 防假 region)
from core.yaml_util import yaml_safe_dump, yaml_safe_load  # noqa: E402

MERGED_STATIC_BRIDGE_REL = "config/static-standalone-bridge.yaml"
MERGED_STATIC_BRIDGE_HOME_REL = "config/static-standalone-bridge"
PINNED_IP_RE = re.compile(r"-ip-(\d+\.\d+\.\d+\.\d+)$")
CITY_RE = re.compile(r"「(.+?)」")
RELAY_LOCAL_YAML = REPO / "config/relay-nodes.local.yaml"


def load_relay_names() -> set:
    """本地凭据文件里登记的全部中继节点名 (2026-11-19 review P1: 接线时必须
    把所有中继定义排除出 leaf 集合 —— 否则旧中继定义被当作普通节点接线,
    形成链式双跳且 watchdog 读到多值判 AMBIGUOUS 静默失效)。"""
    if not RELAY_LOCAL_YAML.exists():
        return set()
    try:
        with open(RELAY_LOCAL_YAML, encoding="utf-8") as fh:
            data = yaml_safe_load(fh) or {}
    except Exception:
        return set()
    return {p.get("name") for p in data.get("relay_nodes", []) if p.get("name")}


def load_relay_definition(relay_name: str) -> Optional[dict]:
    """从 gitignored 本地凭据文件读取中转节点定义 (name 必须精确匹配)."""
    if not RELAY_LOCAL_YAML.exists():
        return None
    try:
        with open(RELAY_LOCAL_YAML, encoding="utf-8") as fh:
            data = yaml_safe_load(fh) or {}
    except Exception as e:  # noqa: BLE001 — 坏文件按缺失处理, 不打断 relay 流程
        log(f"[relay] ⚠️ {RELAY_LOCAL_YAML.name} 解析失败 ({e}), 按缺失处理")
        return None
    for p in data.get("relay_nodes", []):
        if p.get("name") == relay_name:
            return p
    return None


def log(msg):
    print(msg, flush=True)


def load_source(source: str) -> dict:
    if source.startswith("http://") or source.startswith("https://"):
        # 2026-11-19 review P3: bearer-token 型订阅 URL 即凭据, 日志只留 scheme://host
        _p = urllib.parse.urlsplit(source)
        log(f"[1/6] 拉取订阅: {_p.scheme}://{_p.netloc}/<redacted>")
        with urllib.request.urlopen(source, timeout=60) as r:
            data = yaml_safe_load(r.read())
    else:
        log(f"[1/6] 读取本地文件: {source}")
        with open(source, encoding="utf-8") as fh:
            data = yaml_safe_load(fh)
    return data or {}


def pick_proxies(proxies: list, filter_type: str, filter_server: str) -> list:
    picked = []
    for p in proxies:
        if not p.get("server") or not p.get("port"):
            continue
        if filter_type and str(p.get("type", "")).lower() != filter_type:
            continue
        if filter_server and filter_server not in str(p.get("server", "")):
            continue
        picked.append(p)
    return picked


IP_LITERAL_RE = re.compile(r"^\d{1,3}(\.\d{1,3}){3}$|^\[[0-9a-fA-F:]+\]$")


def harden_proxy(p: dict) -> dict:
    """对上游订阅的脏字段做最小必要纠正 (不改协议语义, 只补/删键)。

    1) IP 型 server + tls=true: 证书链不可能含 IP SAN, mihomo 默认校验必失败
       (x509: cannot validate certificate for <ip> because it doesn't contain any
       IP SANs)。这是 TLS 包裹的住宅代理常态, 补 skip-cert-verify 才可用。
    2) vendor 把空凭据写成字符串 "null": mihomo 会真的把 "null" 当用户名发出去,
       认证必然被拒。视为无凭据删键 (socks5/http 匿名或另需凭据)。
    3) tls 与 sni: IP 型无需 sni; 域型保留 vendor 自带 sni 不动。
    """
    q = dict(p)
    for k in ("username", "password"):
        if str(q.get(k, "")).strip().lower() in ("null", "none", ""):
            q.pop(k, None)
    if q.get("tls") and IP_LITERAL_RE.match(str(q.get("server", ""))):
        q.setdefault("skip-cert-verify", True)
    return q


def resolve_fault_domain(raw_fault_domain: Optional[str], group: str) -> str:
    """Resolve explicit fault domain or fall back to per-group tebi-<group>."""
    clean_fd = (raw_fault_domain or "").strip()
    return clean_fd or f"tebi-{group}"


def cmd_import(args):
    if not re.fullmatch(r"[a-z][a-z0-9_]*", args.group):
        log("[-] --group 必须匹配 ^[a-z][a-z0-9_]*$")
        return 1
    args.fault_domain = resolve_fault_domain(getattr(args, "fault_domain", None), args.group)
    manifest = np.load_manifest()
    if args.group in manifest["groups"] and not args.replace:
        log(f"[-] 组 {args.group} 已存在; 加 --replace 覆盖")
        return 1

    data = load_source(args.source)
    proxies = pick_proxies(data.get("proxies", []), args.filter_type, args.filter_server)
    log(f"[2/6] 过滤后节点: {len(proxies)} (type={args.filter_type or '任意'}, server~={args.filter_server or '任意'})")
    if not proxies:
        log("[-] 零节点命中过滤条件")
        return 2

    # 出口 IP / 城市尽力解析 (Bright Data username 内嵌 -ip-; 其他 vendor 留空交 realize 探测)
    parsed = []
    for p in proxies:
        m = PINNED_IP_RE.search(p.get("username") or "")
        city = CITY_RE.search(p.get("name") or "")
        parsed.append({**p, "_exit_ip": m.group(1) if m else "", "_city": city.group(1) if city else ""})
    pinned = sum(1 for p in parsed if p["_exit_ip"])
    log(f"      固定出口 IP 可解析: {pinned}/{len(parsed)}")

    prefix = args.prefix or f"{args.group.upper()}-"
    # region 确定性 (2026-11-19 newfree 事故根修): region 是调度/约束持久化的硬
    # 字段, 默认值绝不可假——显式传入直接用; 未传时按节点名/服务器逐条推导,
    # 全组同区才落该区, 混合区落 global (无 region 约束语义, 消费方不带 region
    # 过滤即可命中; 比 us-west 假标安全得多)。
    if args.region:
        region = args.region
    else:
        regions = {detect_region(p.get("name", ""), p.get("server", "")) for p in parsed}
        regions_seen = sorted(regions)
        region = regions_seen[0] if len(regions_seen) == 1 else "global"
        log(f"      region 自动推导: {regions_seen} → {region!r}")
    exclude_group = args.group if args.replace else ""
    if args.port_base:
        ports = list(range(args.port_base, args.port_base + len(parsed)))
        conflicts = np.validate_port_range(
            ports,
            manifest,
            config_dir=REPO / "config",
            exclude_group=exclude_group,
            check_live=True,
        )
        if conflicts:
            log(f"[-] 指定 --port-base={args.port_base} 与保留/已用端口冲突: {conflicts}")
            return 2
    else:
        import inspect
        sig = inspect.signature(np.next_free_ports)
        if "config_dir" in sig.parameters:
            ports = np.next_free_ports(
                manifest,
                len(parsed),
                config_dir=REPO / "config",
                exclude_group=exclude_group,
                check_live=True,
            )
        else:
            ports = np.next_free_ports(manifest, len(parsed))
    with open(np.NODES_YAML, encoding="utf-8") as fh:
        ny_now = yaml_safe_load(fh) or {}
    seq_start = np.next_free_seq(ny_now, manifest)
    width = max(2, len(str(len(parsed))))

    group = {
        "source": args.source,
        "protocol": str(parsed[0].get("type", "http")).lower(),
        "clash_node_prefix": prefix,
        "tether_name_template": f"clash-{{seq:03d}}-{args.group}-{{idx:0{width}d}}",
        "tether_seq_start": seq_start,
        "region": region,
        "tier": args.tier,
        "egress_type": "clash_proxy",
        "tags": ["clash", "bridge", str(parsed[0].get("type", "http")).lower(), args.group] + args.tags.split(","),
        "relay_mode": "direct_only",
        "bridge_core": {
            "type": "standalone-mihomo" if getattr(args, "separate_bridge", False) else "static-standalone-mihomo",
            "binary": "bin/mihomo",
            "config": f"config/{args.group}-bridge.yaml" if getattr(args, "separate_bridge", False) else MERGED_STATIC_BRIDGE_REL,
            "home": f"config/{args.group}-bridge" if getattr(args, "separate_bridge", False) else MERGED_STATIC_BRIDGE_HOME_REL,
            "log": f"logs/{args.group}-bridge.log" if getattr(args, "separate_bridge", False) else "logs/static-standalone-bridge.log",
            "pid": f"data/{args.group}-bridge.pid" if getattr(args, "separate_bridge", False) else "data/static-standalone-bridge.pid",
            "fault_domain": args.fault_domain,
            "managed_by": "start.sh (bridge-core keeper)" if getattr(args, "separate_bridge", False) else "supervisor (ip-pool-static-standalone-bridge)",
            "note": "仅入 TetherPool, 不写 Clash Verge/tebi/pxed (import_standalone.py)",
        },
        "bridge_ports": {"declared": f"{ports[0]}-{ports[-1]}", "realized": ""},
        "listener_prefix": f"{args.group}-bridge-",
        "gateway_route": f"region={region}&type=clash_proxy",
        "nodes": [
            {**{k: v for k, v in p.items() if not k.startswith("_")},
             "idx": i + 1,
             "name": f"{prefix}{i + 1:0{width}d}",
             "exit_ip": p["_exit_ip"], "city": p["_city"], "vendor_name": p.get("name", "")}
            for i, p in enumerate(parsed)
        ],
    }

    bridge_cfg = {
        "mode": "global", "log-level": "warning", "ipv6": False, "allow-lan": False,
        "external-controller": "", "unified-delay": False, "tcp-concurrent": False,
        "keep-alive-interval": 30, "disable-keep-alive": False,
        # 域名型 server 的桥核必须自解析真实 IP: Mac 上 Clash Verge TUN 劫持全部
        # UDP53 (Fake-IP 198.18.0.x), 桥核用系统解析器会把代理服务器域名解析成
        # 假地址再经 TUN 中继 (xulie 2026-11-27 教训: REALITY 握手过但数据流被掐)。
        # 纯 IP 型 server 无影响; DoH (TCP443) 绕开 UDP53 劫持拿真解。
        "dns": {
            "enable": True, "ipv6": False, "enhanced-mode": "redir-host",
            "default-nameserver": ["223.5.5.5", "119.29.29.29"],
            "nameserver": ["https://223.5.5.5/dns-query", "https://doh.pub/dns-query"],
            "proxy-server-nameserver": ["https://223.5.5.5/dns-query", "https://doh.pub/dns-query"],
        },
        # 原始定义透传（vless reality / hysteria2 / tuic 等协议字段不能按 http vendor
        # 假设重构——uuid/reality-opts/sni 丢了配置即无效；只重命名不改语义）。
        # 剥离导入期临时键 (_exit_ip/_city)；name 冲突免疫：mihomo duplicate name
        # 直接拒载（§八教训 3）。
        "proxies": [
            harden_proxy({k: v for k, v in p.items() if not k.startswith("_")})
            | {"name": n["name"]}
            for p, n in zip(parsed, group["nodes"])
        ],
        "listeners": [
            {"name": f"{args.group}-bridge-{i + 1:03d}", "type": "socks",
             "port": ports[i], "listen": "127.0.0.1", "proxy": n["name"], "udp": False}
            for i, n in enumerate(group["nodes"])
        ],
    }

    if args.dry_run:
        log(f"[dry-run] 将新增组 {args.group}: {len(parsed)} 节点, seq_start={seq_start}, "
            f"桥接段 {ports[0]}-{ports[-1]}, 故障域 {args.fault_domain}")
        return 0

    target_rel = f"config/{args.group}-bridge.yaml" if getattr(args, "separate_bridge", False) else MERGED_STATIC_BRIDGE_REL
    log(f"[3/6] 准备写桥核配置 {target_rel} (取 BRIDGE_WRITER_LOCK 后校验)")
    # 桥写锁 (2026-11-28 review P1): 本脚本对 nodes.yaml / manifest 做 read-modify-write,
    # 与 sub/skyward/teleapi 刷新脚本、api 驱逐路径同抢一份配置 —— 不持
    # BRIDGE_WRITER_LOCK 会被整份覆盖回旧状态 (丢更新竞态, 与 2026-11-23 S4 同型)。
    from atomic_yaml import acquire_bridge_writer_lock, release_bridge_writer_lock
    bridge_wlock = acquire_bridge_writer_lock(timeout_s=300)
    if bridge_wlock is None:
        log("[-] bridge-writer lock busy >300s, 跳过本轮 (与刷新脚本冲突, 稍后重试)")
        return 3
    try:
        return _cmd_import_locked(args, manifest, parsed, region, ports, seq_start,
                                  width, group, bridge_cfg)
    finally:
        release_bridge_writer_lock(bridge_wlock)


def _cmd_import_locked(args, manifest, parsed, region, ports, seq_start, width, group, bridge_cfg):
    separate = getattr(args, "separate_bridge", False)
    if separate:
        bridge_path = REPO / f"config/{args.group}-bridge.yaml"
        home = REPO / f"config/{args.group}-bridge"
        merged_cfg = bridge_cfg
    else:
        bridge_path = REPO / MERGED_STATIC_BRIDGE_REL
        home = REPO / MERGED_STATIC_BRIDGE_HOME_REL
        if bridge_path.exists():
            with open(bridge_path, encoding="utf-8") as fh:
                merged_cfg = yaml_safe_load(fh) or {}
        else:
            merged_cfg = {k: v for k, v in bridge_cfg.items() if k not in ("proxies", "listeners")}
        p_prefix = group["clash_node_prefix"]
        l_prefix = group["listener_prefix"]
        old_proxies = [
            p for p in (merged_cfg.get("proxies") or [])
            if not str(p.get("name", "")).startswith(p_prefix)
        ]
        old_listeners = [
            l for l in (merged_cfg.get("listeners") or [])
            if not str(l.get("name", "")).startswith(l_prefix)
        ]
        merged_cfg["proxies"] = old_proxies + list(bridge_cfg["proxies"])
        merged_cfg["listeners"] = old_listeners + list(bridge_cfg["listeners"])

    log(f"[3/6] 写桥核配置 {bridge_path.relative_to(REPO)} (t-then-write + mihomo -t 校验)")
    home.mkdir(exist_ok=True)
    tmp_path = bridge_path.with_suffix(".yaml.new")
    np.atomic_write_text(tmp_path, yaml_safe_dump(merged_cfg, allow_unicode=True, sort_keys=False))
    r = subprocess.run([str(REPO / "bin/mihomo"), "-d", str(home), "-t", "-f", str(tmp_path)],
                       capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        log(r.stderr[-400:])
        tmp_path.unlink(missing_ok=True)  # 校验失败绝不覆写线上配置
        log("[-] 桥核配置校验失败, 已保留原配置并清理临时文件, manifest/nodes 未写入")
        return 2
    os.replace(tmp_path, bridge_path)

    old_group = manifest.get("groups", {}).get(args.group) if getattr(args, "replace", False) else None
    old_tether_names = set()
    if old_group and isinstance(old_group, dict):
        old_tpl = old_group.get("tether_name_template")
        old_seq = old_group.get("tether_seq_start")
        for idx_i, old_n in enumerate(old_group.get("nodes") or []):
            if old_tpl and old_seq is not None:
                try:
                    old_tether_names.add(old_tpl.format(seq=old_seq + idx_i, idx=old_n.get("idx", idx_i + 1)))
                except Exception:
                    pass

    log("[4/6] 写 manifest (bridge_core 组)")
    manifest["groups"][args.group] = group
    manifest["updated"] = time.strftime("%Y-%m-%d")
    np.save_manifest(manifest)

    log("[5/6] 写 nodes.yaml (含 fault_domain / direct_only)")
    with open(np.NODES_YAML, encoding="utf-8") as fh:
        ny = yaml_safe_load(fh) or {}
    if old_tether_names:
        ny["nodes"] = [item for item in (ny.get("nodes") or []) if item.get("name") not in old_tether_names]
    have = {n.get("name") for n in ny.get("nodes", [])}
    added = 0
    for i, n in enumerate(group["nodes"]):
        tname = group["tether_name_template"].format(seq=seq_start + i, idx=i + 1)
        if tname in have:
            continue
        ny["nodes"].append({
            "name": tname, "host": "127.0.0.1", "port": ports[i],
            "protocol": "socks5h", "region": region, "egress_type": "clash_proxy",
            "tags": group["tags"] + ["bridge-core"], "weight": 100, "tier": args.tier,
            "relay_mode": "direct_only", "fault_domain": args.fault_domain,
        })
        added += 1
    np.atomic_write_text(np.NODES_YAML, yaml_safe_dump(ny, allow_unicode=True, sort_keys=False, width=200))

    log(f"[6/6] 完成: manifest 组 '{args.group}' ({len(parsed)} 节点) + nodes.yaml (+{added})")
    if getattr(args, "separate_bridge", False):
        log(f"      下一步: ① start.sh restart (keeper 拉起桥核并自动 force probe)")
    else:
        log(f"      下一步: ① IPPOOL_RESTART_REASON=\"add-{args.group}\" ippool-restart restart ip-pool-static-standalone-bridge")
        log(f"               ② POST /v1/config/reload (或 load_initial_nodes())")
    log(f"               ③ import_standalone.py realize --group {args.group}")
    return 0


def cmd_realize(args):
    manifest = np.load_manifest()
    group = manifest["groups"][args.group]
    count = len(group["nodes"])
    ports = np.realized_ports(group)
    log(f"[realize] 探活 {args.group}: {ports[0]}–{ports[-1]} ({count} 端口, workers={args.workers})")

    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        exits = list(ex.map(np.probe_bridge_exit, ports))

    alive = [e for e in exits if e]
    ip_to_idx, ambiguous = {}, set()
    for n in group["nodes"]:
        eip = n.get("exit_ip", "")
        if not eip:
            continue  # 导入期未知出口的组 (exit_ip 空) 不参与反查
        if eip in ip_to_idx:
            ambiguous.add(eip)
        ip_to_idx[eip] = n["idx"]

    dead_set = {p for p, e in zip(ports, exits) if not e}
    mapping, unknown = {}, []
    if not ip_to_idx:
        # 组无任何固定出口信息 (exit_ip 全空, 如单 VPS 多协议分享): exit_ip
        # 反查先天无区分度, 活端口按声明端口序恒等映射——探活已证明端口活。
        mapping = {group["nodes"][i]["idx"]: p for i, p in enumerate(ports) if p not in dead_set}
    for port, eip in zip(ports, exits):
        if not eip or not ip_to_idx:
            continue
        if eip not in ip_to_idx:
            unknown.append((port, eip))
            continue
        if eip in ambiguous:
            # 同出口多节点: 按声明端口序回退, 映射取 declared 即恒等语义。
            idx = group["nodes"][ports.index(port)]["idx"]
            mapping[idx] = port
            continue
        mapping[ip_to_idx[eip]] = port

    dead = [p for p, e in zip(ports, exits) if not e]
    log(f"[realize] alive={len(alive)}/{count} dead={len(dead)} mapped={len(mapping)} unknown_exit={len(unknown)}")
    if dead:
        log(f"[realize] dead ports: {dead} (vendor 407/超时 → 断路器自愈; 凭据轮换后重跑 realize)")

    from atomic_yaml import acquire_bridge_writer_lock, release_bridge_writer_lock
    bridge_wlock = acquire_bridge_writer_lock(timeout_s=300)
    if bridge_wlock is None:
        log("[-] bridge-writer lock busy >300s, skip realize write")
        return 3
    try:
        manifest = np.load_manifest()
        group = manifest["groups"][args.group]
        identity = all(mapping.get(n["idx"]) == ports[i] for i, n in enumerate(group["nodes"]) if n["idx"] in mapping)
        if len(mapping) == count and identity:
            group["bridge_ports"]["realized"] = group["bridge_ports"]["declared"]
            log("[realize] ✓ 恒等映射成立, realized_map 不需要回写")
        else:
            group["bridge_ports"]["realized_map"] = {str(i): mapping[i] for i in sorted(mapping)}
            with open(np.NODES_YAML, encoding="utf-8") as fh:
                ny = yaml_safe_load(fh) or {}
            by_name = {n.get("name"): n for n in ny.get("nodes", [])}
            for i, n in enumerate(group["nodes"]):
                tname = group["tether_name_template"].format(seq=group["tether_seq_start"] + i, idx=n["idx"])
                if n["idx"] in mapping and tname in by_name:
                    by_name[tname]["port"] = mapping[n["idx"]]
            np.atomic_write_text(np.NODES_YAML, yaml_safe_dump(ny, allow_unicode=True, sort_keys=False, width=200))
            log(f"[realize] ⚠️ 非恒等映射, realized_map 已回写 {len(mapping)} 条")
        group["import_audit"] = {
            "realized_at": time.strftime("%Y-%m-%d %H:%M"),
            "alive": len(alive), "dead_ports": dead, "unknown_exits": [list(u) for u in unknown[:10]],
        }
        np.save_manifest(manifest)
    finally:
        release_bridge_writer_lock(bridge_wlock)
    log("[realize] import_audit 已写入 manifest")
    return 0 if len(mapping) + len(dead) == count else 2


def cmd_relay(args):
    """在桥核配置内给全部 proxies 接线/摘除 dialer-proxy 中转 (教训 #6 杠杆).

    --relay-node 需已存在于桥核配置; 不存在时从本地凭据文件
    config/relay-nodes.local.yaml (gitignored, 格式见 docs/NODE_ONBOARDING.md §六)
    读取同名节点定义注入。
    ⚠️ 本命令只改配置文件, **不会**重启桥核 —— 改完需手动 restart 对应单元才会加载新配置。
    """
    from atomic_yaml import acquire_bridge_writer_lock, release_bridge_writer_lock
    bridge_wlock = acquire_bridge_writer_lock(timeout_s=300)
    if bridge_wlock is None:
        log("[-] bridge-writer lock busy >300s, skip relay write")
        return 3
    try:
        legacy_path = REPO / f"config/{args.group}-bridge.yaml"
        shared_mode = not legacy_path.exists()
        cfg_path = REPO / MERGED_STATIC_BRIDGE_REL if shared_mode else legacy_path
        home = REPO / MERGED_STATIC_BRIDGE_HOME_REL if shared_mode else REPO / f"config/{args.group}-bridge"
        with open(cfg_path, encoding="utf-8") as fh:
            cfg = yaml_safe_load(fh) or {}
        proxy_prefix = None
        if shared_mode:
            try:
                grp_meta = (np.load_manifest().get("groups") or {}).get(args.group) or {}
                proxy_prefix = grp_meta.get("clash_node_prefix") or f"{args.group.upper()}-"
            except Exception:
                proxy_prefix = f"{args.group.upper()}-"

        def _in_scope(proxy_name: str) -> bool:
            return True if proxy_prefix is None else str(proxy_name).startswith(proxy_prefix)

        def _validate_and_commit() -> int:
            home.mkdir(exist_ok=True)
            tmp_path = cfg_path.with_suffix(".yaml.new")
            np.atomic_write_text(tmp_path, yaml_safe_dump(cfg, allow_unicode=True, sort_keys=False))
            r = subprocess.run(
                [str(REPO / "bin/mihomo"), "-d", str(home), "-t", "-f", str(tmp_path)],
                capture_output=True, text=True, timeout=120,
            )
            if r.returncode != 0:
                log((r.stderr or "")[-400:])
                tmp_path.unlink(missing_ok=True)
                log("[-] [relay] 桥核配置校验失败, 已保留原配置并清理临时文件")
                return 2
            os.replace(tmp_path, cfg_path)
            return 0

        relay_name = args.relay_node
        if args.mode == "off":
            for p in cfg.get("proxies", []):
                if _in_scope(p.get("name", "")):
                    p.pop("dialer-proxy", None)
            rc = _validate_and_commit()
            if rc == 0:
                log(f"[relay] dialer-proxy 已摘除 ({cfg_path}, group={args.group})")
            return rc

        names = {p.get("name") for p in cfg.get("proxies", [])}
        if relay_name not in names:
            relay = load_relay_definition(relay_name)
            if relay is None:
                log(f"[-] 中转节点 {relay_name} 不在桥核配置, 且 config/relay-nodes.local.yaml "
                    f"无同名定义 — 请按 NODE_ONBOARDING.md §六 手工补该文件后重试")
                return 2
            cfg.setdefault("proxies", []).insert(0, relay)
            log(f"[relay] 从 relay-nodes.local.yaml 注入中转节点 {relay_name}")
        wired = 0
        cleaned = 0
        known_relays = load_relay_names() | {relay_name}
        for p in cfg.get("proxies", []):
            pname = p.get("name", "")
            if pname in known_relays:
                # 2026-11-19 review P1: 中继定义 (含被提拔者与历史中继) 一律不接线,
                # 并清掉历史 dialer —— 残留会形成链式双跳 (Oregon→Tokyo), 且
                # watchdog 的 current_relay() 读到多值判 AMBIGUOUS 静默失效。
                if p.pop("dialer-proxy", None) is not None:
                    cleaned += 1
            elif _in_scope(pname):
                p["dialer-proxy"] = relay_name
                wired += 1
        rc = _validate_and_commit()
        if rc == 0:
            extra = f", 中继定义残留 dialer 已清理 {cleaned}" if cleaned else ""
            log(f"[relay] dialer-proxy 已接线 {wired} 节点 → {relay_name} ({cfg_path}){extra}")
        return rc
    finally:
        release_bridge_writer_lock(bridge_wlock)


def main(argv: Optional[Sequence[str]] = None):
    ap = argparse.ArgumentParser(description="standalone 桥核组导入器 (仅入 TetherPool)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_imp = sub.add_parser("import", help="解析订阅并写入 manifest/nodes.yaml/桥核配置")
    p_imp.add_argument("source", help="订阅 url 或本地 clash yaml")
    p_imp.add_argument("--group", required=True)
    p_imp.add_argument("--region", default="",
                       help="不传=按节点名/服务器自动推导 (detect_region), 组内多区域落 global;"
                            " 显式传值仅当整组真实同区 (region 是调度硬约束, 假值=假承诺事故源)")
    p_imp.add_argument("--tier", default="standard", choices=["standard", "premium"])
    p_imp.add_argument("--prefix", default=None)
    p_imp.add_argument("--filter-type", default="http", help="按 type 过滤 (空串=不过滤)")
    p_imp.add_argument("--filter-server", default="", help="按 server 子串过滤")
    p_imp.add_argument("--tags", default="residential", help="逗号分隔追加标签 (机房 IP 用 datacenter)")
    p_imp.add_argument("--port-base", type=int, default=None, help="桥接起始端口 (默认取 manifest 之上空闲段)")
    p_imp.add_argument("--fault-domain", default=None, help="显式故障域 (默认 tebi-<group>)")
    p_imp.add_argument("--replace", action="store_true")
    p_imp.add_argument("--dry-run", action="store_true")
    p_imp.add_argument("--separate-bridge", action="store_true",
                       help="兼容旧模式: 写独立 config/<group>-bridge.yaml (默认合并进 static-standalone-bridge.yaml)")

    p_rl = sub.add_parser("realize", help="探活桥接端口并回写 realized_map/import_audit")
    p_rl.add_argument("--group", required=True)
    p_rl.add_argument("--workers", type=int, default=10)

    p_relay = sub.add_parser("relay", help="桥核中转杠杆: 直拨劣化时接线 dialer-proxy (教训 #6)")
    p_relay.add_argument("--group", required=True)
    p_relay.add_argument("--mode", default="on", choices=["on", "off"])
    p_relay.add_argument("--relay-node", default="[自建] 🇯🇵VLESS-AWS-Tokyo-Reality")

    args = ap.parse_args(argv)
    if args.cmd == "import":
        args.fault_domain = resolve_fault_domain(args.fault_domain, args.group)
        sys.exit(cmd_import(args))
    if args.cmd == "relay":
        sys.exit(cmd_relay(args))
    sys.exit(cmd_realize(args))


if __name__ == "__main__":
    main()
