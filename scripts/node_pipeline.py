#!/usr/bin/env python3
"""
scripts/node_pipeline.py - TetherPool × 3x-ui(Clash Verge) 节点接入流水线

单一入口，保证新增节点同时正确落入两个项目，并持续校验五方一致：

    manifest(config/node_groups.yaml, gitignore, 仅本地)  ← 唯一事实源
      ↔ Script.js 托管块(节点注入/中转组/url-test 组)
      ↔ nodes.yaml(TetherPool 注册)
      ↔ mihomo 活体(节点/dialer-proxy/组/listener)
      ↔ TetherPool 运行时(/v1/nodes)

子命令:
    import <url|file> --group X --region R   新增节点全流程(含 --dry-run)
    check                                    五方一致性审计(健康度仅 WARN)
    verify --group X [--load N]              数据面实测(出口IP/目标矩阵/网关/压测)
    heal   --group X [--yes] [--restart-verge] [--force-js]  漂移修复(含凭据轮换)

实证教训(2026-11-10 深测, 详见 docs/NODE_ONBOARDING.md):
  - Verge 以 root 侧冻结底座为 listener 事实现, Merge listener 按目标代理去重合并
  - 网关无热重载, nodes.yaml 变更后必须 start.sh restart
  - 环回桥必须 relay_mode=direct_only, 否则中继级联语义错乱
  - 凭据经 curl -U 传递, 勿把含 ?& 的凭据塞进 curl 代理 URL; urllib 不支持 https CONNECT
  - vendor 凭据仅存 gitignore 后的 manifest, 严禁入库 (模板: node_groups.example.yaml)
"""
from __future__ import annotations

import argparse
import base64
import concurrent.futures
import ipaddress
import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

import yaml

PROJECT = Path(__file__).resolve().parent.parent
if str(PROJECT) not in sys.path:
    sys.path.insert(0, str(PROJECT))

from core.yaml_util import yaml_safe_dump, yaml_safe_load  # noqa: E402
MANIFEST_PATH = PROJECT / "config" / "node_groups.yaml"
NODES_YAML = PROJECT / "config" / "nodes.yaml"
START_SH = PROJECT / "start.sh"
# 控制面目标 (2026-11-18): 默认 Mac 本地实例; mesh 宿主机验收用
# IP_POOL_CONTROL_URL 指生产 (如 http://10.144.144.9:9100) 校验 L5 注册一致性。
CONTROL = os.environ.get("IP_POOL_CONTROL_URL", "http://127.0.0.1:9100")
GATEWAY = "http://127.0.0.1:9101"
# 网关密码从环境读取 (F2, 二轮 review): 线上启用 GATEWAY_PASSWORD 后, verify
# 阶段硬编码 "x" 会全量 407, 网关路由检查形同虚设。GATEWAY_PASSWORD 未设时
# 回退 "x" (密码门未开时该值被网关忽略, 不影响本地 dev)。
GATEWAY_PASSWORD = os.environ.get("GATEWAY_PASSWORD") or "x"
VERGE_DIR = Path.home() / "Library/Application Support/io.github.clash-verge-rev.clash-verge-rev"
SCRIPT_JS = VERGE_DIR / "profiles" / "Script.js"
MERGE_YAML = VERGE_DIR / "profiles" / "Merge.yaml"
MIHOMO_SOCK = "/var/run/clash-verge-service/users/501/verge-mihomo.sock"
BLOCK_BEGIN = "// >>> NODE-PIPELINE:{group}:v1"
BLOCK_END = "// <<< NODE-PIPELINE:{group}:v1"
MAIN_BEGIN = "// >>> NODE-PIPELINE:main-call:v1"
MAIN_END = "// <<< NODE-PIPELINE:main-call:v1"
# 2026-12-06 事故根修: easytier socks5(11080) / mesh-chain(11081) / port_forward
# (11082-11089) 与控制面端口必须从桥核自动/手工分配段永久隔离, 防止 freebatch 等
# 桥段跨过 11080-11082 造成抢占或 os error 98 导致 easytier 启动崩溃。
RESERVED_INFRA_PORTS: frozenset[int] = (
    frozenset(range(11080, 11090))
    | frozenset({9100, 9101, 10801, 10880, 10882, 12222, 15888, 18610})
)
EASYTIER_CONFIG_PATH = Path("/personal/easytier/config.toml")
PROBE_URL = "https://api.ipify.org"
# ---- 三级判活阶梯 (§92 文档承诺落实, 2026-12-06) ----
# 任一级探得合法出口 IP 即判「活」; 上一级失败 (网络不通 / 返回格式非法) 才降级:
#   (a) cf_trace — https://cloudflare.com/cdn-cgi/trace, 解析 ip= 行
#   (b) ip_api   — http://ip-api.com/line/?fields=query (纯文本 IP 行)
#   (c) ipify    — https://api64.ipify.org (v4/v6 双栈纯文本)
# 返回 IP 一律经 ipaddress 模块格式校验 (IPv4/IPv6), 非法视为该级失败。
# 超时: 每级 LIVENESS_TIMEOUT, 与既有 probe_* 默认值 (18s) 对齐。
LIVENESS_TIMEOUT = 18
LIVENESS_LADDER = (
    ("cf_trace", "https://cloudflare.com/cdn-cgi/trace"),
    ("ip_api", "http://ip-api.com/line/?fields=query"),
    ("ipify", "https://api64.ipify.org"),
)
# 注入 mihomo 的白名单字段(其余 manifest 内部字段如 idx/exit_ip 不得外泄到运行时配置)
PROXY_FIELDS = ("name", "type", "server", "port", "username", "password", "udp")
TARGETS = [
    ("gstatic", "https://www.gstatic.com/generate_204", {"204"}),
    ("google", "https://www.google.com/generate_204", {"204"}),
    ("x.com", "https://x.com/robots.txt", {"200"}),
    ("claude", "https://claude.ai/robots.txt", {"200", "403", "405"}),
]


# ---------------------------------------------------------------- utilities

def log(msg: str):
    print(msg, flush=True)


def load_manifest() -> dict:
    if not MANIFEST_PATH.exists():
        raise SystemExit(
            f"[-] manifest 不存在: {MANIFEST_PATH}\n"
            f"    从模板初始化: cp config/node_groups.example.yaml config/node_groups.yaml 后填入真实凭据")
    with open(MANIFEST_PATH, encoding="utf-8") as f:
        return yaml_safe_load(f)


def atomic_write_text(path: Path, content: str):
    """同目录 tmp + os.replace, 避免并发读者(Verge)读到半文件.

    2026-11-23 review P3: ①固定名 .tmp 并发实例互踩 -> mkstemp 唯一名;
    ②replace 前 fsync —— 断电后 replace 已生效而页缓存未刷时可留空/短文件
    (与 atomic_yaml.atomic_write_text 同一契约)。"""
    import tempfile as _tf
    fd, tmp_name = _tf.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def save_manifest(m: dict):
    atomic_write_text(MANIFEST_PATH, yaml_safe_dump(m, allow_unicode=True, sort_keys=False, width=200))


def read_script() -> str:
    """Script.js 内容 (缺失返回空串 — Verge 重装/首次初始化时 heal 需能从零重建)."""
    return SCRIPT_JS.read_text(encoding="utf-8") if SCRIPT_JS.exists() else ""


def pmap(func, items, workers=10):
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
        return list(ex.map(func, items))


def mihomo_get(path: str, timeout: float = 12):
    """mihomo unix socket GET. 独立短连接, 重试覆盖核心重启窗口(~10s)."""
    import http.client
    import socket as _socket

    class _UnixConn(http.client.HTTPConnection):
        def connect(self):
            self.sock = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
            self.sock.connect(MIHOMO_SOCK)

    last = None
    for _ in range(5):
        try:
            conn = _UnixConn("localhost", timeout=timeout)
            conn.request("GET", path)
            resp = conn.getresponse()
            body = resp.read().decode()
            conn.close()
            return resp.status, (json.loads(body) if body.strip() else {})
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(2)
    raise RuntimeError(f"mihomo API {path} failed: {last}")


def fetch_subscription(source: str) -> dict:
    """拉取订阅 yaml (url 或本地文件)."""
    if source.startswith("http"):
        req = urllib.request.Request(source, headers={"User-Agent": "clash-verge/1.7"})
        with urllib.request.urlopen(req, timeout=30) as r:
            data = r.read()
        return yaml_safe_load(data)
    with open(source, encoding="utf-8") as f:
        return yaml_safe_load(f)


def curl_proxy_exit(proxy_args: list[str], timeout: int = 18, url: str = PROBE_URL) -> str:
    """经指定代理参数 curl 指定 URL (返回 stdout 文本, 空串=失败)."""
    try:
        r = subprocess.run(["curl", "-s", url, "--max-time", str(timeout)] + proxy_args,
                           capture_output=True, text=True, timeout=timeout + 5)
        return r.stdout if r.returncode == 0 else ""
    except Exception:  # noqa: BLE001
        return ""


