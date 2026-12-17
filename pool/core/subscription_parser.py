"""Pure-Python Clash YAML & Base64 URI subscription parser, region detector, and secret redactor.

Shared by ``scripts/sub_pool_refresh.py`` and ``core/subscription_registry.py`` so
offline refresh and HTTP preflight/import follow identical parsing, filtering,
region detection, and secret-redaction rules. Zero POSIX-only imports so unit
tests run uniformly on Windows and Linux.
"""

from __future__ import annotations

import base64
import json
import re
import urllib.parse
from typing import Any, Dict, List, Optional, Tuple

from core.yaml_util import yaml_safe_load

PERMANENT_HTTP = {401, 403, 404, 410}
RATE_LIMITED_HTTP = {429}
JUNK_SERVERS = {"127.0.0.1", "localhost", "::1", "0.0.0.0"}

_URL_RE = re.compile(r"https?://[^\s'\"<>),]+", re.I)
_SECRET_KV_RE = re.compile(
    r"(?i)\b(token|access_token|api_key|apikey|key|auth|sign|uuid|password|secret)"
    r"=([^&\s'\",;]+)"
)
_B64_CHARS = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/=")
_INFO_ENTRY_RE = re.compile(
    r"剩余流量|套餐到期|官网|放丢失|建议|到期|重置剩余|重置流量"
    r"|订阅地址|订阅链接|流量：|过期|刷新订阅|每次连接"
    r"|在线设备(?:数量)?超过|设备(?:数|数量)?超限|设备已满|超过(?:套餐)?允许(?:设备|值)|超出设备|限制设备"
)
_DEVICE_LIMIT_RE = re.compile(
    r"在线设备(?:数量)?超过|设备(?:数|数量)?超限|设备已满|超过(?:套餐)?允许(?:设备|值)"
    r"|超出设备|限制设备|device\s*limit|too\s+many\s+devices|max(?:imum)?\s+devices",
    re.IGNORECASE,
)


class PermanentSubError(Exception):
    """Permanent upstream rejection (frozen/invalid/unauthorized URL)."""


class RateLimitedSubError(Exception):
    """HTTP 429 transient rate-limit response."""

    def __init__(self, code: int, retry_after: Optional[int] = None) -> None:
        self.retry_after = retry_after
        super().__init__(f"HTTP {code}" + (f" (Retry-After {retry_after}s)" if retry_after else ""))


class DeviceLimitedSubError(Exception):
    """Upstream temporarily withheld nodes due to online device limit."""


def _mask_url(match: re.Match) -> str:
    raw = str(match.group(0))
    try:
        parts = urllib.parse.urlsplit(raw)
    except Exception:
        return "https://***"
    if not parts.netloc:
        return "https://***"
    return f"{parts.scheme}://{parts.netloc}/***" + ("?***" if parts.query else "")


def redact_secrets(text: Any) -> str:
    """Mask subscription URLs and query/key-value credentials in error/log strings."""
    cleaned = _SECRET_KV_RE.sub(r"\1=***", str(text))
    return _URL_RE.sub(_mask_url, cleaned)


