"""Admin-only BFF client proxying IP-Pool control-plane operations from loopback API.

Security boundary:
- Communicates only with the local IP-Pool HTTP control plane (`http://127.0.0.1:9100`).
- Never reads or opens IP-Pool's secrets files directly.
- Never echoes bearer tokens or upstream subscription secrets back to callers.
"""

from __future__ import annotations

import copy
import json
import logging
import math
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote, urlencode, urlsplit

_SHARED_ROOT = Path(__file__).resolve().parents[2] / "shared"
if _SHARED_ROOT.is_dir() and str(_SHARED_ROOT) not in sys.path:
    sys.path.insert(0, str(_SHARED_ROOT))

LOGGER = logging.getLogger("mango-share.pool-admin")

try:
    from mango_shared.region import canonical_region
except ImportError as exc:  # deployed legacy share tarballs have no monorepo sibling
    LOGGER.warning(
        "mango-share pool_admin: shared region library unavailable; "
        "using legacy canonical_region fallback: %s",
        exc,
    )

    def canonical_region(value: Optional[str]) -> str:
        return (value or "").strip().lower()

try:  # package import (`src.pool_admin`)
    from . import pool_feed
    from . import share_constants as _sh
    from . import usage_outbox
except ImportError:  # top-level import (`sys.path` includes `src/`)
    import pool_feed
    import share_constants as _sh  # noqa: F401
    import usage_outbox

_MAX_RESPONSE_BYTES = 8 * 1024 * 1024
_URL_REDACT_RE = re.compile(r"https?://[^\s'\"<>),]+", re.I)

_PUBLIC_CACHE_LOCK = threading.Lock()
_PUBLIC_SHOWCASE_TTL_S = 30.0
_PUBLIC_SHOWCASE_NEG_TTL_S = 5.0
_PUBLIC_TRENDS_TTL_S = 60.0
_PUBLIC_CACHE_MAX_ENTRIES = 32
_PUBLIC_SHOWCASE_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}
_PUBLIC_TRENDS_CACHE: Dict[Tuple[str, int], Tuple[float, Dict[str, Any]]] = {}
_PUBLIC_TREND_BUCKET_MAP: Dict[int, int] = {24: 60, 72: 180, 168: 360}
_PUBLIC_EXCLUDED_REGIONS = frozenset({"cn", "china"})

_PUBLIC_REGION_LABELS: Dict[str, str] = {
    "hk": "中国香港",
    "tw": "中国台湾",
    "mo": "中国澳门",
    "jp": "日本",
    "sg": "新加坡",
    "kr": "韩国",
    "us": "美国",
    "us-west": "美西",
    "us-east": "美东",
    "us-central": "美中",
    "us-w": "美西",
    "us-e": "美东",
    "us-c": "美中",
    "de": "德国",
    "nl": "荷兰",
    "gb": "英国",
    "uk": "英国",
    "fr": "法国",
    "ca": "加拿大",
    "au": "澳大利亚",
    "in": "印度",
    "id": "印尼",
    "th": "泰国",
    "vn": "越南",
    "my": "马来西亚",
    "ph": "菲律宾",
    "pl": "波兰",
    "it": "意大利",
    "es": "西班牙",
    "pt": "葡萄牙",
    "ch": "瑞士",
    "se": "瑞典",
    "no": "挪威",
    "fi": "芬兰",
    "dk": "丹麦",
    "ie": "爱尔兰",
    "at": "奥地利",
    "be": "比利时",
    "cz": "捷克",
    "ro": "罗马尼亚",
    "hu": "匈牙利",
    "gr": "希腊",
    "bg": "保加利亚",
    "lt": "立陶宛",
    "lv": "拉脱维亚",
    "ee": "爱沙尼亚",
    "sk": "斯洛伐克",
    "si": "斯洛文尼亚",
    "hr": "克罗地亚",
    "al": "阿尔巴尼亚",
    "rs": "塞尔维亚",
    "ba": "波黑",
    "me": "黑山",
    "mk": "北马其顿",
    "lu": "卢森堡",
    "is": "冰岛",
    "md": "摩尔多瓦",
    "bd": "孟加拉",
    "pk": "巴基斯坦",
    "kh": "柬埔寨",
    "la": "老挝",
    "mm": "缅甸",
    "lk": "斯里兰卡",
    "np": "尼泊尔",
    "tr": "土耳其",
    "ru": "俄罗斯",
    "ua": "乌克兰",
    "br": "巴西",
    "ar": "阿根廷",
    "mx": "墨西哥",
    "cl": "智利",
    "co": "哥伦比亚",
    "pe": "秘鲁",
    "ve": "委内瑞拉",
    "ec": "厄瓜多尔",
    "gt": "危地马拉",
    "py": "巴拉圭",
    "pa": "巴拿马",
    "cr": "哥斯达黎加",
    "uy": "乌拉圭",
    "za": "南非",
    "ke": "肯尼亚",
    "ly": "利比亚",
    "eg": "埃及",
    "ng": "尼日利亚",
    "ma": "摩洛哥",
    "ae": "阿联酋",
    "il": "以色列",
    "sa": "沙特",
    "kz": "哈萨克斯坦",
    "nz": "新西兰",
    "cm": "喀麦隆",
    "eu": "欧洲",
    "misc": "其他地区",
    "global": "全球",
}

_PUBLIC_EGRESS_LABELS: Dict[str, str] = {
    "clash_proxy": "高速代理节点",
    "warp_ipv6": "双栈云端出口",
    "direct": "直连骨干出口",
    "direct_vps": "直连骨干出口",
    "residential": "原生住宅出口",
}

_POOL_TO_SHARE_HEALTH = {
    "healthy": "alive",
    "degraded": "suspect",
    "half_open": "suspect",
    "dead": "dead",
    "disabled": "unmanaged",
    "unprobed": "unmanaged",
}


_FORBIDDEN_SUMMARY_KEYS = frozenset({
    "host",
    "port",
    "password",
    "username",
    "token",
    "private_key",
    "mesh_ip",
    "server",
    "public_key",
    "short_id",
    "uuid",
    "probe_url",
    "proxy_url",
    "new_proxy_url",
})


def _sanitize_backbone_summary(summary_data: Dict[str, Any]) -> Dict[str, Any]:
    """Strip any forbidden secret/topology keys from summary sub-structures."""
    bb = summary_data.get("backbone")
    if isinstance(bb, dict) and isinstance(bb.get("entries"), list):
        clean_entries = []
        for entry in bb["entries"]:
            if isinstance(entry, dict):
                clean_entries.append({
                    k: v for k, v in entry.items()
                    if k not in _FORBIDDEN_SUMMARY_KEYS
                })
        summary_data = {**summary_data, "backbone": {**bb, "entries": clean_entries}}
    return summary_data


def _redact_error(text: Any) -> str:
    return _URL_REDACT_RE.sub("https://***", str(text or "")).strip()[:300]


def _safe_float(value: Any, default: Optional[float] = None) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return default
    try:
        num = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return num if math.isfinite(num) else default


def _safe_int(value: Any, default: int = 0) -> int:
    if value is None or isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    try:
        num = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    if not math.isfinite(num):
        return default
    return int(num)


def _sanitize_latency_ms(value: Any, *, digits: int = 1) -> Optional[float]:
    if isinstance(value, str) and not value.strip():
        return None
    val = _safe_float(value, None)
    if val is None or val < 0.0:
        return None
    return round(val, digits)


def _sanitize_latency_series(raw_series: Any) -> List[Optional[float]]:
    if not isinstance(raw_series, list):
        return []
    return [_sanitize_latency_ms(item) for item in raw_series]


def _sanitize_rate_series(raw_series: Any) -> List[float]:
    if not isinstance(raw_series, list):
        return []
    out: List[float] = []
    for item in raw_series:
        val = _safe_float(item, 0.0)
        out.append(round(val if val is not None else 0.0, 1))
    return out