def valid_exit_ip(text: str) -> str:
    """出口 IP 格式校验: 合法 IPv4/IPv6 原样返回 (strip 后), 否则空串."""
    t = (text or "").strip()
    if not t:
        return ""
    try:
        ipaddress.ip_address(t)
    except ValueError:
        return ""
    return t


def _ladder_fetch(url: str, proxy_args: list[str], timeout: int) -> str:
    """单级阶梯的网络调用 (curl 经代理; 失败返回空串).

    独立薄封装: 测试 monkeypatch 此函数即可注入三级 fake, 不必 mock subprocess。
    curl 隔离惯例与既有 probe_* 一致 (--socks5-hostname / -x 由 proxy_args 传入)。
    """
    return curl_proxy_exit(proxy_args, timeout, url)


def probe_exit_ip_ladder(proxy_args: list[str], timeout: int = LIVENESS_TIMEOUT) -> str:
    """三级判活阶梯 (LIVENESS_LADDER): 返回首个合法出口 IP, 全部失败返回空串。

    调用方契约与旧单级探活一致: 空串=死, 非空=活 (且必为合法 IPv4/IPv6)。
    每级独立超时; 上一级探得 IP 但格式非法同样视为失败并降级。
    """
    for kind, url in LIVENESS_LADDER:
        text = _ladder_fetch(url, proxy_args, timeout)
        if not text:
            continue
        if kind == "cf_trace":
            m = re.search(r"^ip=(\S+)\s*$", text, re.M)
            ip = valid_exit_ip(m.group(1)) if m else ""
        else:  # "line": 纯文本 IP (ip-api /line/ 与 ipify)
            lines = [l for l in text.strip().splitlines() if l.strip()]
            ip = valid_exit_ip(lines[0]) if lines else ""
        if ip:
            return ip
    return ""


def probe_vendor_exit(node: dict, timeout: int = 18) -> str:
    """直连 vendor HTTP 代理测出口 IP — curl -x + 凭据经 Proxy-Authorization 头.

    凭据不进 URL 也不进 argv (`-U user:pass` 会出现在 `ps` 输出, 2026-11-28
    review P2 收敛); 无认证代理 (IP 白名单型) 自动省略认证头。
    判活经三级阶梯 (cf_trace → ip_api → ipify), 见 probe_exit_ip_ladder。
    """
    proxy_args = ["-x", f"{node['server']}:{node['port']}"]
    if node.get("username") or node.get("password"):
        cred = f"{node.get('username', '')}:{node.get('password', '')}"
        tok = base64.b64encode(cred.encode()).decode()
        proxy_args += ["-H", f"Proxy-Authorization: Basic {tok}"]
    return probe_exit_ip_ladder(proxy_args, timeout)


def probe_bridge_exit(port: int, timeout: int = 18) -> str:
    """经本地 mihomo socks 桥测出口 IP (三级判活阶梯, 空串=死)."""
    return probe_exit_ip_ladder(["--socks5-hostname", f"127.0.0.1:{port}"], timeout)


def curl_code(url: str, proxy_args: list[str], timeout: int = 18) -> str:
    try:
        r = subprocess.run(["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}"]
                           + proxy_args + [url, "--max-time", str(timeout)],
                           capture_output=True, text=True, timeout=timeout + 5)
        return r.stdout.strip() if r.returncode == 0 else f"F{r.returncode}"
    except Exception:  # noqa: BLE001
        return "T"


def listening_ports(low: int = 11000, high: int = 11999) -> set[int]:
    out = subprocess.run(["netstat", "-an", "-p", "tcp"], capture_output=True, text=True).stdout
    pat = re.compile(r"127\.0\.0\.1\.(\d+)\s+.*?\s+LISTEN")
    return {int(m.group(1)) for m in pat.finditer(out) if low <= int(m.group(1)) <= high}


def pool_nodes() -> dict:
    with urllib.request.urlopen(f"{CONTROL}/v1/nodes", timeout=15) as r:
        d = json.load(r)
    items = d if isinstance(d, list) else d.get("nodes", [])
    return {n["name"]: n for n in items}


def tether_names(group: dict) -> list[str]:
    """tether 注册名. seq 起始与补零均由 manifest 声明 (tether_seq_start/tether_name_template)."""
    tpl = group["tether_name_template"]
    start = group.get("tether_seq_start")
    if start is None:
        raise SystemExit(f"[-] manifest 组缺少 tether_seq_start (模板: {tpl})")
    return [tpl.format(seq=start + i, idx=n["idx"]) for i, n in enumerate(group["nodes"])]


def declared_ports(group: dict) -> list[int]:
    lo, hi = group["bridge_ports"]["declared"].split("-")
    return list(range(int(lo), int(hi) + 1))


def realized_ports(group: dict) -> list[int]:
    """桥接端口列表: 优先 per-node realized_map, 其次 realized 区间(按节点顺序);
    首次 realize (两者皆空) 回退 declared 区间. realized_map 缺项 (死口未映射)
    以 declared 序占位 — KeyError 会让 check 对部分死组直接崩溃."""
    bp = group.get("bridge_ports") or {}
    rmap = bp.get("realized_map") or {}
    if rmap:
        declared = declared_ports(group)
        return [int(rmap[str(n["idx"])]) if str(n["idx"]) in rmap
                else declared[n["idx"] - 1] for n in group["nodes"]]
    realized = bp.get("realized") or ""
    if not realized:
        return declared_ports(group)
    lo, hi = realized.split("-")
    return list(range(int(lo), int(hi) + 1))


def backup(path: Path, tag: str = "pipeline"):
    """复制备份(非移动), 原文件保持原位."""
    import shutil
    if path.exists():
        bak = path.with_name(f"{path.name}.bak-{tag}-{time.strftime('%Y%m%d-%H%M%S')}")
        shutil.copy2(path, bak)
        log(f"  [backup] {path.name} -> {bak.name}")
        return bak
    return None


def js_check_or_rollback(path: Path, bak: Path | None):
    """node --check 失败则从备份回滚并抛错 (防止坏 JS 部署到 Verge).

    宿主没有 node 时 (如只跑 TetherPool 控制面的 Linux VPS, Verge/Script.js
    是 Mac 侧的资源) 语法校验无从谈起, 跳过即可 — 不能让一次无害的部署
    在文件已落盘后因为缺解释器而崩溃 (2026-11-12 huawei-vps 部署实测)。
    """
    import shutil
    if shutil.which("node") is None:
        log("  [js-check] ⚠️ 宿主无 node, 跳过语法校验 (非 Verge 宿主属预期)")
        return
    r = subprocess.run(["node", "--check", str(path)], capture_output=True, text=True)
    if r.returncode != 0:
        if bak and bak.exists():
            bak.replace(path)  # 回滚(备份文件转移回原位)
        else:
            # 2026-11-19 review P2: 首次部署 (无备份可回滚) 时必须撤销本次写入,
            # 否则坏 JS 留在 Verge profiles 里让整个 profile 加载失败
            path.unlink(missing_ok=True)
            log("  [js-check] 无历史备份 (首次部署) — 已撤销本次写入 (unlink)")
        raise RuntimeError(f"node --check 失败, 已回滚: {r.stderr[:300]}")


def restart_tetherpool() -> bool:
    r = subprocess.run([str(START_SH), "restart"], capture_output=True, text=True)
    time.sleep(3)
    ok = "Running Successfully" in (r.stdout or "")
    log(f"  [tetherpool] restart {'✓' if ok else '⚠️ 未见成功标志: ' + (r.stdout or r.stderr)[-200:]}")
    return ok


def restart_verge_app(wait: float = 16.0):
    subprocess.run(["osascript", "-e", 'tell application "Clash Verge" to quit'],
                   capture_output=True)
    time.sleep(3)
    subprocess.run(["open", "-a", "Clash Verge"], capture_output=True)
    log(f"  [verge] 应用已重启, 等待重组 {wait:.0f}s...")
    time.sleep(wait)


# ---------------------------------------------------------------- JS generation

def clean_nodes(group: dict) -> list[dict]:
    """manifest 节点 → 注入 mihomo 的白名单字段对象 (gen 与 check 共用, 保证一致)."""
    out = []
    for n in group["nodes"]:
        obj = {k: n[k] for k in PROXY_FIELDS if k in n}
        obj["type"] = n.get("type", group.get("protocol", "http"))
        obj["udp"] = False
        out.append(obj)
    return out


