"""
api/routes_export.py - Binding epoch, grok2api/clash export, and OpenMetrics routes.

No `api.server` import: `build_export_router(state)` reads `storage`,
`metrics_collector`, `_EXPORT_CHANGES_CAP`, `_EXPORT_RELAY_HOST`, and
`_EXPORT_RELAY_PORT` dynamically from `state` per request.
"""

import os
import sys
import urllib.parse
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from fastapi import APIRouter, Depends, Query, Response
from fastapi.responses import PlainTextResponse

from api import clash_export_cache
from core.auth_utils import derive_export_password
from core.export_selector import (
    SHARE_ALLOW_TAG,
    SHARE_DENY_TAG,
    SelectionConfig,
    export_score as _selector_export_score,
    fault_domain_of,
    is_residential_node,
)
from core.models import ProxyNode
from core.storage_base import canonical_region

_REPO_SHARED = Path(__file__).resolve().parents[2] / "shared"
_DEPLOY_ROOT = Path(__file__).resolve().parents[1]
for _cand in (_REPO_SHARED, _DEPLOY_ROOT):
    if _cand.is_dir() and str(_cand) not in sys.path:
        sys.path.insert(0, str(_cand))

try:
    from mango_shared.region import REGION_ZH_NAMES, iso_to_flag, region_display_tag
except ImportError:  # standalone fallback mirroring shared/mango_shared/region.py
    REGION_ZH_NAMES: Dict[str, str] = {
        "hk": "香港", "tw": "台湾", "mo": "澳门", "jp": "日本", "sg": "新加坡", "kr": "韩国",
        "us": "美国", "us-west": "美国-美西", "us-east": "美国-美东", "us-central": "美国-美中",
        "us-w": "美国-美西", "us-e": "美国-美东", "us-c": "美国-美中",
        "de": "德国", "nl": "荷兰", "gb": "英国", "uk": "英国", "fr": "法国", "it": "意大利",
        "es": "西班牙", "pt": "葡萄牙", "pl": "波兰", "ch": "瑞士", "se": "瑞典", "no": "挪威",
        "fi": "芬兰", "dk": "丹麦", "ie": "爱尔兰", "at": "奥地利", "be": "比利时", "cz": "捷克",
        "ro": "罗马尼亚", "hu": "匈牙利", "gr": "希腊", "bg": "保加利亚", "lt": "立陶宛",
        "lv": "拉脱维亚", "ee": "爱沙尼亚", "sk": "斯洛伐克", "si": "斯洛文尼亚", "hr": "克罗地亚",
        "al": "阿尔巴尼亚", "rs": "塞尔维亚", "ba": "波黑", "me": "黑山", "mk": "北马其顿",
        "lu": "卢森堡", "is": "冰岛", "md": "摩尔多瓦", "ua": "乌克兰", "ru": "俄罗斯", "eu": "欧洲",
        "id": "印尼", "th": "泰国", "vn": "越南", "my": "马来西亚", "ph": "菲律宾", "in": "印度",
        "bd": "孟加拉", "pk": "巴基斯坦", "kh": "柬埔寨", "la": "老挝", "mm": "缅甸",
        "lk": "斯里兰卡", "np": "尼泊尔",
        "ca": "加拿大", "mx": "墨西哥", "br": "巴西", "ar": "阿根廷", "cl": "智利", "co": "哥伦比亚",
        "pe": "秘鲁", "ve": "委内瑞拉", "ec": "厄瓜多尔", "gt": "危地马拉", "py": "巴拉圭",
        "pa": "巴拿马", "cr": "哥斯达黎加", "uy": "乌拉圭",
        "au": "澳大利亚", "nz": "新西兰", "tr": "土耳其", "il": "以色列", "ae": "阿联酋",
        "sa": "沙特", "kz": "哈萨克斯坦", "za": "南非", "ke": "肯尼亚", "ly": "利比亚",
        "eg": "埃及", "ng": "尼日利亚", "ma": "摩洛哥", "cm": "喀麦隆", "cn": "中国",
        "global": "全球", "misc": "其他", "unknown": "其他",
    }

    def iso_to_flag(iso2: Optional[str]) -> str:
        if not iso2 or not isinstance(iso2, str):
            return ""
        code = iso2.strip().upper()
        if len(code) != 2 or not code.isascii() or not code.isalpha():
            return ""
        return "".join(chr(0x1F1E6 + (ord(ch) - ord("A"))) for ch in code)

    def region_display_tag(region: Optional[str]) -> str:
        canon = canonical_region(region) or "global"
        if canon == "global":
            return "🌐 全球"
        if canon in ("misc", "unknown"):
            return "🌐 其他"
        if canon == "eu":
            return "🇪🇺 欧洲"
        iso2 = (
            "us" if canon.startswith("us-")
            else ("gb" if canon == "uk"
                  else (canon if len(canon) == 2 and canon.isascii() and canon.isalpha() else ""))
        )
        flag = iso_to_flag(iso2) or "🌐"
        zh = REGION_ZH_NAMES.get(canon) or canon.upper()
        return f"{flag} {zh}"