def unbool_proxies(proxies: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Restore YAML 1.1 booleans accidentally parsed from strings like 'no'/'on'."""
    for p in proxies:
        for key in ("username", "password", "server"):
            val = p.get(key)
            if isinstance(val, bool):
                p[key] = "true" if val else "false"
    return proxies


def _raise_on_subscription_error(raw: str) -> None:
    """Reject provider JSON/text error payloads before YAML/Base64 parsing hides them."""
    text = str(raw or "")
    compact = re.sub(r"\s+", " ", text).strip()
    if not compact:
        return
    lower = compact.lower()
    if len(compact) <= 512 and "proxies:" not in lower and "://" not in lower:
        markers = ("token is error", "token error", "invalid token", "token expired")
        if any(marker in lower for marker in markers):
            raise PermanentSubError(redact_secrets(compact[:240]))
    if not compact.startswith("{"):
        return
    try:
        payload = json.loads(compact)
    except (TypeError, ValueError):
        return
    if not isinstance(payload, dict):
        return
    status = str(payload.get("status") or "").lower()
    message = str(payload.get("message") or payload.get("error") or "")
    if status in {"fail", "error", "failed"} and message:
        if _DEVICE_LIMIT_RE.search(message):
            raise DeviceLimitedSubError(redact_secrets(message)[:200])
        raise PermanentSubError(redact_secrets(message[:240]))


def is_info_or_notice_proxy_name(name: str) -> bool:
    """Return True if a proxy name is an upstream info/ad or device-limit notice entry."""
    text = str(name or "")
    return bool(_INFO_ENTRY_RE.search(text) or _DEVICE_LIMIT_RE.search(text))


def _has_usable_proxy(proxies: List[Dict[str, Any]]) -> bool:
    for proxy in proxies:
        name = str(proxy.get("name") or "").strip()
        if not name or is_info_or_notice_proxy_name(name):
            continue
        server = str(proxy.get("server") or "").strip()
        try:
            port = int(proxy.get("port") or 0)
        except (TypeError, ValueError):
            port = 0
        if server and port > 1 and server not in JUNK_SERVERS:
            return True
    return False


def _decode_base64_uri_entries(raw: str) -> Tuple[List[Dict[str, Any]], int, Optional[str]]:
    """Decode base64 URI lines, filtering info/notice entries and returning first device-limit match."""
    decoded = _b64_decode_loose(raw).decode("utf-8", "replace")
    filtered_info = 0
    matched_reason: Optional[str] = None
    proxies: List[Dict[str, Any]] = []
    for line in decoded.splitlines():
        line = line.strip()
        if not line or "://" not in line:
            continue
        name_part = urllib.parse.unquote(line.split("#", 1)[1]).strip() if "#" in line else ""
        if name_part and _DEVICE_LIMIT_RE.search(name_part) and matched_reason is None:
            matched_reason = name_part
        if is_info_or_notice_proxy_name(name_part):
            filtered_info += 1
            continue
        proxy = _parse_uri_to_clash(line)
        if proxy:
            proxies.append(proxy)
    return proxies, filtered_info, matched_reason


def inspect_device_limit_payload(raw: str) -> Optional[str]:
    """Detect device-limit errors in YAML, Base64 URI lists, JSON, or compact error text."""
    text = str(raw or "")
    compact = re.sub(r"\s+", " ", text).strip()
    if not compact:
        return None

    def _clean_reason(msg: str) -> str:
        return redact_secrets(re.sub(r"\s+", " ", str(msg or "")).strip())[:200]

    if compact.startswith("{"):
        try:
            payload = json.loads(compact)
        except (TypeError, ValueError):
            payload = None
        if isinstance(payload, dict) and "proxies" not in payload:
            for key in ("message", "error", "msg", "detail", "reason"):
                val = str(payload.get(key) or "").strip()
                if val and _DEVICE_LIMIT_RE.search(val):
                    return _clean_reason(val)
            if len(compact) <= 1024 and _DEVICE_LIMIT_RE.search(compact):
                return _clean_reason(compact)
            return None

    if _looks_like_base64_uri_list(text):
        parsed_uris, _, matched_reason = _decode_base64_uri_entries(text)
        if not _has_usable_proxy(parsed_uris) and matched_reason:
            return _clean_reason(matched_reason)
        return None

    try:
        doc = yaml_safe_load(text)
    except Exception:
        doc = None
    if isinstance(doc, dict) and "proxies" in doc:
        raw_proxies = [p for p in (doc.get("proxies") or []) if isinstance(p, dict)]
        if _has_usable_proxy(raw_proxies):
            return None
        for proxy in raw_proxies:
            name = str(proxy.get("name") or "").strip()
            if name and _DEVICE_LIMIT_RE.search(name):
                return _clean_reason(name)
        for key in ("message", "error", "msg", "detail", "reason"):
            val = str(doc.get(key) or "").strip()
            if val and _DEVICE_LIMIT_RE.search(val):
                return _clean_reason(val)
        return None

    lower = compact.lower()
    is_uri_feed = bool(
        re.search(r"^\s*(?:ss|ssr|vmess|vless|trojan|hysteria2?|hy2|tuic)://", text, re.I | re.M)
    )
    if len(compact) <= 2048 and "proxies:" not in lower and not is_uri_feed:
        if _DEVICE_LIMIT_RE.search(compact):
            return _clean_reason(compact)

    return None


def _b64_decode_loose(raw: str) -> bytes:
    """Decode base64 payloads tolerating whitespace or missing '=' padding."""
    compact = "".join(raw.split())
    pad = "=" * (-len(compact) % 4)
    try:
        return base64.b64decode(compact + pad, validate=True)
    except Exception:
        return base64.b64decode("".join(c for c in compact if c in _B64_CHARS) + pad)


def _looks_like_base64_uri_list(raw: str) -> bool:
    """Return True if raw payload looks like a base64-encoded list of proxy URIs."""
    compact = "".join(raw.split())
    if not compact or any(c not in _B64_CHARS for c in compact):
        return False
    try:
        decoded = _b64_decode_loose(compact).decode("utf-8", "replace")
    except Exception:
        return False
    return bool(re.search(r"^\s*\w+://", decoded, re.M))


def _decode_ss_userinfo(userinfo: str) -> Optional[Tuple[str, str]]:
    """Decode SIP002 base64url(method:password) or plain method:password userinfo."""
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


def _parse_ss_uri(uri: str) -> Optional[Dict[str, Any]]:
    """Parse ss:// SIP002 URI into a Clash/mihomo ss proxy dictionary."""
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
    p: Dict[str, Any] = {
        "name": name,
        "type": "ss",
        "server": server,
        "port": port,
        "cipher": method,
        "password": password,
        "udp": True,
    }
    if plugin:
        parts = urllib.parse.unquote(plugin).split(";")
        kind = parts[0]
        opts: Dict[str, str] = {}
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
            po: Dict[str, Any] = {}
            for src, dst in (("mode", "mode"), ("host", "host"), ("path", "path")):
                if opts.get(src):
                    po[dst] = opts[src]
            if "tls" in opts and opts["tls"].lower() not in ("0", "false", "none"):
                po["tls"] = True
            p["plugin-opts"] = po
        else:
            return None
    return p


def _parse_uri_to_clash(uri: str) -> Optional[Dict[str, Any]]:
    """Parse trojan/hysteria2/vless/ss proxy URIs into Clash proxy dictionaries."""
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
        p: Dict[str, Any] = {
            "name": name,
            "type": "trojan",
            "server": server,
            "port": port,
            "password": userinfo,
            "udp": True,
        }
        if sni:
            p["sni"] = sni
        if insecure:
            p["skip-cert-verify"] = True
        net = q1.get("type") or ""
        if net and net != "tcp":
            p["network"] = net
        return p

    if scheme == "hysteria2":
        if not userinfo:
            return None
        p = {
            "name": name,
            "type": "hysteria2",
            "server": server,
            "port": port,
            "password": userinfo,
        }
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
        p = {
            "name": name,
            "type": "vless",
            "server": server,
            "port": port,
            "uuid": userinfo,
            "udp": True,
        }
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
                return None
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
                if net == "xhttp":
                    p["xhttp-opts"] = {"path": q1["path"], "method": "GET"}
                else:
                    p["ws-opts"] = {"path": q1["path"]}
        return p

    return None


def _decode_base64_uri_subscription(raw: str) -> List[Dict[str, Any]]:
    """Decode a base64 URI subscription body into Clash proxy dicts."""
    proxies, _, _ = _decode_base64_uri_entries(raw)
    return proxies


def parse_subscription_payload(raw: str) -> Tuple[List[Dict[str, Any]], str, int]:
    """Parse Clash YAML or Base64 URI list payload into `(proxies, fmt, filtered_info_count)`."""
    _raise_on_subscription_error(raw)
    if _looks_like_base64_uri_list(raw):
        proxies, filtered_info, _ = _decode_base64_uri_entries(raw)
        return unbool_proxies(proxies), "base64_uri", filtered_info

    doc = yaml_safe_load(raw) or {}
    if not isinstance(doc, dict):
        return [], "clash_yaml", 0
    raw_proxies = [p for p in (doc.get("proxies") or []) if isinstance(p, dict)]
    filtered_info = 0
    kept: List[Dict[str, Any]] = []
    for proxy in raw_proxies:
        if is_info_or_notice_proxy_name(str(proxy.get("name") or "")):
            filtered_info += 1
            continue
        kept.append(proxy)
    return unbool_proxies(kept), "clash_yaml", filtered_info


_CN_REGION = {
    "新加坡": "sg", "香港": "hk", "台湾": "tw", "台灣": "tw", "台北": "tw",
    "澳門": "mo", "澳门": "mo",
    "日本": "jp", "韩国": "kr", "韓國": "kr",
    "美国": "us", "美國": "us", "加拿大": "ca",
    "英国": "gb", "英國": "gb", "德国": "de", "德國": "de",
    "法国": "fr", "法國": "fr", "荷兰": "nl", "荷蘭": "nl",
    "瑞士": "ch", "俄罗斯": "ru", "越南": "vn",
    "马来西亚": "my", "泰国": "th", "菲律宾": "ph",
    "澳大利亚": "au", "土耳其": "tr", "阿联酋": "ae", "巴西": "br",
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

_EN_REGION = {
    "tokyo": "jp", "osaka": "jp", "japan": "jp",
    "singapore": "sg",
    "hongkong": "hk", "hong kong": "hk",
    "taiwan": "tw", "taipei": "tw",
    "macau": "mo", "macao": "mo",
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
    re.IGNORECASE,
)
_SAR_TW_REGIONS = frozenset({"hk", "tw", "mo"})
_SAR_TW_ISO_PAT = re.compile(
    r"(?<![A-Za-z])(hk|tw|mo)(?=\d*(?:[^A-Za-z]|$))",
    re.IGNORECASE,
)


def _sar_or_tw_indicator(name: str) -> Optional[str]:
    """Check HK/TW/MO markers before trusting a CN flag emoji."""
    cn_match = next(
        (v for k, v in _CN_REGION.items() if v in _SAR_TW_REGIONS and k in name),
        None,
    )
    if cn_match:
        return cn_match
    for en_match in _EN_REGION_PAT.finditer(name):
        en_cc = _EN_REGION[en_match.group(0).rstrip("0123456789").lower()]
        if en_cc in _SAR_TW_REGIONS:
            return en_cc
    iso_match = _SAR_TW_ISO_PAT.search(name)
    if iso_match:
        return iso_match.group(1).lower()
    return None


def _flag_cc(name: str) -> Optional[str]:
    """Convert flag emoji pair into lowercase ISO 3166-1 alpha-2 country code."""
    ri = [ord(ch) - 0x1F1E6 for ch in name if 0x1F1E6 <= ord(ch) <= 0x1F1FF]
    if len(ri) >= 2:
        return chr(ord("a") + ri[0]) + chr(ord("a") + ri[1])
    return None


def region_of(name: str) -> str:
    """Infer canonical pool region tag from a proxy display name."""
    cc = _flag_cc(name)
    if cc == "cn":
        cc = _sar_or_tw_indicator(name) or cc
    if not cc:
        m = re.search(r"(?:^|s\d-)([A-Z]{2})(?:[\s_-]|$)", name)
        cc = m.group(1).lower() if m else None
    if not cc:
        cc = next((v for k, v in _CN_REGION.items() if k in name), None)
    if not cc:
        m = _EN_REGION_PAT.search(name)
        cc = _EN_REGION[m.group(0).rstrip("0123456789").lower()] if m else None
    return "us-west" if cc == "us" else (cc or "misc")