def gen_group_js(group_name: str, group: dict) -> str:
    nodes_js = ",\n      ".join(json.dumps(n, ensure_ascii=False) for n in clean_nodes(group))
    dialer = json.dumps(group.get("dialer_proxy"), ensure_ascii=False)
    # 2026-11-19 可用性根修: relay_group (fallback 组) —— 节点 dialer-proxy 指向组,
    # mihomo 健康检查自动在候选中继间切换 (亚秒级, 无需外部 watchdog/重渲染)。
    rg = group.get("relay_group") or None
    relay_group = json.dumps(rg, ensure_ascii=False) if rg else "null"
    inject = json.dumps(group.get("inject_into_groups", []), ensure_ascii=False)
    legacy = json.dumps(group.get("legacy_groups_cleanup", []), ensure_ascii=False)
    realized = group["bridge_ports"].get("realized", "")
    fn = f"ensureNPGroup_{group_name}"
    return f"""// >>> NODE-PIPELINE:{group_name}:v1
// 由 scripts/node_pipeline.py 管理(managed block), 手改会被 import/heal 覆盖。
// 设计: 中继(dialer-proxy 指向 fallback 组, mihomo 健康检查自动切换候选中继;
// 无 relay_group 时退化为固定单节点; 候选全缺失时退直连防悬空引用)
// + 节点注入现有组(不独立成组)。
// TetherPool 桥接 listener 驻留在 Verge 冻结底座({realized}
// → 本数组节点), Merge.yaml 内为同目标重建镜像(按代理去重, 勿重复加)。
const NP_{group_name.upper()} = {{
  dialerProxy: {dialer},
  relayGroup: {relay_group},
  injectIntoGroups: {inject},
  legacyGroupsCleanup: {legacy},
  nodes: [
      {nodes_js}
  ],
}};

function {fn}(config) {{
  const spec = NP_{group_name.upper()};
  const proxies = asArray(config.proxies);
  const names = new Set(
    proxies.map((proxy) => proxy?.name).filter(Boolean)
  );

  // 中继选择 (2026-11-19 可用性根修):
  // 1) relayGroup 且候选存在 -> 创建/刷新 fallback 组, dialer 指向组名
  //    (mihomo 健康检查自动在候选中继间切换, 无需外部 watchdog);
  // 2) 否则退固定单节点 (旧语义);
  // 3) 全部不存在 -> 直连 (防悬空引用炸配置)。
  let dialer = null;
  const groupsAll =
    config["proxy-groups"] ||
    (config["proxy-groups"] = []);
  const rg = spec.relayGroup;
  if (rg) {{
    const avail = (rg.candidates || []).filter((c) => names.has(c));
    if (avail.length > 0) {{
      let g = groupsAll.find((x) => x?.name === rg.name);
      if (!g) {{
        groupsAll.push({{
          name: rg.name,
          type: rg.type || "fallback",
          url: rg.url || "http://www.gstatic.com/generate_204",
          interval: rg.interval || 300,
          proxies: avail,
        }});
      }} else {{
        g.type = rg.type || "fallback";
        g.url = rg.url || "http://www.gstatic.com/generate_204";
        g.interval = rg.interval || 300;
        g.proxies = avail;
      }}
      dialer = rg.name;
    }}
  }}
  if (!dialer && spec.dialerProxy && names.has(spec.dialerProxy)) {{
    dialer = spec.dialerProxy;
  }}

  for (const base of spec.nodes) {{
    const node = dialer
      ? {{ ...base, "dialer-proxy": dialer }}
      : {{ ...base }};
    if (names.has(node.name)) {{
      const idx = proxies.findIndex((p) => p?.name === node.name);
      proxies[idx] = {{ ...proxies[idx], ...node }};
    }} else {{
      proxies.push(node);
      names.add(node.name);
    }}
  }}
  config.proxies = proxies;

  // 注入现有组 (PROXY/AUTO/...), 幂等追加; 组不存在(其它 profile)则跳过
  const groups =
    config["proxy-groups"] ||
    (config["proxy-groups"] = []);
  for (const gname of spec.injectIntoGroups || []) {{
    const g = groups.find((x) => x?.name === gname);
    if (!g) continue;
    const members = asArray(g.proxies);
    const missing = spec.nodes
      .map((n) => n.name)
      .filter((n) => !members.includes(n));
    if (missing.length > 0) {{
      g.proxies = [...members, ...missing];
    }}
  }}

  // 清理历史遗留的自建组 (改为注入现有组前遗留的空壳)
  if ((spec.legacyGroupsCleanup || []).length > 0) {{
    config["proxy-groups"] = groups.filter(
      (g) => !spec.legacyGroupsCleanup.includes(g?.name)
    );
  }}
}}
// <<< NODE-PIPELINE:{group_name}:v1"""


def group_kind(group: dict) -> str:
    """组类型三态 (2026-11-18 mesh 宿主机收编):
    - 'standalone': bridge_core.type=standalone-mihomo — Mac 本地独立桥核 (teleapi)
    - 'mesh':       kind=mesh — EasyTier mesh 宿主机直连 socks5 (节点 host=mesh IP,
                    无桥核/无 Verge/无 listener, check L4 = 远端拨测, heal 只同步 nodes.yaml)
    - 'verge':      默认 — Clash Verge 注入组 (Script.js 托管块 + mihomo 活体)"""
    if (group.get("bridge_core") or {}).get("type") == "standalone-mihomo":
        return "standalone"
    if group.get("kind") == "mesh":
        return "mesh"
    return "verge"


def mesh_ports(group: dict) -> list[int]:
    """mesh 组端口: 每节点自带 port (无 bridge_ports 桥接段概念)."""
    return [int(n["port"]) for n in group["nodes"]]


def mesh_expected_entry(group: dict, i: int) -> dict:
    """mesh 组第 i 个节点在 nodes.yaml 的期望条目 (节点级字段覆盖组级).

    这是 L3 比对与 heal 写入的唯一权威形态 —— 两处必须消费同一函数,
    不得各自手写字段清单 (2026-11-18 review 根修: check/heal 契约对齐)。"""
    n = group["nodes"][i]
    spec = {
        "name": tether_names(group)[i],
        "host": n.get("host_ip") or group.get("host_ip", ""),
        "port": int(n["port"]),
        "protocol": "socks5h",
        "region": n.get("region") or group.get("region", ""),
        "egress_type": n.get("egress_type") or group.get("egress_type", "native_ipv4"),
        "tags": list(dict.fromkeys((group.get("tags") or []) + ["mesh", "pipeline"])),
        "weight": n.get("weight") or group.get("weight", 100),
        "tier": n.get("tier") or group.get("tier", "standard"),
        "relay_mode": group.get("relay_mode", "direct_only"),
    }
    fd = n.get("fault_domain") or group.get("fault_domain") or ""
    if fd:
        spec["fault_domain"] = fd
    pu = n.get("probe_url") or group.get("probe_url") or ""
    if pu:
        spec["probe_url"] = pu
    return spec


def mesh_yaml_drift(expected: dict, entry: dict) -> list[str]:
    """L3 与 heal 共用的漂移判定: 双向全字段比对 (manifest 为权威源)。

    - expected 有而 entry 不同 -> 漂移 (值错)
    - entry 有而 expected 无   -> 漂移 (多余键, 如已移除的 probe_url 旧值 ——
      否则移除字段永不清除且 check 不报, review P3 根修)"""
    name = expected["name"]
    drift = []
    for f, v in expected.items():
        if f == "name":
            continue
        if entry.get(f) != v:
            drift.append(f"{name}({f} {entry.get(f)!r}≠{v!r})")
    for f in entry:
        if f != "name" and f not in expected:
            drift.append(f"{name}({f} {entry.get(f)!r} 多余)")
    return drift


def socks5_probe_dial(host: str, port: int, timeout: float = 4.0) -> tuple[bool, str]:
    """mesh L4 远端拨测: TCP 连通 + SOCKS5 no-auth 问候握手 (05 01 00 -> 05 00).

    只验证 listener 在位且说 SOCKS5, 不做出口探测 (L5b 健康度由 TetherPool
    自身 prober 负责, check 不重复烧探测预算)。"""
    try:
        with socket.create_connection((host, port), timeout=timeout) as s:
            s.settimeout(timeout)
            s.sendall(b"\x05\x01\x00")
            resp = b""
            while len(resp) < 2:
                chunk = s.recv(2 - len(resp))
                if not chunk:
                    break
                resp += chunk
            if resp != b"\x05\x00":
                return False, f"socks5 握手拒绝: {resp.hex() or 'EOF'}"
            return True, "ok"
    except OSError as e:
        return False, str(e)


def gen_main_call_js(manifest: dict) -> str:
    # standalone/mesh 组没有 ensureNPGroup_<name> 函数, 主调用块绝不能引用它
    # (否则 JS ReferenceError 使整个宿主脚本失效, 连带 pigeonw 等受管组全灭)。
    calls = "\n".join(
        f"  ensureNPGroup_{gname}(config);" for gname, g in manifest["groups"].items()
        if group_kind(g) == "verge")
    return f"""{MAIN_BEGIN.format()}
  // 节点流水线: 所有受管组(节点注入/中转/url-test)统一入口。
{calls}
{MAIN_END.format()}"""