# Clash 客户端订阅导出 (2026-12-03, mihomo-suite ip-pool-import.py 消费):
# 每次拉取都应得到同一批"最优节点"的稳定视图, 因此排序必须确定性 ——
# score 降序为主键, name 升序做同分 tie-break。默认上限 _EXPORT_CLASH_DEFAULT_LIMIT
# 控制注入 clash 站的节点规模; 0 节点是正常的池级状态 (如刷新轮探活失败),
# 上游空载荷语义由调用方 (HTTP 200 + count=0) 自行处理, 不视为服务端错误。
# 🔴 2026-12-04 口径裁定 (用户): 导出排序不用 provenance —— 自建/原生节点用户
# 自行维护, clash 订阅只看 延迟+稳定性+出口验真-欺诈 (归一化 0-100, 见
# IPQualityEvaluator.export_score)。池内 quality_score (含 provenance) 仅供
# 分池/绑定消费, 两套分数严禁混用。
_EXPORT_CLASH_DEFAULT_LIMIT = SelectionConfig.limit
_EXPORT_CLASH_MAX_LIMIT = 2000
# 2026-12-10 §114 (用户口径): 70 -> 65。export_score 把延迟量化成档 —— <=700ms 得
# 83, 700ms~5s 一律 67; 70 这个门槛正好卡在 83/67 档之间, 于是所有海外节点 (到
# tebi 的 RTT 就 >700ms) 永远不可导出, 按 region 拉取 (region=us-east 等) 恒为
# 0 成员。65 只放开 67 档: 83 档的排序与成员完全不变, 全局 limit=30 名单仍按
# score 排序, 不会膨胀; 实际变化只落在按 region 过滤的消费方。
# 单源约定: 该值与 SelectionConfig.min_score 必须一致 (clash_export_cache.DEFAULT_KEY
# 也由它派生), 因此这里直接取 dataclass 默认值, 不再重复字面量 —— 重复字面量
# 正是缓存键与路由默认值分裂的原因。
_EXPORT_CLASH_DEFAULT_MIN_SCORE = SelectionConfig.min_score


def _format_display_name(node: ProxyNode) -> str:
    prefix = region_display_tag(node.region)
    if is_residential_node(node):
        return f"{prefix} · 🏠家宽 · {node.name}"
    return f"{prefix} · {node.name}"


def _encode_pinned_node(name: str) -> str:
    """dunder pinned 凭据编码契约 (2026-12-04): quote 全量转义 + `_`→%5F。

    编码值内不含字面 `_` 与 `__`, 网关 parse_proxy_credentials 按
    `__`/`node_` 前缀切分时, 含 `__`/`%`/空格/`_` 的节点名不会被提前截断;
    网关侧对 pinned_node 做 unquote 还原 (导出↔网关双向契约)。"""
    return urllib.parse.quote(name, safe="").replace("_", "%5F")


