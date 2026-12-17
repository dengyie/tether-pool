"""Subscription source registry, SSRF-safe preflight validator, and async refresh runner.

Physical security boundary:
- Lives ONLY inside `pool/` (`ip-pool-core`, running as root) — `share/` never reads
  or writes `/etc/ip-pool-secrets.env`.
- Treats every subscription URL as a credential: never echoes raw URLs in return
  payloads, persisted metadata, job logs, or exception strings. Always masks as
  `scheme://host[:port]/••••#<sha256[:6]>` and scrubs log lines via `redact_secrets`.
"""

from __future__ import annotations

import datetime as _dt
import glob
import hashlib
import ipaddress
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows test fallback
    fcntl = None  # type: ignore[assignment]

from core.subscription_parser import (
    JUNK_SERVERS,
    PERMANENT_HTTP,
    RATE_LIMITED_HTTP,
    DeviceLimitedSubError,
    PermanentSubError,
    inspect_device_limit_payload,
    parse_subscription_payload,
    redact_secrets,
    region_of,
)
from core.yaml_util import yaml_safe_load

CONTRACT_VERSION = "subscriptions.v1"

_ACTIVE_SUB_RE = re.compile(r"^(?:export\s+)?(SUB(\d+)_(URL|RELAY))=(.*)$")
_DISABLED_SUB_RE = re.compile(
    r"^#\s*DISABLED_([A-Za-z0-9_-]+)\s+(SUB(\d+)_(URL|RELAY))=(.*)$"
)
_SUB_TAG_RE = re.compile(r"^s(\d+)$")
_ANY_SUB_PREFIX_RE = re.compile(r"^s(\d+)-")
_REGION_RE = re.compile(r"^(?:-|auto|[a-z]{2}(?:-[a-z0-9]{1,8})?)$")

MAX_PREFLIGHT_BYTES = 5 * 1024 * 1024  # 5 MiB cap
MAX_REDIRECTS = 5
MAX_URL_LENGTH = 2048
MAX_BACKUPS = 10


class SubscriptionError(Exception):
    """Structured error mapped cleanly to HTTP status codes in routes_subscriptions."""

    def __init__(self, status_code: int, message: str) -> None:
        self.status_code = int(status_code)
        super().__init__(redact_secrets(message))


def _utc_now_iso() -> str:
    return _dt.datetime.now(_dt.timezone.utc).isoformat().replace("+00:00", "Z")


def url_fingerprint(url: str) -> str:
    """Return a 12-hex SHA-256 fingerprint of a normalized subscription URL."""
    cleaned = str(url or "").strip()
    return hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:12]


def mask_subscription_url(url: str) -> str:
    """Mask a subscription URL preserving only scheme, netloc, and short hash."""
    cleaned = str(url or "").strip()
    if not cleaned:
        return "—"
    fp = url_fingerprint(cleaned)[:6]
    try:
        parts = urllib.parse.urlsplit(cleaned)
        scheme = (parts.scheme or "https").lower()
        hostname = parts.hostname or "unknown"
        netloc = f"[{hostname}]" if ":" in hostname else hostname
        if parts.port:
            netloc = f"{netloc}:{parts.port}"
        return f"{scheme}://{netloc}/••••#{fp}"
    except Exception:
        return f"https://unknown/••••#{fp}"


def _is_public_ip(ip_str: str) -> bool:
    """Return True iff `ip_str` parses as a globally routable IP address."""
    try:
        ip_obj = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    if ip_obj.version == 4:
        # Extra explicit CGNAT 100.64.0.0/10 guard alongside is_global/is_private.
        cgnat = ipaddress.ip_network("100.64.0.0/10")
        if ip_obj in cgnat:
            return False
    return bool(
        ip_obj.is_global
        and not (
            ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_multicast
            or ip_obj.is_reserved
            or ip_obj.is_unspecified
        )
    )