def strip_managed(script: str, begin: str, end: str) -> str:
    """剥离全部受管区域(防御历史嵌套/孤儿标记), 返回无该区域的脚本."""
    pat = re.compile(re.escape(begin) + r"\n?.*?" + re.escape(end) + r"\n*", re.S)
    prev = None
    while pat.search(script) and prev != script:
        prev = script
        script = pat.sub("", script, count=1)
    orphan = {begin.strip(), end.strip()}
    script = "\n".join(l for l in script.splitlines() if l.strip() not in orphan)
    return re.sub(r"\n{3,}", "\n\n", script)


def upsert_js_block(script: str, group_name: str, block: str) -> str:
    """幂等替换托管块(先剥离全部旧区域再插入); 不存在时插到 Mihomo 节点兼容 段之前."""
    script = strip_managed(script, BLOCK_BEGIN.format(group=group_name),
                           BLOCK_END.format(group=group_name))
    anchor = "// ==================== Mihomo 节点兼容 ===================="
    if anchor in script:
        return script.replace(anchor, block + "\n\n" + anchor, 1)
    return script.rstrip() + "\n\n" + block + "\n"


def upsert_main_call(script: str, manifest: dict) -> str:
    script = strip_managed(script, MAIN_BEGIN, MAIN_END)
    block = gen_main_call_js(manifest)
    anchor = "  ensureHomeMeshNode(config);"
    if anchor in script:
        return script.replace(anchor, block + "\n" + anchor, 1)
    raise RuntimeError("main() 注入锚点缺失(ensureHomeMeshNode)")


# ---------------------------------------------------------------- 托管块解析 (check/heal 共用)

def parse_managed_nodes(script: str, group_name: str) -> list[dict] | None:
    """解析托管块 nodes 数组 (每行一个 json.dumps 对象). 缺块返回 None, 解析失败抛错."""
    begin = BLOCK_BEGIN.format(group=group_name)
    end = BLOCK_END.format(group=group_name)
    if begin not in script or end not in script:
        return None
    body = script.split(begin, 1)[1].split(end, 1)[0]
    objs = []
    for line in body.splitlines():
        line = line.strip().rstrip(",")
        if line.startswith("{") and line.endswith("}"):
            objs.append(json.loads(line))
    if not objs:
        raise RuntimeError(f"managed block {group_name} nodes 解析为空")
    return objs


def parse_managed_dialer(script: str, group_name: str) -> tuple[object, bool]:
    """托管块内的 dialerProxy 值. 返回 (值, 块是否存在); 值 None=直连(null)."""
    begin = BLOCK_BEGIN.format(group=group_name)
    end = BLOCK_END.format(group=group_name)
    i = script.find(begin)
    if i < 0:
        return None, False
    j = script.find(end, i)
    if j < 0:
        return None, False
    m = re.search(r"^\s*dialerProxy:\s*(.+?)\s*,?\s*$", script[i:j], re.M)
    if not m:
        return None, True
    val = m.group(1)
    return (None if val == "null" else json.loads(val)), True


def js_block_drift(group_name: str, group: dict, script: str) -> list[str]:
    """托管块与 manifest 期望(clean_nodes)的全字段对比. 返回漂移节点名列表(空=一致).

    dialerProxy 一并纳入 (教训 2026-11-19: 中继割接只改 manifest 的 dialer_proxy,
    节点字段全不变, 旧检测漏报导致 heal 静默空转, 只能 --force-js 兜底).
    """
    deployed = parse_managed_nodes(script, group_name)
    if deployed is None:
        return [f"<block-missing:{group_name}>"]
    expected = clean_nodes(group)
    dep_by = {o.get("name"): o for o in deployed}
    drift = []
    for exp in expected:
        dep = dep_by.get(exp["name"])
        if dep is None or {k: v for k, v in dep.items()} != exp:
            drift.append(exp["name"])
    cur_dialer, found = parse_managed_dialer(script, group_name)
    if found and cur_dialer != group.get("dialer_proxy"):
        drift.append("<dialer-proxy>")
    cur_rg, rg_found = parse_managed_relay_group(script, group_name)
    if rg_found and cur_rg != (group.get("relay_group") or None):
        drift.append("<relay-group>")
    return drift


def parse_managed_relay_group(script: str, group_name: str) -> tuple[object, bool]:
    """托管块内的 relayGroup 对象 (fallback 中继组定义). 返回 (值, 块是否存在)."""
    begin = BLOCK_BEGIN.format(group=group_name)
    end = BLOCK_END.format(group=group_name)
    i = script.find(begin)
    if i < 0:
        return None, False
    j = script.find(end, i)
    if j < 0:
        return None, False
    m = re.search(r"^\s*relayGroup:\s*(.+?)\s*,?\s*$", script[i:j], re.M)
    if not m:
        return None, True
    val = m.group(1)
    return (None if val == "null" else json.loads(val)), True


# ---------------------------------------------------------------- check

def layer(name: str, ok: bool, detail: str = "") -> bool:
    log(f"  [{'PASS ' if ok else 'DRIFT'}] {name}" + (f" — {detail}" if detail else ""))
    return ok


def warn(name: str, detail: str = ""):
    log(f"  [WARN ] {name}" + (f" — {detail}" if detail else ""))


