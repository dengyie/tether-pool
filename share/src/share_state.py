"""Thread-safe render state, per-user caching, and ingress memo for mango-share."""

from __future__ import annotations

from datetime import datetime
import hashlib
import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Dict, Optional, Tuple

import gateway_probe
import ingress
import node_pool
import owner_feed
import pool_feed
import render_public
import render_rules
import share_constants as const
import users

_SHARED_ROOT = Path(__file__).resolve().parents[2] / 'shared'
if _SHARED_ROOT.is_dir() and str(_SHARED_ROOT) not in sys.path:
    sys.path.insert(0, str(_SHARED_ROOT))

try:
    from mango_shared.health_map import map_pool_health as _map_pool_health
except ImportError:
    _FALLBACK_POOL_HEALTH = {
        'healthy': 'alive',
        'degraded': 'suspect',
        'half_open': 'suspect',
        'dead': 'dead',
        'disabled': 'unmanaged',
        'unprobed': 'unmanaged',
    }

    def _map_pool_health(value: str, *, default: Optional[str] = None) -> str:
        key = str(value or '').strip().lower()
        if key in _FALLBACK_POOL_HEALTH:
            return _FALLBACK_POOL_HEALTH[key]
        return default if default is not None else 'unmanaged'


class ShareState:
    def __init__(self) -> None:
        self.paths = render_public.default_paths()
        self.last_inputs_sha: str = ''
        self.last_meta: dict = {}
        self._render_lock = threading.Lock()
        # per-user render memo: uid -> (inputs sha, sha256 of output)
        self.user_renders: Dict[str, tuple] = {}
        self._user_render_lock = threading.Lock()
        self.pool = node_pool.NodePool(self.paths['pool'], self.paths['pool_dead'])
        # Backbone ingress pilot (phase-2): manifest memo guarded by its own
        # lock so an expired TTL cannot turn every /sub request into a 5s
        # blocking station fetch (thundering herd).
        self._ingress_memo_lock = threading.Lock()
        self._ingress_memo: tuple = (0.0, None)  # (expires_at, entries|None)
        self._ingress_inflight: Optional[threading.Event] = None
        self._owner_feed_memo_lock = threading.Lock()
        self._owner_feed_memo: tuple = (0.0, None)  # (expires_at, proxies|None)
        self._owner_feed_memo_key: tuple = ()
        self._owner_feed_inflight: Optional[threading.Event] = None
        self._pool_feed_memo_lock = threading.Lock()
        self._pool_feed_memo: tuple = (0.0, None)  # (expires_at, proxies|None)
        self._pool_feed_memo_key: tuple = ()
        self._pool_feed_inflight: Optional[threading.Event] = None
        self._pool_feed_status: Dict[str, object] = {}
        # Landing-page region badges cached by out (mtime_ns, size).
        self._regions_lock = threading.Lock()
        self._regions_cache: Tuple[Optional[tuple], list] = (None, [])

    def _hash_inputs(self, h) -> None:
        """Feed every render input into `h`. share-nodes.json, exclude.json
        and pool-dead.json are optional (render reads a missing one as empty), so a
        fresh install without them must still render; the source pool is
        mandatory and its absence raises."""
        for key in ('source', 'share_nodes', 'exclude', 'pool_dead', 'tier_policy'):
            try:
                data = self.paths[key].read_bytes()
            except FileNotFoundError:
                if key == 'source':
                    raise
                data = b'\0missing'
            h.update(hashlib.sha256(data).digest())

    def _inputs_sha(self) -> str:
        """Fingerprint every render input, not just the source pool, so
        share-nodes.json / exclude.json edits take effect without a restart."""
        h = hashlib.sha256()
        self._hash_inputs(h)
        return h.hexdigest()

    def _node_cred_map(self) -> list:
        """node-credentials.json: [{node: <pool node name>, key: <credential
        key>, type: vless|tuic|anytls}] mapping shared pool nodes to the
        per-user credential keys assigned during rollout. Empty/missing file
        = per-user rendering has nothing to substitute."""
        p = self.paths['state'] / 'node-credentials.json'
        try:
            data = json.loads(p.read_text(encoding='utf-8'))
            return data if isinstance(data, list) else []
        except (OSError, ValueError):
            return []

    def read_meta(self) -> dict:
        """Return latest render metadata from memory or meta.json on disk."""
        with self._render_lock:
            if self.last_meta:
                return dict(self.last_meta)
        try:
            meta = json.loads(self.paths['meta'].read_text(encoding='utf-8'))
            if isinstance(meta, dict):
                with self._render_lock:
                    if not self.last_meta:
                        self.last_meta = meta
                return dict(meta)
        except (OSError, ValueError):
            pass
        return {}

    def landing_regions(self) -> list:
        """Region summary badges for the landing page, cached by output signature."""
        out_path = self.paths['out']
        try:
            st = out_path.stat()
        except OSError:
            return []
        pool_proxies: Optional[list] = None
        pool_sig = ''
        if self.pool_feed_enabled():
            pool_proxies, _ = self._pool_feed_proxies()
            pool_sig = pool_feed.feed_digest(pool_proxies) if pool_proxies else 'none'
        key = (st.st_mtime_ns, st.st_size, pool_sig)
        with self._regions_lock:
            if self._regions_cache[0] == key:
                return list(self._regions_cache[1])
        try:
            doc = const.yaml_load(out_path.read_text(encoding='utf-8')) or {}
            names = [str(p.get('name') or '') for p in (doc.get('proxies') or [])]
            if pool_proxies:
                seen = set(names)
                for p in pool_proxies:
                    if isinstance(p, dict):
                        pname = str(p.get('name') or '')
                        if pname and pname not in seen:
                            names.append(pname)
                            seen.add(pname)
            regions = render_public.node_regions(names)
        except Exception as e:
            sys.stderr.write(f'mango-share WARN landing_regions parse failed: {e!r}\n')
            return []
        with self._regions_lock:
            self._regions_cache = (key, regions)
        return list(regions)

    def effective_node_count(self) -> int:
        """Public node count combining rendered base YAML + active pool_feed count."""
        base = int(self.read_meta().get('node_count') or 0)
        if not self.pool_feed_enabled():
            return base
        with self._pool_feed_memo_lock:
            _, memo = self._pool_feed_memo
            if memo is not None:
                return base + len(memo)
        snap = self.pool_feed_status()
        return base + int(snap.get('count') or 0)

    def pool_feed_status(self) -> dict:
        """Non-secret pool_feed telemetry for /health."""
        cfg = pool_feed.load_config()
        if not os.environ.get('SHARE_POOL_STATE_DIR'):
            cfg.state_dir = self.paths['state'] / 'pool-feed'
        with self._pool_feed_memo_lock:
            memo_meta = dict(self._pool_feed_status) if self._pool_feed_status else None
        return pool_feed.status_snapshot(cfg, memo_meta)

    def ingress_pilot(self, user: Optional[dict]) -> bool:
        """True only when the feature is on AND this user is allowlisted.

        Cheap (env parse + list membership, no network), so the /sub paths can
        use it to decide whether a per-user render is worth attempting.
        """
        if not user:
            return False
        cfg = ingress.load_config()
        return bool(cfg.share_backbone_ingress and ingress.is_pilot(user, cfg))

    def _ingress_entries(self, user: dict) -> Optional[list]:
        """Backbone entry nodes for a pilot user, or None.

        None is the safe default (feature off / not a pilot / manifest
        unavailable) and keeps the per-user render byte-identical to the
        pre-ingress output. Only the public manifest is consumed; no secrets.
        """
        if not self.ingress_pilot(user):
            return None
        cfg = ingress.load_config()
        now = time.time()
        with self._ingress_memo_lock:
            expires, memo = self._ingress_memo
            if now < expires:
                return memo
            leader_event = self._ingress_inflight
            is_leader = leader_event is None
            if is_leader:
                leader_event = threading.Event()
                self._ingress_inflight = leader_event
        if not is_leader:
            leader_event.wait(cfg.share_backbone_timeout + 1.0)
            with self._ingress_memo_lock:
                return self._ingress_memo[1]
        entries: list = []
        status, reason = 'unavailable', 'error:exception'
        try:
            cfg.share_backbone_state_dir = self.paths['state'] / 'backbone'
            entries, status, reason = ingress.fetch_manifest(cfg)
        finally:
            now = time.time()
            with self._ingress_memo_lock:
                if entries:
                    self._ingress_memo = (now + cfg.share_backbone_ttl, entries)
                else:
                    self._ingress_memo = (
                        now + min(60, cfg.share_backbone_ttl), None)
                self._ingress_inflight = None
            leader_event.set()
        if entries:
            return entries
        print(f'backbone ingress: no entries ({status}: {reason})', flush=True)
        return None

    def owner_feed_enabled_for(self, user: Optional[dict]) -> bool:
        """True only for active admins when SHARE_OWNER_FEED_URLS is set."""
        if not user or user.get('role') != 'admin':
            return False
        return bool(owner_feed.load_config().urls)

    def _owner_feed_proxies(
        self, user: dict,
    ) -> Tuple[Optional[list], Optional[owner_feed.OwnerFeedConfig]]:
        """Remote owner-only feed proxies for an admin user, or (None, None)."""
        if not self.owner_feed_enabled_for(user):
            return None, None
        cfg = owner_feed.load_config()
        memo_key = (tuple(cfg.urls), cfg.exposed_name, cfg.direct, cfg.ttl, cfg.stale_max)
        now = time.time()
        with self._owner_feed_memo_lock:
            expires, memo = self._owner_feed_memo
            if now < expires and self._owner_feed_memo_key == memo_key:
                return memo, cfg
            leader_event = self._owner_feed_inflight
            is_leader = leader_event is None
            if is_leader:
                leader_event = threading.Event()
                self._owner_feed_inflight = leader_event
        if not is_leader:
            leader_event.wait(min(cfg.timeout * max(1, len(cfg.urls)) + 1.0, 35.0))
            with self._owner_feed_memo_lock:
                if self._owner_feed_memo_key == memo_key:
                    return self._owner_feed_memo[1], cfg
            return None, cfg
        proxies: list = []
        status, reason = 'unavailable', 'error:exception'
        try:
            if not os.environ.get('SHARE_OWNER_FEED_STATE_DIR'):
                cfg.state_dir = self.paths['state'] / 'owner-feed'
            proxies, status, reason = owner_feed.fetch_feed(cfg)
        finally:
            now = time.time()
            with self._owner_feed_memo_lock:
                ttl_wait = cfg.ttl if (proxies and status == 'fresh') else min(120, cfg.ttl)
                self._owner_feed_memo = (now + ttl_wait, proxies or None)
                self._owner_feed_memo_key = memo_key
                self._owner_feed_inflight = None
            leader_event.set()
        if proxies:
            if status == 'stale':
                print(f'owner feed: serving stale cache ({reason})', flush=True)
            return proxies, cfg
        print(f'owner feed: no proxies ({status}: {reason})', flush=True)
        return None, cfg

    def pool_feed_enabled(self) -> bool:
        """True when SHARE_POOL_FEED=1 direct pool export overlay is active."""
        return bool(pool_feed.load_config().enabled)

    def _pool_feed_proxies(
        self,
        *,
        force: bool = False,
    ) -> Tuple[Optional[list], Optional[pool_feed.PoolFeedConfig]]:
        """Direct TetherPool exported proxies with TTL memo and single-flight fetch."""
        if not self.pool_feed_enabled():
            return None, None
        cfg = pool_feed.load_config()
        memo_key = (
            cfg.api_base, cfg.service, cfg.limit, cfg.min_score,
            cfg.ttl, cfg.stale_max, cfg.group_name,
        )
        now = time.time()
        with self._pool_feed_memo_lock:
            expires, memo = self._pool_feed_memo
            if not force and now < expires and self._pool_feed_memo_key == memo_key:
                return memo, cfg
            leader_event = self._pool_feed_inflight
            is_leader = leader_event is None
            if is_leader:
                leader_event = threading.Event()
                self._pool_feed_inflight = leader_event
        if not is_leader:
            leader_event.wait(min(cfg.timeout + 1.0, 15.0))
            with self._pool_feed_memo_lock:
                if self._pool_feed_memo_key == memo_key:
                    return self._pool_feed_memo[1], cfg
            return None, cfg
        proxies: list = []
        status, reason = 'unavailable', 'error:exception'
        fetched_iso = ''
        contract = ''
        try:
            if not os.environ.get('SHARE_POOL_STATE_DIR'):
                cfg.state_dir = self.paths['state'] / 'pool-feed'
            proxies, status, reason = pool_feed.fetch_feed(cfg, force=force)
            _, fetched_iso, disk_contract = pool_feed.load_display_meta(cfg)
            contract = cfg.last_contract_version or disk_contract or ''
        finally:
            now = time.time()
            with self._pool_feed_memo_lock:
                ttl_wait = cfg.ttl if (proxies and status == 'fresh') else min(60, cfg.ttl)
                self._pool_feed_memo = (now + ttl_wait, proxies or None)
                self._pool_feed_memo_key = memo_key
                self._pool_feed_status = {
                    'status': status,
                    'count': len(proxies or []),
                    'contract': contract,
                    'fetched_at': fetched_iso or None,
                    'error': '' if status == 'fresh' else reason,
                }
                self._pool_feed_inflight = None
            leader_event.set()
        if proxies:
            if status == 'stale':
                print(f'pool feed: serving stale cache ({reason})', flush=True)
            return proxies, cfg
        print(f'pool feed: no proxies ({status}: {reason})', flush=True)
        return None, cfg

    def invalidate_pool_feed_cache(self, *, refresh: bool = True) -> dict:
        """Clear pool_feed memo and optionally force an immediate reload."""
        with self._pool_feed_memo_lock:
            self._pool_feed_memo = (0.0, None)
            self._pool_feed_memo_key = ()
        with self._regions_lock:
            self._regions_cache = (None, [])
        if refresh and self.pool_feed_enabled():
            self._pool_feed_proxies(force=True)
        return self.pool_feed_status()

    def ensure_user_fresh(self, user: dict) -> tuple:
        """Render (or reuse) the per-user YAML; returns (path, sha256).
        Fingerprint covers every render input plus the user's own
        credentials and role (role gates owner-only airports), so a
        credential rotation or role change re-renders immediately."""
        uid = str(user['id'])
        creds = user.get('credentials') or {}
        cred_map = self._node_cred_map()
        ingress_entries = self._ingress_entries(user)
        ingress_digest = ingress.manifest_digest(ingress_entries) if ingress_entries else ''
        owner_proxies, owner_cfg = self._owner_feed_proxies(user)
        owner_digest = owner_feed.feed_digest(owner_proxies) if owner_proxies else ''
        owner_fp = owner_cfg.fingerprint() if (owner_cfg and owner_proxies) else {}
        pool_proxies, pool_cfg = self._pool_feed_proxies()
        pool_digest = pool_feed.feed_digest(pool_proxies) if pool_proxies else ''
        pool_fp = pool_cfg.fingerprint() if (pool_cfg and pool_proxies) else {}
        h = hashlib.sha256()
        self._hash_inputs(h)
        h.update(hashlib.sha256(
            json.dumps({'c': creds, 'm': cred_map, 'r': user.get('role'),
                        'pl': users.effective_plan(user),
                        'i': ingress_digest, 'o': owner_digest, 'of': owner_fp,
                        'p': pool_digest, 'pf': pool_fp},
                       sort_keys=True,
                       ensure_ascii=False).encode('utf-8')).digest())
        sha_in = h.hexdigest()
        out_path = self.paths['out'].parent / f'users/{uid}.yaml'
        with self._user_render_lock:
            memo = self.user_renders.get(uid)
            if memo and memo[0] == sha_in and out_path.exists():
                return out_path, memo[1]
            other_secrets = []
            for r in users.load_cached(users.users_file()):
                if str(r.get('id')) == uid:
                    continue
                for c in (r.get('credentials') or {}).values():
                    if isinstance(c, dict) and c.get('uuid'):
                        other_secrets.append(str(c['uuid']))
            meta = render_public.render_user(
                self.paths['source'], self.paths['share_nodes'],
                self.paths['exclude'], out_path, None,
                user=user, cred_map=cred_map, other_secrets=other_secrets,
                pool_dead_path=self.paths['pool_dead'],
                tier_policy_path=self.paths['tier_policy'],
                ingress_entries=ingress_entries,
                owner_feed_proxies=owner_proxies,
                owner_feed_config=owner_cfg,
                pool_feed_proxies=pool_proxies,
                pool_feed_config=pool_cfg)
            self.user_renders[uid] = (sha_in, meta['sha256'])
            return out_path, meta['sha256']

    def resolve_user_render(self, user: Optional[dict], *,
                            per_user_yaml: bool,
                            require_global: bool = True) -> Tuple[Path, bool]:
        """Resolve which rendered YAML path to serve for `user`.
        Returns (path, stale). If `require_global` is True, raises when
        `ensure_fresh` fails and no last-good global output exists yet."""
        stale = False
        try:
            self.ensure_fresh()
        except Exception:
            if require_global and not self.paths['out'].exists():
                raise
            stale = True
        body_path = self.paths['out']
        if user is not None and (
                per_user_yaml or render_public.SUBSCRIBER_RELAY
                or self.ingress_pilot(user)
                or self.owner_feed_enabled_for(user)
                or self.pool_feed_enabled()):
            try:
                cred_map = self._node_cred_map()
                user_creds = user.get('credentials') or {}
                provisioned = (
                    self.ingress_pilot(user)
                    or self.owner_feed_enabled_for(user)
                    or self.pool_feed_enabled()
                    or render_public.SUBSCRIBER_RELAY
                    or (bool(cred_map) and any(
                        isinstance(m, dict) and str(m.get('key')) in user_creds
                        for m in cred_map)))
                if provisioned:
                    user_path, _ = self.ensure_user_fresh(user)
                    if user_path.exists():
                        return user_path, False
            except ValueError:
                raise
            except Exception as e:
                sys.stderr.write(
                    f'mango-share WARN per-user render failed for '
                    f'{user.get("username")}: {e!r}\n')
        return body_path, stale

    def gateway_nodes(self, *, include_owner_only: bool = True, relay: bool = True,
                      plan: str = 'paid') -> tuple:
        """Node rows for /nodes from the self-maintained pool (verdicts come
        from our own probes through the gateway, see node_pool):
        [{name,type,udp,status,alive,delay,checkedAt,fails,since}]. No
        server/uuid ever leaves. ([], error) while the pool has no verdicts."""
        snap = self.pool.snapshot()
        export_list = gateway_probe.export_nodes(self.paths['source'])
        tier_policy = render_rules.load_tier_policy(self.paths.get('tier_policy'))
        is_free_view = (not include_owner_only and str(plan or 'paid').strip().lower() == 'free')
        hidden: set[str] = set()
        allowed: Optional[set[str]] = None
        prefixes: tuple[str, ...] = ()
        if not include_owner_only:
            prefixes = tuple(p for p in render_public.OWNER_ONLY_PREFIXES if p)
            if prefixes:
                hidden.update(
                    str(n['name']) for n in export_list
                    if str(n['name']).startswith(prefixes))
            if tier_policy.owner_only_nodes:
                hidden.update(
                    str(n['name']) for n in export_list
                    if tier_policy.is_owner_only_node(str(n['name'])))
            if is_free_view:
                hidden.update(
                    str(n['name']) for n in export_list
                    if tier_policy.is_limited_node(str(n['name'])))
            try:
                hidden.update(
                    str(x) for x in render_public.load_json_list(self.paths['exclude']))
            except Exception:
                pass
            if render_public.share_scope() != 'full':
                try:
                    allowed = {
                        str(x) for x in render_public.load_json_list(self.paths['share_nodes'])
                    }
                except Exception:
                    allowed = set()
            if render_public.SUBSCRIBER_RELAY:
                try:
                    doc = const.yaml_load(self.paths['source'].read_text(encoding='utf-8')) or {}
                    hidden.update(render_public.subscriber_unreachable(
                        doc.get('proxies') or [], relay=relay))
                except Exception:
                    pass
        info = {n['name']: n for n in export_list}
        rows = []
        seen_names: set[str] = set()
        for name, rec in snap.items():
            if not include_owner_only and (
                name in hidden
                or (prefixes and name.startswith(prefixes))
                or tier_policy.is_owner_only_node(name)
                or (is_free_view and tier_policy.is_limited_node(name))
                or (allowed is not None and name not in allowed)
            ):
                continue
            status = rec['status']
            if status != node_pool.UNMANAGED and not rec.get('probed'):
                status = 'pending'
            meta = info.get(name, {})
            last = rec.get('last_probe')
            seen_names.add(name)
            rows.append({
                'name': name,
                'type': meta.get('type', ''),
                'udp': bool(meta.get('udp')),
                'status': status,
                'alive': status == node_pool.ALIVE,
                'delay': (rec.get('delay') if status in (node_pool.ALIVE, node_pool.SUSPECT)
                          and not rec.get('fails') else None),
                'checkedAt': (time.strftime('%Y-%m-%dT%H:%M:%S%z', time.localtime(last))
                              if last else None),
                'fails': int(rec.get('fails') or 0),
                'since': int(rec.get('since') or 0),
                'source': ('ip-pool' if name.startswith(pool_feed.POOL_PREFIX) else 'core'),
            })

        if self.pool_feed_enabled() and not (is_free_view and tier_policy.free_pool_feed_mode == 'none'):
            pool_proxies, pool_cfg = self._pool_feed_proxies()
            if pool_proxies and pool_cfg is not None:
                display_meta, disk_fetched, _ = pool_feed.load_display_meta(pool_cfg)
                try:
                    excl_pool = {
                        str(x).strip()
                        for x in render_public.load_json_list(self.paths['exclude'])
                        if x
                    }
                except Exception:
                    excl_pool = set()
                for p in pool_proxies:
                    if not isinstance(p, dict):
                        continue
                    pname = str(p.get('name') or '').strip()
                    if not pname or pname in seen_names:
                        continue
                    if is_free_view and tier_policy.free_pool_feed_mode == 'non_residential':
                        if pool_feed._is_residential_proxy_name(pname):
                            continue
                    if is_free_view and tier_policy.is_limited_node(pname):
                        continue
                    bare = render_rules._strip_prefix(pname)
                    suffix = bare[len(pool_cfg.prefix):] if bare.startswith(pool_cfg.prefix) else bare
                    if pname in excl_pool or suffix in excl_pool:
                        continue
                    dmeta = display_meta.get(pname) or {}
                    if not include_owner_only and not relay and dmeta.get('private'):
                        continue
                    mapped_status = _map_pool_health(
                        str(dmeta.get('pool_status') or 'healthy'), default='alive',
                    )
                    raw_lat = dmeta.get('latency_ms')
                    delay = (
                        int(round(float(raw_lat)))
                        if (mapped_status in (node_pool.ALIVE, node_pool.SUSPECT)
                            and isinstance(raw_lat, (int, float))
                            and not isinstance(raw_lat, bool)
                            and float(raw_lat) >= 0)
                        else None
                    )
                    checked_iso = str(dmeta.get('fetched_at') or disk_fetched or '').strip()
                    since_ts = 0
                    if checked_iso:
                        try:
                            since_ts = int(
                                datetime.fromisoformat(
                                    checked_iso.replace('Z', '+00:00')
                                ).timestamp()
                            )
                        except ValueError:
                            since_ts = 0
                    seen_names.add(pname)
                    rows.append({
                        'name': pname,
                        'type': str(p.get('type') or 'http'),
                        'udp': bool(p.get('udp')),
                        'status': mapped_status,
                        'alive': mapped_status == node_pool.ALIVE,
                        'delay': delay,
                        'checkedAt': checked_iso or None,
                        'fails': 0,
                        'since': since_ts,
                        'source': 'ip-pool',
                    })

        order = {node_pool.ALIVE: 0, node_pool.SUSPECT: 1, 'pending': 2,
                 node_pool.UNMANAGED: 3, node_pool.DEAD: 4}
        rows.sort(key=lambda n: (order.get(n['status'], 5),
                                 n['delay'] if n['delay'] is not None else 1 << 30,
                                 n['name'].lower()))
        err = self.pool.last_error
        if not any(r['status'] != 'pending' for r in rows):
            return [], err or 'node pool warming up'
        return rows, err

    def ensure_fresh(self) -> dict:
        """Re-render when any input changed. Serialized by a lock: concurrent
        requests must not race two renders. Raises on failure (caller serves
        last-good)."""
        with self._render_lock:
            inputs_sha = self._inputs_sha()
            if inputs_sha != self.last_inputs_sha or not self.paths['out'].exists():
                meta = render_public.render(
                    self.paths['source'], self.paths['share_nodes'],
                    self.paths['exclude'], self.paths['out'], self.paths['meta'],
                    pool_dead_path=self.paths['pool_dead'],
                    tier_policy_path=self.paths['tier_policy'],
                )
                self.last_inputs_sha = inputs_sha
                self.last_meta = meta
            if not self.last_meta:
                try:
                    self.last_meta = json.loads(self.paths['meta'].read_text(encoding='utf-8'))
                except Exception:
                    self.last_meta = {}
            return self.last_meta