def _sanitize_public_trends_snapshot(raw: Any) -> Dict[str, Any]:
    src = raw if isinstance(raw, dict) else {}
    if isinstance(src.get("summary"), dict):
        merged = {**src["summary"], **src}
    else:
        merged = src
    out: Dict[str, Any] = {
        "current_p50_latency_ms": _sanitize_latency_ms(merged.get("current_p50_latency_ms")),
        "current_p90_latency_ms": _sanitize_latency_ms(merged.get("current_p90_latency_ms")),
        "current_avg_latency_ms": _sanitize_latency_ms(merged.get("current_avg_latency_ms")),
    }
    cur_health = _safe_float(merged.get("current_health_rate_pct"), None)
    if cur_health is not None:
        out["current_health_rate_pct"] = round(cur_health, 1)
    delta_health = _safe_float(merged.get("delta_health_rate_pct"), None)
    if delta_health is not None:
        out["delta_health_rate_pct"] = round(delta_health, 1)
    return out


def _merge_region_count_map(raw_map: Any, *, exclude_public: bool = False) -> Dict[str, int]:
    if not isinstance(raw_map, dict):
        return {}
    merged: Dict[str, int] = {}
    for r_code, r_cnt in raw_map.items():
        code = canonical_region(str(r_code or ""))
        if not code:
            continue
        if exclude_public and _is_public_excluded_region(code):
            continue
        cnt = max(0, _safe_int(r_cnt, 0))
        if cnt > 0:
            merged[code] = merged.get(code, 0) + cnt
    return merged


def _merge_region_stats_map(
    raw_regions: Any,
    *,
    exclude_public: bool = False,
    skip_zero_total: bool = False,
) -> Dict[str, Dict[str, Any]]:
    if not isinstance(raw_regions, dict):
        return {}
    acc: Dict[str, Dict[str, Any]] = {}
    for r_code, r_info in raw_regions.items():
        if not isinstance(r_info, dict):
            continue
        code = canonical_region(str(r_code or ""))
        if not code:
            continue
        if exclude_public and _is_public_excluded_region(code):
            continue
        r_total = max(0, _safe_int(r_info.get("total"), 0))
        if skip_zero_total and r_total <= 0:
            continue
        r_healthy = max(0, _safe_int(r_info.get("healthy"), 0))
        r_lat = _sanitize_latency_ms(r_info.get("avg_latency_ms"))
        r_p50 = _sanitize_latency_ms(r_info.get("p50_latency_ms")) if "p50_latency_ms" in r_info else None
        r_p90 = _sanitize_latency_ms(r_info.get("p90_latency_ms")) if "p90_latency_ms" in r_info else None
        if code not in acc:
            acc[code] = {
                "total": r_total,
                "healthy": r_healthy,
                "_lat_sum": (r_lat * r_healthy) if (r_lat is not None and r_healthy > 0) else 0.0,
                "_lat_w": r_healthy if (r_lat is not None and r_healthy > 0) else 0,
                "_exact_lat": r_lat,
                "_p50": r_p50,
                "_p90": r_p90,
                "_has_p50": "p50_latency_ms" in r_info,
                "_has_p90": "p90_latency_ms" in r_info,
                "_collisions": 0,
            }
        else:
            m = acc[code]
            m["total"] += r_total
            m["healthy"] += r_healthy
            m["_collisions"] += 1
            if r_lat is not None and r_healthy > 0:
                m["_lat_sum"] += r_lat * r_healthy
                m["_lat_w"] += r_healthy
            elif m["_exact_lat"] is None and r_lat is not None:
                m["_exact_lat"] = r_lat
            m["_has_p50"] = m["_has_p50"] or ("p50_latency_ms" in r_info)
            m["_has_p90"] = m["_has_p90"] or ("p90_latency_ms" in r_info)

    out: Dict[str, Dict[str, Any]] = {}
    for code, m in acc.items():
        if m["_collisions"] == 0:
            r_lat = m["_exact_lat"]
        elif m["_lat_w"] > 0:
            r_lat = round(m["_lat_sum"] / m["_lat_w"], 1)
        else:
            r_lat = m["_exact_lat"]
        row: Dict[str, Any] = {
            "total": m["total"],
            "healthy": m["healthy"],
            "avg_latency_ms": r_lat,
        }
        if m["_has_p50"]:
            row["p50_latency_ms"] = m["_p50"] if m["_collisions"] == 0 else None
        if m["_has_p90"]:
            row["p90_latency_ms"] = m["_p90"] if m["_collisions"] == 0 else None
        out[code] = row
    return out


def _normalize_overview_summary(summary_data: Dict[str, Any]) -> Dict[str, Any]:
    """Sanitize backbone secrets, canonicalize region maps, and sanitize P50/P90 latencies."""
    clean = dict(_sanitize_backbone_summary(summary_data))

    if isinstance(clean.get("regions"), dict):
        merged_regs = _merge_region_stats_map(
            clean["regions"], exclude_public=False, skip_zero_total=False
        )
        clean["regions"] = dict(sorted(merged_regs.items()))

    raw_se = clean.get("share_export")
    if isinstance(raw_se, dict):
        se = dict(raw_se)
        if isinstance(se.get("regions"), dict):
            se["regions"] = dict(
                sorted(_merge_region_count_map(se["regions"], exclude_public=False).items())
            )
        se["p50_latency_ms"] = _sanitize_latency_ms(se.get("p50_latency_ms"))
        se["p90_latency_ms"] = _sanitize_latency_ms(se.get("p90_latency_ms"))
        se["avg_latency_ms"] = _sanitize_latency_ms(se.get("avg_latency_ms"))
        if isinstance(se.get("selected_nodes"), list):
            norm_selected: List[Dict[str, Any]] = []
            for item in se["selected_nodes"]:
                if isinstance(item, dict):
                    row = {k: v for k, v in item.items() if k not in _FORBIDDEN_SUMMARY_KEYS}
                    if "region" in row:
                        row["region"] = canonical_region(str(row.get("region") or "global")) or "global"
                    if "latency_ms" in row:
                        row["latency_ms"] = _sanitize_latency_ms(row.get("latency_ms"))
                    if "quality_score" in row:
                        q_val = _safe_float(row.get("quality_score"), 0.0)
                        row["quality_score"] = round(q_val if q_val is not None else 0.0, 1)
                    norm_selected.append(row)
            se["selected_nodes"] = norm_selected
        clean["share_export"] = se

    raw_bindings = clean.get("bindings")
    if isinstance(raw_bindings, dict) and isinstance(raw_bindings.get("by_region"), dict):
        clean["bindings"] = {
            **raw_bindings,
            "by_region": dict(
                sorted(
                    _merge_region_count_map(
                        raw_bindings["by_region"], exclude_public=False
                    ).items()
                )
            ),
        }

    for tr_key in ("trends_24h", "trends"):
        raw_tr = clean.get(tr_key)
        if isinstance(raw_tr, dict):
            tr_clean = {k: v for k, v in raw_tr.items() if k not in _FORBIDDEN_SUMMARY_KEYS}
            for lat_k in ("current_p50_latency_ms", "current_p90_latency_ms", "current_avg_latency_ms"):
                if lat_k in tr_clean or tr_key == "trends_24h":
                    tr_clean[lat_k] = _sanitize_latency_ms(tr_clean.get(lat_k))
            if isinstance(tr_clean.get("summary"), dict):
                tr_sum = {
                    k: v for k, v in tr_clean["summary"].items() if k not in _FORBIDDEN_SUMMARY_KEYS
                }
                for lat_k in ("current_p50_latency_ms", "current_p90_latency_ms", "current_avg_latency_ms"):
                    if lat_k in tr_sum:
                        tr_sum[lat_k] = _sanitize_latency_ms(tr_sum.get(lat_k))
                tr_clean["summary"] = tr_sum
            clean[tr_key] = tr_clean

    return clean


@dataclass
class PoolAdminConfig:
    """Resolved loopback API settings for the isolated IP-Pool admin console."""

    api_base: str = "http://127.0.0.1:9100"
    read_token: str = ""
    admin_token: str = ""
    timeout: float = 12.0
    preflight_timeout: float = 35.0


def load_config(env: Optional[Dict[str, str]] = None) -> PoolAdminConfig:
    source = env if env is not None else os.environ
    api_base = (
        source.get("SHARE_POOL_API_BASE")
        or source.get("SHARE_BACKBONE_API_BASE")
        or "http://127.0.0.1:9100"
    ).strip().rstrip("/")
    admin_token = (source.get("SHARE_POOL_ADMIN_TOKEN") or "").strip()
    read_token = (
        admin_token
        or source.get("SHARE_POOL_TOKEN")
        or source.get("SHARE_BACKBONE_TOKEN")
        or ""
    ).strip()
    return PoolAdminConfig(
        api_base=api_base,
        read_token=read_token,
        admin_token=admin_token,
    )