def cmd_check(args):
    manifest = load_manifest()
    all_ok = True
    with open(NODES_YAML, encoding="utf-8") as _f:
        nodes_yaml = yaml_safe_load(_f) or {}
    pool_registry = pool_nodes()
    live_listening = listening_ports()

    # Verge 侧依赖惰性拉取: 全 standalone/mesh 环境无 Verge 也必须能跑 check;
    # 有受管组但 Verge 不可达时降级为 L2/L4 DRIFT(语义正确), 不再直接崩溃。
    has_verge_groups = any(group_kind(g) == "verge" for g in manifest["groups"].values())
    script = None
    if has_verge_groups:
        try:
            script = read_script()
        except Exception as e:  # noqa: BLE001 — 缺文件/权限问题统一降级为 DRIFT
            log(f"[check] ⚠️ Script.js 不可读 ({e}) — 受管组 L2 将报 DRIFT")
    try:
        _, body = mihomo_get("/proxies")
        px = body.get("proxies", {})
    except Exception as e:  # noqa: BLE001
        px = {}
        if has_verge_groups:
            log(f"[check] ⚠️ mihomo 活体不可达 ({e}) — 受管组 L4 将报节点缺失")
    live_names = set(px.keys())

    for gname, group in manifest["groups"].items():
        log(f"\n== 组 {gname} ==")
        kind = group_kind(group)
        standalone = kind == "standalone"
        mesh = kind == "mesh"
        tnames = tether_names(group)
        # mesh 组端口来自节点自身 port (无桥接段); vendor 组走 realized_ports
        ports = mesh_ports(group) if mesh else realized_ports(group)
        # 非 verge 组 (standalone 桥核 / mesh 宿主机) 均不进 Verge: L2 豁免。
        # L4 差异: standalone 验自有核 listener; mesh 从 Mac 远端拨测宿主 socks5。
        # L3 差异: mesh 用 mesh_yaml_drift 全字段比对 (与 heal 同源同语义)。

        # L1 manifest 内部完备性 (server 必填; username/password 成对 — http vendor
        # 语义; 协议型节点 (vless/hysteria2/tuic 等) 无 Basic Auth 概念, 凭据以
        # uuid/password/sni 等原始字段存在 manifest 节点里, 只要求 server+type 在位)
        if mesh:
            def _l1_ok(n: dict) -> bool:
                return bool(n.get("port")) and bool(n.get("host_ip") or group.get("host_ip"))
        else:
            def _l1_ok(n: dict) -> bool:
                if not n.get("server"):
                    return False
                if str(n.get("type", "")).lower() in ("vless", "vmess", "hysteria2", "tuic", "hysteria", "ss", "ssr", "trojan", "snell", "wireguard"):
                    return bool(n.get("type"))
                return bool(n.get("username")) == bool(n.get("password"))
        complete = all(_l1_ok(n) for n in group["nodes"])
        all_ok &= layer("L1 manifest 完备性", complete,
                        f"{len(group['nodes'])} nodes" if complete else
                        ("缺 host_ip/port (mesh)" if mesh else "缺 server 或凭据不成对"))

        # L2 manifest ↔ Script.js 托管块 (全字段)
        if standalone:
            log("  [SKIP ] L2 Script.js 托管块 — standalone 桥核组 (仅 TetherPool, 无 Verge 注入)")
        elif mesh:
            log("  [SKIP ] L2 Script.js 托管块 — mesh 宿主机组 (mesh IP 直连, 无 Verge 注入)")
        elif script is None:
            all_ok &= layer("L2 Script.js 托管块", False, "Script.js 不可读 — 需恢复宿主脚本")
        else:
            drift = js_block_drift(gname, group, script)
            all_ok &= layer("L2 Script.js 托管块", not drift,
                            "节点全字段一致" if not drift else f"漂移: {drift[:4]}")

        # L3 manifest ↔ nodes.yaml
        by_name = {n.get("name"): n for n in nodes_yaml.get("nodes", [])}
        node_region = {n["idx"]: n.get("region") for n in group["nodes"] if n.get("region")}
        if mesh:
            drift = []
            for i in range(len(group["nodes"])):
                expected = mesh_expected_entry(group, i)
                entry = by_name.get(expected["name"])
                if not entry:
                    drift.append(f"{expected['name']}(缺失)")
                    continue
                drift.extend(mesh_yaml_drift(expected, entry))
            all_ok &= layer("L3 nodes.yaml 注册", not drift, "一致" if not drift else str(drift[:4]))
        else:
            drift = []
            for i, (tname, port) in enumerate(zip(tnames, ports)):
                entry = by_name.get(tname)
                if not entry:
                    drift.append(f"{tname}(缺失)")
                    continue
                if entry.get("port") != port:
                    drift.append(f"{tname}(port {entry.get('port')}≠{port})")
                if entry.get("relay_mode") != group.get("relay_mode", "direct_only"):
                    drift.append(f"{tname}(relay_mode)")
                expected_region = node_region.get(group["nodes"][i]["idx"], group["region"])
                if entry.get("region") != expected_region:
                    drift.append(f"{tname}(region {entry.get('region')}≠{expected_region})")
            all_ok &= layer("L3 nodes.yaml 注册", not drift, "一致" if not drift else str(drift[:4]))

        # L4 manifest ↔ mihomo 活体 (固定中转: dialer 节点存活才要求; 注入组须包含全部节点)
        if standalone:
            ports_up = [p for p in ports if p in live_listening]
            all_ok &= layer("L4 自有桥核 listener", len(ports_up) == len(ports),
                            f"listener {len(ports_up)}/{len(ports)} 在位 ({ports[0]}–{ports[-1]})")
        elif mesh:
            # mesh 宿主机组: 远端 socks5 拨测 (TCP + 05 01 00 -> 05 00),
            # 从 Mac 侧拨 mesh IP —— 与 TetherPool prober 同路径; 并发拨测
            # 防节点数增长时 check 时长线性膨胀。
            targets = [(mesh_expected_entry(group, i)["name"],
                        mesh_expected_entry(group, i)["host"],
                        mesh_expected_entry(group, i)["port"])
                       for i in range(len(group["nodes"]))]
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, max(1, len(targets)))) as ex:
                results = list(ex.map(lambda t: socks5_probe_dial(t[1], t[2]), targets))
            dead = [f"{targets[i][0]}({why})" for i, (ok, why) in enumerate(results) if not ok]
            all_ok &= layer("L4 mesh 宿主拨测", not dead,
                            f"{len(ports) - len(dead)}/{len(ports)} socks5 在位"
                            if not dead else str(dead[:4]))
        else:
            missing = [n["name"] for n in group["nodes"] if n["name"] not in live_names]
            dialer = group.get("dialer_proxy")
            dialer_active = bool(dialer) and dialer in live_names
            dp_expected = dialer if dialer_active else None
            dp_bad = [n["name"] for n in group["nodes"]
                      if n["name"] in px and px[n["name"]].get("dialer-proxy") != dp_expected]
            inject_bad = []
            for gname in group.get("inject_into_groups", []):
                g = px.get(gname)
                if not g:
                    inject_bad.append(f"{gname}(组缺)")
                    continue
                members = set(g.get("all", []))
                not_in = [n["name"] for n in group["nodes"] if n["name"] not in members]
                if not_in:
                    inject_bad.append(f"{gname}(缺{len(not_in)}成员)")
            ports_up = [p for p in ports if p in live_listening]
            all_ok &= layer("L4 mihomo 活体", not missing and not dp_bad and not inject_bad and len(ports_up) == len(ports),
                            f"节点缺{len(missing)} dialer偏移{len(dp_bad)} 注入{inject_bad or '✓'} "
                            f"listener {len(ports_up)}/{len(ports)}")

        # L5a manifest ↔ TetherPool 注册一致性 (计入 DRIFT)
        pool_drift = []
        for tname, port in zip(tnames, ports):
            entry = pool_registry.get(tname)
            if not entry:
                pool_drift.append(f"{tname}(未注册)")
            elif entry.get("port") != port:
                pool_drift.append(f"{tname}(port {entry.get('port')}≠{port})")
        all_ok &= layer("L5 TetherPool 注册", not pool_drift,
                        "一致" if not pool_drift else str(pool_drift[:4]))

        # L5b 探活健康度 (仅 WARN — vendor 瞬时抖动属自愈范畴, 不改判一致性)
        unhealthy = [f"{tname}={pool_registry[tname]['status']}"
                     for tname in tnames
                     if tname in pool_registry and pool_registry[tname].get("status") != "healthy"]
        warn("L5 探活健康度", f"{len(tnames) - len(unhealthy)}/{len(tnames)} healthy"
             + (f" | 非healthy: {unhealthy[:4]}" if unhealthy else ""))

    log("\n" + ("✅ 五方一致: 全部 PASS" if all_ok else "⚠️ 存在 DRIFT — 运行 heal 修复"))
    return 0 if all_ok else 2


# ---------------------------------------------------------------- verify

def cmd_verify(args):
    manifest = load_manifest()
    group = manifest["groups"][args.group]
    ports = realized_ports(group)
    servers = {n["exit_ip"] for n in group["nodes"]}
    ok = True

    log(f"== 数据面实测: {args.group} ({ports[0]}–{ports[-1]}) ==")
    exits = pmap(probe_bridge_exit, ports, workers=10)
    matched = sum(1 for e in exits if e in servers)
    log(f"  出口IP ∈ vendor 集合: {matched}/{len(ports)}")
    if matched != len(ports):
        log(f"  → 修复指引: python3 scripts/node_pipeline.py heal --group {args.group} --realize --yes")
    ok &= matched == len(ports)

    for tname, url, okc in TARGETS:
        codes = pmap(lambda p: curl_code(url, ["--socks5-hostname", f"127.0.0.1:{p}"]), ports, workers=10)
        good = sum(1 for c in codes if c in okc)
        log(f"  {tname:8s}: {good}/{len(ports)}")
        ok &= good == len(ports)

    route = group.get("gateway_route", "")
    if route:
        def gw(user):
            try:
                # 凭据经 -H Proxy-Authorization 头传递 (2026-11-28 review P2: 旧版
                # `-U user:pass` 会把网关密码放进 `ps` argv, 本机进程列表可读)。
                import base64 as _b64
                _tok = _b64.b64encode(user.encode()).decode()
                r = subprocess.run(
                    ["curl", "-s", "-x", GATEWAY,
                     "-H", f"Proxy-Authorization: Basic {_tok}",
                     PROBE_URL, "--max-time", "35"],
                    capture_output=True, text=True, timeout=40)
                return r.stdout.strip() if r.returncode == 0 else ""
            except Exception:  # noqa: BLE001
                return ""

        def binding(acc):
            try:
                with urllib.request.urlopen(f"{CONTROL}/v1/acquire?account_id={acc}", timeout=10) as r:
                    d = json.load(r)
                return d.get("node_name", ""), d.get("exit_ip", "")
            except Exception:  # noqa: BLE001
                return "", ""

        e1, e2, s1 = gw(f"pipe_v1?{route}"), gw(f"pipe_v2?{route}"), gw(f"pipe_v1?{route}")
        n1, x1 = binding("pipe_v1")
        n2, x2 = binding("pipe_v2")
        consistent = (e1 == x1 and bool(x1)) and (e2 == x2 and bool(x2))
        sticky = s1 == e1 and bool(e1)
        log(f"  网关路由: {n1 or '?'}→{e1} | {n2 or '?'}→{e2} "
            f"{'✅ 出口与绑定一致' if consistent else '⚠️ 不一致'}")
        log(f"  粘性: {'✅ ' + s1 if sticky else '⚠️ 漂移 ' + str([e1, s1])}")
        ok &= consistent and sticky

    if args.load:
        burst_ports = (ports * args.load)[: max(args.load, len(ports))]
        burst = pmap(lambda p: curl_code("https://www.google.com/generate_204",
                                         ["--socks5-hostname", f"127.0.0.1:{p}"]),
                     burst_ports, workers=min(args.load, 60))
        good = sum(1 for c in burst if c == "204")
        log(f"  压测 {len(burst)} 并发连接: {good}/{len(burst)}")
        ok &= good == len(burst)

    log("\n" + (f"✅ verify {args.group}: 全绿" if ok else "⚠️ verify 存在失败项"))
    return 0 if ok else 2


