"""Direct TetherPool export feed: fetch, validate, cache, and build proxy overlays.

Security & trust boundary:
- Consumes ``GET /v1/export/clash?mode=share`` from the pool control plane.
- Private/relay-pinned entries MUST carry scoped ``exp_*`` credentials (never
  master ``GATEWAY_PASSWORD``); entries without scoped credentials fail closed
  and are discarded.
- Falls back to atomic disk cache (``0600``) when the pool control plane is
  temporarily unavailable so subscriber renders stay resilient.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
import math
import os
import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlencode

try:  # imported as package (src.pool_feed)
    from . import share_constants as _sh
    from . import store_io
except ImportError:  # imported top-level with src/ on sys.path
    import share_constants as _sh
    import store_io

_SHARED_ROOT = Path(__file__).resolve().parents[2] / "shared"
if _SHARED_ROOT.is_dir() and str(_SHARED_ROOT) not in sys.path:
    sys.path.insert(0, str(_SHARED_ROOT))

LOGGER = logging.getLogger("mango-share.pool-feed")

try:
    from mango_shared.region import canonical_region
except ImportError:
    def canonical_region(value: Optional[str]) -> str:
        return (value or "").strip().lower()

_MAX_FEED_BYTES = 1024 * 1024
_MAX_PROXIES = 200
POOL_PREFIX = "[ip-pool] "
DEFAULT_GROUP_NAME = "IP-Pool"
VALID_TYPES = frozenset({"http", "socks5"})
_HOST_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?\Z")
_REGION_FLAGS = {
    "hk": "🇭🇰 HK", "jp": "🇯🇵 JP", "sg": "🇸🇬 SG", "tw": "🇹🇼 TW",
    "us": "🇺🇸 US", "us-west": "🇺🇸 US-W", "us-east": "🇺🇸 US-E", "us-central": "🇺🇸 US-C",
    "de": "🇩🇪 DE", "gb": "🇬🇧 GB", "kr": "🇰🇷 KR", "nl": "🇳🇱 NL",
    "fr": "🇫🇷 FR", "ca": "🇨🇦 CA", "au": "🇦🇺 AU", "in": "🇮🇳 IN",
    "th": "🇹🇭 TH", "vn": "🇻🇳 VN", "id": "🇮🇩 ID", "ph": "🇵🇭 PH",
    "lt": "🇱🇹 LT", "ro": "🇷🇴 RO", "cz": "🇨🇿 CZ", "hu": "🇭🇺 HU",
    "at": "🇦🇹 AT", "be": "🇧🇪 BE", "dk": "🇩🇰 DK", "ie": "🇮🇪 IE",
    "pt": "🇵🇹 PT", "gr": "🇬🇷 GR", "ua": "🇺🇦 UA",
}
_REGIONAL_GROUP_ORDER: Tuple[str, ...] = (
    "🇭🇰 香港",
    "🇯🇵 日本",
    "🇸🇬 新加坡",
    "🇺🇸 美国",
    "🇹🇼 台湾",
    "🇰🇷 韩国",
    "🇪🇺 欧洲",
)
_EU_FLAGS: Tuple[str, ...] = (
    "🇩🇪", "🇬🇧", "🇳🇱", "🇫🇷", "🇨🇭", "🇮🇹", "🇪🇸", "🇵🇱",
    "🇸🇪", "🇫🇮", "🇳🇴", "🇷🇴", "🇨🇿", "🇱🇻", "🇺🇦",
    "🇱🇹", "🇦🇹", "🇧🇪", "🇩🇰", "🇮🇪", "🇵🇹", "🇬🇷", "🇭🇺",
    "🇧🇬", "🇸🇰", "🇸🇮", "🇭🇷", "🇪🇪",
)
_EU_ISOS: Tuple[str, ...] = (
    "DE", "GB", "NL", "FR", "CH", "IT", "ES", "PL",
    "SE", "FI", "NO", "RO", "CZ", "LV", "UA",
    "LT", "AT", "BE", "DK", "IE", "PT", "GR", "HU",
    "BG", "SK", "SI", "HR", "EE",
)
_FLAG_TO_REGIONAL_LABEL: Dict[str, str] = {
    "🇭🇰": "🇭🇰 香港",
    "🇯🇵": "🇯🇵 日本",
    "🇸🇬": "🇸🇬 新加坡",
    "🇺🇸": "🇺🇸 美国",
    "🇹🇼": "🇹🇼 台湾",
    "🇰🇷": "🇰🇷 韩国",
    **{flag: "🇪🇺 欧洲" for flag in _EU_FLAGS},
}
_ISO_TO_REGIONAL_LABEL: Dict[str, str] = {
    "HK": "🇭🇰 香港",
    "JP": "🇯🇵 日本",
    "SG": "🇸🇬 新加坡",
    "US": "🇺🇸 美国",
    "TW": "🇹🇼 台湾",
    "KR": "🇰🇷 韩国",
    **{code: "🇪🇺 欧洲" for code in _EU_ISOS},
}
_FLAG_SEARCH_RE = re.compile("|".join(re.escape(k) for k in _FLAG_TO_REGIONAL_LABEL))
_LEADING_ISO_RE = re.compile(
    r"^(" + "|".join(_ISO_TO_REGIONAL_LABEL) + r")(?=$|[\s·\-_/:.])"
)
_BOUNDED_ISO_RE = re.compile(
    r"(?<![A-Za-z0-9])(" + "|".join(_ISO_TO_REGIONAL_LABEL) + r")(?=$|[\s·\-_/:.])"
)


@dataclass
class PoolFeedConfig:
    """Resolved pool-feed configuration (all from env, all optional)."""

    enabled: bool = False
    api_base: str = "http://127.0.0.1:9100"
    token: str = ""
    service: str = "backbone"
    limit: int = 30
    min_score: int = 65
    ttl: int = 300
    stale_max: int = 3600
    timeout: float = 5.0
    state_dir: Path = Path("pool-feed")
    group_name: str = DEFAULT_GROUP_NAME
    prefix: str = POOL_PREFIX
    last_contract_version: str = ""

    def fingerprint(self) -> Dict[str, Any]:
        """Render-cache fingerprint without secrets or URLs."""
        return {
            "limit": self.limit,
            "min_score": self.min_score,
            "group_name": self.group_name,
            "prefix": self.prefix,
        }


def _env_number(env: Dict[str, str], key: str, default, cast, low, high):
    raw = env.get(key)
    if raw is None or str(raw).strip() == "":
        return default
    try:
        value = cast(str(raw).strip())
    except (TypeError, ValueError):
        return default
    if isinstance(value, float) and value != value:
        return default
    if value < low:
        return low
    if value > high:
        return high
    return value


def load_config(env: Optional[Dict[str, str]] = None) -> PoolFeedConfig:
    """Read pool-feed config from ``env`` (defaults to os.environ)."""
    if env is None:
        env = os.environ
    api_base = (
        env.get("SHARE_POOL_API_BASE")
        or env.get("SHARE_BACKBONE_API_BASE")
        or "http://127.0.0.1:9100"
    ).strip().rstrip("/")
    token = (
        env.get("SHARE_POOL_EXPORT_TOKEN")
        or env.get("SHARE_POOL_TOKEN")
        or env.get("SHARE_BACKBONE_TOKEN")
        or ""
    ).strip()
    service = (env.get("SHARE_POOL_SERVICE") or "backbone").strip() or "backbone"
    limit = _env_number(env, "SHARE_POOL_LIMIT", 100, int, 1, _MAX_PROXIES)
    min_score = _env_number(env, "SHARE_POOL_MIN_SCORE", 65, int, 0, 100)
    ttl = _env_number(env, "SHARE_POOL_TTL", 300, int, 30, 86400)
    stale_max = _env_number(env, "SHARE_POOL_STALE_MAX", 3600, int, ttl, 7 * 86400)
    timeout = _env_number(env, "SHARE_POOL_TIMEOUT", 5.0, float, 0.5, 30.0)
    raw_state = env.get("SHARE_POOL_STATE_DIR")
    pstate = Path(raw_state) if raw_state else _sh.state_dir(env) / "pool-feed"
    group_name = (env.get("SHARE_POOL_GROUP_NAME") or DEFAULT_GROUP_NAME).strip() or DEFAULT_GROUP_NAME
    return PoolFeedConfig(
        enabled=(env.get("SHARE_POOL_FEED", "") == "1"),
        api_base=api_base,
        token=token,
        service=service,
        limit=limit,
        min_score=min_score,
        ttl=ttl,
        stale_max=stale_max,
        timeout=timeout,
        state_dir=pstate,
        group_name=group_name,
        prefix=POOL_PREFIX,
    )


def feed_digest(proxies: List[Dict[str, Any]]) -> str:
    """Canonical sha256 over sanitized feed proxies."""
    canonical = json.dumps(proxies, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _is_valid_server(server: Any) -> bool:
    if not isinstance(server, str) or server != server.strip() or not server:
        return False
    if any(ord(c) < 32 or ord(c) == 127 for c in server):
        return False
    host = server.strip("[]")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        low = server.lower()
        return (
            len(server) <= 253
            and bool(_HOST_RE.match(server))
            and low != "localhost"
            and not low.endswith((".localhost", ".local"))
        )
    return not (ip.is_loopback or ip.is_unspecified or ip.is_link_local or ip.is_multicast)


def _is_private_server(server: str) -> bool:
    host = str(server or "").strip().strip("[]")
    if not host:
        return False
    if host.lower() == "localhost":
        return True
    try:
        return not ipaddress.ip_address(host).is_global
    except ValueError:
        return False


def _format_proxy_name(raw: Dict[str, Any], prefix: str) -> str:
    raw_name = str(raw.get("name") or "").strip()
    display = str(raw.get("display_name") or "").strip()
    if display:
        base = display
    elif raw_name.startswith(prefix):
        base = raw_name[len(prefix):].strip()
    else:
        canon = canonical_region(raw.get("region"))
        if canon:
            tag = _REGION_FLAGS.get(canon, f"🌐 {canon.upper()}")
            base = f"{tag} · {raw_name}"
        else:
            base = raw_name
    return base if base.startswith(prefix) else f"{prefix}{base}"


def _sanitize_proxy(raw: Any, prefix: str = POOL_PREFIX) -> Optional[Dict[str, Any]]:
    """Validate one exported pool proxy and enforce scoped `exp_*` relay auth."""
    if not isinstance(raw, dict):
        return None
    raw_name = raw.get("name")
    if not isinstance(raw_name, str) or not raw_name.strip():
        return None
    ptype = str(raw.get("type") or "").strip().lower()
    if ptype not in VALID_TYPES:
        return None
    raw_port = raw.get("port")
    if isinstance(raw_port, bool):
        return None
    try:
        port = int(raw_port)
    except (TypeError, ValueError):
        return None
    if not 1 <= port <= 65535:
        return None
    server = raw.get("server")
    if not _is_valid_server(server):
        return None

    username = raw.get("username")
    password = raw.get("password")
    is_relay_entry = (
        _is_private_server(server)
        or (isinstance(username, str) and "clash-export__node_" in username)
        or raw.get("auth_scope") == "pinned_export"
    )
    if is_relay_entry:
        # Zero-trust fail-closed guard: relay entries into public share MUST carry
        # per-node `exp_*` HMAC passwords and `node_` pinning, never master password.
        if (
            ptype != "http"
            or not isinstance(username, str)
            or "__node_" not in username
            or not isinstance(password, str)
            or not password.startswith("exp_")
        ):
            return None

    clean: Dict[str, Any] = {
        "name": _format_proxy_name(raw, prefix),
        "type": ptype,
        "server": server,
        "port": port,
        "udp": bool(raw.get("udp", ptype == "socks5")),
    }
    if isinstance(username, str) and username.strip():
        clean["username"] = username.strip()
    if isinstance(password, str) and password.strip():
        clean["password"] = password.strip()
    return clean


def _unique_name(name: str, seen: set[str]) -> str:
    candidate = name
    idx = 2
    while candidate in seen:
        candidate = f"{name} #{idx}"
        idx += 1
    seen.add(candidate)
    return candidate


def _sanitize_cached_proxy(raw: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(raw, dict):
        return None
    name = raw.get("name")
    if not isinstance(name, str) or not name.strip():
        return None
    return _sanitize_proxy(raw, prefix=POOL_PREFIX)


def _extract_display_meta(raw: Dict[str, Any], clean: Dict[str, Any], fetched_at_iso: str) -> Dict[str, Any]:
    """Extract non-secret telemetry metadata for /nodes and health displays."""
    pool_status = str(raw.get("status") or "healthy").strip().lower() or "healthy"
    raw_lat = raw.get("latency_ms")
    latency_ms: Optional[float] = None
    if isinstance(raw_lat, (int, float)) and not isinstance(raw_lat, bool) and math.isfinite(float(raw_lat)) and float(raw_lat) >= 0:
        latency_ms = float(raw_lat)
    raw_score = raw.get("score")
    score: Optional[int] = None
    if isinstance(raw_score, (int, float)) and not isinstance(raw_score, bool) and math.isfinite(float(raw_score)):
        score = int(raw_score)
    return {
        "type": clean["type"],
        "udp": bool(clean.get("udp")),
        "pool_status": pool_status,
        "latency_ms": latency_ms,
        "region": str(raw.get("region") or "").strip(),
        "score": score,
        "private": _is_private_server(str(clean.get("server") or "")),
        "residential": bool(raw.get("residential") or ("🏠家宽" in clean["name"])),
        "fetched_at": fetched_at_iso,
    }


def _read_cache(state_path: Path) -> Optional[Tuple[List[Dict[str, Any]], float]]:
    try:
        with open(state_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        fetched_at = data.get("fetched_at")
        raw_proxies = data.get("proxies")
        if not isinstance(raw_proxies, list) or not fetched_at:
            return None
        proxies = [p for p in (_sanitize_cached_proxy(x) for x in raw_proxies) if p is not None]
        if not proxies:
            return None
        dt = datetime.fromisoformat(str(fetched_at).replace("Z", "+00:00"))
        return proxies, dt.timestamp()
    except Exception:
        return None


def load_display_meta(cfg: PoolFeedConfig) -> Tuple[Dict[str, Dict[str, Any]], str, str]:
    """Read non-secret node telemetry from pool-feed cache (never includes URLs/secrets)."""
    state_path = cfg.state_dir / "pool-feed.json"
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
    except Exception:
        return {}, "", ""
    if not isinstance(data, dict):
        return {}, "", ""
    fetched_at = str(data.get("fetched_at") or "").strip()
    contract = str(data.get("contract_version") or "").strip()
    raw_meta = data.get("display_meta")
    if isinstance(raw_meta, dict):
        clean_meta: Dict[str, Dict[str, Any]] = {}
        for name, item in raw_meta.items():
            if isinstance(name, str) and isinstance(item, dict):
                clean_meta[name] = dict(item)
        return clean_meta, fetched_at, contract
    rebuilt: Dict[str, Dict[str, Any]] = {}
    for p in data.get("proxies") or []:
        if isinstance(p, dict) and isinstance(p.get("name"), str):
            rebuilt[p["name"]] = {
                "type": str(p.get("type") or "http"),
                "udp": bool(p.get("udp")),
                "pool_status": "healthy",
                "latency_ms": None,
                "region": "",
                "score": None,
                "private": _is_private_server(str(p.get("server") or "")),
                "residential": bool(p.get("residential") or ("🏠家宽" in p["name"])),
                "fetched_at": fetched_at,
            }
    return rebuilt, fetched_at, contract


def status_snapshot(
    cfg: PoolFeedConfig,
    memo_meta: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Return non-secret /health summary for pool_feed."""
    if not cfg.enabled:
        return {
            "enabled": False,
            "status": "disabled",
            "count": 0,
            "limit": cfg.limit,
            "min_score": cfg.min_score,
            "contract": "",
            "fetched_at": None,
            "error": "",
        }
    info = dict(memo_meta or {})
    meta_map, disk_fetched, disk_contract = load_display_meta(cfg)
    disk_count = len(meta_map)
    if not disk_count:
        cached = _read_cache(cfg.state_dir / "pool-feed.json")
        if cached is not None:
            disk_count = len(cached[0])
    return {
        "enabled": True,
        "status": str(info.get("status") or ("fresh" if disk_count else "cold")),
        "count": int(info.get("count") if info.get("count") is not None else disk_count),
        "limit": cfg.limit,
        "min_score": cfg.min_score,
        "contract": str(info.get("contract") or cfg.last_contract_version or disk_contract or ""),
        "fetched_at": info.get("fetched_at") or (disk_fetched or None),
        "error": str(info.get("error") or ""),
    }


