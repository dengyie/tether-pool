"""Admin-only BFF client proxying IP-Pool control-plane operations from loopback API.

Security boundary:
- Communicates only with the local IP-Pool HTTP control plane (`http://127.0.0.1:9100`).
- Never reads or opens IP-Pool's secrets files directly.
- Never echoes bearer tokens or upstream subscription secrets back to callers.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode

try:  # package import (`src.pool_admin`)
    from . import share_constants as _sh
    from . import usage_outbox
except ImportError:  # top-level import (`sys.path` includes `src/`)
    import share_constants as _sh  # noqa: F401
    import usage_outbox

_MAX_RESPONSE_BYTES = 4 * 1024 * 1024
_URL_REDACT_RE = re.compile(r"https?://[^\s'\"<>),]+", re.I)

_POOL_TO_SHARE_HEALTH = {
    "healthy": "alive",
    "degraded": "suspect",
    "half_open": "suspect",
    "dead": "dead",
    "disabled": "unmanaged",
    "unprobed": "unmanaged",
}


def _redact_error(text: Any) -> str:
    return _URL_REDACT_RE.sub("https://***", str(text or "")).strip()[:300]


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

    summary_code, summary_data = _pool_request(
        conf,
        "GET",
        "/v1/observability/summary?include_events=true&events_limit=30&share_limit=40",
        token=conf.read_token,
    )
    pool_reachable = summary_code == 200 and isinstance(summary_data, dict) and "pool_health" in summary_data
    errors: List[str] = []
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
        t = str(tag)
        if re.fullmatch(r"s\d+", t):
            return t
    for cand in ("skyward", "teleapisub", "pigeonw", "manual", "home"):
        if cand in (tags or []):
            return cand
    return "other"


def fetch_nodes(
    cfg: Optional[PoolAdminConfig] = None,
    *,
    q: str = "",
    region: str = "",
    status: str = "",
    policy: str = "",
    source: str = "",
    preset: str = "",
    page: int = 1,
    page_size: int = 25,
) -> Tuple[int, Dict[str, Any]]:
    """Query, filter, and paginate IP-Pool nodes for export & lifecycle inspection."""
    conf = cfg or load_config()
    tok = conf.admin_token or conf.read_token
    code, payload = _pool_request(conf, "GET", "/v1/nodes?limit=2500", token=tok, timeout=15.0)
    if code != 200:
        return code, {"ok": False, "error": str(payload.get("error") or f"HTTP {code}")}

    raw_nodes = payload.get("items") or []
    q_norm = (q or "").strip().lower()
    reg_norm = (region or "").strip().lower()
    st_norm = (status or "").strip().lower()
    pol_norm = (policy or "").strip().lower()
    src_norm = (source or "").strip().lower()
    preset_norm = (preset or "").strip().lower()

    all_regions: set[str] = set()
    all_sources: set[str] = set()
    filtered: List[Dict[str, Any]] = []

    for node in raw_nodes:
        if not isinstance(node, dict):
            continue
        tags = [str(t) for t in (node.get("tags") or [])]
        n_reg = str(node.get("region") or "global").lower()
        n_status = str(node.get("status") or "unprobed").lower()
        n_policy = _node_share_policy(tags)
        n_source = _node_source_tag(tags)
        n_egress = str(node.get("egress_type") or "")
        n_tier = str(node.get("tier") or "standard")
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
        if preset_norm == "residential":
            is_res_tag = any(t.lower() in ("residential", "home", "isp") for t in tags)
            is_standalone = not bool(re.fullmatch(r"s\d+", n_source))
            if not (n_egress == "residential" or n_tier == "premium" or is_res_tag or is_standalone):
                continue

        name = str(node.get("name") or "")
        vendor = str(node.get("vendor_name") or "")
        exit_ip = str(node.get("exit_ip") or "")
        if q_norm and not (
            q_norm in name.lower()
            or q_norm in vendor.lower()
            or q_norm in exit_ip.lower()
            or q_norm in n_reg
            or q_norm in n_source
        ):
            continue

        filtered.append({
            "name": name,
            "region": n_reg,
            "status": n_status,
            "share_status": _POOL_TO_SHARE_HEALTH.get(n_status, "unmanaged"),
            "egress_type": str(node.get("egress_type") or ""),
            "tier": str(node.get("tier") or "standard"),
            "quality_score": round(float(node.get("quality_score") or 0.0), 1),
            "latency_ms": (
                round(float(node["latency_ms"]), 1)
                if node.get("latency_ms") is not None
                else None
            ),
            "consecutive_failures": int(node.get("consecutive_failures") or 0),
            "share_policy": n_policy,
            "source": n_source,
            "exit_ip": exit_ip,
            "vendor_name": vendor,
            "tags": tags[:12],
        })

    pol_rank = {"allow": 0, "auto": 1, "deny": 2}
    st_rank = {"healthy": 0, "degraded": 1, "half_open": 2, "unprobed": 3, "dead": 4, "disabled": 5}
    filtered.sort(
        key=lambda item: (
            pol_rank.get(item["share_policy"], 9),
            st_rank.get(item["status"], 9),
            -float(item["quality_score"]),
            item["name"],
        )
    )

    safe_size = max(5, min(100, int(page_size or 25)))
    total = len(filtered)
    total_pages = max(1, (total + safe_size - 1) // safe_size)
    safe_page = max(1, min(total_pages, int(page or 1)))
    start = (safe_page - 1) * safe_size

    return 200, {
        "ok": True,
        "total": total,
        "page": safe_page,
        "page_size": safe_size,
        "total_pages": total_pages,
        "regions": sorted(all_regions),
        "sources": sorted(all_sources),
        "items": filtered[start:start + safe_size],
    }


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