# ---------------------------------------------------------------- import

def _yaml_load_fast(path: Path) -> dict:
    """优先使用 libyaml CSafeLoader 解析大 YAML (huawei-bridge 3800+ listeners ~30ms)."""
    loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
    with open(path, encoding="utf-8") as f:
        return yaml.load(f, Loader=loader) or {}


def _collect_easytier_ports(easytier_toml: Path | None = None) -> set[int]:
    """解析 easytier config.toml 中的本机监听端口 (socks5_proxy / rpc_portal / port_forward.bind_addr)."""
    path = easytier_toml
    if path is None or not path.exists():
        return set()
    ports: set[int] = set()
    port_re = re.compile(r'^(?:socks5_proxy|rpc_portal|bind_addr)\s*=.*?:(\d+)"')
    for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = port_re.match(line)
        if m:
            ports.add(int(m.group(1)))
    return ports


def _collect_bridge_yaml_ports(config_dir: Path, exclude_group: str = "") -> set[int]:
    """扫描所有 *-bridge.yaml 的 listener 端口 (涵盖未登记在 node_groups.yaml 的 huawei 等池)."""
    if not config_dir or not config_dir.exists():
        return set()
    ports: set[int] = set()
    skip_name = f"{exclude_group}-bridge.yaml" if exclude_group else ""
    for path in sorted(config_dir.glob("*-bridge.yaml")):
        if skip_name and path.name == skip_name:
            continue
        try:
            data = _yaml_load_fast(path)
        except Exception:  # noqa: BLE001
            continue
        for item in data.get("listeners") or []:
            if isinstance(item, dict) and item.get("port"):
                try:
                    ports.add(int(item["port"]))
                except (TypeError, ValueError):
                    pass
    return ports


def _is_localhost_port_busy(port: int) -> bool:
    """无 SO_REUSEADDR 实测 127.0.0.1 TCP/UDP 端口是否已被占用."""
    for sock_type in (socket.SOCK_STREAM, socket.SOCK_DGRAM):
        s = socket.socket(socket.AF_INET, sock_type)
        try:
            s.bind(("127.0.0.1", port))
        except OSError:
            return True
        finally:
            s.close()
    return False


def collect_blocked_ports(
    manifest: dict,
    *,
    config_dir: Path | None = None,
    exclude_group: str = "",
    reserved_ports=None,
    easytier_toml: Path | None = EASYTIER_CONFIG_PATH,
) -> set[int]:
    """汇总全部不可分配端口 = manifest 声明/实际段 + 基础设施保留段 + easytier + 现存 *-bridge.yaml."""
    blocked: set[int] = set(RESERVED_INFRA_PORTS if reserved_ports is None else reserved_ports)
    for gname, g in (manifest.get("groups") or {}).items():
        if exclude_group and gname == exclude_group:
            continue
        bp = g.get("bridge_ports") or {}
        for key in ("declared", "realized"):
            val = str(bp.get(key) or "").strip()
            if val and "-" in val:
                lo, hi = val.split("-", 1)
                blocked.update(range(int(lo), int(hi) + 1))
        for port in (bp.get("realized_map") or {}).values():
            try:
                blocked.add(int(port))
            except (TypeError, ValueError):
                pass
    if easytier_toml is not None:
        blocked.update(_collect_easytier_ports(easytier_toml))
    if config_dir is not None:
        blocked.update(_collect_bridge_yaml_ports(config_dir, exclude_group=exclude_group))
    return blocked


def validate_port_range(
    ports: list[int],
    manifest: dict,
    *,
    config_dir: Path | None = None,
    exclude_group: str = "",
    reserved_ports=None,
    easytier_toml: Path | None = EASYTIER_CONFIG_PATH,
    check_live: bool = False,
) -> list[int]:
    """检查给定端口列表与保留/已用/实绑端口的冲突, 返回排序后的冲突端口."""
    blocked = collect_blocked_ports(
        manifest,
        config_dir=config_dir,
        exclude_group=exclude_group,
        reserved_ports=reserved_ports,
        easytier_toml=easytier_toml,
    )
    conflicts = [p for p in ports if p in blocked or (check_live and _is_localhost_port_busy(p))]
    return sorted(set(conflicts))


def next_free_ports(
    manifest: dict,
    count: int,
    *,
    base_port: int = 11053,
    config_dir: Path | None = None,
    exclude_group: str = "",
    reserved_ports=None,
    easytier_toml: Path | None = EASYTIER_CONFIG_PATH,
    check_live: bool = False,
) -> list[int]:
    """从 base_port 起寻找最低连续空闲窗口, 自动绕过保留段/已用桥段/easytier/实占端口."""
    if count <= 0:
        return []
    blocked = collect_blocked_ports(
        manifest,
        config_dir=config_dir,
        exclude_group=exclude_group,
        reserved_ports=reserved_ports,
        easytier_toml=easytier_toml,
    )
    cand = base_port
    limit = 65535 - count + 1
    while cand <= limit:
        conflict_offset = -1
        for offset in range(count):
            port = cand + offset
            if port in blocked or (check_live and _is_localhost_port_busy(port)):
                conflict_offset = offset
                break
        if conflict_offset == -1:
            return list(range(cand, cand + count))
        cand += conflict_offset + 1
    raise SystemExit(f"[-] 无法为 {count} 个节点分配连续可用端口 (base={base_port})")


def next_free_seq(nodes_yaml: dict, manifest: dict) -> int:
    """tether 注册名 seq 起始 = 已用最大 seq + 1 (扫描 nodes.yaml 的 clash-NNN-*)."""
    seqs = [int(m.group(1)) for n in nodes_yaml.get("nodes", [])
            if (m := re.match(r"clash-(\d+)-", str(n.get("name", ""))))]
    for g in manifest["groups"].values():
        seqs.append(int(g.get("tether_seq_start", 0)))
    return (max(seqs) + 1) if seqs else 52