def _write_cache(
    state_path: Path,
    proxies: List[Dict[str, Any]],
    now_epoch: float,
    display_meta: Optional[Dict[str, Dict[str, Any]]] = None,
    contract_version: str = "",
) -> None:
    try:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(state_path.parent, 0o700)
    except OSError:
        pass
    payload = {
        "fetched_at": datetime.fromtimestamp(
            now_epoch, timezone.utc).isoformat().replace("+00:00", "Z"),
        "contract_version": str(contract_version or ""),
        "proxies": proxies,
        "display_meta": display_meta or {},
        "digest": feed_digest(proxies),
    }
    store_io.atomic_write_text(
        state_path,
        json.dumps(payload, indent=2, ensure_ascii=False),
        mode=0o600,
        preserve_owner=True,
        fsync=False,
        prefix=".pool-feed-",
    )


def _record_contract_version(response: Any, cfg: PoolFeedConfig) -> None:
    headers = getattr(response, "headers", None)
    ver = ""
    if headers is not None:
        getter = getattr(headers, "get", None)
        if callable(getter):
            ver = str(getter("X-Contract-Version", "") or "").strip()
    if not ver:
        getheader = getattr(response, "getheader", None)
        if callable(getheader):
            ver = str(getheader("X-Contract-Version", "") or "").strip()
    if ver:
        cfg.last_contract_version = ver


