"""Backbone ingress manifest: fetch, validate, cache, and build sing-box proxies.

Security boundary: this module only ever handles PUBLIC backbone parameters. Secrets
(private_key, hysteria2 password material, etc.) stay on the entry host and are never
stored here or committed to the repo. Per-(user, entry) UUIDs are derived locally via
``users._node_uuid`` so no new node credentials need to be added to ``users.json``.
"""

import base64
import binascii
import hashlib
import json
import logging
import os
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from share_constants import state_dir
import store_io

_SHARED_ROOT = Path(__file__).resolve().parents[2] / "shared"
if _SHARED_ROOT.is_dir() and str(_SHARED_ROOT) not in sys.path:
    sys.path.insert(0, str(_SHARED_ROOT))
LOGGER = logging.getLogger("mango-share.ingress")

try:
    from mango_shared.region import canonical_region
except ImportError as exc:  # deployed legacy share tarballs have no monorepo sibling
    LOGGER.warning(
        "mango-share ingress: shared region library unavailable; "
        "using legacy canonical_region fallback: %s",
        exc,
    )

    def canonical_region(value: Optional[str]) -> str:
        return (value or "").strip().lower()


try:  # imported as package (src.ingress) during tests
    from .users import _node_uuid
except ImportError:  # imported top-level with src/ on sys.path
    from users import _node_uuid

ENTRY_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}\Z")
VALID_PROTOCOLS = {"vless_reality", "hysteria2"}
PUBLIC_KEY_RE = re.compile(r"^[A-Za-z0-9_-]{43}\Z")
SHORT_ID_RE = re.compile(r"^[0-9a-fA-F]{0,16}\Z")
HOST_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?\Z")
REGION_RE = re.compile(r"^[A-Za-z0-9 _-]{0,32}\Z")
_MAX_MANIFEST_BYTES = 512 * 1024


@dataclass
class BackboneConfig:
    """Resolved ingress configuration (all from env, all optional)."""

    share_backbone_ingress: bool = False
    share_backbone_api_base: str = "http://127.0.0.1:9100"
    share_backbone_token: str = ""
    share_backbone_pilot_users: List[str] = field(default_factory=list)
    share_backbone_state_dir: Path = Path("backbone")
    share_backbone_ttl: int = 300
    share_backbone_timeout: float = 5.0
    last_contract_version: str = ""


def _env_number(env: Dict[str, str], key: str, default, cast, low, high):
    """Parse a numeric env var defensively without raising on /sub."""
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


def load_config(env: Optional[Dict[str, str]] = None) -> BackboneConfig:
    """Read config from ``env`` (defaults to os.environ). Only exact '1' enables."""
    if env is None:
        env = os.environ

    pilots = [
        u.strip().lower()
        for u in env.get("SHARE_BACKBONE_PILOT_USERS", "").split(",")
        if u.strip()
    ]
    raw_state = env.get("SHARE_BACKBONE_STATE_DIR")
    bstate = Path(raw_state) if raw_state else state_dir(env) / "backbone"

    return BackboneConfig(
        share_backbone_ingress=env.get("SHARE_BACKBONE_INGRESS") == "1",
        share_backbone_api_base=env.get(
            "SHARE_BACKBONE_API_BASE", "http://127.0.0.1:9100"),
        share_backbone_token=env.get("SHARE_BACKBONE_TOKEN", ""),
        share_backbone_pilot_users=pilots,
        share_backbone_state_dir=bstate,
        share_backbone_ttl=_env_number(
            env, "SHARE_BACKBONE_TTL", 300, int, 30, 86400),
        share_backbone_timeout=_env_number(
            env, "SHARE_BACKBONE_TIMEOUT", 5.0, float, 0.5, 30.0),
    )