def validate_subscription_url(
    url: str,
    *,
    resolve_dns: bool = False,
) -> str:
    """Validate URL syntax and (optionally) verify DNS does not resolve to internal IPs."""
    raw = str(url or "").strip()
    if not raw:
        raise SubscriptionError(422, "subscription URL is required")
    if len(raw) > MAX_URL_LENGTH:
        raise SubscriptionError(422, f"subscription URL exceeds {MAX_URL_LENGTH} chars")
    if any(ch in raw for ch in ("\r", "\n", "\x00", "\t", " ")):
        raise SubscriptionError(422, "subscription URL must not contain whitespace or control chars")
    try:
        parts = urllib.parse.urlsplit(raw)
    except ValueError as exc:
        raise SubscriptionError(422, "malformed subscription URL") from exc
    scheme = (parts.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise SubscriptionError(422, "only http:// or https:// subscription URLs are allowed")
    host = (parts.hostname or "").strip().lower()
    if not host:
        raise SubscriptionError(422, "subscription URL must include a hostname")
    if host in ("localhost", "localhost.localdomain", "metadata.google.internal") or host.endswith(
        (".local", ".internal", ".localhost")
    ):
        raise SubscriptionError(422, f"disallowed internal hostname: {host}")
    try:
        port = parts.port
    except ValueError as exc:
        raise SubscriptionError(422, "invalid port in subscription URL") from exc
    if port is not None and not (1 <= port <= 65535):
        raise SubscriptionError(422, "port out of range")

    if resolve_dns:
        # Check literal IP first so invalid/private IPs fail immediately.
        try:
            ipaddress.ip_address(host)
            is_literal = True
        except ValueError:
            is_literal = False
        if is_literal:
            if not _is_public_ip(host):
                raise SubscriptionError(422, f"blocked non-public IP target: {host}")
        else:
            try:
                infos = socket.getaddrinfo(host, port or (443 if scheme == "https" else 80), type=socket.SOCK_STREAM)
            except OSError as exc:
                raise SubscriptionError(422, f"DNS resolution failed for {host}") from exc
            addrs = [info[4][0] for info in infos if info and info[4]]
            if not addrs:
                raise SubscriptionError(422, f"no addresses resolved for {host}")
            for addr in addrs:
                # Strip IPv6 zone index if present
                clean_addr = addr.split("%", 1)[0]
                if not _is_public_ip(clean_addr):
                    raise SubscriptionError(422, f"blocked non-public DNS resolution for {host}")
    return raw


def parse_subscription_userinfo(header_val: Optional[str]) -> Optional[Dict[str, Any]]:
    """Parse Clash `Subscription-Userinfo` header into byte counters and expiry."""
    text = str(header_val or "").strip()
    if not text:
        return None
    kv: Dict[str, int] = {}
    for part in text.split(";"):
        if "=" not in part:
            continue
        k, v = part.split("=", 1)
        key = k.strip().lower()
        try:
            kv[key] = max(0, int(float(v.strip())))
        except (TypeError, ValueError):
            continue
    if not kv:
        return None
    upload = kv.get("upload", 0)
    download = kv.get("download", 0)
    total = kv.get("total", 0)
    used = upload + download
    remaining = max(0, total - used) if total > 0 else None
    return {
        "upload_bytes": upload,
        "download_bytes": download,
        "used_bytes": used,
        "total_bytes": total,
        "remaining_bytes": remaining,
        "expire_ts": kv.get("expire", 0),
    }


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Redirect handler enforcing SSRF validation on every redirect hop."""

    def __init__(self, *, resolve_dns: bool = True) -> None:
        super().__init__()
        self._resolve_dns = resolve_dns

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        hops = int(getattr(req, "_ssrf_hops", 0)) + 1
        if hops > MAX_REDIRECTS:
            raise SubscriptionError(422, f"exceeded max {MAX_REDIRECTS} HTTP redirects")
        resolved_target = urllib.parse.urljoin(req.full_url, newurl)
        validate_subscription_url(resolved_target, resolve_dns=self._resolve_dns)
        next_req = super().redirect_request(req, fp, code, msg, headers, resolved_target)
        if next_req is not None:
            setattr(next_req, "_ssrf_hops", hops)
        return next_req


def _default_http_fetch(
    url: str,
    *,
    timeout: float = 20.0,
    resolve_dns: bool = True,
) -> Tuple[int, Dict[str, str], bytes]:
    """Fetch a subscription URL using SSRF-safe redirects and Clash UA headers."""
    validate_subscription_url(url, resolve_dns=resolve_dns)
    opener = urllib.request.build_opener(_SafeRedirectHandler(resolve_dns=resolve_dns))
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "clash-verge/v2.2.3",
            "Accept": "*/*",
        },
    )
    setattr(req, "_ssrf_hops", 0)
    try:
        with opener.open(req, timeout=timeout) as resp:
            status = int(getattr(resp, "status", 200) or 200)
            hdrs = {str(k).lower(): str(v) for k, v in resp.headers.items()} if resp.headers else {}
            raw = resp.read(MAX_PREFLIGHT_BYTES + 1)
            if len(raw) > MAX_PREFLIGHT_BYTES:
                raise SubscriptionError(413, "subscription response exceeds 5 MiB safety limit")
            return status, hdrs, raw
    except urllib.error.HTTPError as exc:
        hdrs = {str(k).lower(): str(v) for k, v in exc.headers.items()} if exc.headers else {}
        snippet = b""
        try:
            snippet = exc.read(512)
        except Exception:
            pass
        return int(exc.code), hdrs, snippet


_PROBE_SUMMARY_KEYS = (
    "ok",
    "http_status",
    "format",
    "raw_count",
    "valid_count",
    "filtered_info_count",
    "filtered_junk_count",
    "protocols",
    "regions",
    "userinfo",
    "device_limited",
    "device_limit_reason",
    "error",
    "checked_at",
)


def _probe_summary_from_result(result: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Extract persisted `last_probe` summary fields from a preflight result dict."""
    if not isinstance(result, dict):
        return None
    summary = {k: result.get(k) for k in _PROBE_SUMMARY_KEYS}
    summary["device_limited"] = bool(result.get("device_limited"))
    summary["device_limit_reason"] = result.get("device_limit_reason")
    return summary


def _classify_probe_failure(
    probe_data: Dict[str, Any], *, now_ts: Optional[float] = None
) -> Tuple[bool, bool]:
    """Return ``(is_permanent_err, is_expired)`` for a probe result or summary dict."""
    uinfo = probe_data.get("userinfo") if isinstance(probe_data.get("userinfo"), dict) else None
    expire_ts = int((uinfo or {}).get("expire_ts") or 0)
    check_now = float(now_ts if now_ts is not None else time.time())
    is_expired = expire_ts > 0 and expire_ts < check_now
    http_code = probe_data.get("http_status")
    is_device_limited = bool(probe_data.get("device_limited"))
    err_lower = str(probe_data.get("error") or "").lower()
    is_permanent_err = (
        (not probe_data.get("ok"))
        and (not is_device_limited)
        and (
            http_code in PERMANENT_HTTP
            or any(
                tok in err_lower
                for tok in ("token is error", "token error", "invalid token", "token expired")
            )
        )
    )
    return is_permanent_err, is_expired


def _apply_probe_device_limit_meta(
    rec_meta: Dict[str, Any],
    probe_data: Optional[Dict[str, Any]],
    *,
    fallback_ts: Optional[str] = None,
    now_ts: Optional[float] = None,
) -> None:
    """Persist or clear device-limit telemetry fields on a source metadata record."""
    if not isinstance(probe_data, dict):
        return
    is_dl = bool(probe_data.get("device_limited"))
    is_permanent_err, is_expired = _classify_probe_failure(probe_data, now_ts=now_ts)
    if is_dl:
        rec_meta["device_limited"] = True
        rec_meta["device_limit_reason"] = str(probe_data.get("device_limit_reason") or "")[:200]
        rec_meta["last_device_limit_at"] = (
            probe_data.get("checked_at") or fallback_ts or _utc_now_iso()
        )
    elif (probe_data.get("ok") and int(probe_data.get("valid_count") or 0) > 0) or (
        is_permanent_err or is_expired
    ):
        rec_meta["device_limited"] = False
        rec_meta["device_limit_reason"] = ""


def preflight_subscription(
    url: str,
    *,
    existing_sources: Optional[List[Dict[str, Any]]] = None,
    timeout: float = 20.0,
    resolve_dns: bool = True,
    fetcher: Optional[Callable[[str], Tuple[int, Dict[str, str], bytes]]] = None,
) -> Dict[str, Any]:
    """Validate, fetch, parse, and summarize a subscription URL without persisting."""
    cleaned = validate_subscription_url(url, resolve_dns=resolve_dns)
    fp = url_fingerprint(cleaned)
    masked = mask_subscription_url(cleaned)

    dup_slot: Optional[int] = None
    for item in existing_sources or []:
        if item.get("url_fingerprint") == fp:
            dup_slot = int(item["slot"])
            break

    base_result: Dict[str, Any] = {
        "ok": False,
        "url_masked": masked,
        "url_fingerprint": fp,
        "duplicate_of": dup_slot,
        "http_status": None,
        "format": None,
        "raw_count": 0,
        "valid_count": 0,
        "filtered_info_count": 0,
        "filtered_junk_count": 0,
        "protocols": {},
        "regions": {},
        "sample_names": [],
        "userinfo": None,
        "device_limited": False,
        "device_limit_reason": None,
        "error": None,
        "checked_at": _utc_now_iso(),
    }

    try:
        if fetcher is not None:
            status, headers, raw_bytes = fetcher(cleaned)
        else:
            status, headers, raw_bytes = _default_http_fetch(
                cleaned, timeout=timeout, resolve_dns=resolve_dns
            )
    except SubscriptionError:
        raise
    except Exception as exc:
        base_result["error"] = redact_secrets(f"fetch failed: {exc}")
        return base_result

    norm_headers = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
    base_result["http_status"] = int(status)
    base_result["userinfo"] = parse_subscription_userinfo(norm_headers.get("subscription-userinfo"))

    if status in PERMANENT_HTTP or status >= 400:
        raw_err_text = (raw_bytes or b"").decode("utf-8", "replace")
        detail = redact_secrets((raw_bytes or b"")[:180].decode("utf-8", "replace").strip())
        notice = inspect_device_limit_payload(raw_err_text) or inspect_device_limit_payload(detail)
        if notice:
            base_result["device_limited"] = True
            base_result["device_limit_reason"] = notice
            base_result["error"] = f"Device limit exceeded (retained for scheduled retry): {notice}"
            return base_result
        if status in RATE_LIMITED_HTTP:
            base_result["error"] = f"Upstream rate limited (HTTP {status})"
        else:
            base_result["error"] = f"HTTP {status}" + (f": {detail}" if detail else "")
        return base_result

    text = (raw_bytes or b"").decode("utf-8", "replace")
    if status == 204 or not text.strip():
        base_result["error"] = "Empty subscription response (0 bytes)"
        return base_result

    try:
        proxies, fmt, filtered_info = parse_subscription_payload(text)
    except DeviceLimitedSubError as exc:
        notice = redact_secrets(str(exc))[:200]
        base_result["device_limited"] = True
        base_result["device_limit_reason"] = notice
        base_result["error"] = f"Device limit exceeded (retained for scheduled retry): {notice}"
        return base_result
    except PermanentSubError as exc:
        notice = inspect_device_limit_payload(text)
        if notice:
            base_result["device_limited"] = True
            base_result["device_limit_reason"] = notice
            base_result["error"] = f"Device limit exceeded (retained for scheduled retry): {notice}"
            return base_result
        base_result["error"] = redact_secrets(str(exc))
        return base_result
    except Exception as exc:
        base_result["error"] = redact_secrets(f"parse error: {exc}")
        return base_result

    protocols: Dict[str, int] = {}
    regions: Dict[str, int] = {}
    samples: List[str] = []
    filtered_junk = 0
    valid_count = 0

    for proxy in proxies:
        name = re.sub(r"^s\d+-", "", str(proxy.get("name") or "")).strip()
        server = str(proxy.get("server") or "").strip()
        try:
            port = int(proxy.get("port") or 0)
        except (TypeError, ValueError):
            port = 0
        if not name or not server or port <= 1 or server in JUNK_SERVERS:
            filtered_junk += 1
            continue
        valid_count += 1
        ptype = str(proxy.get("type") or "unknown").strip().lower() or "unknown"
        protocols[ptype] = protocols.get(ptype, 0) + 1
        reg = region_of(name)
        regions[reg] = regions.get(reg, 0) + 1
        if len(samples) < 8:
            samples.append(name)

    device_limited = False
    device_limit_reason: Optional[str] = None
    error_msg: Optional[str] = None
    if valid_count == 0:
        notice = inspect_device_limit_payload(text)
        if notice:
            device_limited = True
            device_limit_reason = notice
            error_msg = f"Device limit exceeded (retained for scheduled retry): {notice}"
        else:
            error_msg = "No usable proxy nodes parsed from payload"

    base_result.update({
        "ok": valid_count > 0,
        "format": fmt,
        "raw_count": len(proxies) + filtered_info,
        "valid_count": valid_count,
        "filtered_info_count": filtered_info,
        "filtered_junk_count": filtered_junk,
        "protocols": dict(sorted(protocols.items())),
        "regions": dict(sorted(regions.items(), key=lambda kv: (-kv[1], kv[0]))),
        "sample_names": samples,
        "device_limited": device_limited,
        "device_limit_reason": device_limit_reason,
        "error": error_msg,
    })
    return base_result


def _unquote_env_value(val: str) -> str:
    s = val.strip()
    if len(s) >= 2 and ((s[0] == '"' and s[-1] == '"') or (s[0] == "'" and s[-1] == "'")):
        return s[1:-1]
    return s


def _format_env_value(val: str) -> str:
    cleaned = str(val or "").replace("\r", "").replace("\n", "").strip()
    # Quote safely only if needed or stick to double quotes without shell interpolation risk
    # (`secrets_env.py` strips matching single/double quotes literally).
    if any(c in cleaned for c in ('"', "'", " ", "#", "\t")):
        escaped = cleaned.replace('"', '\\"')
        return f'"{escaped}"'
    return cleaned


def _atomic_write_0600(target: Path, text: str) -> None:
    """Write UTF-8 LF text atomically to `target` with 0600 permissions."""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.tmp.{os.getpid()}")
    normalized = text.replace("\r\n", "\n")
    flags = os.O_CREAT | os.O_WRONLY | os.O_TRUNC
    fd = os.open(tmp, flags, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(normalized)
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass
        os.replace(tmp, target)
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _read_json_safe(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return default


class SubscriptionRegistry:
    """Manages SUB<N>_URL/SUB<N>_RELAY entries in env + non-secret telemetry metadata."""

    def __init__(
        self,
        *,
        secrets_file: Optional[Path] = None,
        meta_file: Optional[Path] = None,
        slots_file: Optional[Path] = None,
        fails_file: Optional[Path] = None,
        bridge_cfg: Optional[Path] = None,
        backup_dir: Optional[Path] = None,
    ) -> None:
        self._lock = threading.RLock()
        self._secrets_file = secrets_file
        self._meta_file = meta_file
        self._slots_file = slots_file
        self._fails_file = fails_file
        self._bridge_cfg = bridge_cfg
        self._backup_dir = backup_dir

    @property
    def secrets_file(self) -> Path:
        return Path(self._secrets_file or os.environ.get("IP_POOL_SECRETS_FILE") or "/etc/ip-pool-secrets.env")

    @property
    def data_dir(self) -> Path:
        return Path(os.environ.get("IP_POOL_DATA_DIR") or "/opt/ip-pool/data")

    @property
    def meta_file(self) -> Path:
        return Path(self._meta_file or os.environ.get("IP_POOL_SUB_META_FILE") or (self.data_dir / "sub_sources_meta.json"))

    @property
    def slots_file(self) -> Path:
        return Path(self._slots_file or os.environ.get("IP_POOL_SUB_SLOTS_FILE") or (self.data_dir / "sub_slots.json"))

    @property
    def fails_file(self) -> Path:
        return Path(self._fails_file or os.environ.get("IP_POOL_SUB_FAILS_FILE") or (self.data_dir / "sub_source_fails.json"))

    @property
    def bridge_cfg(self) -> Path:
        return Path(self._bridge_cfg or os.environ.get("IP_POOL_BRIDGE_CFG") or "/opt/ip-pool/config/dynamic-sub-bridge.yaml")

    @property
    def backup_dir(self) -> Path:
        return Path(self._backup_dir or os.environ.get("IP_POOL_SUB_BACKUP_DIR") or (self.data_dir / "backups"))

    @contextmanager
    def _locked(self) -> Iterator[None]:
        with self._lock:
            lock_path = self.meta_file.with_name(".sub_registry.lock")
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            fh = open(lock_path, "a+", encoding="utf-8")
            try:
                if fcntl is not None:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
                yield
            finally:
                if fcntl is not None:
                    try:
                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                    except OSError:
                        pass
                fh.close()

    def _read_meta(self) -> Dict[str, Any]:
        raw = _read_json_safe(self.meta_file, {})
        if not isinstance(raw, dict):
            return {"version": 1, "sources": {}}
        if "sources" in raw and isinstance(raw["sources"], dict):
            return {"version": int(raw.get("version") or 1), "sources": dict(raw["sources"])}
        # Support flat {slot: {...}} compatibility too
        sources = {str(k): v for k, v in raw.items() if str(k).isdigit() and isinstance(v, dict)}
        return {"version": 1, "sources": sources}

    def _write_meta(self, meta: Dict[str, Any]) -> None:
        payload = {"version": 1, "sources": meta.get("sources") or {}}
        _atomic_write_0600(
            self.meta_file,
            json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        )

    def _parse_env_state(self) -> Tuple[List[str], Dict[int, Dict[str, Any]]]:
        """Parse lines of `/etc/ip-pool-secrets.env` without losing comments or unrelated keys."""
        path = self.secrets_file
        if not path.exists():
            return [], {}
        lines = path.read_text(encoding="utf-8").splitlines()
        entries: Dict[int, Dict[str, Any]] = {}

        for raw in lines:
            s = raw.strip()
            m_act = _ACTIVE_SUB_RE.match(s)
            if m_act:
                slot = int(m_act.group(2))
                kind = m_act.group(3)
                val = _unquote_env_value(m_act.group(4))
                rec = entries.setdefault(slot, {"slot": slot, "enabled": True, "url": "", "relay": "", "disabled_reason": None})
                if kind == "URL":
                    rec["url"] = val
                    rec["enabled"] = True
                    rec["disabled_reason"] = None
                else:
                    rec["relay"] = val
                continue

            m_dis = _DISABLED_SUB_RE.match(s)
            if m_dis:
                tag = m_dis.group(1)
                slot = int(m_dis.group(3))
                kind = m_dis.group(4)
                val = _unquote_env_value(m_dis.group(5))
                rec = entries.setdefault(slot, {"slot": slot, "enabled": False, "url": "", "relay": "", "disabled_reason": tag})
                if kind == "URL":
                    if not rec["url"]:
                        rec["url"] = val
                        rec["enabled"] = False
                        rec["disabled_reason"] = f"DISABLED_{tag}"
                else:
                    if not rec["relay"]:
                        rec["relay"] = val
        return lines, entries

    def _backup_secrets_file(self) -> None:
        src = self.secrets_file
        if not src.exists():
            return
        bdir = self.backup_dir
        bdir.mkdir(parents=True, exist_ok=True)
        stamp = _dt.datetime.now(_dt.timezone.utc).strftime("%Y%m%d%H%M%S")
        dst = bdir / f"{src.name}.{stamp}"
        if dst.exists():
            dst = bdir / f"{src.name}.{stamp}.{os.getpid()}"
        _atomic_write_0600(dst, src.read_text(encoding="utf-8"))
        existing = sorted(glob.glob(str(bdir / f"{src.name}.*")))
        for old in existing[:-MAX_BACKUPS]:
            try:
                os.unlink(old)
            except OSError:
                pass

    def _rewrite_env_slot(
        self,
        slot: int,
        *,
        url: Optional[str] = None,
        relay: Optional[str] = None,
        enabled: bool = True,
        remove: bool = False,
        disable_prefix: str = "WEB",
    ) -> None:
        """Rewrite or insert `SUB<slot>_URL` / `SUB<slot>_RELAY` atomically with backup."""
        lines, _ = self._parse_env_state()
        self._backup_secrets_file()

        today = _dt.datetime.now(_dt.timezone.utc).strftime("%Y%m%d")
        clean_tag = re.sub(r"[^A-Za-z0-9_-]", "", str(disable_prefix or "WEB")) or "WEB"
        prefix_comment = f"# DISABLED_{clean_tag}_{today} "
        url_key = f"SUB{slot}_URL"
        relay_key = f"SUB{slot}_RELAY"

        new_lines: List[str] = []
        for raw in lines:
            s = raw.strip()
            m_act = _ACTIVE_SUB_RE.match(s)
            m_dis = _DISABLED_SUB_RE.match(s)
            key = (m_act.group(1) if m_act else (m_dis.group(2) if m_dis else ""))
            if key in (url_key, relay_key):
                continue
            new_lines.append(raw)

        if not remove and url:
            if new_lines and new_lines[-1].strip():
                new_lines.append("")
            if enabled:
                new_lines.append(f"{url_key}={_format_env_value(url)}")
                if relay:
                    new_lines.append(f"{relay_key}={_format_env_value(relay)}")
            else:
                new_lines.append(f"{prefix_comment}{url_key}={_format_env_value(url)}")
                if relay:
                    new_lines.append(f"{prefix_comment}{relay_key}={_format_env_value(relay)}")

        out_text = "\n".join(new_lines).rstrip("\n") + "\n" if new_lines else ""
        _atomic_write_0600(self.secrets_file, out_text)

    def _available_relays(self) -> List[str]:
        """Return candidate bridge relay proxy names (excluding dynamic s<N>- nodes)."""
        cfg = self.bridge_cfg
        if not cfg.exists():
            return []
        try:
            doc = yaml_safe_load(cfg.read_text(encoding="utf-8")) or {}
        except Exception:
            return []
        relays: List[str] = []
        for proxy in (doc.get("proxies") or []):
            if not isinstance(proxy, dict):
                continue
            name = str(proxy.get("name") or "").strip()
            if name and not _ANY_SUB_PREFIX_RE.match(name):
                relays.append(name)
        return sorted(set(relays))[:100]

    def _slot_counts(self) -> Dict[int, int]:
        raw = _read_json_safe(self.slots_file, {})
        slots = raw.get("slots") if isinstance(raw, dict) else None
        if not isinstance(slots, dict):
            return {}
        counts: Dict[int, int] = {}
        for vendor_name in slots:
            m = _ANY_SUB_PREFIX_RE.match(str(vendor_name))
            if m:
                idx = int(m.group(1))
                counts[idx] = counts.get(idx, 0) + 1
        return counts

    def _fail_counts(self) -> Dict[str, int]:
        raw = _read_json_safe(self.fails_file, {})
        if not isinstance(raw, dict):
            return {}
        return {str(k): int(v) for k, v in raw.items() if str(k).isdigit()}

    def _clear_fail_count(self, slot: int) -> None:
        if not self.fails_file.exists():
            return
        raw = _read_json_safe(self.fails_file, {})
        if isinstance(raw, dict) and str(slot) in raw:
            raw.pop(str(slot), None)
            _atomic_write_0600(self.fails_file, json.dumps(raw, ensure_ascii=False, indent=1) + "\n")

    def _assemble_source_items(
        self,
        nodes: List[Any],
        entries: Dict[int, Dict[str, Any]],
        meta: Dict[str, Any],
        fails: Dict[str, int],
        slot_counts: Dict[int, int],
    ) -> Tuple[List[Dict[str, Any]], int, int, int]:
        """Build sanitized per-slot source telemetry items from snapshot inputs."""
        node_agg: Dict[int, Dict[str, Any]] = {}
        for node in nodes:
            src_slot: Optional[int] = None
            for tag in (node.tags or []):
                m = _SUB_TAG_RE.match(str(tag))
                if m:
                    src_slot = int(m.group(1))
                    break
            if src_slot is None:
                continue
            bucket = node_agg.setdefault(
                src_slot,
                {"total": 0, "healthy": 0, "degraded": 0, "dead": 0, "lat_sum": 0.0, "lat_cnt": 0, "regions": {}},
            )
            bucket["total"] += 1
            st = (node.status or "unprobed").lower()
            if st == "healthy":
                bucket["healthy"] += 1
            elif st in ("degraded", "half_open"):
                bucket["degraded"] += 1
            elif st == "dead":
                bucket["dead"] += 1
            if node.latency_ms is not None and node.latency_ms >= 0:
                bucket["lat_sum"] += float(node.latency_ms)
                bucket["lat_cnt"] += 1
            reg = str(node.region or "misc").lower()
            bucket["regions"][reg] = bucket["regions"].get(reg, 0) + 1

        all_slots = sorted(set(entries.keys()) | {int(k) for k in meta.keys() if str(k).isdigit()})
        items: List[Dict[str, Any]] = []
        enabled_count = 0
        disabled_count = 0
        warning_count = 0

        for slot in all_slots:
            env_rec = entries.get(slot)
            if not env_rec:
                continue
            m_rec = meta.get(str(slot)) or {}
            raw_url = env_rec.get("url") or ""
            fail_streak = int(fails.get(str(slot), 0))
            live = node_agg.get(slot) or {
                "total": 0, "healthy": 0, "degraded": 0, "dead": 0, "lat_sum": 0.0, "lat_cnt": 0, "regions": {}
            }
            avg_lat = round(live["lat_sum"] / live["lat_cnt"], 1) if live["lat_cnt"] > 0 else None
            last_probe = m_rec.get("last_probe") if isinstance(m_rec.get("last_probe"), dict) else None

            if "device_limited" in m_rec:
                device_limited = bool(m_rec.get("device_limited"))
            else:
                device_limited = bool(last_probe and last_probe.get("device_limited"))
            if device_limited:
                raw_reason = m_rec.get("device_limit_reason")
                if not raw_reason and last_probe:
                    raw_reason = last_probe.get("device_limit_reason")
                device_limit_reason = str(raw_reason)[:200] if raw_reason else None
            else:
                device_limit_reason = None
            last_device_limit_at = m_rec.get("last_device_limit_at")
            if last_device_limit_at is None and last_probe and last_probe.get("device_limited"):
                last_device_limit_at = last_probe.get("checked_at")

            zero_healthy_streak = int(m_rec.get("zero_healthy_streak") or 0)
            enabled = bool(env_rec.get("enabled", True))
            if enabled:
                enabled_count += 1
                if (
                    fail_streak > 0
                    or zero_healthy_streak >= 3
                    or device_limited
                    or (last_probe and last_probe.get("ok") is False)
                ):
                    warning_count += 1
            else:
                disabled_count += 1

            items.append({
                "slot": slot,
                "env_key": f"SUB{slot}_URL",
                "tag": f"s{slot}",
                "enabled": enabled,
                "disabled_reason": env_rec.get("disabled_reason"),
                "url_masked": mask_subscription_url(raw_url),
                "url_fingerprint": url_fingerprint(raw_url) if raw_url else "",
                "relay": env_rec.get("relay") or "",
                "label": str(m_rec.get("label") or f"SUB{slot}"),
                "notes": str(m_rec.get("notes") or ""),
                "region_override": str(m_rec.get("region_override") or ""),
                "fail_streak": fail_streak,
                "zero_healthy_streak": zero_healthy_streak,
                "last_healthy_at": m_rec.get("last_healthy_at"),
                "device_limited": device_limited,
                "device_limit_reason": device_limit_reason,
                "last_device_limit_at": last_device_limit_at,
                "slot_count": int(slot_counts.get(slot, 0)),
                "live_nodes": {
                    "total": live["total"],
                    "healthy": live["healthy"],
                    "degraded": live["degraded"],
                    "dead": live["dead"],
                    "avg_latency_ms": avg_lat,
                    "regions": dict(sorted(live["regions"].items(), key=lambda kv: (-kv[1], kv[0]))),
                },
                "last_probe": last_probe,
                "created_at": m_rec.get("created_at"),
                "updated_at": m_rec.get("updated_at"),
            })

        return items, enabled_count, disabled_count, warning_count

    def list_sources(self, storage: Any) -> Dict[str, Any]:
        """List all subscription sources combined with live pool node & slot telemetry."""
        nodes = storage.list_nodes() if storage is not None else []
        with self._locked():
            _, entries = self._parse_env_state()
            meta = self._read_meta().get("sources", {})
            fails = self._fail_counts()
            slot_counts = self._slot_counts()

        items, enabled_count, disabled_count, warning_count = self._assemble_source_items(
            nodes, entries, meta, fails, slot_counts
        )

        return {
            "contract_version": CONTRACT_VERSION,
            "summary": {
                "total_sources": len(items),
                "enabled_sources": enabled_count,
                "disabled_sources": disabled_count,
                "warning_sources": warning_count,
                "total_live_nodes": sum(it["live_nodes"]["total"] for it in items),
                "healthy_live_nodes": sum(it["live_nodes"]["healthy"] for it in items),
            },
            "maintenance_policy": {
                "sub_death_after": int(os.environ.get("SUB_SOURCE_DEATH_AFTER", "3")),
                "probe_interval_s": int(os.environ.get("IP_POOL_PROBE_INTERVAL", "300")),
                "sick_probe_interval_s": int(os.environ.get("IP_POOL_PROBE_SICK_INTERVAL", "60")),
                "janitor_interval_s": int(os.environ.get("IP_POOL_JANITOR_INTERVAL", "3600")),
                "janitor_freeze_hours": int(os.environ.get("IP_POOL_JANITOR_FREEZE_HOURS", "24")),
                "janitor_evict_days": int(os.environ.get("IP_POOL_JANITOR_EVICT_DAYS", "7")),
            },
            "sources": items,
            "available_relays": self._available_relays(),
        }

    def existing_fingerprints(self) -> List[Dict[str, Any]]:
        """Return `[{slot, url_fingerprint}]` for duplicate checks without exposing URLs."""
        with self._locked():
            _, entries = self._parse_env_state()
        return [
            {"slot": slot, "url_fingerprint": url_fingerprint(rec["url"])}
            for slot, rec in sorted(entries.items())
            if rec.get("url")
        ]

    def _sanitize_region_override(self, region_override: str) -> str:
        val = str(region_override or "").strip().lower()
        if not val:
            return ""
        if not _REGION_RE.match(val):
            raise SubscriptionError(422, f"invalid region_override format: {val!r}")
        return val

    def add_source(
        self,
        storage: Any,
        *,
        url: str,
        label: str = "",
        notes: str = "",
        relay: str = "",
        region_override: str = "",
        enabled: bool = True,
        allow_duplicate: bool = False,
        preflight_result: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Allocate a monotonic `SUB<N>_URL` slot and persist atomically."""
        cleaned_url = validate_subscription_url(url, resolve_dns=False)
        cleaned_relay = str(relay or "").strip()[:64]
        cleaned_region = self._sanitize_region_override(region_override)
        cleaned_label = str(label or "").strip()[:64]
        cleaned_notes = str(notes or "").strip()[:240]
        new_fp = url_fingerprint(cleaned_url)

        with self._locked():
            _, entries = self._parse_env_state()
            meta = self._read_meta()
            sources_meta = meta.setdefault("sources", {})

            if not allow_duplicate:
                for slot, rec in entries.items():
                    if rec.get("url") and url_fingerprint(rec["url"]) == new_fp:
                        raise SubscriptionError(409, f"subscription URL already exists in SUB{slot}")

            used_slots = set(entries.keys()) | {int(k) for k in sources_meta.keys() if str(k).isdigit()}
            next_slot = (max(used_slots) + 1) if used_slots else 1

            self._rewrite_env_slot(
                next_slot,
                url=cleaned_url,
                relay=cleaned_relay,
                enabled=bool(enabled),
            )
            now_iso = _utc_now_iso()
            probe_summary = _probe_summary_from_result(preflight_result)
            rec_meta = {
                "label": cleaned_label or f"SUB{next_slot}",
                "notes": cleaned_notes,
                "region_override": cleaned_region,
                "device_limited": False,
                "device_limit_reason": "",
                "last_device_limit_at": None,
                "last_probe": probe_summary,
                "created_at": now_iso,
                "updated_at": now_iso,
            }
            _apply_probe_device_limit_meta(rec_meta, probe_summary, fallback_ts=now_iso)
            sources_meta[str(next_slot)] = rec_meta
            self._write_meta(meta)

        listed = self.list_sources(storage)
        for item in listed["sources"]:
            if item["slot"] == next_slot:
                return item
        raise SubscriptionError(500, "failed to load newly created subscription slot")

    def update_source(
        self,
        storage: Any,
        slot: int,
        *,
        url: Optional[str] = None,
        label: Optional[str] = None,
        notes: Optional[str] = None,
        relay: Optional[str] = None,
        region_override: Optional[str] = None,
        enabled: Optional[bool] = None,
        last_probe: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Update metadata, enabled flag, relay, or rotated URL for an existing slot."""
        with self._locked():
            _, entries = self._parse_env_state()
            existing = entries.get(int(slot))
            if not existing:
                raise SubscriptionError(404, f"subscription slot SUB{slot} not found")

            new_url = existing["url"]
            url_rotated = False
            if url is not None and url.strip():
                new_url = validate_subscription_url(url, resolve_dns=False)
                url_rotated = url_fingerprint(new_url) != url_fingerprint(existing["url"])

            new_relay = str(relay if relay is not None else existing.get("relay") or "").strip()[:64]
            new_enabled = existing["enabled"] if enabled is None else bool(enabled)

            if url_rotated or new_relay != (existing.get("relay") or "") or new_enabled != existing["enabled"]:
                self._rewrite_env_slot(
                    int(slot),
                    url=new_url,
                    relay=new_relay,
                    enabled=new_enabled,
                )
            meta = self._read_meta()
            sources_meta = meta.setdefault("sources", {})
            rec_meta = dict(sources_meta.get(str(slot)) or {})
            if url_rotated:
                self._clear_fail_count(int(slot))
                rec_meta["zero_healthy_streak"] = 0
                rec_meta["device_limited"] = False
                rec_meta["device_limit_reason"] = ""
                rec_meta.pop("last_probe", None)
                rec_meta.pop("last_device_limit_at", None)
                rec_meta["created_at"] = _utc_now_iso()
            if label is not None:
                rec_meta["label"] = str(label).strip()[:64] or f"SUB{slot}"
            elif not rec_meta.get("label"):
                rec_meta["label"] = f"SUB{slot}"
            if notes is not None:
                rec_meta["notes"] = str(notes).strip()[:240]
            if region_override is not None:
                rec_meta["region_override"] = self._sanitize_region_override(region_override)
            if last_probe is not None:
                rec_meta["last_probe"] = last_probe
                _apply_probe_device_limit_meta(rec_meta, last_probe)
            rec_meta["updated_at"] = _utc_now_iso()
            sources_meta[str(slot)] = rec_meta
            self._write_meta(meta)

        listed = self.list_sources(storage)
        for item in listed["sources"]:
            if item["slot"] == int(slot):
                return item
        raise SubscriptionError(404, f"subscription slot SUB{slot} not found after update")

    def probe_existing_source(
        self,
        storage: Any,
        slot: int,
        *,
        resolve_dns: bool = True,
        fetcher: Optional[Callable[[str], Tuple[int, Dict[str, str], bytes]]] = None,
    ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        """Run non-destructive preflight against an existing slot's stored URL."""
        with self._locked():
            _, entries = self._parse_env_state()
            existing = entries.get(int(slot))
            if not existing or not existing.get("url"):
                raise SubscriptionError(404, f"subscription slot SUB{slot} not found")
            raw_url = existing["url"]
        result = preflight_subscription(raw_url, resolve_dns=resolve_dns, fetcher=fetcher)
        # Never treat own slot as duplicate.
        result["duplicate_of"] = None
        probe_summary = _probe_summary_from_result(result)
        updated = self.update_source(storage, int(slot), last_probe=probe_summary)
        return updated, result

    def delete_source(
        self,
        storage: Any,
        slot: int,
        *,
        purge: bool = False,
        disable_prefix: str = "WEB",
    ) -> Dict[str, Any]:
        """Soft-disable a slot (default) or purge it from `/etc/ip-pool-secrets.env`."""
        with self._locked():
            _, entries = self._parse_env_state()
            existing = entries.get(int(slot))
            if not existing:
                raise SubscriptionError(404, f"subscription slot SUB{slot} not found")

            self._rewrite_env_slot(
                int(slot),
                url=existing.get("url") or "",
                relay=existing.get("relay") or "",
                enabled=False,
                remove=bool(purge),
                disable_prefix=disable_prefix,
            )
            meta = self._read_meta()
            sources_meta = meta.setdefault("sources", {})
            if purge:
                sources_meta.pop(str(slot), None)
            else:
                rec = dict(sources_meta.get(str(slot)) or {})
                rec["updated_at"] = _utc_now_iso()
                sources_meta[str(slot)] = rec
            self._write_meta(meta)

        return {
            "slot": int(slot),
            "deleted": True,
            "purged": bool(purge),
            "enabled": False,
        }

    def probe_all_sources(
        self,
        storage: Any,
        *,
        auto_disable_dead: bool = False,
        resolve_dns: bool = True,
        fetcher: Optional[Callable[[str], Tuple[int, Dict[str, str], bytes]]] = None,
        now_ts: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Concurrently probe all enabled SUB<N> sources and optionally disable dead/expired ones."""
        with self._locked():
            _, entries = self._parse_env_state()
            meta = self._read_meta()
            sources_meta = meta.get("sources") or {}

        targets: List[Tuple[int, Dict[str, Any], str]] = []
        for slot in sorted(entries):
            rec = entries[slot]
            if rec.get("enabled") and rec.get("url"):
                label = str((sources_meta.get(str(slot)) or {}).get("label") or f"SUB{slot}")
                targets.append((slot, rec, label))

        def _probe_one(item: Tuple[int, Dict[str, Any], str]) -> Tuple[int, Dict[str, Any], str, Dict[str, Any]]:
            slot_id, rec_entry, slot_label = item
            try:
                res = preflight_subscription(
                    rec_entry["url"],
                    resolve_dns=resolve_dns,
                    fetcher=fetcher,
                    timeout=15.0,
                )
                res["duplicate_of"] = None
            except SubscriptionError as exc:
                res = {
                    "ok": False,
                    "url_masked": mask_subscription_url(rec_entry["url"]),
                    "url_fingerprint": url_fingerprint(rec_entry["url"]),
                    "duplicate_of": None,
                    "http_status": None,
                    "format": None,
                    "raw_count": 0,
                    "valid_count": 0,
                    "filtered_info_count": 0,
                    "filtered_junk_count": 0,
                    "protocols": {},
                    "regions": {},
                    "sample_names": [],
                    "userinfo": None,
                    "device_limited": False,
                    "device_limit_reason": None,
                    "error": redact_secrets(str(exc)),
                    "checked_at": _utc_now_iso(),
                }
            return slot_id, rec_entry, slot_label, res

        probed_items: List[Tuple[int, Dict[str, Any], str, Dict[str, Any]]] = []
        if targets:
            workers = min(6, len(targets))
            with ThreadPoolExecutor(max_workers=workers) as pool:
                probed_items = list(pool.map(_probe_one, targets))

        check_now = float(now_ts if now_ts is not None else time.time())
        expired_slots: List[int] = []
        dead_slots: List[int] = []
        device_limited_slots: List[int] = []
        auto_disabled_slots: List[int] = []
        results: List[Dict[str, Any]] = []
        ok_count = 0
        failed_count = 0

        with self._locked():
            meta = self._read_meta()
            sources_meta = meta.setdefault("sources", {})
            _, latest_entries = self._parse_env_state()

            for slot_id, rec_entry, slot_label, res in probed_items:
                http_code = res.get("http_status")
                is_device_limited = bool(res.get("device_limited"))
                is_permanent_err, is_expired = _classify_probe_failure(res, now_ts=check_now)
                if is_device_limited:
                    device_limited_slots.append(slot_id)
                if is_expired:
                    expired_slots.append(slot_id)
                if is_permanent_err:
                    dead_slots.append(slot_id)

                if res.get("ok") and not is_expired:
                    ok_count += 1
                else:
                    failed_count += 1

                probe_summary = _probe_summary_from_result(res) or {}
                if is_expired and not probe_summary.get("error"):
                    probe_summary["error"] = "Subscription plan expired"
                    probe_summary["ok"] = False

                rec_meta = dict(sources_meta.get(str(slot_id)) or {})
                rec_meta.setdefault("label", slot_label)
                rec_meta["updated_at"] = _utc_now_iso()
                rec_meta["last_probe"] = probe_summary
                _apply_probe_device_limit_meta(
                    rec_meta,
                    probe_summary,
                    fallback_ts=rec_meta["updated_at"],
                    now_ts=check_now,
                )
                sources_meta[str(slot_id)] = rec_meta

                auto_disabled = False
                if auto_disable_dead and (is_permanent_err or is_expired):
                    latest = latest_entries.get(slot_id) or rec_entry
                    self._rewrite_env_slot(
                        slot_id,
                        url=latest.get("url") or "",
                        relay=latest.get("relay") or "",
                        enabled=False,
                        remove=False,
                        disable_prefix="AUTO",
                    )
                    auto_disabled = True
                    auto_disabled_slots.append(slot_id)

                results.append({
                    "slot": slot_id,
                    "label": slot_label,
                    "url_masked": res.get("url_masked"),
                    "ok": bool(res.get("ok")) and not is_expired,
                    "http_status": http_code,
                    "valid_count": int(res.get("valid_count") or 0),
                    "device_limited": is_device_limited,
                    "device_limit_reason": res.get("device_limit_reason"),
                    "expired": is_expired,
                    "permanent_dead": is_permanent_err,
                    "auto_disabled": auto_disabled,
                    "error": probe_summary.get("error"),
                })

            self._write_meta(meta)

        _ = storage  # keeps uniform storage parameter signature
        return {
            "contract_version": CONTRACT_VERSION,
            "probed": len(probed_items),
            "ok_count": ok_count,
            "failed_count": failed_count,
            "device_limited_slots": sorted(set(device_limited_slots)),
            "expired_slots": sorted(set(expired_slots)),
            "dead_slots": sorted(set(dead_slots)),
            "auto_disabled_slots": sorted(set(auto_disabled_slots)),
            "results": results,
            "checked_at": _utc_now_iso(),
        }

    def validate_refresh_slots(self, slots: Optional[List[int]]) -> Optional[List[int]]:
        """Validate, deduplicate, and verify requested slots exist and are enabled."""
        if not slots:
            return None
        cleaned: List[int] = []
        for raw in slots:
            if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
                raise SubscriptionError(422, f"invalid slot id {raw!r}; slots must be positive integers")
            cleaned.append(int(raw))
        deduped = sorted(set(cleaned))
        with self._locked():
            _, entries = self._parse_env_state()
        missing = [s for s in deduped if s not in entries]
        if missing:
            raise SubscriptionError(422, f"unknown subscription slot(s): {missing}")
        disabled = [s for s in deduped if not entries[s].get("enabled", True) or not entries[s].get("url")]
        if disabled:
            raise SubscriptionError(422, f"subscription slot(s) disabled or missing URL: {disabled}")
        return deduped

    def evaluate_and_clean_hygiene(
        self,
        storage: Any,
        *,
        dry_run: bool = True,
        min_fail_streak: int = 5,
        min_zero_healthy_streak: int = 3,
        min_age_hours: int = 48,
        min_remaining_enabled: int = 5,
        include_expired: bool = True,
        include_permanent_dead: bool = True,
        now_ts: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Evaluate enabled sources against dead/zero-healthy rules with age & floor guardrails."""
        nodes = storage.list_nodes() if storage is not None else []
        check_now = float(now_ts if now_ts is not None else time.time())

        def _parse_created_status(raw: Any) -> Tuple[str, Optional[float]]:
            if raw is None:
                return "missing", None
            if not isinstance(raw, str):
                return "malformed", None
            text = raw.strip()
            if not text:
                return "missing", None
            try:
                dt = _dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=_dt.timezone.utc)
                return "valid", dt.timestamp()
            except ValueError:
                return "malformed", None

        with self._locked():
            _, entries = self._parse_env_state()
            meta_doc = self._read_meta()
            sources_meta = meta_doc.setdefault("sources", {})
            fails = self._fail_counts()
            slot_counts = self._slot_counts()

            items, _, _, _ = self._assemble_source_items(
                nodes, entries, sources_meta, fails, slot_counts
            )
            enabled_sources = [src for src in items if src.get("enabled")]
            enabled_before = len(enabled_sources)

            qualifying: List[Tuple[Tuple[bool, int, int, bool, int], Dict[str, Any]]] = []
            skipped_too_new: List[int] = []
            skipped_device_limited: List[int] = []

            for src in enabled_sources:
                slot = int(src["slot"])
                fail_streak = int(src.get("fail_streak") or 0)
                zero_healthy_streak = int(src.get("zero_healthy_streak") or 0)
                live_nodes = src.get("live_nodes") or {}
                live_total = int(live_nodes.get("total") or 0)
                healthy_nodes = int(live_nodes.get("healthy") or 0)
                last_probe = src.get("last_probe") if isinstance(src.get("last_probe"), dict) else None
                is_device_limited = bool(src.get("device_limited"))

                reasons: List[str] = []
                is_permanent_dead = False
                is_expired = False

                if fail_streak >= int(min_fail_streak):
                    reasons.append(f"fail_streak>={int(min_fail_streak)}")

                if zero_healthy_streak >= int(min_zero_healthy_streak) or (
                    live_total == 0 and last_probe is not None and last_probe.get("ok") is False
                ):
                    reasons.append("zero_healthy")

                if include_permanent_dead and last_probe is not None:
                    http_status = last_probe.get("http_status")
                    if http_status in PERMANENT_HTTP and not is_device_limited:
                        is_permanent_dead = True
                        reasons.append(f"permanent_http_{http_status}")

                if include_expired and last_probe is not None:
                    uinfo = last_probe.get("userinfo") if isinstance(last_probe.get("userinfo"), dict) else None
                    expire_ts = int((uinfo or {}).get("expire_ts") or 0)
                    if expire_ts > 0 and expire_ts < check_now:
                        is_expired = True
                        reasons.append("plan_expired")

                if not reasons:
                    continue

                if is_device_limited and not is_permanent_dead and not is_expired:
                    skipped_device_limited.append(slot)
                    continue

                if int(min_age_hours) > 0:
                    c_status, created_ts = _parse_created_status(src.get("created_at"))
                    if c_status == "malformed":
                        skipped_too_new.append(slot)
                        continue
                    if c_status == "valid" and created_ts is not None and (check_now - created_ts) < (int(min_age_hours) * 3600.0):
                        skipped_too_new.append(slot)
                        continue

                sev_key = (
                    bool(is_permanent_dead or is_expired),
                    fail_streak,
                    zero_healthy_streak,
                    healthy_nodes == 0,
                    -slot,
                )
                qualifying.append((
                    sev_key,
                    {
                        "slot": slot,
                        "env_key": f"SUB{slot}_URL",
                        "label": str(src.get("label") or f"SUB{slot}"),
                        "url_masked": str(src.get("url_masked") or "—"),
                        "reasons": reasons,
                        "fail_streak": fail_streak,
                        "zero_healthy_streak": zero_healthy_streak,
                        "healthy_nodes": healthy_nodes,
                        "created_at": src.get("created_at"),
                    },
                ))

            qualifying.sort(key=lambda pair: pair[0], reverse=True)
            ordered_items = [pair[1] for pair in qualifying]

            max_disables = max(0, enabled_before - int(min_remaining_enabled))
            to_disable = ordered_items[:max_disables]
            guarded = ordered_items[max_disables:]
            guarded_slots = {item["slot"] for item in guarded}
            skipped_guardrail = [item["slot"] for item in guarded]
            would_disable_slots = [item["slot"] for item in to_disable]

            disabled_slots: List[int] = []
            disabled_reason_by_slot: Dict[int, str] = {}

            if not dry_run and to_disable:
                now_iso = _utc_now_iso()
                for item in to_disable:
                    slot = item["slot"]
                    latest = entries.get(slot)
                    if not latest or not latest.get("enabled", True):
                        continue
                    reason_str = f"HYGIENE: {', '.join(item['reasons'])}"
                    self._rewrite_env_slot(
                        slot,
                        url=latest.get("url") or "",
                        relay=latest.get("relay") or "",
                        enabled=False,
                        remove=False,
                        disable_prefix="HYGIENE",
                    )
                    rec_meta = dict(sources_meta.get(str(slot)) or {})
                    rec_meta.setdefault("label", item["label"])
                    rec_meta["disabled_reason"] = reason_str
                    rec_meta["updated_at"] = now_iso
                    sources_meta[str(slot)] = rec_meta
                    disabled_slots.append(slot)
                    disabled_reason_by_slot[slot] = reason_str
                self._write_meta(meta_doc)

            remaining_enabled = enabled_before - (len(disabled_slots) if not dry_run else len(would_disable_slots))

        candidates: List[Dict[str, Any]] = []
        for item in ordered_items:
            row = dict(item)
            slot = row["slot"]
            if slot in guarded_slots:
                row["action"] = "skipped_guardrail"
                row["disabled_reason"] = None
            elif dry_run:
                row["action"] = "would_disable"
                row["disabled_reason"] = None
            elif slot in disabled_reason_by_slot:
                row["action"] = "disabled"
                row["disabled_reason"] = disabled_reason_by_slot[slot]
            else:
                row["action"] = "skipped"
                row["disabled_reason"] = None
            candidates.append(row)

        return {
            "contract_version": CONTRACT_VERSION,
            "dry_run": bool(dry_run),
            "evaluated": enabled_before,
            "candidate_count": len(candidates),
            "disabled_count": len(disabled_slots),
            "disabled_slots": disabled_slots,
            "would_disable_slots": would_disable_slots,
            "skipped_too_new": skipped_too_new,
            "skipped_device_limited": skipped_device_limited,
            "skipped_guardrail": skipped_guardrail,
            "candidates": candidates,
            "remaining_enabled": remaining_enabled,
            "checked_at": _utc_now_iso(),
        }


class JobConflictError(Exception):
    """Raised when a refresh job is requested while another refresh job is running."""


class SubscriptionJobManager:
    """Single-flight background runner for `sub_pool_refresh.py` and `run_overnight_refresh.sh`."""

    def __init__(
        self,
        *,
        jobs_file: Optional[Path] = None,
        runs_file: Optional[Path] = None,
        cron_log_file: Optional[Path] = None,
        secrets_file: Optional[Path] = None,
    ) -> None:
        self._lock = threading.Lock()
        self._jobs_file = jobs_file
        self._runs_file = runs_file
        self._cron_log_file = cron_log_file
        self._secrets_file = secrets_file
        self._active_id: Optional[str] = None
        self._history: List[Dict[str, Any]] = []
        self._loaded = False

    @property
    def pool_root(self) -> Path:
        return Path(__file__).resolve().parents[1]

    @property
    def jobs_file(self) -> Path:
        default_dir = Path(os.environ.get("IP_POOL_DATA_DIR") or "/opt/ip-pool/data")
        return Path(self._jobs_file or os.environ.get("IP_POOL_SUB_JOBS_FILE") or (default_dir / "sub_refresh_jobs.json"))

    @property
    def runs_file(self) -> Path:
        if self._runs_file is not None:
            return Path(self._runs_file)
        env_runs = os.environ.get("IP_POOL_SUB_RUNS_FILE", "").strip()
        if env_runs:
            return Path(env_runs)
        env_data = os.environ.get("IP_POOL_DATA_DIR", "").strip()
        if env_data:
            return Path(env_data) / "sub_refresh_runs.jsonl"
        if self._jobs_file is not None:
            return Path(self._jobs_file).with_name("sub_refresh_runs.jsonl")
        return Path("/opt/ip-pool/data/sub_refresh_runs.jsonl")

    @property
    def cron_log_file(self) -> Path:
        return Path(self._cron_log_file or os.environ.get("IP_POOL_SUB_REFRESH_LOG") or "/var/log/sub_pool_refresh.log")

    @property
    def secrets_file(self) -> Path:
        return Path(self._secrets_file or os.environ.get("IP_POOL_SECRETS_FILE") or "/etc/ip-pool-secrets.env")

    def _ensure_loaded_locked(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        raw = _read_json_safe(self.jobs_file, [])
        if isinstance(raw, list):
            clean: List[Dict[str, Any]] = []
            for item in raw[:20]:
                if not isinstance(item, dict):
                    continue
                # Any job marked "running" from a prior process crash is stale -> failed.
                if item.get("status") == "running":
                    item = dict(item, status="interrupted", finished_at=item.get("finished_at") or _utc_now_iso())
                clean.append(item)
            self._history = clean

    def _persist_locked(self) -> None:
        trimmed = []
        for item in self._history[:20]:
            copy = dict(item)
            copy["log_lines"] = [redact_secrets(line) for line in (item.get("log_lines") or [])[-120:]]
            trimmed.append(copy)
        try:
            _atomic_write_0600(
                self.jobs_file,
                json.dumps(trimmed, ensure_ascii=False, indent=1) + "\n",
            )
        except OSError:
            pass

    def _build_command(self, target: str, slots: Optional[List[int]] = None) -> Tuple[List[str], Dict[str, str]]:
        env = dict(os.environ)
        env["PYTHONUNBUFFERED"] = "1"
        env["IP_POOL_SECRETS_FILE"] = str(self.secrets_file)
        scripts_dir = self.pool_root / "scripts"
        if target == "overnight":
            env["IP_POOL_DIR"] = str(self.pool_root)
            return ["bash", str(scripts_dir / "run_overnight_refresh.sh")], env
        cmd = [
            sys.executable,
            str(scripts_dir / "secrets_env.py"),
            "--scope",
            "refresh",
            "--secrets-file",
            str(self.secrets_file),
            "--",
            sys.executable,
            "-u",
            str(scripts_dir / "sub_pool_refresh.py"),
        ]
        if slots:
            cmd.extend(["--slots", ",".join(str(s) for s in slots)])
        return cmd, env

    def _run_job_thread(self, job_id: str, cmd: List[str], env: Dict[str, str]) -> None:
        rc = -1
        status = "failed"
        try:
            proc = subprocess.Popen(
                cmd,
                cwd=str(self.pool_root),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
            )
            assert proc.stdout is not None
            for raw_line in proc.stdout:
                cleaned = redact_secrets(raw_line.rstrip("\r\n"))
                with self._lock:
                    for job in self._history:
                        if job["id"] == job_id:
                            lines = job.setdefault("log_lines", [])
                            lines.append(cleaned)
                            if len(lines) > 400:
                                del lines[:-400]
                            break
            rc = proc.wait()
            status = "succeeded" if rc == 0 else "failed"
        except Exception as exc:
            err_line = redact_secrets(f"[SUB_REFRESH_ERROR] {exc}")
            with self._lock:
                for job in self._history:
                    if job["id"] == job_id:
                        job.setdefault("log_lines", []).append(err_line)
                        break
        finally:
            with self._lock:
                for job in self._history:
                    if job["id"] == job_id:
                        job["status"] = status
                        job["return_code"] = rc
                        job["finished_at"] = _utc_now_iso()
                        break
                if self._active_id == job_id:
                    self._active_id = None
                self._persist_locked()

    def trigger_refresh(
        self,
        *,
        target: str = "sub",
        trigger: str = "web_admin",
        slots: Optional[List[int]] = None,
        cmd_override: Optional[Tuple[List[str], Dict[str, str]]] = None,
    ) -> Dict[str, Any]:
        """Start an asynchronous single-flight refresh job."""
        norm_target = str(target or "sub").strip().lower()
        if norm_target not in ("sub", "overnight"):
            raise SubscriptionError(422, "refresh target must be 'sub' or 'overnight'")
        norm_slots: Optional[List[int]] = None
        if slots is not None:
            cleaned: List[int] = []
            for raw in slots:
                if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
                    raise SubscriptionError(422, f"invalid slot id {raw!r}; slots must be positive integers")
                cleaned.append(int(raw))
            if cleaned:
                norm_slots = sorted(set(cleaned))
        if norm_target == "overnight" and norm_slots:
            raise SubscriptionError(422, "targeted slots are not supported when target='overnight'")

        with self._lock:
            self._ensure_loaded_locked()
            if self._active_id is not None:
                raise JobConflictError("a refresh job is already running")
            job_id = f"job-{int(time.time() * 1000)}"
            slots_note = f", slots={norm_slots}" if norm_slots else ""
            job = {
                "id": job_id,
                "target": norm_target,
                "trigger": str(trigger or "web_admin")[:64],
                "slots": norm_slots,
                "status": "running",
                "return_code": None,
                "started_at": _utc_now_iso(),
                "finished_at": None,
                "log_lines": [f"[{_utc_now_iso()}] started {norm_target} refresh (trigger={trigger}{slots_note})"],
            }
            self._active_id = job_id
            self._history.insert(0, job)
            del self._history[20:]
            self._persist_locked()
            cmd, env = (
                cmd_override
                if cmd_override is not None
                else self._build_command(norm_target, slots=norm_slots)
            )

        t = threading.Thread(
            target=self._run_job_thread,
            args=(job_id, cmd, env),
            name=f"sub-refresh-{job_id}",
            daemon=True,
        )
        t.start()
        return dict(job)

    def _read_cron_log_tail(self, limit: int = 80) -> List[str]:
        path = self.cron_log_file
        if not path.is_file():
            return []
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return []
        lines = text.splitlines()[-limit:]
        return [redact_secrets(line) for line in lines]

    def _read_recent_runs(self, limit: int = 15) -> List[Dict[str, Any]]:
        path = self.runs_file
        if not path.is_file():
            return []
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return []

        def _sanitize_val(val: Any) -> Any:
            if isinstance(val, str):
                return redact_secrets(val)
            if isinstance(val, list):
                return [_sanitize_val(v) for v in val]
            if isinstance(val, dict):
                return {str(k): _sanitize_val(v) for k, v in val.items()}
            return val

        out: List[Dict[str, Any]] = []
        for raw in reversed(lines):
            stripped = raw.strip()
            if not stripped:
                continue
            try:
                parsed = json.loads(stripped)
            except (ValueError, TypeError):
                continue
            if not isinstance(parsed, dict):
                continue
            out.append(_sanitize_val(parsed))
            if len(out) >= limit:
                break
        return out

    def get_jobs(self) -> Dict[str, Any]:
        """Return current active job, recent job history, and redacted cron log tail."""
        with self._lock:
            self._ensure_loaded_locked()
            active = None
            jobs_copy: List[Dict[str, Any]] = []
            for item in self._history:
                snap = dict(item)
                snap["log_lines"] = [redact_secrets(l) for l in (item.get("log_lines") or [])]
                jobs_copy.append(snap)
                if item["id"] == self._active_id and item.get("status") == "running":
                    active = snap
            running = active is not None
        return {
            "contract_version": CONTRACT_VERSION,
            "running": running,
            "active_job": active,
            "jobs": jobs_copy,
            "recent_runs": self._read_recent_runs(15),
            "cron_log_tail": self._read_cron_log_tail(80),
        }