def fetch_feed(
    cfg: PoolFeedConfig,
    now: Optional[float] = None,
    urlopen=None,
    *,
    force: bool = False,
) -> Tuple[List[Dict[str, Any]], str, str]:
    """Fetch pool clash export with TTL cache and bounded stale fallback."""
    if not cfg.enabled:
        return [], "unavailable", "feature_disabled"

    current = time.time() if now is None else float(now)
    state_path = cfg.state_dir / "pool-feed.json"
    cache = _read_cache(state_path)
    if not force and cache is not None and current - cache[1] < cfg.ttl:
        return cache[0], "fresh", "cache_hit"

    query = urlencode({
        "mode": "share",
        "limit": cfg.limit,
        "min_score": cfg.min_score,
        "service": cfg.service,
    })
    url = f"{cfg.api_base}/v1/export/clash?{query}"
    headers = {"Accept": "application/json"}
    if cfg.token:
        headers["Authorization"] = f"Bearer {cfg.token}"

    try:
        if urlopen is None:
            import urllib.request

            request = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(request, timeout=cfg.timeout) as resp:
                raw = resp.read(_MAX_FEED_BYTES + 1)
                _record_contract_version(resp, cfg)
        else:
            resp = urlopen(url, headers=headers, timeout=cfg.timeout)
            try:
                try:
                    raw = resp.read(_MAX_FEED_BYTES + 1)
                except TypeError:
                    raw = resp.read()
                _record_contract_version(resp, cfg)
            finally:
                close_fn = getattr(resp, "close", None)
                if callable(close_fn):
                    close_fn()

        if len(raw) > _MAX_FEED_BYTES:
            raise ValueError("pool feed payload exceeds size cap")
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        doc = json.loads(raw)
        if not isinstance(doc, dict) or not isinstance(doc.get("proxies"), list):
            raise ValueError("pool feed response is missing proxies list")

        cleaned: List[Dict[str, Any]] = []
        display_meta: Dict[str, Dict[str, Any]] = {}
        seen_names: set[str] = set()
        fetched_iso = datetime.fromtimestamp(
            current, timezone.utc).isoformat().replace("+00:00", "Z")
        for item in doc["proxies"][: cfg.limit]:
            proxy = _sanitize_proxy(item, prefix=cfg.prefix)
            if proxy is None:
                continue
            proxy["name"] = _unique_name(proxy["name"], seen_names)
            cleaned.append(proxy)
            display_meta[proxy["name"]] = _extract_display_meta(item, proxy, fetched_iso)

        if not cleaned:
            raise ValueError("pool feed produced zero valid proxies")

        _write_cache(
            state_path,
            cleaned,
            current,
            display_meta=display_meta,
            contract_version=cfg.last_contract_version,
        )
        return cleaned, "fresh", "fetched"
    except Exception as exc:
        if cache is not None and current - cache[1] < cfg.stale_max:
            return cache[0], "stale", f"error:{type(exc).__name__}"
        return [], "unavailable", f"error:{type(exc).__name__}"