def _clash_export_key(n: ProxyNode) -> int:
    """消费侧评分: 无 provenance, 单源 core.export_selector.export_score。"""
    return _selector_export_score(n)


def _binding_reason_breakdown(changes) -> Dict[str, int]:
    breakdown: Dict[str, int] = {}
    for change in changes:
        breakdown[change.reason] = breakdown.get(change.reason, 0) + 1
    return breakdown


def build_export_router(
    state: Any,
    auth_dependency: Optional[Callable[[str], Callable[..., None]]] = None,
) -> APIRouter:
    router = APIRouter()
    share_summary_deps = [Depends(auth_dependency("agent"))] if auth_dependency is not None else []

    @router.get("/v1/bindings/epoch")
    def get_bindings_epoch(service: str = Query("default", min_length=1)):
        """
        R5(b): current monotonic binding epoch for a service.

        Downstreams poll this cheaply; when `epoch` differs from the value they last
        reconciled they pull `GET /v1/export/grok2api?since_epoch=N` for the delta.
        This replaces "import once and trust it forever", the pattern that let 511
        grok2api accounts keep dialling mesh-nl after the host was gone.
        """
        info = state.storage.get_binding_epoch(service)
        if info is None:
            return {"service": service, "epoch": 0, "changed_at": None, "last_change_reason": None}
        return info

    @router.get("/v1/export/grok2api")
    def export_grok2api(
        since_epoch: Optional[int] = Query(
            None, ge=0,
            description="When set, return only the bindings that moved after this epoch"
        )
    ):
        """Export healthy nodes formatted for grok2api egress node injection.

        With `since_epoch=N` the response carries only accounts whose binding moved since epoch
        N (mapped to their *current* node, not the intermediate hop) plus the current epoch, so
        a downstream can reconcile incrementally instead of doing a one-time static import.
        """
        storage = state.storage
        if since_epoch is not None:
            service = "grok2api"
            snapshot = storage.get_binding_delta_snapshot(
                service, since_epoch, state._EXPORT_CHANGES_CAP
            )
            changes = snapshot["changes"]
            # 末条变更定归属 (2026-11-22 review P1): 同账号在本页内可同时出现 move 与
            # delete 行 (先 rebind 后配额回收), 若按"先到先得"去重, delete-after-move
            # 会让下游保留幽灵绑定。变更流按 epoch,id 升序, 每账号取末条决定归属。
            final_by_account: Dict[str, object] = {}
            for change in changes:
                final_by_account[change.account_id] = change
            assignments = {}
            deletions = []
            for acc, change in final_by_account.items():
                if change.to_node is None:
                    deletions.append(acc)
                    continue
                alloc = snapshot["allocations"].get(acc)
                node = snapshot["nodes"].get(alloc["node_name"]) if alloc else None
                if not node:
                    deletions.append(acc)
                    continue
                assignments[acc] = {
                    "name": node.name,
                    "url": f"socks5://{node.host}:{node.port}",
                    "region": node.region,
                    "egress_type": node.egress_type,
                    "exit_ip": node.exit_ip or ""
                }
            nodes = []
            seen_nodes = set()
            for assignment in assignments.values():
                if assignment["name"] not in seen_nodes:
                    seen_nodes.add(assignment["name"])
                    nodes.append(assignment)
            return {
                "count": len(assignments),
                "truncated": snapshot["truncated"],
                "has_more": snapshot["has_more"],
                # 四轮 review S3: since_epoch 早于保留窗 (下游离线超过 prune 保留期)
                # 时 delta 为空但游标会静默跳到 current_epoch —— 这里显式告知下游
                # 必须全量冷启动 (不带 since_epoch 重拉) 重建镜像, 不可信任空 delta。
                "gap": snapshot["gap"],
                "nodes": nodes,
                "assignments": assignments,
                "deletions": deletions,
                "epoch": snapshot["epoch"],
                "since_epoch": since_epoch,
                "changed_at": snapshot["changed_at"],
                "last_change_reason": changes[-1].reason if changes else None,
                "reason_breakdown": _binding_reason_breakdown(changes),
            }

        nodes = storage.list_nodes(status="healthy")
        if not nodes:
            nodes = storage.list_nodes()  # fallback

        egress_nodes = []
        for n in nodes:
            egress_nodes.append({
                "name": n.name,
                "url": f"socks5://{n.host}:{n.port}",
                "region": n.region,
                "egress_type": n.egress_type,
                "exit_ip": n.exit_ip or ""
            })
        return {"count": len(egress_nodes), "nodes": egress_nodes}

    @router.get("/v1/export/clash")
    def export_clash(
        response: Response,
        limit: int = Query(_EXPORT_CLASH_DEFAULT_LIMIT, ge=0, le=_EXPORT_CLASH_MAX_LIMIT,
                           description="Max nodes returned (0 = all qualified up to 2000; best-score first)"),
        min_score: int = Query(_EXPORT_CLASH_DEFAULT_MIN_SCORE, ge=0, le=100,
                               description="Minimum export_score (provenance-free) to be exported"),
        region: Optional[str] = Query(None, max_length=64, description="Optional exact region filter"),
        mode: Optional[str] = Query(None, pattern="^(default|share)$", description="Export profile ('share' excludes native VPS and warp_ipv6, enforces per-source and per-region balance)"),
    ):
        """Export one cached generation of pinned relay Clash entries.

        Consumers (ip-pool-import.py) poll this and mirror it into their Clash
        configs. Membership is chosen by `core.export_selector` (quality order,
        endpoint/exit-IP dedupe, CN exclusion, per-fault-domain cap, bounded
        newcomer budget) and frozen once per probe sweep by
        `api.clash_export_cache` — polls inside one generation return the same
        members, so the consumer stops rewriting its config on every poll.

        `limit`/`min_score`/`region` keep their old meaning; non-default values
        build their own generation (lazily, at most 16 cached). `count` may be
        lower than the generation size if a member stopped being servable
        mid-generation; the next sweep decides replacements.

        2026-12-05 起 pinned 中继契约 (§83): 设 IP_POOL_EXPORT_RELAY_HOST 后,
        每条导出改写为 type=http / server=<relay host>:<relay port> 的网关入口,
        username=clash-export__node_<quote(名)+_%5F> 钉住凭据; 真实出口 password
        由可信 importer 从 /etc/ip-pool-secrets.env 本地注入 (不随 API 传输)。
        pinned 请求在网关 fail-closed 503, 绝不替换出口 —— 消费方无需也不允许
        直连节点原 server (原 server 可能仅 mesh 内可达)。
        """
        response.headers["X-Contract-Version"] = "clash-export.v1"
        snapshot = clash_export_cache.get_export(
            state, limit=limit, min_score=min_score, region=region, mode=mode,
        )
        relay_host = state._EXPORT_RELAY_HOST
        relay_port = state._EXPORT_RELAY_PORT
        export_secret = (
            getattr(state, "_EXPORT_SECRET", "")
            or os.environ.get("GATEWAY_EXPORT_SECRET", "")
        ).strip()
        proxies = []
        for n in snapshot.nodes:
            server_addr = n.host
            port_num = n.port
            proxy_type = "socks5"
            username_val = None
            password_val = None
            auth_scope = None
            udp_val = True

            if relay_host:
                # 改写为中继网关出口: server 指向 relay host (如 tebi mesh IP),
                # port 指向网关 :9101, type=http (网关入站协议), 用户名是纯路由
                # 元数据 (dunder node_ 钉住凭据, 节点名经 _encode_pinned_node 编码)。
                # 密码绝不出口 (2026-12-04 口径): 导出体永不含主 GATEWAY_PASSWORD,
                # 当配置 GATEWAY_EXPORT_SECRET 时派生每节点仅限 pinned_node 出口的
                # HMAC 限权口令 `exp_*` (不可越权路由或写入绑定)。
                server_addr = relay_host
                port_num = relay_port
                proxy_type = "http"
                username_val = f"clash-export__node_{_encode_pinned_node(n.name)}"
                udp_val = False
                if export_secret:
                    password_val = derive_export_password(export_secret, n.name)
                    auth_scope = "pinned_export"

            proxy_entry = {
                "name": n.name,
                "display_name": _format_display_name(n),
                "type": proxy_type,
                "server": server_addr,
                "port": port_num,
                "udp": udp_val,
                "score": _clash_export_key(n),
                "region": n.region,
                "tier": n.tier,
                # 出口画像 (2026-12-10 §108): 消费方可据此本地复盘/分组, 不必再拉
                # /v1/nodes 全表; 均为导出时快照, 不随请求实时刷新。
                "egress_type": n.egress_type,
                "exit_ip": n.exit_ip or "",
                "fault_domain": fault_domain_of(n),
                "status": n.status,
                "latency_ms": n.latency_ms,
                "residential": is_residential_node(n),
            }
            if username_val:
                proxy_entry["username"] = username_val
            if password_val:
                proxy_entry["password"] = password_val
            if auth_scope:
                proxy_entry["auth_scope"] = auth_scope
            proxies.append(proxy_entry)
        return {
            "count": len(proxies),
            "truncated": snapshot.truncated,
            "total_qualified": snapshot.qualified,
            "min_score": min_score,
            "limit": limit,
            # 代际元数据 (2026-12-10 §108): generation 单调递增, membership_hash
            # 是成员名集的稳定指纹 —— 消费方比对 hash 即可跳过整轮写盘,
            # 无需再靠 diff 推断"这轮有没有变"。
            "generation": snapshot.generation,
            "generated_at": clash_export_cache.generated_at(snapshot.created_at),
            "membership_hash": snapshot.membership_hash,
            "eligible": snapshot.eligible,
            "composition": snapshot.composition,
            "proxies": proxies,
        }

    @router.get("/v1/export/clash/share-summary", dependencies=share_summary_deps)
    def export_clash_share_summary(
        limit: int = Query(_EXPORT_CLASH_DEFAULT_LIMIT, ge=0, le=_EXPORT_CLASH_MAX_LIMIT),
        min_score: int = Query(_EXPORT_CLASH_DEFAULT_MIN_SCORE, ge=0, le=100),
    ):
        """Non-secret governance summary for mode=share export and override tags."""
        snapshot = clash_export_cache.get_export(
            state, limit=limit, min_score=min_score, region=None, mode="share",
        )
        regions: Dict[str, int] = {}
        members = []
        for n in snapshot.nodes:
            canon = canonical_region(n.region) or "global"
            regions[canon] = regions.get(canon, 0) + 1
            members.append({
                "name": n.name,
                "display_name": _format_display_name(n),
                "region": canon,
                "score": _clash_export_key(n),
                "latency_ms": n.latency_ms,
                "status": n.status,
                "egress_type": n.egress_type,
                "residential": is_residential_node(n),
            })
        all_nodes = state.storage.list_nodes()
        share_allow_nodes = sorted(
            n.name for n in all_nodes
            if SHARE_ALLOW_TAG in {str(t).strip().lower() for t in (n.tags or []) if t}
        )
        share_deny_nodes = sorted(
            n.name for n in all_nodes
            if SHARE_DENY_TAG in {str(t).strip().lower() for t in (n.tags or []) if t}
        )
        return {
            "count": len(members),
            "generation": snapshot.generation,
            "membership_hash": snapshot.membership_hash,
            "regions": regions,
            "share_allow_nodes": share_allow_nodes,
            "share_deny_nodes": share_deny_nodes,
            "members": members,
        }

    @router.get("/metrics", response_class=PlainTextResponse)
    def get_metrics():
        """Prometheus OpenMetrics exporter with low-cardinality labels"""
        return PlainTextResponse(
            content=state.metrics_collector.generate_metrics(),
            media_type="text/plain; version=0.0.4; charset=utf-8"
        )

    return router