def _pool_request(
    cfg: PoolAdminConfig,
    method: str,
    path: str,
    *,
    token: str = "",
    body: Optional[Dict[str, Any]] = None,
    timeout: Optional[float] = None,
    urlopen=urllib.request.urlopen,
) -> Tuple[int, Dict[str, Any]]:
    """Perform a bounded JSON HTTP request to the pool control plane."""
    url = f"{cfg.api_base}{path}"
    headers: Dict[str, str] = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    raw_body: Optional[bytes] = None
    if body is not None:
        raw_body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=raw_body, headers=headers, method=method.upper())
    effective_timeout = float(timeout or cfg.timeout)

    try:
        with urlopen(req, timeout=effective_timeout) as resp:
            status = int(getattr(resp, "status", 200) or 200)
            payload = resp.read(_MAX_RESPONSE_BYTES)
            if not payload:
                return status, {}
            data = json.loads(payload.decode("utf-8", "replace"))
            if isinstance(data, list):
                return status, {"items": data}
            return status, data if isinstance(data, dict) else {"value": data}
    except urllib.error.HTTPError as exc:
        code = int(getattr(exc, "code", 502) or 502)
        detail = ""
        try:
            err_raw = exc.read(16 * 1024).decode("utf-8", "replace")
            err_json = json.loads(err_raw) if err_raw.strip().startswith("{") else None
            if isinstance(err_json, dict):
                detail = str(err_json.get("detail") or err_json.get("error") or err_raw)
            else:
                detail = err_raw
        except Exception:
            detail = str(exc)
        return code, {"error": _redact_error(detail) or f"HTTP {code}"}
    except Exception as exc:
        return 502, {"error": _redact_error(f"upstream unavailable: {exc}")}


def fetch_overview(
    state: Any,
    cfg: Optional[PoolAdminConfig] = None,
    *,
    uptime_s: Optional[int] = None,
) -> Dict[str, Any]:
    """Assemble overview telemetry, subscription registry, jobs, and local share sync status."""
    conf = cfg or load_config()
    now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    resolved_uptime = uptime_s if uptime_s is not None else getattr(state, "uptime_s", None)
    local: Dict[str, Any] = {
        "pool_feed": state.pool_feed_status() if hasattr(state, "pool_feed_status") else {},
        "node_pool": state.pool.counts() if hasattr(state, "pool") else {},
        "usage_outbox": (
            usage_outbox.stats(state.paths["state"])
            if hasattr(state, "paths") and "state" in state.paths
            else {}
        ),
    }
    if resolved_uptime is not None:
        local["uptime_s"] = max(0, int(resolved_uptime))

    pf_cfg = pool_feed.load_config()
    share_limit = max(0, min(pool_feed._MAX_PROXIES, _safe_int(pf_cfg.limit, 0)))
    share_min_score = max(0, min(100, int(pf_cfg.min_score)))
    summary_code, summary_data = _pool_request(
        conf,
        "GET",
        f"/v1/observability/summary?include_events=true&events_limit=30&share_limit={share_limit}&share_min_score={share_min_score}",
        token=conf.read_token,
    )
    pool_reachable = summary_code == 200 and isinstance(summary_data, dict) and "pool_health" in summary_data
    errors: List[str] = []
    if pool_reachable and isinstance(summary_data, dict):
        summary_data = _normalize_overview_summary(summary_data)
    if not pool_reachable:
        errors.append(str(summary_data.get("error") or f"observability HTTP {summary_code}"))

    subscriptions_data: Optional[Dict[str, Any]] = None
    jobs_data: Optional[Dict[str, Any]] = None
    can_manage = bool(conf.admin_token)

    if conf.admin_token:
        sub_code, sub_payload = _pool_request(
            conf,
            "GET",
            "/v1/subscriptions",
            token=conf.admin_token,
        )
        if sub_code == 200:
            subscriptions_data = sub_payload
        elif sub_code in (401, 403):
            can_manage = False
            errors.append("IP-Pool 管理令牌校验失败")
        else:
            errors.append(str(sub_payload.get("error") or f"subscriptions HTTP {sub_code}"))

        jobs_code, jobs_payload = _pool_request(
            conf,
            "GET",
            "/v1/subscriptions/jobs",
            token=conf.admin_token,
        )
        if jobs_code == 200:
            jobs_data = jobs_payload

    return {
        "ok": pool_reachable,
        "generated_at": now_iso,
        "pool_reachable": pool_reachable,
        "can_manage": can_manage,
        "error": "; ".join(e for e in errors if e),
        "summary": summary_data if pool_reachable else None,
        "subscriptions": subscriptions_data,
        "jobs": jobs_data,
        "local": local,
    }


def _node_share_policy(tags: List[str]) -> str:
    tag_set = set(tags or [])
    if "share_allow" in tag_set:
        return "allow"
    if "share_deny" in tag_set:
        return "deny"
    return "auto"


def _node_source_tag(tags: List[str]) -> str:
    for tag in tags or []:
        t = str(tag).strip().lower()
        if re.fullmatch(r"s\d+", t):
            return t
    tag_set = {str(tag).strip().lower() for tag in (tags or []) if tag}
    for cand in ("skyward", "teleapisub", "pigeonw", "freebatch", "proxya", "manual", "home"):
        if cand in tag_set:
            return cand
    return "other"