def _url_test_group(name: str, proxies: List[str]) -> Dict[str, Any]:
    """Build a standard lazy Clash url-test proxy-group entry."""
    return {
        "name": name,
        "type": "url-test",
        "url": "http://www.gstatic.com/generate_204",
        "interval": 300,
        "tolerance": 80,
        "lazy": True,
        "proxies": proxies,
    }


def _is_residential_proxy_name(name: str) -> bool:
    """Return True when ``name`` marks a non-owner residential pool node."""
    text = str(name or "").strip()
    if not text or "[owner]" in text.lower():
        return False
    body = text[len(POOL_PREFIX):].strip() if text.startswith(POOL_PREFIX) else text
    return "🏠家宽" in body


def build_overlay(
    proxies: List[Dict[str, Any]],
    cfg: PoolFeedConfig,
    *,
    exclude: Iterable[str] = (),
    existing_names: Iterable[str] = (),
) -> Tuple[List[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """Filter and build url-test group for pool proxies merged into share."""
    excluded = {str(x).strip() for x in exclude if x}
    used = {str(x) for x in existing_names if x}
    added: List[Dict[str, Any]] = []
    for p in proxies:
        if not isinstance(p, dict):
            continue
        name = str(p.get("name") or "").strip()
        if not name:
            continue
        raw_suffix = name[len(cfg.prefix):] if name.startswith(cfg.prefix) else name
        if name in excluded or raw_suffix in excluded:
            continue
        clone = dict(p)
        clone["name"] = _unique_name(name, used)
        added.append(clone)
    if not added:
        return [], None
    return added, _url_test_group(cfg.group_name, [p["name"] for p in added])


def _classify_proxy_region(name: str, prefix: str = POOL_PREFIX) -> Optional[str]:
    text = str(name or "").strip()
    if not text:
        return None
    flag_match = _FLAG_SEARCH_RE.search(text)
    if flag_match:
        return _FLAG_TO_REGIONAL_LABEL.get(flag_match.group(0))
    body = text[len(prefix):].strip() if prefix and text.startswith(prefix) else text
    if body.startswith(POOL_PREFIX):
        body = body[len(POOL_PREFIX):].strip()
    if body.startswith("🌐"):
        body = body[1:].strip()
    lead_match = _LEADING_ISO_RE.match(body)
    if lead_match:
        return _ISO_TO_REGIONAL_LABEL.get(lead_match.group(1))
    bounded_match = _BOUNDED_ISO_RE.search(body)
    if bounded_match:
        return _ISO_TO_REGIONAL_LABEL.get(bounded_match.group(1))
    return None


def build_regional_groups(
    proxies: List[Dict[str, Any]],
    cfg: PoolFeedConfig,
    *,
    min_nodes: int = 2,
) -> List[Dict[str, Any]]:
    """Build deterministic residential and per-region url-test groups preserving feed proxy order."""
    threshold = max(1, int(min_nodes))
    res_members: List[str] = []
    buckets: Dict[str, List[str]] = {label: [] for label in _REGIONAL_GROUP_ORDER}
    for p in proxies:
        if not isinstance(p, dict):
            continue
        name = str(p.get("name") or "").strip()
        if not name or "[owner]" in name.lower():
            continue
        if _is_residential_proxy_name(name):
            res_members.append(name)
        label = _classify_proxy_region(name, cfg.prefix)
        if label in buckets:
            buckets[label].append(name)
    groups: List[Dict[str, Any]] = []
    if res_members:
        groups.append(_url_test_group(f"{cfg.group_name} · 🏠 家宽", res_members))
    for label in _REGIONAL_GROUP_ORDER:
        members = buckets[label]
        if len(members) < threshold:
            continue
        groups.append(_url_test_group(f"{cfg.group_name} · {label}", members))
    return groups