def cmd_import(args):
    if not re.fullmatch(r"[a-z][a-z0-9_]*", args.group):
        log("[-] --group 必须匹配 ^[a-z][a-z0-9_]*$ (同时用作 JS 标识符 / YAML key / 文件名片段)")
        return 1
    manifest = load_manifest()
    if args.group in manifest["groups"] and not args.replace:
        log(f"组 {args.group} 已存在于 manifest; 加 --replace 覆盖")
        return 1
    if args.relay_node is not None and not args.relay_node.strip():
        log("[-] --relay-node 不能为空串")
        return 1

    # 2026-11-19 review P3: bearer-token 型订阅 URL 即凭据, 日志只留 scheme://host
    _sp = urllib.parse.urlsplit(args.source)
    log(f"[1/7] 拉取订阅: {_sp.scheme}://{_sp.netloc}/<redacted>" if _sp.scheme else f"[1/7] 读取本地: {args.source}")
    sub = fetch_subscription(args.source)
    proxies = [p for p in sub.get("proxies", []) if p.get("server") and p.get("port")]
    log(f"      解析到 {len(proxies)} 个节点")

    log("[2/7] 并发预测活 (直连 vendor, 记录实测出口 IP)")
    exits = pmap(probe_vendor_exit, proxies, workers=10)
    pairs = [(p, ip) for p, ip in zip(proxies, exits) if ip]
    log(f"      存活 {len(pairs)}/{len(proxies)}")
    if not pairs:
        log("      ❌ 全灭, 终止")
        return 2
    if len(pairs) < len(proxies):
        log("      ⚠️ 存在死亡节点, 仅导入存活部分")
    proxies = [p for p, _ in pairs]

    count = len(proxies)
    declared = next_free_ports(
        manifest,
        count,
        config_dir=PROJECT / "config",
        exclude_group=args.group if args.replace else "",
        check_live=True,
    )
    with open(NODES_YAML, encoding="utf-8") as _f:
        ny_now = yaml_safe_load(_f) or {}
    seq_start = next_free_seq(ny_now, manifest)
    prefix = args.prefix or f"{args.group}-"
    clash_names = [f"{prefix}{i+1:02d}" for i in range(count)]
    relay = args.relay_node
    group = {
        "source": args.source,
        "protocol": str(proxies[0].get("type", "http")).lower(),
        "clash_node_prefix": prefix,
        "tether_name_template": f"clash-{{seq:03d}}-{args.group}-{{idx:02d}}",
        "tether_seq_start": seq_start,
        "region": args.region,
        "tier": args.tier,
        "egress_type": "clash_proxy",
        "tags": ["clash", "bridge", str(proxies[0].get("type", "http")).lower(), args.group],
        "relay_mode": "direct_only",
        "dialer_proxy": relay,
        "inject_into_groups": args.inject_into_groups,
        "legacy_groups_cleanup": args.legacy_groups_cleanup,
        "bridge_ports": {"declared": f"{declared[0]}-{declared[-1]}", "realized": ""},
        "gateway_route": f"region={args.region}&type=clash_proxy",
        "nodes": [
            {"idx": i + 1, "name": clash_names[i], "type": str(proxies[0].get("type", "http")).lower(),
             "server": p["server"], "port": p["port"],
             "username": p.get("username", ""), "password": p.get("password", ""),
             "exit_ip": exits_i}
            for i, (p, exits_i) in enumerate(pairs)
        ],
    }

    if args.dry_run:
        log(f"[dry-run] 将新增组 {args.group}: {count} 节点, seq_start={seq_start}, "
            f"声明桥接段 {declared[0]}-{declared[-1]}")
        log("[dry-run] 将写入: Script.js 托管块 / Merge.yaml listeners / nodes.yaml / manifest")
        return 0

    log("[3/7] 写 Script.js 托管块 + main() 调用")
    bak = backup(SCRIPT_JS, f"import-{args.group}")
    script = read_script()
    try:
        script = upsert_js_block(script, args.group, gen_group_js(args.group, group))
        script = upsert_main_call(script, {**manifest, "groups": {**manifest["groups"], args.group: group}})
    except RuntimeError as e:
        log(f"[-] Script.js 注入失败: {e} — 请先恢复 Clash Verge 宿主 Script.js (含 main/ensureHomeMeshNode 锚点)")
        return 1
    atomic_write_text(SCRIPT_JS, script)
    js_check_or_rollback(SCRIPT_JS, bak)

    log("[4/7] 写 Merge.yaml listeners (底座重建保险)")
    backup(MERGE_YAML, f"import-{args.group}")
    with open(MERGE_YAML, encoding="utf-8") as _f:
        merge = yaml_safe_load(_f) or {}
    listeners = merge.get("listeners") or []
    existing_proxies = {str(l.get("proxy")) for l in listeners}
    new_ls = [{"name": f"pipe-{args.group}-{i+1:03d}", "type": "socks",
               "port": declared[i], "listen": "127.0.0.1", "proxy": clash_names[i], "udp": False}
              for i in range(count) if clash_names[i] not in existing_proxies]
    merge["listeners"] = listeners + new_ls
    atomic_write_text(MERGE_YAML, yaml_safe_dump(merge, allow_unicode=True, sort_keys=False))

    log("[5/7] 写 nodes.yaml + manifest")
    backup(NODES_YAML, f"import-{args.group}")
    have = {n.get("name") for n in ny_now.get("nodes", [])}
    for i, cname in enumerate(clash_names):
        tname = group["tether_name_template"].format(seq=seq_start + i, idx=i + 1)
        if tname in have:
            continue
        ny_now["nodes"].append({
            "name": tname, "host": "127.0.0.1", "port": declared[i],
            "protocol": "socks5h", "region": group["region"],
            "egress_type": "clash_proxy", "tags": group["tags"] + ["pipeline"],
            "weight": 100, "tier": group["tier"], "relay_mode": "direct_only",
        })
    atomic_write_text(NODES_YAML, yaml_safe_dump(ny_now, allow_unicode=True, sort_keys=False, width=200))

    group["bridge_ports"]["realized"] = group["bridge_ports"]["declared"]
    manifest["groups"][args.group] = group
    save_manifest(manifest)

    log("[6/7] 重载: Verge 重新激活 → TetherPool 重启")
    if args.restart_verge:
        restart_verge_app()
    else:
        try:
            log("      ⏸ 请在 Clash Verge 里重新激活当前配置, 然后回车继续...")
            input()
        except EOFError:
            log("      [-] 非交互环境且未指定 --restart-verge, 中止 (重载未完成)")
            return 1
    restart_tetherpool()

    rc, _ = realize_group(manifest, args.group, declared)
    if rc != 0:
        return rc
    return cmd_verify(argparse.Namespace(group=args.group, load=10))


def realize_group(manifest: dict, gname: str, declared: list[int]) -> tuple[int, bool]:
    """实现端口映射: 探测声明端口出口 IP ↔ 节点 exit_ip 匹配, 漂移时回写 manifest+nodes.yaml.

    返回 (rc, changed): rc 0=一致或已校正, 2=无法唯一匹配(需人工); changed=是否发生回写.
    """
    group = manifest["groups"][gname]
    count = len(group["nodes"])
    time.sleep(5)
    live = listening_ports()
    up = [p for p in declared if p in live]
    if len(up) != count:
        log(f"      ⚠️ listener 在位 {len(up)}/{count} — 缺失部分需 Verge 重新激活后重跑 heal")
        return 2, False

    exits = pmap(probe_bridge_exit, declared, workers=10)
    ip_to_idx: dict[str, int] = {}
    ambiguous = set()
    for n in group["nodes"]:
        eip = n.get("exit_ip", "")
        if eip in ip_to_idx:
            ambiguous.add(eip)
        ip_to_idx[eip] = n["idx"]

    mapping: dict[int, int] = {}
    unknown = []
    for port, eip in zip(declared, exits):
        if not eip or eip not in ip_to_idx or eip in ambiguous:
            unknown.append((port, eip))
            continue
        mapping[ip_to_idx[eip]] = port
    if unknown or len(mapping) != count:
        log(f"      ❌ 端口↔节点无法唯一匹配 (未识别: {unknown[:3]}...), 需人工核对订阅出口")
        return 2, False

    order_changed = any(mapping[n["idx"]] != declared[i] for i, n in enumerate(group["nodes"]))
    if not order_changed:
        log(f"      ✓ 桥接段 {declared[0]}-{declared[-1]} 全部在位且映射与声明一致")
        return 0, False

    # 漂移: 回写 realized_map + nodes.yaml 端口, 重启 TetherPool
    log(f"      ⚠️ 端口映射漂移, 回写 realized_map: {mapping}")
    group["bridge_ports"]["realized_map"] = {str(idx): port for idx, port in mapping.items()}
    save_manifest(manifest)
    with open(NODES_YAML, encoding="utf-8") as _f:
        ny = yaml_safe_load(_f) or {}
    tnames = tether_names(group)
    by_name = {n.get("name"): n for n in ny.get("nodes", [])}
    for tname, n in zip(tnames, group["nodes"]):
        entry = by_name.get(tname)
        if entry:
            entry["port"] = mapping[n["idx"]]
    atomic_write_text(NODES_YAML, yaml_safe_dump(ny, allow_unicode=True, sort_keys=False, width=200))
    restart_tetherpool()
    log("      ✓ realized_map + nodes.yaml 已校正, TetherPool 已重启")
    return 0, True


# ---------------------------------------------------------------- heal