def manifest_digest(entries: List[Dict[str, Any]]) -> str:
    """Canonical (sort_keys) sha256 over the entries."""
    canonical = json.dumps(entries, sort_keys=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _canonical_base64url(value: str) -> bool:
    """True for a 32-byte value encoded as canonical 43-char base64url."""
    if not isinstance(value, str) or len(value) != 43:
        return False
    try:
        raw = base64.urlsafe_b64decode(value + "=")
    except (binascii.Error, ValueError):
        return False
    return (len(raw) == 32
            and base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=") == value)


def _validate_entry(entry: Any) -> bool:
    """Strictly validate one manifest entry; return False to discard it."""
    if not isinstance(entry, dict):
        return False

    entry_id = entry.get("entry_id")
    protocol = entry.get("protocol")
    port = entry.get("port")
    server = entry.get("server")
    sni = entry.get("sni")
    public_key = entry.get("public_key")
    short_id = entry.get("short_id")

    if not isinstance(entry_id, str) or not ENTRY_ID_RE.match(entry_id):
        return False
    if protocol not in VALID_PROTOCOLS:
        return False
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        return False
    if not isinstance(server, str) or server != server.strip() or not HOST_RE.match(server):
        return False
    if not isinstance(sni, str) or sni != sni.strip() or not HOST_RE.match(sni):
        return False
    region = entry.get("region")
    if region is not None and (not isinstance(region, str) or not REGION_RE.match(region)):
        return False

    if protocol == "vless_reality":
        if not _canonical_base64url(public_key):
            return False
    if short_id is not None:
        if not isinstance(short_id, str):
            return False
        if len(short_id) > 16 or len(short_id) % 2 != 0:
            return False
        if not SHORT_ID_RE.match(short_id):
            return False

    return True


def _read_cache(state_path: Path) -> Optional[Tuple[List[Dict[str, Any]], float]]:
    """Return (entries, fetched_at_epoch) from a valid cache file, else None."""
    try:
        with open(state_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        fetched_at = data.get("fetched_at")
        entries = data.get("entries")
        if not isinstance(entries, list) or not fetched_at:
            return None
        dt = datetime.fromisoformat(str(fetched_at).replace("Z", "+00:00"))
        return entries, dt.timestamp()
    except Exception:
        return None


def _write_cache(state_path: Path, entries: List[Dict[str, Any]], now_epoch: float) -> None:
    """Atomically write the cache with a UTC ISO timestamp and digest."""
    payload = {
        "fetched_at": datetime.fromtimestamp(
            now_epoch, timezone.utc).isoformat().replace("+00:00", "Z"),
        "entries": entries,
        "digest": manifest_digest(entries),
    }
    store_io.atomic_write_text(
        state_path, json.dumps(payload, indent=2),
        mode=0o640, preserve_owner=True, fsync=False, prefix=".ingress-")


def _record_contract_version(response: Any, cfg: BackboneConfig) -> None:
    """Inspect the optional response header without coupling to urllib types."""
    response_headers = getattr(response, "headers", None)
    contract_version = ""
    if response_headers is not None:
        getter = getattr(response_headers, "get", None)
        if callable(getter):
            contract_version = str(getter("X-Contract-Version", "") or "").strip()
    if not contract_version:
        getheader = getattr(response, "getheader", None)
        if callable(getheader):
            contract_version = str(getheader("X-Contract-Version", "") or "").strip()
    if contract_version:
        cfg.last_contract_version = contract_version
        if contract_version != "ingress-manifest.v1":
            LOGGER.warning("backbone manifest has unknown contract version %r", contract_version)
        else:
            LOGGER.info("backbone manifest contract=%s", contract_version)


def fetch_manifest(
    cfg: BackboneConfig,
    now: Optional[float] = None,
    urlopen=None,
    json_loads=json.loads,
) -> Tuple[List[Dict[str, Any]], str, str]:
    """Load the public manifest, with TTL cache and stale fallback."""
    if not cfg.share_backbone_ingress:
        return [], "unavailable", "feature_disabled"

    current = time.time() if now is None else now
    state_path = cfg.share_backbone_state_dir / "backbone-ingress.json"

    try:
        cfg.share_backbone_state_dir.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass

    cache = _read_cache(state_path)
    if cache is not None and current - cache[1] < cfg.share_backbone_ttl:
        return cache[0], "fresh", "cache_hit"

    api_base = str(cfg.share_backbone_api_base or "").rstrip("/")
    url = f"{api_base}/v1/backbone/entries?service=backbone&limit=100"
    headers = {
        "Authorization": f"Bearer {cfg.share_backbone_token}",
        "Accept": "application/json",
    }

    try:
        if urlopen is None:
            import urllib.request

            request = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(request, timeout=cfg.share_backbone_timeout) as response:
                raw = response.read(_MAX_MANIFEST_BYTES + 1)
                _record_contract_version(response, cfg)
        else:
            response = urlopen(url, headers=headers, timeout=cfg.share_backbone_timeout)
            try:
                try:
                    raw = response.read(_MAX_MANIFEST_BYTES + 1)
                except TypeError:
                    raw = response.read()
                _record_contract_version(response, cfg)
            finally:
                close_fn = getattr(response, "close", None)
                if callable(close_fn):
                    close_fn()

        if len(raw) > _MAX_MANIFEST_BYTES:
            raise ValueError("manifest too large")

        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        parsed = json_loads(raw)
        if not isinstance(parsed, list):
            raise ValueError("manifest is not a list")

        valid: List[Dict[str, Any]] = [e for e in parsed if _validate_entry(e)]

        try:
            _write_cache(state_path, valid, current)
        except Exception:
            pass

        return valid, "fresh", "fetched"
    except Exception as exc:  # noqa: BLE001 - never propagate
        close_fn = getattr(exc, "close", None)
        if callable(close_fn):
            try:
                close_fn()
            except Exception:
                pass
        if cache is not None and current - cache[1] < 2 * cfg.share_backbone_ttl:
            return cache[0], "stale", "refresh_failed_using_stale_cache"
        return [], "unavailable", f"error:{type(exc).__name__}"


def is_pilot(user: Dict[str, Any], cfg: BackboneConfig) -> bool:
    """True if the user (case-insensitive username) is in the pilot allowlist."""
    if not cfg.share_backbone_pilot_users:
        return False
    return str(user.get("username", "")).lower() in cfg.share_backbone_pilot_users


def build_proxies(
    entries: List[Dict[str, Any]],
    user: Dict[str, Any],
    uuid_fn=None,
) -> Dict[str, Dict[str, Any]]:
    """Build one proxy per entry, keyed by display name ``[入口] {region}-{entry_id}``."""
    proxies: Dict[str, Dict[str, Any]] = {}
    user_id = str(user["id"])

    for entry in entries:
        entry_id = entry["entry_id"]
        # Keep the display label supplied by pool, but run the fallback through
        # the shared vocabulary so both services agree on alias semantics.
        region = entry.get("region") or canonical_region(entry_id)
        protocol = entry["protocol"]
        server = entry["server"]
        port = entry["port"]
        sni = entry["sni"]

        uuid = uuid_fn(user_id, entry_id) if uuid_fn else _node_uuid(user_id, entry_id)
        name = f"[入口] {region}-{entry_id}"

        if protocol == "vless_reality":
            reality_opts: Dict[str, str] = {"public-key": entry["public_key"]}
            short_id = entry.get("short_id")
            if short_id:
                reality_opts["short-id"] = short_id
            proxies[name] = {
                "name": name,
                "type": "vless",
                "server": server,
                "port": port,
                "uuid": uuid,
                "tls": True,
                "servername": sni,
                "reality-opts": reality_opts,
                "client-fingerprint": "chrome",
                "network": "tcp",
                "udp": True,
            }
        elif protocol == "hysteria2":
            proxies[name] = {
                "name": name,
                "type": "hysteria2",
                "server": server,
                "port": port,
                "password": uuid,
                "sni": sni,
                "skip-cert-verify": False,
            }

    return proxies


def build_group(entry_names: List[str]) -> Optional[Dict[str, Any]]:
    """Build the ``mango-ingress`` url-test group, or None when empty."""
    if not entry_names:
        return None
    return {
        "name": "mango-ingress",
        "type": "url-test",
        "proxies": list(entry_names),
        "url": "https://www.gstatic.com/generate_204",
        "interval": 300,
        "tolerance": 50,
    }
