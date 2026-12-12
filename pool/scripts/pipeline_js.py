"""
scripts/pipeline_js.py - Clash Verge Script.js 托管块生成、幂等注入、解析与漂移检测.

Pure move from scripts/node_pipeline.py (zero node_pipeline import).
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

BLOCK_BEGIN = "// >>> NODE-PIPELINE:{group}:v1"
BLOCK_END = "// <<< NODE-PIPELINE:{group}:v1"
MAIN_BEGIN = "// >>> NODE-PIPELINE:main-call:v1"
MAIN_END = "// <<< NODE-PIPELINE:main-call:v1"
# 注入 mihomo 的白名单字段(其余 manifest 内部字段如 idx/exit_ip 不得外泄到运行时配置)
PROXY_FIELDS = ("name", "type", "server", "port", "username", "password", "udp")


def _default_log(msg: str) -> None:
    print(msg, flush=True)


def js_check_or_rollback(
    path: Path,
    bak: Path | None,
    *,
    _log_fn=None,
    _run_fn=None,
    _which_fn=None,
):
    """node --check 失败则从备份回滚并抛错 (防止坏 JS 部署到 Verge).

    宿主没有 node 时 (如只跑 TetherPool 控制面的 Linux VPS, Verge/Script.js
    是 Mac 侧的资源) 语法校验无从谈起, 跳过即可 — 不能让一次无害的部署
    在文件已落盘后因为缺解释器而崩溃 (2026-11-12 huawei-vps 部署实测)。
    """
    log_fn = _default_log if _log_fn is None else _log_fn
    run_fn = subprocess.run if _run_fn is None else _run_fn
    which_fn = shutil.which if _which_fn is None else _which_fn
    if which_fn("node") is None:
        log_fn("  [js-check] ⚠️ 宿主无 node, 跳过语法校验 (非 Verge 宿主属预期)")
        return
    r = run_fn(["node", "--check", str(path)], capture_output=True, text=True)
    if r.returncode != 0:
        if bak and bak.exists():
            bak.replace(path)  # 回滚(备份文件转移回原位)
        else:
            # 2026-11-19 review P2: 首次部署 (无备份可回滚) 时必须撤销本次写入,
            # 否则坏 JS 留在 Verge profiles 里让整个 profile 加载失败
            path.unlink(missing_ok=True)
            log_fn("  [js-check] 无历史备份 (首次部署) — 已撤销本次写入 (unlink)")
        raise RuntimeError(f"node --check 失败, 已回滚: {r.stderr[:300]}")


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
    if (group.get("bridge_core") or {}).get("type") in ("standalone-mihomo", "static-standalone-mihomo"):
        return "standalone"
    if group.get("kind") == "mesh":
        return "mesh"
    return "verge"


def gen_main_call_js(manifest: dict, *, _group_kind_fn=None) -> str:
    # standalone/mesh 组没有 ensureNPGroup_<name> 函数, 主调用块绝不能引用它
    # (否则 JS ReferenceError 使整个宿主脚本失效, 连带 pigeonw 等受管组全灭)。
    kind_fn = group_kind if _group_kind_fn is None else _group_kind_fn
    calls = "\n".join(
        f"  ensureNPGroup_{gname}(config);" for gname, g in manifest["groups"].items()
        if isinstance(g, dict) and kind_fn(g) == "verge")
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


def upsert_main_call(script: str, manifest: dict, *, _gen_main_call_fn=None) -> str:
    script = strip_managed(script, MAIN_BEGIN, MAIN_END)
    gen_fn = gen_main_call_js if _gen_main_call_fn is None else _gen_main_call_fn
    block = gen_fn(manifest)
    anchor = "  ensureHomeMeshNode(config);"
    if anchor in script:
        return script.replace(anchor, block + "\n" + anchor, 1)
    raise RuntimeError("main() 注入锚点缺失(ensureHomeMeshNode)")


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