def cmd_heal(args):
    manifest = load_manifest()
    gname = args.group
    group = manifest["groups"][gname]
    kind = group_kind(group)
    standalone = kind == "standalone"
    mesh = kind == "mesh"
    fixed = []

    # standalone/mesh 组不进 Verge: 跳过宿主脚本恢复/重建与 Merge.yaml 镜像,
    # 只对齐 nodes.yaml (standalone 另有 realize 端口映射)。
    js_skip_reason = None
    if standalone:
        js_skip_reason = "standalone 桥核组 — 无 Verge 注入, 跳过 Script.js/Merge.yaml"
    elif mesh:
        js_skip_reason = "mesh 宿主机组 — mesh IP 直连, 跳过 Script.js/Merge.yaml"
    elif not SCRIPT_JS.exists():
        baks = sorted(VERGE_DIR.joinpath("profiles").glob("Script.js.bak-*"))
        if baks:
            import shutil
            log(f"[heal] Script.js 缺失 — 从最新备份恢复宿主脚本: {baks[-1].name}")
            shutil.copy2(baks[-1], SCRIPT_JS)
            fixed.append("Script.js restore")
        else:
            js_skip_reason = ("Script.js 缺失且无备份 (profiles/Script.js.bak-*) — "
                              "请先恢复宿主脚本(含 main/ensureHomeMeshNode 锚点)再重跑 heal")

    script = None if standalone or mesh else read_script()
    drift = [] if standalone or mesh else js_block_drift(gname, group, script)
    js_rebuilt = False
    if js_skip_reason is None and (drift or args.force_js):
        log(f"[heal] 重建 Script.js 托管块 (漂移: {drift[:4] if drift else 'force'})")
        bak = backup(SCRIPT_JS, f"heal-{gname}")
        try:
            script = upsert_js_block(script, gname, gen_group_js(gname, group))
            script = upsert_main_call(script, manifest)
        except RuntimeError as e:
            log(f"[heal] ❌ Script.js 重建失败: {e} — 请恢复宿主脚本后重跑 heal")
            js_skip_reason = str(e)
        else:
            atomic_write_text(SCRIPT_JS, script)
            js_check_or_rollback(SCRIPT_JS, bak)
            fixed.append("Script.js")
            js_rebuilt = True
    if js_skip_reason:
        log(f"[heal] ⚠️ 跳过 JS 重建: {js_skip_reason}")

    # 重启 Verge 使重建后的托管块进入渲染 (此前参数只在 cmd_import 生效, heal 静默忽略)
    if js_rebuilt and getattr(args, "restart_verge", False):
        restart_verge_app()

    with open(NODES_YAML, encoding="utf-8") as _f:
        ny = yaml_safe_load(_f) or {}
    by_name = {n.get("name"): n for n in ny.get("nodes", [])}
    tnames = tether_names(group)
    ports = mesh_ports(group) if mesh else realized_ports(group)
    if mesh:
        # mesh 组: 按 mesh_expected_entry 全字段对齐 (与 L3 共用 mesh_yaml_drift,
        # 无条件写入 —— manifest 移除 probe_url 等字段时 yaml 同步清空)。
        expected_entries = [mesh_expected_entry(group, i) for i in range(len(group["nodes"]))]
        need_node_fix = any(
            (e := by_name.get(x["name"])) is None or mesh_yaml_drift(x, e)
            for x in expected_entries)
        if need_node_fix:
            log("[heal] 对齐 nodes.yaml (mesh: 全字段对齐 + 多余键清除, manifest 为权威源)")
            backup(NODES_YAML, f"heal-{gname}")
            for x in expected_entries:
                entry = by_name.get(x["name"])
                if entry is None:
                    ny["nodes"].append(dict(x))
                else:
                    for f in list(entry.keys()):
                        if f != "name" and f not in x:
                            del entry[f]  # 多余键清除 (如已移除的 probe_url)
                    for f, v in x.items():
                        if f != "name":
                            entry[f] = v
            atomic_write_text(NODES_YAML, yaml_safe_dump(ny, allow_unicode=True, sort_keys=False, width=200))
            fixed.append("nodes.yaml")
    else:
        need_node_fix = any(
            (n := by_name.get(t)) is None or n.get("port") != p or n.get("relay_mode") != "direct_only"
            for t, p in zip(tnames, ports))
        node_region = {n["idx"]: n.get("region") for n in group["nodes"] if n.get("region")}
        if not need_node_fix and node_region:
            # 节点级 region 覆盖组默认时, 还要比对 region 本身 (standalone/多地区组)
            need_node_fix = any(
                (e := by_name.get(t)) is not None
                and e.get("region") != node_region.get(group["nodes"][i]["idx"], group["region"])
                for i, (t, _p) in enumerate(zip(tnames, ports)))
        if need_node_fix:
            log("[heal] 对齐 nodes.yaml (端口/relay_mode/region)")
            backup(NODES_YAML, f"heal-{gname}")
            for i, (t, p) in enumerate(zip(tnames, ports)):
                entry = by_name.get(t)
                expected_region = node_region.get(group["nodes"][i]["idx"], group["region"])
                if entry is None:
                    ny["nodes"].append({"name": t, "host": "127.0.0.1", "port": p,
                                        "protocol": "socks5h", "region": expected_region,
                                        "egress_type": "clash_proxy", "tags": group["tags"] + ["pipeline"],
                                        "weight": 100, "tier": group["tier"], "relay_mode": "direct_only"})
                else:
                    entry["port"] = p
                    entry["relay_mode"] = "direct_only"
                    if node_region:
                        entry["region"] = expected_region
            atomic_write_text(NODES_YAML, yaml_safe_dump(ny, allow_unicode=True, sort_keys=False, width=200))
            fixed.append("nodes.yaml")

    if not standalone and not mesh:
        with open(MERGE_YAML, encoding="utf-8") as _f:
            merge = yaml_safe_load(_f) or {}
        have_insurance = {str(l.get("proxy")) for l in merge.get("listeners", [])}
        missing_insurance = [n["name"] for n in group["nodes"] if n["name"] not in have_insurance]
        if missing_insurance:
            log("[heal] 补 Merge.yaml 重建镜像 listeners")
            backup(MERGE_YAML, f"heal-{gname}")
            ports_decl = declared_ports(group)
            new_ls = [{"name": f"pipe-{gname}-{i+1:03d}", "type": "socks",
                       "port": ports_decl[i], "listen": "127.0.0.1", "proxy": n["name"]}
                      for i, n in enumerate(group["nodes"]) if n["name"] not in have_insurance]
            merge["listeners"] = (merge.get("listeners") or []) + new_ls
            atomic_write_text(MERGE_YAML, yaml_safe_dump(merge, allow_unicode=True, sort_keys=False))
            fixed.append("Merge.yaml")

    if fixed:
        if args.yes or (sys.stdin.isatty() and input("应用 TetherPool 重启? [y/N] ").lower() == "y"):
            restart_tetherpool()
            fixed.append("TetherPool restart")
        else:
            log("[heal] ⚠️ 未重启 TetherPool — 网关注册表仍是旧快照, 需手动 start.sh restart")

    if args.realize and not mesh:
        rc_r, changed = realize_group(manifest, gname, declared_ports(group))
        if changed:
            fixed.append("realize(端口映射回写)")
        if rc_r != 0:
            log("[heal] ❌ realize 未能唯一匹配端口映射, 需人工核对")
            return 2

    if mesh:
        # mesh 组无本地 listener: 直接远端拨测给出健康概况 (L5b 由 TetherPool prober 负责)
        dead = [x["name"] for x in [mesh_expected_entry(group, i) for i in range(len(group["nodes"]))]
                if not socks5_probe_dial(x["host"], x["port"])[0]]
        if dead:
            log(f"[heal] ⚠️ mesh 宿主拨测失败 {len(dead)}/{len(ports)}: {dead[:4]} — "
                f"检查宿主机 sing-box-native 服务与防火墙")
    else:
        live = listening_ports()
        ports_up = [p for p in ports if p in live]
        if len(ports_up) != len(ports):
            if standalone:
                log(f"[heal] ⚠️ 桥核 listener 缺失 {len(ports) - len(ports_up)} 个 — "
                    f"检查桥核进程 (start.sh status / logs/teleapi-bridge.log)")
            else:
                log(f"[heal] ⚠️ Verge 底座 listener 缺失 {len(ports) - len(ports_up)} 个 — "
                    f"需在 Clash Verge 重新激活配置后重跑 heal")
                if args.restart_verge:
                    restart_verge_app()
    rc = cmd_check(argparse.Namespace())
    log(("[heal] 已修复: " + ", ".join(fixed)) if fixed else "[heal] 无需修复")
    return rc


# ---------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(description="TetherPool × 3x-ui 节点接入流水线")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_imp = sub.add_parser("import", help="新增节点组全流程")
    p_imp.add_argument("source", help="订阅 url 或本地 yaml")
    p_imp.add_argument("--group", required=True)
    p_imp.add_argument("--region", required=True)
    p_imp.add_argument("--tier", default="standard", choices=["standard", "premium"])
    p_imp.add_argument("--prefix", default=None, help="mihomo 节点名前缀")
    p_imp.add_argument("--url-test-group", default=None)
    p_imp.add_argument("--relay-node", default=None, help="固定中转节点名 (dialer-proxy 直指, 不建组)")
    p_imp.add_argument("--inject-into-groups", nargs="*", default=["PROXY", "AUTO"],
                       help="节点注入的现有组名列表")
    p_imp.add_argument("--legacy-groups-cleanup", nargs="*", default=[],
                       help="需清理的历史遗留组名")
    p_imp.add_argument("--replace", action="store_true")
    p_imp.add_argument("--dry-run", action="store_true")
    p_imp.add_argument("--restart-verge", action="store_true")
    p_imp.set_defaults(func=cmd_import)

    p_chk = sub.add_parser("check", help="五方一致性审计")
    p_chk.set_defaults(func=cmd_check)

    p_ver = sub.add_parser("verify", help="数据面实测")
    p_ver.add_argument("--group", required=True)
    p_ver.add_argument("--load", type=int, default=0)
    p_ver.set_defaults(func=cmd_verify)

    p_heal = sub.add_parser("heal", help="漂移修复(含凭据轮换)")
    p_heal.add_argument("--group", required=True)
    p_heal.add_argument("--yes", action="store_true")
    p_heal.add_argument("--force-js", action="store_true")
    p_heal.add_argument("--realize", action="store_true",
                        help="探测实际端口↔节点映射并回写 (出口 IP 漂移时使用)")
    p_heal.add_argument("--restart-verge", action="store_true")
    p_heal.set_defaults(func=cmd_heal)

    args = ap.parse_args()
    sys.exit(args.func(args))


if __name__ == "__main__":
    main()