def _normalize_node_item(node: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize an upstream node object while stripping any secret/topology fields."""
    tags = [str(t) for t in (node.get("tags") or [])]
    n_reg = canonical_region(str(node.get("region") or "global")) or "global"
    n_status = str(node.get("status") or "unprobed").lower()
    n_policy = str(node.get("share_policy") or "").strip().lower()
    if n_policy not in ("allow", "deny", "auto"):
        n_policy = _node_share_policy(tags)
    n_source = str(node.get("source") or "").strip() or _node_source_tag(tags)
    raw_err = node.get("last_error") if "last_error" in node else node.get("last_probe_error")
    clean_err = _redact_error(raw_err) if raw_err else None
    last_probed = node.get("last_probed_at")
    q_score = _safe_float(node.get("quality_score"), 0.0)
    lat_ms = _sanitize_latency_ms(node.get("latency_ms"))
    out = {
        "name": str(node.get("name") or ""),
        "region": n_reg,
        "status": n_status,
        "share_status": str(
            node.get("share_status") or _POOL_TO_SHARE_HEALTH.get(n_status, "unmanaged")
        ),
        "egress_type": str(node.get("egress_type") or ""),
        "tier": str(node.get("tier") or "standard"),
        "quality_score": round(q_score if q_score is not None else 0.0, 1),
        "latency_ms": lat_ms,
        "consecutive_failures": _safe_int(node.get("consecutive_failures"), 0),
        "share_policy": n_policy,
        "source": n_source,
        "exit_ip": str(node.get("exit_ip") or ""),
        "vendor_name": str(node.get("vendor_name") or ""),
        "tags": tags[:12],
        "bindings_count": _safe_int(node.get("bindings_count"), 0),
        "relay_mode": str(node.get("relay_mode") or ""),
        "fault_domain": str(node.get("fault_domain") or ""),
        "circuit_state": str(node.get("circuit_state") or n_status),
        "last_error": clean_err or None,
        "last_probed_at": str(last_probed) if last_probed else None,
        "is_quarantined": bool(node.get("is_quarantined", False)),
    }
    if "ewma_latency_ms" in node:
        out["ewma_latency_ms"] = _sanitize_latency_ms(node.get("ewma_latency_ms"))
    return out


def _sort_nodes(items: List[Dict[str, Any]], sort_key: str) -> None:
    pol_rank = {"allow": 0, "auto": 1, "deny": 2}
    st_rank = {"healthy": 0, "degraded": 1, "half_open": 2, "unprobed": 3, "dead": 4, "disabled": 5}
    if sort_key in ("score_desc", "score"):
        items.sort(key=lambda item: (-float(item["quality_score"]), item["name"]))
    elif sort_key in ("latency_asc", "latency"):
        items.sort(
            key=lambda item: (
                item["latency_ms"] is None,
                float(item["latency_ms"]) if item["latency_ms"] is not None else 999999.0,
                item["name"],
            )
        )
    elif sort_key in ("bindings_desc", "bindings"):
        items.sort(
            key=lambda item: (
                -int(item["bindings_count"]),
                -float(item["quality_score"]),
                item["name"],
            )
        )
    elif sort_key in ("failures_desc", "failures"):
        items.sort(key=lambda item: (-int(item["consecutive_failures"]), item["name"]))
    elif sort_key in ("name", "name_asc"):
        items.sort(key=lambda item: item["name"].lower())
    else:
        items.sort(
            key=lambda item: (
                pol_rank.get(item["share_policy"], 9),
                st_rank.get(item["status"], 9),
                -float(item["quality_score"]),
                item["name"],
            )
        )


_OBS_SORT_ALIASES = {
    "policy": "policy",
    "score": "score",
    "score_desc": "score",
    "latency": "latency",
    "latency_asc": "latency",
    "bindings": "bindings",
    "bindings_desc": "bindings",
    "failures": "failures",
    "failures_desc": "failures",
    "name": "name",
    "name_asc": "name",
}

_OBS_PRESET_ALIASES = {
    "residential": "residential_standalone",
    "residential_standalone": "residential_standalone",
    "bound": "bound",
    "has_bindings": "bound",
    "degraded": "degraded",
    "disabled": "disabled",
}


def fetch_nodes(
    cfg: Optional[PoolAdminConfig] = None,
    *,
    q: str = "",
    region: str = "",
    status: str = "",
    policy: str = "",
    source: str = "",
    preset: str = "",
    sort: str = "policy",
    page: int = 1,
    page_size: int = 25,
) -> Tuple[int, Dict[str, Any]]:
    """Query, filter, sort, and paginate IP-Pool nodes for export & lifecycle inspection."""
    conf = cfg or load_config()
    tok = conf.admin_token or conf.read_token
    q_raw = (q or "").strip()
    q_norm = q_raw.lower()
    reg_norm = canonical_region(region) if (region or "").strip() else ""
    st_norm = (status or "").strip().lower()
    pol_norm = (policy or "").strip().lower()
    src_norm = (source or "").strip().lower()
    preset_raw = (preset or "").strip().lower()
    preset_norm = _OBS_PRESET_ALIASES.get(preset_raw, preset_raw)
    sort_raw = (sort or "policy").strip().lower() or "policy"
    sort_norm = _OBS_SORT_ALIASES.get(sort_raw, "policy")
    safe_size = max(5, min(100, int(page_size or 25)))
    safe_page = max(1, int(page or 1))

    obs_params: Dict[str, Any] = {
        "sort": sort_norm,
        "page": safe_page,
        "page_size": safe_size,
    }
    if q_raw:
        obs_params["q"] = q_raw
    if reg_norm:
        obs_params["region"] = reg_norm
    if st_norm:
        obs_params["status"] = st_norm
    if pol_norm:
        obs_params["policy"] = pol_norm
    if src_norm:
        obs_params["source"] = src_norm
    if preset_norm:
        obs_params["preset"] = preset_norm

    obs_code, obs_payload = _pool_request(
        conf,
        "GET",
        f"/v1/observability/nodes?{urlencode(obs_params)}",
        token=tok,
        timeout=15.0,
    )
    if obs_code == 200 and isinstance(obs_payload.get("items"), list):
        raw_items = obs_payload["items"]
        norm_items = [_normalize_node_item(n) for n in raw_items if isinstance(n, dict)]
        total = int(
            obs_payload.get("total")
            if obs_payload.get("total") is not None
            else len(norm_items)
        )
        resp_page = max(1, int(obs_payload.get("page") or safe_page))
        resp_size = max(5, min(100, int(obs_payload.get("page_size") or safe_size)))
        total_pages = max(1, int(obs_payload.get("total_pages") or ((total + resp_size - 1) // resp_size)))
        raw_regions = obs_payload.get("regions")
        raw_sources = obs_payload.get("sources")
        regions = (
            sorted({canonical_region(r) or str(r).lower() for r in raw_regions if r})
            if isinstance(raw_regions, list)
            else sorted({item["region"] for item in norm_items if item["region"]})
        )
        sources = (
            sorted({str(s) for s in raw_sources if s})
            if isinstance(raw_sources, list)
            else sorted({item["source"] for item in norm_items if item["source"]})
        )
        return 200, {
            "ok": True,
            "total": total,
            "page": min(resp_page, total_pages),
            "page_size": resp_size,
            "total_pages": total_pages,
            "regions": regions,
            "sources": sources,
            "items": norm_items,
        }
    if obs_code not in (200, 404):
        return obs_code, {"ok": False, "error": str(obs_payload.get("error") or f"HTTP {obs_code}")}

    code, payload = _pool_request(conf, "GET", "/v1/nodes?limit=2500", token=tok, timeout=15.0)
    if code != 200:
        return code, {"ok": False, "error": str(payload.get("error") or f"HTTP {code}")}

    raw_nodes = payload.get("items") or []
    all_regions: set[str] = set()
    all_sources: set[str] = set()
    filtered: List[Dict[str, Any]] = []

    for node in raw_nodes:
        if not isinstance(node, dict):
            continue
        norm = _normalize_node_item(node)
        tags = norm["tags"]
        n_reg = norm["region"]
        n_status = norm["status"]
        n_policy = norm["share_policy"]
        n_source = norm["source"]
        n_egress = norm["egress_type"]
        n_tier = norm["tier"]
        all_regions.add(n_reg)
        all_sources.add(n_source)

        if reg_norm and n_reg != reg_norm:
            continue
        if st_norm and n_status != st_norm:
            continue
        if pol_norm and n_policy != pol_norm:
            continue
        if src_norm and n_source != src_norm:
            continue
        if preset_norm in ("residential", "residential_standalone"):
            is_res_tag = any(t.lower() in ("residential", "home", "isp") for t in tags)
            is_standalone = not bool(re.fullmatch(r"s\d+", n_source))
            if not (n_egress == "residential" or n_tier == "premium" or is_res_tag or is_standalone):
                continue
        elif preset_norm in ("bound", "has_bindings"):
            if int(norm["bindings_count"]) <= 0:
                continue
        elif preset_norm == "degraded":
            if n_status not in ("degraded", "half_open", "dead"):
                continue
        elif preset_norm == "disabled":
            if n_status != "disabled":
                continue

        name = norm["name"]
        vendor = norm["vendor_name"]
        exit_ip = norm["exit_ip"]
        if q_norm and not (
            q_norm in name.lower()
            or q_norm in vendor.lower()
            or q_norm in exit_ip.lower()
            or q_norm in n_reg
            or q_norm in n_source
        ):
            continue

        filtered.append(norm)

    _sort_nodes(filtered, sort_norm)

    total = len(filtered)
    total_pages = max(1, (total + safe_size - 1) // safe_size)
    clamped_page = min(safe_page, total_pages)
    start = (clamped_page - 1) * safe_size

    return 200, {
        "ok": True,
        "total": total,
        "page": clamped_page,
        "page_size": safe_size,
        "total_pages": total_pages,
        "regions": sorted(all_regions),
        "sources": sorted(all_sources),
        "items": filtered[start:start + safe_size],
    }


def fetch_trends(
    hours: int = 24,
    bucket_minutes: int = 60,
    cfg: Optional[PoolAdminConfig] = None,
) -> Tuple[int, Dict[str, Any]]:
    """Query aggregated probe health, latency, and circuit transition trends."""
    conf = cfg or load_config()
    tok = conf.admin_token or conf.read_token
    try:
        safe_hours = max(1, min(168, int(hours)))
    except (TypeError, ValueError):
        safe_hours = 24
    try:
        safe_bucket = max(15, min(360, int(bucket_minutes)))
    except (TypeError, ValueError):
        safe_bucket = 60
    qs = urlencode({"hours": safe_hours, "bucket_minutes": safe_bucket})
    code, payload = _pool_request(
        conf,
        "GET",
        f"/v1/observability/trends?{qs}",
        token=tok,
        timeout=15.0,
    )
    if code != 200:
        return code, {"ok": False, "error": str(payload.get("error") or f"HTTP {code}")}
    out = {k: v for k, v in payload.items() if k not in _FORBIDDEN_SUMMARY_KEYS}
    out["ok"] = True
    out.setdefault("hours", safe_hours)
    out.setdefault("bucket_minutes", safe_bucket)
    if "health_rate_pct" in out and isinstance(out["health_rate_pct"], list):
        out["health_rate_pct"] = _sanitize_rate_series(out["health_rate_pct"])
    out["avg_latency_ms"] = _sanitize_latency_series(payload.get("avg_latency_ms"))
    out["p50_latency_ms"] = _sanitize_latency_series(payload.get("p50_latency_ms"))
    out["p90_latency_ms"] = _sanitize_latency_series(payload.get("p90_latency_ms"))
    raw_sum = payload.get("summary")
    sum_dict = (
        {k: v for k, v in raw_sum.items() if k not in _FORBIDDEN_SUMMARY_KEYS}
        if isinstance(raw_sum, dict)
        else {}
    )
    for lat_key in ("current_avg_latency_ms", "current_p50_latency_ms", "current_p90_latency_ms"):
        sum_dict[lat_key] = _sanitize_latency_ms(sum_dict.get(lat_key))
    if "avg_latency_ms" in sum_dict:
        sum_dict["avg_latency_ms"] = _sanitize_latency_ms(sum_dict.get("avg_latency_ms"))
    for pct_key in ("current_health_rate_pct", "delta_health_rate_pct", "avg_health_rate_pct"):
        if pct_key in sum_dict:
            pct_val = _safe_float(sum_dict.get(pct_key), None)
            sum_dict[pct_key] = round(pct_val, 1) if pct_val is not None else None
    out["summary"] = sum_dict
    return 200, out


def _require_admin_cfg(cfg: Optional[PoolAdminConfig]) -> Tuple[Optional[PoolAdminConfig], Optional[Tuple[int, Dict[str, Any]]]]:
    conf = cfg or load_config()
    if not conf.admin_token:
        return None, (503, {"error": "SHARE_POOL_ADMIN_TOKEN is not configured"})
    return conf, None


def preflight_subscription(payload: Dict[str, Any], cfg: Optional[PoolAdminConfig] = None) -> Tuple[int, Dict[str, Any]]:
    conf, err = _require_admin_cfg(cfg)
    if err or conf is None:
        return err  # type: ignore[return-value]
    return _pool_request(
        conf,
        "POST",
        "/v1/subscriptions/preflight",
        token=conf.admin_token,
        body={"url": str(payload.get("url") or ""), "timeout": float(payload.get("timeout") or 20.0)},
        timeout=conf.preflight_timeout,
    )


def probe_all_subscriptions(payload: Dict[str, Any], cfg: Optional[PoolAdminConfig] = None) -> Tuple[int, Dict[str, Any]]:
    conf, err = _require_admin_cfg(cfg)
    if err or conf is None:
        return err  # type: ignore[return-value]
    return _pool_request(
        conf,
        "POST",
        "/v1/subscriptions/probe-all",
        token=conf.admin_token,
        body={"auto_disable_dead": bool(payload.get("auto_disable_dead", False))},
        timeout=max(conf.preflight_timeout, 45.0),
    )


def probe_subscription_slot(slot: int, cfg: Optional[PoolAdminConfig] = None) -> Tuple[int, Dict[str, Any]]:
    conf, err = _require_admin_cfg(cfg)
    if err or conf is None:
        return err  # type: ignore[return-value]
    return _pool_request(
        conf,
        "POST",
        f"/v1/subscriptions/{int(slot)}/probe",
        token=conf.admin_token,
        body={},
        timeout=conf.preflight_timeout,
    )


def create_subscription(payload: Dict[str, Any], cfg: Optional[PoolAdminConfig] = None) -> Tuple[int, Dict[str, Any]]:
    conf, err = _require_admin_cfg(cfg)
    if err or conf is None:
        return err  # type: ignore[return-value]
    req_body: Dict[str, Any] = {
        "url": str(payload.get("url") or ""),
        "label": str(payload.get("label") or ""),
        "notes": str(payload.get("notes") or ""),
        "relay": str(payload.get("relay") or ""),
        "region_override": str(payload.get("region_override") or ""),
        "enabled": bool(payload.get("enabled", True)),
        "allow_duplicate": bool(payload.get("allow_duplicate", False)),
        "run_preflight": bool(payload.get("run_preflight", False)),
        "trigger_refresh": bool(payload.get("trigger_refresh", False)),
    }
    if isinstance(payload.get("preflight"), dict):
        req_body["preflight"] = payload["preflight"]
    return _pool_request(
        conf,
        "POST",
        "/v1/subscriptions",
        token=conf.admin_token,
        body=req_body,
        timeout=conf.preflight_timeout,
    )


def update_subscription(slot: int, payload: Dict[str, Any], cfg: Optional[PoolAdminConfig] = None) -> Tuple[int, Dict[str, Any]]:
    conf, err = _require_admin_cfg(cfg)
    if err or conf is None:
        return err  # type: ignore[return-value]
    allowed = ("url", "label", "notes", "relay", "region_override", "enabled")
    body = {k: payload[k] for k in allowed if k in payload}
    return _pool_request(
        conf,
        "PATCH",
        f"/v1/subscriptions/{int(slot)}",
        token=conf.admin_token,
        body=body,
    )


def delete_subscription(slot: int, *, purge: bool = False, cfg: Optional[PoolAdminConfig] = None) -> Tuple[int, Dict[str, Any]]:
    conf, err = _require_admin_cfg(cfg)
    if err or conf is None:
        return err  # type: ignore[return-value]
    qs = f"?{urlencode({'purge': 'true' if purge else 'false'})}"
    return _pool_request(
        conf,
        "DELETE",
        f"/v1/subscriptions/{int(slot)}{qs}",
        token=conf.admin_token,
    )


def trigger_refresh(payload: Dict[str, Any], cfg: Optional[PoolAdminConfig] = None) -> Tuple[int, Dict[str, Any]]:
    conf, err = _require_admin_cfg(cfg)
    if err or conf is None:
        return err  # type: ignore[return-value]
    req_body: Dict[str, Any] = {
        "target": str(payload.get("target") or "sub"),
        "trigger": str(payload.get("trigger") or "web_admin"),
    }
    raw_slots = payload.get("slots")
    if raw_slots is not None:
        if not isinstance(raw_slots, list):
            return 422, {"error": "slots must be an array of positive integers"}
        clean_slots: List[int] = []
        for item in raw_slots:
            if isinstance(item, bool):
                return 422, {"error": "slots must contain positive integers"}
            try:
                slot_id = int(item)
            except (TypeError, ValueError):
                return 422, {"error": "slots must contain positive integers"}
            if slot_id <= 0:
                return 422, {"error": "slots must contain positive integers"}
            if slot_id not in clean_slots:
                clean_slots.append(slot_id)
        if clean_slots:
            req_body["slots"] = sorted(clean_slots)
    return _pool_request(
        conf,
        "POST",
        "/v1/subscriptions/refresh",
        token=conf.admin_token,
        body=req_body,
    )


def run_subscription_hygiene(
    payload: Dict[str, Any],
    cfg: Optional[PoolAdminConfig] = None,
) -> Tuple[int, Dict[str, Any]]:
    conf, err = _require_admin_cfg(cfg)
    if err or conf is None:
        return err  # type: ignore[return-value]
    req_body: Dict[str, Any] = {
        "dry_run": bool(payload.get("dry_run", True)),
    }
    for int_key in (
        "min_fail_streak",
        "min_zero_healthy_streak",
        "min_age_hours",
        "min_remaining_enabled",
    ):
        if int_key in payload and payload[int_key] is not None and not isinstance(payload[int_key], bool):
            try:
                req_body[int_key] = int(payload[int_key])
            except (TypeError, ValueError):
                return 422, {"error": f"{int_key} must be an integer"}
    for bool_key in ("include_expired", "include_permanent_dead"):
        if bool_key in payload and payload[bool_key] is not None:
            req_body[bool_key] = bool(payload[bool_key])
    return _pool_request(
        conf,
        "POST",
        "/v1/subscriptions/hygiene",
        token=conf.admin_token,
        body=req_body,
        timeout=max(conf.preflight_timeout, 45.0),
    )


def fetch_jobs(cfg: Optional[PoolAdminConfig] = None) -> Tuple[int, Dict[str, Any]]:
    conf, err = _require_admin_cfg(cfg)
    if err or conf is None:
        return err  # type: ignore[return-value]
    return _pool_request(conf, "GET", "/v1/subscriptions/jobs", token=conf.admin_token)


def trigger_pool_probe(*, force: bool = False, cfg: Optional[PoolAdminConfig] = None) -> Tuple[int, Dict[str, Any]]:
    conf, err = _require_admin_cfg(cfg)
    if err or conf is None:
        return err  # type: ignore[return-value]
    qs = f"?force={'true' if force else 'false'}"
    return _pool_request(conf, "POST", f"/v1/probe{qs}", token=conf.admin_token, body={})


def set_node_share_policy(name: str, policy: str, cfg: Optional[PoolAdminConfig] = None) -> Tuple[int, Dict[str, Any]]:
    conf, err = _require_admin_cfg(cfg)
    if err or conf is None:
        return err  # type: ignore[return-value]
    return _pool_request(
        conf,
        "POST",
        f"/v1/nodes/{urllib.request.quote(str(name or ''), safe='')}/share-policy",
        token=conf.admin_token,
        body={"policy": str(policy or "").strip().lower()},
    )


def set_nodes_share_policy_batch(
    items: List[Dict[str, Any]],
    cfg: Optional[PoolAdminConfig] = None,
) -> Tuple[int, Dict[str, Any]]:
    if not isinstance(items, list) or not items:
        return 422, {"error": "items must be a non-empty list"}
    if len(items) > 100:
        return 422, {"error": "batch limit is 100 items"}
    clean_items: List[Dict[str, str]] = []
    for raw in items:
        if not isinstance(raw, dict):
            return 422, {"error": "each item must be an object"}
        name = str(raw.get("name") or "").strip()
        policy = str(raw.get("policy") or "").strip().lower()
        if not name or policy not in ("allow", "deny", "auto"):
            return 422, {"error": "each item requires valid name and policy"}
        clean_items.append({"name": name, "policy": policy})
    conf, err = _require_admin_cfg(cfg)
    if err or conf is None:
        return err  # type: ignore[return-value]
    return _pool_request(
        conf,
        "POST",
        "/v1/nodes/share-policy/batch",
        token=conf.admin_token,
        body={"items": clean_items},
    )


def probe_single_node(name: str, cfg: Optional[PoolAdminConfig] = None) -> Tuple[int, Dict[str, Any]]:
    clean_name = str(name or "").strip()
    if not clean_name:
        return 422, {"error": "node name is required"}
    conf = cfg or load_config()
    tok = conf.admin_token or conf.read_token
    return _pool_request(
        conf,
        "POST",
        f"/v1/probe/test_node?node_name={urllib.request.quote(clean_name, safe='')}",
        token=tok,
        body={},
        timeout=max(float(conf.timeout), 25.0),
    )


def reset_node_circuit(name: str, cfg: Optional[PoolAdminConfig] = None) -> Tuple[int, Dict[str, Any]]:
    clean_name = str(name or "").strip()
    if not clean_name:
        return 422, {"error": "node name is required"}
    conf, err = _require_admin_cfg(cfg)
    if err or conf is None:
        return err  # type: ignore[return-value]
    return _pool_request(
        conf,
        "POST",
        f"/v1/circuit/reset?node_name={urllib.request.quote(clean_name, safe='')}",
        token=conf.admin_token,
        body={},
    )


def probe_node_target(
    name: str,
    target_url: str,
    cfg: Optional[PoolAdminConfig] = None,
) -> Tuple[int, Dict[str, Any]]:
    clean_name = str(name or "").strip()
    clean_url = str(target_url or "").strip()
    if not clean_name:
        return 422, {"error": "node name is required"}
    if not clean_url or any(ch.isspace() for ch in clean_url):
        return 422, {"error": "target_url must be a valid https:// URL"}
    parsed = urlsplit(clean_url)
    if (
        parsed.scheme.lower() != "https"
        or not parsed.netloc
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        return 422, {"error": "target_url must be a clean https:// URL"}
    conf, err = _require_admin_cfg(cfg)
    if err or conf is None:
        return err  # type: ignore[return-value]
    path = (
        f"/v1/probe/target?node_name={quote(clean_name, safe='')}"
        f"&target_url={quote(clean_url, safe='')}"
    )
    code, payload = _pool_request(
        conf,
        "POST",
        path,
        token=conf.admin_token,
        body={},
        timeout=max(float(conf.timeout), 25.0),
    )
    if code != 200:
        return code, payload
    lat_ms = _safe_float(payload.get("latency_ms"), 0.0)
    return 200, {
        "node_name": str(payload.get("node_name") or clean_name),
        "target_url": str(payload.get("target_url") or clean_url),
        "success": bool(payload.get("success", False)),
        "exit_ip": payload.get("exit_ip"),
        "latency_ms": lat_ms if lat_ms is not None else 0.0,
        "error": _redact_error(payload.get("error")) if payload.get("error") else None,
        "country_code": payload.get("country_code"),
    }


def set_node_enabled(
    name: str,
    enabled: bool,
    cfg: Optional[PoolAdminConfig] = None,
) -> Tuple[int, Dict[str, Any]]:
    clean_name = str(name or "").strip()
    if not clean_name:
        return 422, {"error": "node name is required"}
    conf, err = _require_admin_cfg(cfg)
    if err or conf is None:
        return err  # type: ignore[return-value]
    action = "enable" if bool(enabled) else "disable"
    code, payload = _pool_request(
        conf,
        "POST",
        f"/v1/nodes/{quote(clean_name, safe='')}/{action}",
        token=conf.admin_token,
        body={},
    )
    if code != 200:
        return code, payload
    return 200, {
        "ok": True,
        "enabled": bool(enabled),
        "node": _normalize_node_item(payload),
    }


def rehome_node_leases(
    name: str,
    cfg: Optional[PoolAdminConfig] = None,
) -> Tuple[int, Dict[str, Any]]:
    clean_name = str(name or "").strip()
    if not clean_name:
        return 422, {"error": "node name is required"}
    conf, err = _require_admin_cfg(cfg)
    if err or conf is None:
        return err  # type: ignore[return-value]
    code, payload = _pool_request(
        conf,
        "POST",
        f"/v1/circuit/rehome?node_name={quote(clean_name, safe='')}",
        token=conf.admin_token,
        body={},
    )
    if code != 200:
        return code, payload
    return 200, {
        "ok": True,
        "node_name": clean_name,
        "rehomed_count": int(payload.get("rehomed_count") or 0),
        "leases_rehomed_count": int(payload.get("leases_rehomed_count") or 0),
        "allocations_rehomed_count": int(payload.get("allocations_rehomed_count") or 0),
        "rehome_blocked_count": int(payload.get("rehome_blocked_count") or 0),
    }


def revive_tombstoned_node(
    name: str,
    cfg: Optional[PoolAdminConfig] = None,
) -> Tuple[int, Dict[str, Any]]:
    clean_name = str(name or "").strip()
    if not clean_name:
        return 422, {"error": "node name is required"}
    conf, err = _require_admin_cfg(cfg)
    if err or conf is None:
        return err  # type: ignore[return-value]
    code, payload = _pool_request(
        conf,
        "POST",
        f"/v1/nodes/{quote(clean_name, safe='')}/revive",
        token=conf.admin_token,
        body={},
    )
    if code != 200:
        return code, payload
    return 200, {
        "ok": True,
        "node": _normalize_node_item(payload),
    }


def _is_future_iso(raw: Any) -> bool:
    text = str(raw or "").strip()
    if not text:
        return False
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return False
    if dt.tzinfo is not None:
        return dt > datetime.now(timezone.utc)
    return dt > datetime.now()


def _sanitize_ban_row(row: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "ban_id": str(row.get("ban_id") or ""),
        "service": str(row.get("service") or ""),
        "node_name": str(row.get("node_name") or ""),
        "exit_ip": str(row.get("exit_ip") or ""),
        "isp": str(row.get("isp") or ""),
        "reason": str(row.get("reason") or ""),
        "quarantined_until": row.get("quarantined_until"),
        "released_at": row.get("released_at"),
        "created_at": str(row.get("created_at") or ""),
    }


def fetch_quarantines(service: str = "", cfg: Optional[PoolAdminConfig] = None) -> Tuple[int, Dict[str, Any]]:
    conf = cfg or load_config()
    tok = conf.admin_token or conf.read_token
    params: Dict[str, Any] = {"limit": 100}
    clean_svc = str(service or "").strip()
    if clean_svc:
        params["service"] = clean_svc
    qs = urlencode(params)
    code, payload = _pool_request(conf, "GET", f"/v1/feedback/bans?{qs}", token=tok)
    if code != 200:
        err_msg = str(payload.get("error") or f"HTTP {code}")
        if code in (401, 403) and not conf.admin_token and not clean_svc:
            err_msg = "需配置 SHARE_POOL_ADMIN_TOKEN 或指定 service"
        return code, {"ok": False, "error": err_msg}
    raw_rows = payload.get("items") if isinstance(payload.get("items"), list) else []
    active: List[Dict[str, Any]] = []
    history: List[Dict[str, Any]] = []
    for row in raw_rows:
        if not isinstance(row, dict):
            continue
        sanitized = _sanitize_ban_row(row)
        if not row.get("released_at") and _is_future_iso(row.get("quarantined_until")):
            active.append(sanitized)
        else:
            history.append(sanitized)
    return 200, {
        "ok": True,
        "active": active,
        "history": history,
        "total_active": len(active),
    }


def release_quarantine(
    service: str,
    node_id: str,
    cfg: Optional[PoolAdminConfig] = None,
) -> Tuple[int, Dict[str, Any]]:
    clean_svc = str(service or "").strip()
    clean_node = str(node_id or "").strip()
    if not clean_svc or not clean_node:
        return 422, {"error": "service and node_id are required"}
    conf, err = _require_admin_cfg(cfg)
    if err or conf is None:
        return err  # type: ignore[return-value]
    qs = urlencode({"service": clean_svc, "node_id": clean_node})
    return _pool_request(
        conf,
        "POST",
        f"/v1/feedback/ban/release?{qs}",
        token=conf.admin_token,
        body={},
    )


def clear_public_showcase_cache() -> None:
    """Clear in-memory public showcase and trends TTL caches (for deterministic tests)."""
    with _PUBLIC_CACHE_LOCK:
        _PUBLIC_SHOWCASE_CACHE.clear()
        _PUBLIC_TRENDS_CACHE.clear()


def _is_public_excluded_region(code: str) -> bool:
    norm = canonical_region(code)
    return norm in _PUBLIC_EXCLUDED_REGIONS or norm.startswith(("cn-", "cn_", "zh-cn", "zh_cn"))


def _public_region_label(code: str) -> str:
    norm = canonical_region(code)
    if not norm:
        return "其他地区"
    if norm in _PUBLIC_REGION_LABELS:
        return _PUBLIC_REGION_LABELS[norm]
    return norm.upper() if len(norm) <= 6 and norm.isascii() else "其他地区"


def _normalize_public_trend_hours(hours: Any) -> Tuple[int, int]:
    h = _safe_int(hours, 24)
    if h <= 24:
        norm_h = 24
    elif h <= 72:
        norm_h = 72
    else:
        norm_h = 168
    return norm_h, _PUBLIC_TREND_BUCKET_MAP[norm_h]


def _public_local_sync(state: Any, share_limit: int) -> Dict[str, Any]:
    pf_raw = state.pool_feed_status() if (state is not None and hasattr(state, "pool_feed_status")) else {}
    pf = pf_raw if isinstance(pf_raw, dict) else {}
    raw_share_count = state.effective_node_count() if (state is not None and hasattr(state, "effective_node_count")) else 0
    return {
        "status": str(pf.get("status") or "disabled").strip()[:32] or "disabled",
        "count": max(0, _safe_int(pf.get("count"), 0)),
        "limit": max(0, _safe_int(pf.get("limit"), share_limit)),
        "share_node_count": max(0, _safe_int(raw_share_count, 0)),
    }


def _aggregate_public_egress(raw_egress: Any) -> List[Dict[str, Any]]:
    if not isinstance(raw_egress, dict):
        return []
    agg: Dict[str, Tuple[str, int]] = {}
    for raw_key, raw_cnt in raw_egress.items():
        cnt = max(0, _safe_int(raw_cnt, 0))
        if cnt <= 0:
            continue
        norm_key = str(raw_key or "").strip().lower()
        if norm_key in _PUBLIC_EGRESS_LABELS:
            label = _PUBLIC_EGRESS_LABELS[norm_key]
            canon_key = "direct" if norm_key == "direct_vps" else norm_key
        else:
            label = "其他可用出口"
            canon_key = "other"
        prev_label, prev_cnt = agg.get(canon_key, (label, 0))
        agg[canon_key] = (prev_label, prev_cnt + cnt)
    return [
        {"key": k, "label": lbl, "count": cnt}
        for k, (lbl, cnt) in sorted(
            agg.items(),
            key=lambda item: (-item[1][1], item[0] == "other", item[0]),
        )
    ]


def _public_cache_get(cache: Dict[Any, Tuple[float, Dict[str, Any]]], key: Any) -> Optional[Dict[str, Any]]:
    now_m = time.monotonic()
    with _PUBLIC_CACHE_LOCK:
        entry = cache.get(key)
        if entry is not None and now_m < entry[0]:
            return copy.deepcopy(entry[1])
    return None


def _public_cache_set(
    cache: Dict[Any, Tuple[float, Dict[str, Any]]],
    key: Any,
    payload: Dict[str, Any],
    ttl_s: float,
) -> None:
    now_m = time.monotonic()
    with _PUBLIC_CACHE_LOCK:
        if len(cache) >= _PUBLIC_CACHE_MAX_ENTRIES and key not in cache:
            expired = [k for k, (exp, _) in cache.items() if now_m >= exp]
            for k in expired:
                cache.pop(k, None)
            if len(cache) >= _PUBLIC_CACHE_MAX_ENTRIES:
                oldest = min(cache.items(), key=lambda kv: kv[1][0])[0]
                cache.pop(oldest, None)
        cache[key] = (now_m + ttl_s, copy.deepcopy(payload))


def _build_public_showcase_from_summary(
    summary_data: Dict[str, Any],
    *,
    share_limit: int,
    now_iso: str,
) -> Dict[str, Any]:
    raw_ph = summary_data.get("pool_health")
    ph_dict = raw_ph if isinstance(raw_ph, dict) else {}
    by_st = ph_dict.get("by_status")
    st_dict = by_st if isinstance(by_st, dict) else {}
    total_nodes = max(0, _safe_int(ph_dict.get("total_nodes"), 0))
    healthy_nodes = max(0, _safe_int(st_dict.get("healthy"), 0))
    degraded_nodes = max(0, _safe_int(st_dict.get("degraded"), 0)) + max(
        0, _safe_int(st_dict.get("half_open"), 0)
    )
    health_rate_pct = round(healthy_nodes / total_nodes * 100.0, 1) if total_nodes > 0 else 0.0

    raw_se = summary_data.get("share_export")
    se_dict = raw_se if isinstance(raw_se, dict) else {}
    export_region_counts = _merge_region_count_map(se_dict.get("regions"), exclude_public=True)
    export_regions_sorted = [
        {"code": code, "label": _public_region_label(code), "count": cnt}
        for code, cnt in sorted(
            export_region_counts.items(),
            key=lambda item: (-item[1], item[0]),
        )
    ]

    merged_regions = _merge_region_stats_map(
        summary_data.get("regions"),
        exclude_public=True,
        skip_zero_total=True,
    )
    region_rows: List[Dict[str, Any]] = []
    healthy_region_count = 0
    weighted_lat_sum = 0.0
    weighted_lat_weight = 0
    for code, m in merged_regions.items():
        r_total = m["total"]
        r_healthy = m["healthy"]
        r_lat = m["avg_latency_ms"]
        if r_healthy > 0:
            healthy_region_count += 1
            if r_lat is not None:
                weighted_lat_sum += r_lat * r_healthy
                weighted_lat_weight += r_healthy
        region_rows.append({
            "code": code,
            "label": _public_region_label(code),
            "total": r_total,
            "healthy": r_healthy,
            "health_rate_pct": round(r_healthy / r_total * 100.0, 1) if r_total > 0 else 0.0,
            "avg_latency_ms": r_lat,
        })

    region_rows.sort(
        key=lambda item: (
            -item["healthy"],
            item["avg_latency_ms"] is None,
            item["avg_latency_ms"] if item["avg_latency_ms"] is not None else 999999.0,
            item["code"],
        )
    )
    avg_latency_ms = int(round(weighted_lat_sum / weighted_lat_weight)) if weighted_lat_weight > 0 else None

    raw_trends_24h = summary_data.get("trends_24h")
    raw_trends = summary_data.get("trends")
    trends_snapshot = _sanitize_public_trends_snapshot(
        raw_trends_24h if isinstance(raw_trends_24h, dict) else raw_trends
    )

    out: Dict[str, Any] = {
        "ok": True,
        "pool_reachable": True,
        "generated_at": str(summary_data.get("generated_at") or now_iso)[:64],
        "pool_health": {
            "total_nodes": total_nodes,
            "healthy_nodes": healthy_nodes,
            "degraded_nodes": degraded_nodes,
            "health_rate_pct": health_rate_pct,
        },
        "share_export": {
            "count": max(0, _safe_int(se_dict.get("count"), 0)),
            "limit": max(0, _safe_int(se_dict.get("limit"), share_limit)),
            "qualified": max(0, _safe_int(se_dict.get("qualified"), 0)),
            "eligible": max(0, _safe_int(se_dict.get("eligible"), 0)),
            "region_count": len(export_regions_sorted),
            "regions": export_regions_sorted[:12],
            "p50_latency_ms": _sanitize_latency_ms(se_dict.get("p50_latency_ms")),
            "p90_latency_ms": _sanitize_latency_ms(se_dict.get("p90_latency_ms")),
            "avg_latency_ms": _sanitize_latency_ms(se_dict.get("avg_latency_ms")),
        },
        "trends_24h": trends_snapshot,
        "regions": region_rows[:16],
        "region_count": healthy_region_count,
        "avg_latency_ms": avg_latency_ms,
        "egress_mix": _aggregate_public_egress(summary_data.get("egress_types")),
    }
    if isinstance(raw_trends, dict):
        out["trends"] = _sanitize_public_trends_snapshot(raw_trends)
    return out


def fetch_public_pool_showcase(
    state: Any,
    cfg: Optional[PoolAdminConfig] = None,
    *,
    force: bool = False,
) -> Dict[str, Any]:
    """Return strictly allowlisted public-safe IP-Pool showcase telemetry with 30s TTL cache.

    Uses a 5.0s short negative cache when upstream ip-pool-core is unreachable to protect
    loopback during transient restarts while permitting quick recovery (and deterministic
    unit testing via ``clear_public_showcase_cache()``). Never calls ``/v1/subscriptions``
    or leaks internal/admin fields.
    """
    conf = cfg or load_config()
    pf_cfg = pool_feed.load_config()
    share_limit = max(0, min(pool_feed._MAX_PROXIES, _safe_int(pf_cfg.limit, 0)))
    share_min_score = max(0, min(100, _safe_int(pf_cfg.min_score, 65)))
    local_sync = _public_local_sync(state, share_limit)

    if not force:
        cached = _public_cache_get(_PUBLIC_SHOWCASE_CACHE, conf.api_base)
        if cached is not None:
            cached["local_sync"] = local_sync
            return cached

    now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    summary_code, summary_data = _pool_request(
        conf,
        "GET",
        f"/v1/observability/summary?include_events=false&share_limit={share_limit}&share_min_score={share_min_score}",
        token=conf.read_token,
        timeout=2.5,
    )
    pool_reachable = (
        summary_code == 200
        and isinstance(summary_data, dict)
        and isinstance(summary_data.get("pool_health"), dict)
    )
    if pool_reachable:
        upstream_payload = _build_public_showcase_from_summary(
            summary_data,
            share_limit=share_limit,
            now_iso=now_iso,
        )
        _public_cache_set(_PUBLIC_SHOWCASE_CACHE, conf.api_base, upstream_payload, _PUBLIC_SHOWCASE_TTL_S)
    else:
        upstream_payload = {
            "ok": False,
            "pool_reachable": False,
            "generated_at": now_iso,
            "pool_health": {
                "total_nodes": 0,
                "healthy_nodes": 0,
                "degraded_nodes": 0,
                "health_rate_pct": 0.0,
            },
            "share_export": {
                "count": 0,
                "limit": share_limit,
                "qualified": 0,
                "eligible": 0,
                "region_count": 0,
                "regions": [],
                "p50_latency_ms": None,
                "p90_latency_ms": None,
                "avg_latency_ms": None,
            },
            "trends_24h": _sanitize_public_trends_snapshot(None),
            "regions": [],
            "region_count": 0,
            "avg_latency_ms": None,
            "egress_mix": [],
        }
        _public_cache_set(_PUBLIC_SHOWCASE_CACHE, conf.api_base, upstream_payload, _PUBLIC_SHOWCASE_NEG_TTL_S)

    return {**upstream_payload, "local_sync": local_sync}


def fetch_public_trends(
    hours: int = 24,
    cfg: Optional[PoolAdminConfig] = None,
    *,
    force: bool = False,
) -> Tuple[int, Dict[str, Any]]:
    """Return strictly allowlisted public health & latency trends with 60s TTL cache."""
    conf = cfg or load_config()
    norm_h, norm_b = _normalize_public_trend_hours(hours)
    cache_key = (conf.api_base, norm_h)

    if not force:
        cached = _public_cache_get(_PUBLIC_TRENDS_CACHE, cache_key)
        if cached is not None:
            return 200, cached

    code, payload = _pool_request(
        conf,
        "GET",
        f"/v1/observability/trends?hours={norm_h}&bucket_minutes={norm_b}",
        token=conf.read_token,
        timeout=5.0,
    )
    if code != 200 or not isinstance(payload, dict):
        return (code if code != 200 else 502), {
            "ok": False,
            "error": "trends temporarily unavailable",
        }

    now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    raw_labels = payload.get("labels")
    labels = [str(item)[:32] for item in raw_labels] if isinstance(raw_labels, list) else []

    health_rate_pct = _sanitize_rate_series(payload.get("health_rate_pct"))
    avg_latency_ms = _sanitize_latency_series(payload.get("avg_latency_ms"))
    p50_latency_ms = _sanitize_latency_series(payload.get("p50_latency_ms"))
    p90_latency_ms = _sanitize_latency_series(payload.get("p90_latency_ms"))

    raw_summary = payload.get("summary")
    summary_dict = raw_summary if isinstance(raw_summary, dict) else {}
    raw_probe_total = payload.get("probe_total")
    raw_probe_ok = payload.get("probe_ok")
    fallback_total_probes = (
        sum(max(0, _safe_int(x, 0)) for x in raw_probe_total)
        if isinstance(raw_probe_total, list)
        else 0
    )
    fallback_ok_probes = (
        sum(max(0, _safe_int(x, 0)) for x in raw_probe_ok)
        if isinstance(raw_probe_ok, list)
        else 0
    )
    cur_health = _safe_float(summary_dict.get("current_health_rate_pct"), None)
    delta_health = _safe_float(summary_dict.get("delta_health_rate_pct"), None)

    out: Dict[str, Any] = {
        "ok": True,
        "generated_at": str(payload.get("generated_at") or now_iso)[:64],
        "hours": norm_h,
        "bucket_minutes": norm_b,
        "labels": labels,
        "health_rate_pct": health_rate_pct,
        "avg_latency_ms": avg_latency_ms,
        "p50_latency_ms": p50_latency_ms,
        "p90_latency_ms": p90_latency_ms,
        "summary": {
            "current_health_rate_pct": round(cur_health, 1) if cur_health is not None else None,
            "delta_health_rate_pct": round(delta_health, 1) if delta_health is not None else None,
            "current_avg_latency_ms": _sanitize_latency_ms(summary_dict.get("current_avg_latency_ms")),
            "current_p50_latency_ms": _sanitize_latency_ms(summary_dict.get("current_p50_latency_ms")),
            "current_p90_latency_ms": _sanitize_latency_ms(summary_dict.get("current_p90_latency_ms")),
            "total_probes": max(0, _safe_int(summary_dict.get("total_probes"), fallback_total_probes)),
            "ok_probes": max(0, _safe_int(summary_dict.get("ok_probes"), fallback_ok_probes)),
        },
    }
    _public_cache_set(_PUBLIC_TRENDS_CACHE, cache_key, out, _PUBLIC_TRENDS_TTL_S)
    return 200, out
