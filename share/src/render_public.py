#!/usr/bin/env python3
"""Render a sanitized public Clash subscription from the private merged pool.

Pipeline: read gateway airports/mango-clash.yaml -> filter/prune/rewrite ->
atomic write public/mango-share.yaml (+ meta JSON).

Pure selection/pruning/relay/region helpers live in render_rules.py and are
re-exported here so existing callers and tests stay intact.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ingress as _ingress
import owner_feed as _owner_feed
import pool_feed as _pool_feed
import render_rules as _rules
import share_constants as _sh
import store_io
import users as _users

from render_rules import (  # noqa: F401 - re-exported for callers/tests
    DEFAULT_EXCLUDE_FILTER,
    FAKE_NODE_RE,
    LOOP_GUARD_PREFIXES,
    NODE_PREFIX,
    PUBLIC_GROUPS,
    PUBLIC_RULES,
    REGION_FLAGS,
    RenderConfig,
    SUBSCRIBER_RELAY_CRED_KEY,
    SUBSCRIBER_RELAY_GROUP,
    SUBSCRIBER_RELAY_MESH_GROUP,
    SUBSCRIBER_RELAY_MESH_NAME,
    SUBSCRIBER_RELAY_MESH_SERVER,
    TierPolicy,
    _match_target,
    _server_direct_rule,
    _unreachable_for_subscribers,
    apply_free_tier_policy,
    apply_subscriber_relay,
    build_clash_document,
    load_tier_policy,
    node_regions,
    plan_drop,
    prune_groups,
    prune_subscriber_groups,
    relay_mesh_node_for,
    relay_node_for,
    relay_pool_group_for,
    sanitize_node,
    select_nodes,
    select_nodes_full,
    strip_owner_only_groups_and_rules,
    subscriber_unreachable,
    with_server_direct_rules,
)

RENDER_REV = _sh.RENDER_REV
PROFILE_TITLE = _sh.PROFILE_TITLE

SUBSCRIBER_RELAY = os.environ.get('SHARE_SUBSCRIBER_RELAY', '') == '1'
OWNER_ONLY_PREFIXES = tuple(
    x.strip() for x in os.environ.get(
        'SHARE_OWNER_ONLY_PREFIXES', '[hutao],[pokemon]').split(',') if x.strip())
RESERVED_OWNER_PREFIXES: Tuple[str, ...] = ('[owner]',)


def _effective_owner_prefixes(prefixes: Tuple[str, ...]) -> Tuple[str, ...]:
    """Always reserve ``[owner]`` alongside configured owner-only prefixes."""
    return tuple(dict.fromkeys(tuple(prefixes) + RESERVED_OWNER_PREFIXES))


def current_config(env: Optional[Dict[str, str]] = None,
                   *, scope: Optional[str] = None) -> RenderConfig:
    """Build an explicit RenderConfig, honoring module overrides and env."""
    return RenderConfig.from_env(
        env,
        scope=scope,
        subscriber_relay=SUBSCRIBER_RELAY,
        owner_only_prefixes=OWNER_ONLY_PREFIXES,
    )


def owner_only_names(proxies: List[Any], prefixes: tuple = None) -> List[str]:
    """Source proxy names reserved for the owner (prefix match)."""
    return _rules.owner_only_names(
        proxies, OWNER_ONLY_PREFIXES if prefixes is None else prefixes)


def assert_no_owner_only(proxies: List[Any], include_owner_only: bool) -> None:
    """Fail-closed leak gate: non-owner output must not carry owner-only nodes."""
    _rules.assert_no_owner_only(proxies, include_owner_only, OWNER_ONLY_PREFIXES)


def share_scope(env: Optional[Dict[str, str]] = None) -> str:
    env = env or os.environ
    return 'full' if str(env.get('SHARE_SCOPE', '')).lower() == 'full' else 'whitelist'


def default_paths(env: Optional[Dict[str, str]] = None) -> Dict[str, Path]:
    env = env or os.environ
    clash_dir = _sh.clash_dir(env)
    share_dir = _sh.state_dir(env)
    return {
        'state': share_dir,
        'source': clash_dir / 'airports/mango-clash.yaml',
        'share_nodes': share_dir / 'share-nodes.json',
        'exclude': share_dir / 'exclude.json',
        'tier_policy': share_dir / 'tier-policy.json',
        'pool': share_dir / 'node-pool.json',
        'pool_dead': share_dir / 'pool-dead.json',
        'out': share_dir / 'public/mango-share.yaml',
        'meta': share_dir / 'public/mango-share.meta.json',
    }


def load_json_list(path: Path) -> List[str]:
    if not path.exists():
        return []
    data = json.loads(path.read_text(encoding='utf-8'))
    if isinstance(data, dict):
        data = data.get('nodes') or data.get('names') or []
    if not isinstance(data, list):
        raise ValueError(f'{path}: expected a JSON list of node names')
    return [str(x) for x in data]


def _write_meta(meta_path: Optional[Path], meta: Dict[str, Any]) -> None:
    if meta_path is None:
        return
    store_io.atomic_write_text(
        meta_path,
        json.dumps(meta, ensure_ascii=False, indent=2) + '\n',
        mode=0o640,
        preserve_owner=False,
        fsync=False,
        prefix='mango-share-meta-',
    )


def _publish_output(out_path: Path, meta_path: Optional[Path],
                    body_bytes: bytes, meta: Dict[str, Any]) -> None:
    store_io.atomic_write_bytes(
        out_path, body_bytes, mode=0o640, preserve_owner=False,
        fsync=False, prefix='mango-share-')
    _write_meta(meta_path, meta)


def render(source_path: Path, share_nodes_path: Path, exclude_path: Path,
           out_path: Path, meta_path: Path,
           pool_dead_path: Optional[Path] = None,
           *, tier_policy_path: Optional[Path] = None,
           config: Optional[RenderConfig] = None) -> Dict[str, Any]:
    cfg = config or current_config()
    eff_tp = tier_policy_path if tier_policy_path is not None else (share_nodes_path.parent / 'tier-policy.json')
    return _render(source_path, share_nodes_path, exclude_path, out_path, meta_path,
                   pool_dead_path=pool_dead_path, tier_policy_path=eff_tp,
                   scope=cfg.scope, config=cfg)


def render_user(source_path: Path, share_nodes_path: Path, exclude_path: Path,
                out_path: Path, meta_path: Optional[Path] = None, *,
                user: Dict[str, Any], cred_map: List[Dict[str, Any]],
                other_secrets: List[str],
                pool_dead_path: Optional[Path] = None,
                tier_policy_path: Optional[Path] = None,
                ingress_entries: Optional[List[Dict[str, Any]]] = None,
                owner_feed_proxies: Optional[List[Dict[str, Any]]] = None,
                owner_feed_config: Optional[_owner_feed.OwnerFeedConfig] = None,
                pool_feed_proxies: Optional[List[Dict[str, Any]]] = None,
                pool_feed_config: Optional[_pool_feed.PoolFeedConfig] = None,
                config: Optional[RenderConfig] = None,
                ) -> Dict[str, Any]:
    """Per-user render: substitute user credentials and enforce per-user leak gate."""
    cfg = config or current_config()
    include_owner_only = (user.get('role') == 'admin')
    user_plan = _users.effective_plan(user)
    eff_tp = tier_policy_path if tier_policy_path is not None else (share_nodes_path.parent / 'tier-policy.json')
    return _render(source_path, share_nodes_path, exclude_path, out_path,
                   meta_path,
                   user_credentials=user.get('credentials') or {},
                   cred_map=cred_map,
                   other_secrets=other_secrets,
                   pool_dead_path=pool_dead_path,
                   tier_policy_path=eff_tp,
                   user_name=str(user.get('username') or ''),
                   user_id=str(user.get('id') or ''),
                   include_owner_only=include_owner_only,
                   user_plan=user_plan,
                   scope=cfg.scope,
                   ingress_entries=ingress_entries,
                   owner_feed_proxies=(owner_feed_proxies if include_owner_only else None),
                   owner_feed_config=(owner_feed_config if include_owner_only else None),
                   pool_feed_proxies=pool_feed_proxies,
                   pool_feed_config=pool_feed_config,
                   config=cfg)


def ensure_all_nodes_in_match_target(groups: List[Any], rules: List[Any],
                                     names: List[str],
                                     hidden: Tuple[str, ...] = ()) -> bool:
    """Make the MATCH target (PROXY) offer every node the subscriber receives.

    A node must not be "missing from PROXY" just because the source grouped it
    inside a gradient. Hidden names (synthetic relay hops = transport, not
    user-selectable endpoints; owner-feed nodes behind their dedicated hidden
    group) stay out. Returns True when any group changed.
    """
    target = _match_target(rules or [])
    changed = False
    for g in groups or []:
        if not (isinstance(g, dict) and g.get('name') == target
                and isinstance(g.get('proxies'), list)):
            continue
        members = g['proxies']
        missing = [n for n in names if n not in members and n not in hidden]
        if not missing:
            continue
        if 'DIRECT' in members:
            idx = members.index('DIRECT')
            members[idx:idx] = missing
        else:
            members.extend(missing)
        g['proxies'] = list(dict.fromkeys(members))
        changed = True
    return changed


def _render_full_mirror(source_path: Path, out_path: Path,
                        meta_path: Optional[Path],
                        exclude: Optional[List[str]] = None,
                        pool_dead: Optional[List[str]] = None,
                        include_owner_only: bool = False,
                        *, tier_policy_path: Optional[Path] = None,
                        config: Optional[RenderConfig] = None) -> Dict[str, Any]:
    """Full scope = mirror of the gateway's own client export."""
    import yaml as _yaml

    cfg = config or current_config(scope='full')
    eff_tp = tier_policy_path if tier_policy_path is not None else (out_path.parent.parent / 'tier-policy.json')
    policy = load_tier_policy(eff_tp)
    source_bytes = source_path.read_bytes()
    source_sha = hashlib.sha256(source_bytes).hexdigest()
    doc = None
    node_count = 0
    try:
        doc = _sh.yaml_load(source_bytes)
        node_count = len((doc or {}).get('proxies') or [])
    except Exception:
        pass
    pool_dropped: List[str] = []
    floor_hit = False
    out_bytes = source_bytes
    source_count = node_count
    exclude = list(exclude or [])
    if os.environ.get('SHARE_POOL_FEED', '') == '1' and isinstance(doc, dict):
        # When direct pool_feed is enabled, drop any legacy gateway [ip-pool]
        # entries from the unauthenticated static mirror so no shared gateway
        # password ever lands in public/mango-share.yaml.
        exclude.extend(
            str(p.get('name') or '')
            for p in (doc.get('proxies') or [])
            if isinstance(p, dict)
            and _rules._strip_prefix(str(p.get('name') or '')).startswith(_pool_feed.POOL_PREFIX)
        )
    eff_prefixes = _effective_owner_prefixes(cfg.owner_only_prefixes)
    if not include_owner_only and (eff_prefixes or policy.owner_only_nodes or policy.owner_only_groups):
        if not isinstance(doc, dict):
            raise ValueError(f'{source_path}: unparseable; refusing a verbatim '
                             'mirror that may carry owner-only nodes')
        if eff_prefixes:
            exclude += _rules.owner_only_names(doc.get('proxies') or [], eff_prefixes)
        if policy.owner_only_nodes:
            exclude.extend(
                str(p.get('name') or '')
                for p in (doc.get('proxies') or [])
                if isinstance(p, dict) and policy.is_owner_only_node(str(p.get('name') or ''))
            )
    if isinstance(doc, dict):
        proxies = doc.get('proxies') or []
        rules_src = list(doc.get('rules') or [])
        groups_src = doc.get('proxy-groups') or []
        groups = [dict(g, proxies=list(g['proxies']))
                  if isinstance(g, dict) and isinstance(g.get('proxies'), list)
                  else (dict(g) if isinstance(g, dict) else g)
                  for g in groups_src]
        rules = list(rules_src)
        owner_stripped = False
        if not include_owner_only and policy.owner_only_groups:
            next_groups, next_rules = strip_owner_only_groups_and_rules(
                groups, rules, policy.owner_only_groups)
            if len(next_groups) != len(groups) or len(next_rules) != len(rules):
                owner_stripped = True
            groups, rules = next_groups, next_rules
        drop: set = set()
        if exclude or pool_dead:
            drop, pool_dropped, floor_hit = plan_drop(
                proxies, rules, exclude, pool_dead or [])
            _rules.assert_no_owner_only(
                [p for p in proxies if isinstance(p, dict) and p.get('name') not in drop],
                include_owner_only,
                eff_prefixes)
        kept = [p for p in proxies if not (isinstance(p, dict) and p.get('name') in drop)]
        if not include_owner_only and policy.owner_only_nodes:
            for p in kept:
                if isinstance(p, dict) and policy.is_owner_only_node(str(p.get('name') or '')):
                    raise ValueError('owner-only node survived full mirror render')
        if drop:
            groups = prune_groups(groups, drop)
        kept_names = [p['name'] for p in kept
                      if isinstance(p, dict) and p.get('name')]
        completed = ensure_all_nodes_in_match_target(
            groups, rules, kept_names,
            (SUBSCRIBER_RELAY_GROUP, SUBSCRIBER_RELAY_MESH_NAME))
        if drop or completed or owner_stripped:
            pruned = dict(doc)
            pruned['proxies'] = kept
            pruned['proxy-groups'] = groups
            pruned['rules'] = rules
            out_bytes = _yaml.safe_dump(pruned, allow_unicode=True, sort_keys=False,
                                        default_flow_style=False).encode('utf-8')
            node_count = len(kept)
    sha = hashlib.sha256(out_bytes).hexdigest()
    aligned = None
    try:
        gm = json.loads((source_path.parent / 'mango-clash.meta.json').read_text(encoding='utf-8'))
        aligned = (gm.get('sha256') == source_sha)
    except Exception:
        pass
    meta = {
        'render_rev': cfg.render_rev,
        'scope': 'full',
        'sha256': sha,
        'node_count': node_count,
        'aligned': aligned,
        'source_sha256': source_sha,
        'source_node_count': source_count,
        'pool_dropped': pool_dropped,
        'pool_floor_hit': floor_hit,
        'whitelist_count': None,
        'generated_at': __json_ts__(),
    }
    _publish_output(out_path, meta_path, out_bytes, meta)
    return meta


def _select_and_prune_stage(
    doc: Dict[str, Any],
    proxies: List[Any],
    whitelist: List[str],
    exclude: List[str],
    pool_dead: List[str],
    *,
    scope: str,
    include_owner_only: bool,
    prefixes: Tuple[str, ...],
    tier_policy: Optional[TierPolicy] = None,
) -> Tuple[List[Dict[str, Any]], Optional[List[Any]], Optional[List[Any]]]:
    eff_exclude = list(exclude)
    if not include_owner_only and prefixes:
        eff_exclude.extend(_rules.owner_only_names(proxies, prefixes))
    if not include_owner_only and tier_policy is not None and tier_policy.owner_only_nodes:
        eff_exclude.extend(
            str(p['name'])
            for p in proxies
            if isinstance(p, dict) and p.get('name') and tier_policy.is_owner_only_node(str(p['name']))
        )
    if scope == 'full':
        public_rules: Optional[List[Any]] = list(doc.get('rules') or [])
        public_groups_src: List[Any] = list(doc.get('proxy-groups') or [])
        if not include_owner_only and tier_policy is not None and tier_policy.owner_only_groups:
            public_groups_src, public_rules = strip_owner_only_groups_and_rules(
                public_groups_src, public_rules, tier_policy.owner_only_groups)
        drop, _, _ = plan_drop(proxies, public_rules, eff_exclude, pool_dead)
        picked = select_nodes_full(proxies, sorted(drop))
        kept_names = {p['name'] for p in picked}
        source_names = {str(p['name']) for p in proxies if isinstance(p, dict) and p.get('name')}
        public_groups: Optional[List[Any]] = prune_groups(
            public_groups_src, drop | (source_names - kept_names))
    else:
        picked = select_nodes(proxies, whitelist, eff_exclude + pool_dead)
        public_groups, public_rules = None, None
    _rules.assert_no_owner_only(picked, include_owner_only, prefixes)
    if not include_owner_only and tier_policy is not None and tier_policy.owner_only_nodes:
        if any(
            isinstance(p, dict) and tier_policy.is_owner_only_node(str(p.get('name') or ''))
            for p in picked
        ):
            raise ValueError('owner-only node survived selection stage')
    if not [p['name'] for p in picked]:
        raise ValueError('render produced zero nodes; refusing to publish an empty subscription')
    return picked, public_groups, public_rules


def _apply_user_overlays_stage(
    picked: List[Dict[str, Any]],
    public_groups: Optional[List[Any]],
    public_rules: Optional[List[Any]],
    *,
    user_credentials: Optional[Dict[str, Any]],
    cred_map: List[Dict[str, Any]],
    user_name: str,
    user_id: str,
    include_owner_only: bool,
    user_plan: str = 'paid',
    tier_policy: Optional[TierPolicy] = None,
    ingress_entries: Optional[List[Dict[str, Any]]],
    owner_feed_proxies: Optional[List[Dict[str, Any]]],
    owner_feed_config: Optional[_owner_feed.OwnerFeedConfig],
    pool_feed_proxies: Optional[List[Dict[str, Any]]] = None,
    pool_feed_config: Optional[_pool_feed.PoolFeedConfig] = None,
    exclude: Optional[List[str]] = None,
    config: RenderConfig,
) -> Tuple[List[Dict[str, Any]], Optional[List[Any]], Optional[List[Any]], int, bool, Optional[Dict[str, Any]], set, Optional[Dict[str, Any]], Optional[str], Optional[Dict[str, Any]], List[Dict[str, Any]]]:
    if user_credentials is not None:
        _rules.substitute_credentials(picked, user_credentials, cred_map)

    final_groups = public_groups
    final_rules = public_rules

    pool_cfg = pool_feed_config or _pool_feed.load_config()
    pool_feed_active = (
        bool(pool_feed_proxies)
        or (pool_feed_config is not None and bool(pool_feed_config.enabled))
        or os.environ.get('SHARE_POOL_FEED', '') == '1'
    )
    added_pool: List[Dict[str, Any]] = []
    pool_group: Optional[Dict[str, Any]] = None
    pool_added_names: set = set()
    rule_targets: set = set()
    for r in (final_rules or []):
        parts = [x.strip() for x in str(r).split(',')]
        rule_targets.update(parts[1:])
    if pool_feed_active:
        legacy_names = {
            str(p.get('name') or '')
            for p in picked
            if isinstance(p, dict)
            and _rules._strip_prefix(str(p.get('name') or '')).startswith(pool_cfg.prefix)
        }
        if legacy_names:
            picked = [p for p in picked if str(p.get('name') or '') not in legacy_names]
        if final_groups is not None:
            regional_prefix = f"{pool_cfg.group_name} · "
            stale_regional = {
                str(g.get('name') or '')
                for g in final_groups
                if isinstance(g, dict)
                and str(g.get('name') or '').startswith(regional_prefix)
                and str(g.get('name') or '') not in rule_targets
            }
            if stale_regional:
                final_groups = [
                    g for g in final_groups
                    if not (isinstance(g, dict) and str(g.get('name') or '') in stale_regional)
                ]
            drop_items = legacy_names | stale_regional
            if drop_items:
                final_groups = prune_subscriber_groups(
                    final_groups, drop_items, final_rules or [])
        if pool_feed_proxies and not include_owner_only and user_plan == 'free' and tier_policy is not None:
            if tier_policy.free_pool_feed_mode == 'none':
                pool_feed_proxies = None
            else:
                filtered_pool = [
                    p for p in pool_feed_proxies
                    if isinstance(p, dict)
                    and not tier_policy.is_limited_node(str(p.get('name') or ''))
                ]
                if tier_policy.free_pool_feed_mode == 'non_residential':
                    filtered_pool = [
                        p for p in filtered_pool
                        if not _pool_feed._is_residential_proxy_name(str(p.get('name') or ''))
                    ]
                pool_feed_proxies = filtered_pool or None
        if pool_feed_proxies:
            existing_pool_names = {str(p.get('name') or '') for p in picked if isinstance(p, dict)}
            added_pool, pool_group = _pool_feed.build_overlay(
                pool_feed_proxies,
                pool_cfg,
                exclude=exclude or (),
                existing_names=existing_pool_names,
            )
            if added_pool:
                picked.extend(added_pool)
                pool_added_names = {p['name'] for p in added_pool}

    relay_dropped = 0
    relay_added = False
    if config.subscriber_relay and user_credentials is not None:
        relay_cred = (user_credentials.get(SUBSCRIBER_RELAY_CRED_KEY) or {}).get('uuid')
        if relay_cred:
            picked.append(relay_node_for(user_name, str(relay_cred), config=config))
            picked.append(relay_mesh_node_for(user_name, str(relay_cred), config=config))
            relay_added = True
        pre_relay_names = {p['name'] for p in picked}
        relay_dropped = apply_subscriber_relay(picked, relay=relay_added)
        if not [p['name'] for p in picked]:
            raise ValueError('render produced zero nodes; refusing to publish an empty subscription')
        if relay_dropped:
            dropped_by_relay = pre_relay_names - {p['name'] for p in picked}
            final_groups = prune_subscriber_groups(
                final_groups or [], dropped_by_relay, final_rules or [])
            if pool_group is not None and (pool_added_names & dropped_by_relay):
                remaining_pool = [
                    n for n in pool_group.get('proxies', []) if n not in dropped_by_relay
                ]
                if remaining_pool:
                    pool_group['proxies'] = remaining_pool
                else:
                    pool_group = None

    kept_names_after_relay = {p['name'] for p in picked}
    surviving_pool_proxies = [
        p for p in added_pool if p['name'] in kept_names_after_relay
    ]
    pool_regional_groups = (
        _pool_feed.build_regional_groups(surviving_pool_proxies, pool_cfg)
        if pool_group is not None and surviving_pool_proxies
        else []
    )
    if pool_feed_active and pool_group is None and final_groups is not None:
        pg_name = pool_cfg.group_name
        if pg_name not in rule_targets:
            empty_pg = any(
                isinstance(g, dict)
                and g.get('name') == pg_name
                and not g.get('use')
                and [str(m) for m in (g.get('proxies') or [])] == ['DIRECT']
                for g in final_groups
            )
            if empty_pg:
                final_groups = [
                    g for g in final_groups
                    if not (isinstance(g, dict) and g.get('name') == pg_name)
                ]
                final_groups = prune_subscriber_groups(
                    final_groups, {pg_name}, final_rules or [])

    ingress_group: Optional[Dict[str, Any]] = None
    if user_credentials is not None and ingress_entries:
        ingress_proxies = _ingress.build_proxies(ingress_entries, {'id': user_id})
        existing = {p.get('name') for p in picked if isinstance(p, dict)}
        ingress_proxies = {n: p for n, p in ingress_proxies.items() if n not in existing}
        picked.extend(ingress_proxies.values())
        ingress_group = _ingress.build_group(list(ingress_proxies.keys()))

    owner_feed_names: set = set()
    owner_feed_group: Optional[Dict[str, Any]] = None
    owner_feed_target: Optional[str] = None
    if include_owner_only and user_credentials is not None and owner_feed_proxies:
        eff_cfg = owner_feed_config or _owner_feed.load_config()
        relay_group = SUBSCRIBER_RELAY_MESH_GROUP if (relay_added and not eff_cfg.direct) else None
        existing_names = (
            {p.get('name') for p in picked if isinstance(p, dict)}
            | {g.get('name') for g in (final_groups or []) if isinstance(g, dict)}
        )
        added_proxies, owner_feed_group, owner_feed_target = _owner_feed.build_overlay(
            owner_feed_proxies,
            eff_cfg,
            relay_group=relay_group,
            existing_names=existing_names,
        )
        picked.extend(added_proxies)
        owner_feed_names = {p['name'] for p in added_proxies}

    if not include_owner_only:
        blocked_servers = {
            str(p.get('server') or '').strip()
            for p in (owner_feed_proxies or [])
            if isinstance(p, dict) and p.get('server')
        }
        for p in picked:
            pname = str(p.get('name') or '')
            if _rules._strip_prefix(pname).startswith('[owner]'):
                raise ValueError('owner-only node survived render for non-admin recipient')
            if tier_policy is not None and tier_policy.is_owner_only_node(pname):
                raise ValueError('owner-only node survived render for non-admin recipient')
            srv = str(p.get('server') or '').strip()
            if srv and srv in blocked_servers:
                raise ValueError('owner-feed server survived render for non-admin recipient')

    if not [p['name'] for p in picked]:
        raise ValueError('render produced zero nodes; refusing to publish an empty subscription')

    return (
        picked, final_groups, final_rules, relay_dropped, relay_added,
        ingress_group, owner_feed_names, owner_feed_group, owner_feed_target,
        pool_group, pool_regional_groups,
    )


def _assemble_groups_and_rules_stage(
    picked: List[Dict[str, Any]],
    final_groups: Optional[List[Any]],
    final_rules: Optional[List[Any]],
    *,
    scope: str,
    relay_added: bool,
    ingress_group: Optional[Dict[str, Any]],
    owner_feed_names: set,
    owner_feed_group: Optional[Dict[str, Any]],
    owner_feed_target: Optional[str],
    pool_group: Optional[Dict[str, Any]] = None,
    pool_regional_groups: Optional[List[Dict[str, Any]]] = None,
    has_user_creds: bool,
    include_owner_only: bool = False,
    user_plan: str = 'paid',
    tier_policy: Optional[TierPolicy] = None,
) -> Tuple[Optional[List[Any]], Optional[List[Any]]]:
    names = [p['name'] for p in picked]
    relay_hops = {SUBSCRIBER_RELAY_GROUP, SUBSCRIBER_RELAY_MESH_NAME}
    free_tier_active = (
        not include_owner_only
        and user_plan == 'free'
        and tier_policy is not None
        and tier_policy.is_active()
    )
    if scope != 'full':
        if free_tier_active and tier_policy is not None:
            filtered = [
                p for p in picked
                if not (
                    isinstance(p, dict)
                    and str(p.get('name') or '') not in relay_hops
                    and tier_policy.is_limited_node(str(p.get('name') or ''))
                )
            ]
            if not filtered:
                raise ValueError('free-tier render produced zero nodes; refusing to publish')
            picked[:] = filtered
            names = [p['name'] for p in picked]
        auto = dict(PUBLIC_GROUPS[1])
        auto['proxies'] = [
            n for n in names
            if n not in relay_hops and n not in owner_feed_names
        ]
        proxy_grp = dict(PUBLIC_GROUPS[0])
        proxy_grp['proxies'] = ['AUTO', 'DIRECT']
        final_groups = [proxy_grp, auto]
        final_rules = list(PUBLIC_RULES)

    def _wire_target(member_name: str) -> None:
        target = _match_target(final_rules or [])
        for g in final_groups or []:
            if (isinstance(g, dict) and isinstance(g.get('proxies'), list)
                    and g.get('name') == target and member_name not in g['proxies']):
                g['proxies'].append(member_name)

    def _wire_target_after_auto(member_names: List[str]) -> None:
        clean_names = [n for n in dict.fromkeys(member_names) if n]
        if not clean_names:
            return
        member_set = set(clean_names)
        target = _match_target(final_rules or [])
        for g in final_groups or []:
            if not (isinstance(g, dict) and isinstance(g.get('proxies'), list)
                    and g.get('name') == target):
                continue
            cleaned = [m for m in g['proxies'] if m not in member_set]
            insert_at = cleaned.index('AUTO') + 1 if 'AUTO' in cleaned else 0
            cleaned[insert_at:insert_at] = clean_names
            g['proxies'] = cleaned

    def _wire_group(grp: Dict[str, Any]) -> None:
        nonlocal final_groups
        gname = grp['name']
        if not any(isinstance(g, dict) and g.get('name') == gname for g in (final_groups or [])):
            final_groups = (final_groups or []) + [grp]
        _wire_target(gname)

    def _upsert_url_test_group(grp: Dict[str, Any]) -> None:
        nonlocal final_groups
        gname = grp['name']
        existing = next(
            (g for g in (final_groups or []) if isinstance(g, dict) and g.get('name') == gname),
            None,
        )
        if existing is not None:
            existing['type'] = grp.get('type', 'url-test')
            existing['url'] = grp.get('url', 'http://www.gstatic.com/generate_204')
            existing['interval'] = grp.get('interval', 300)
            existing['tolerance'] = grp.get('tolerance', 80)
            existing['lazy'] = bool(grp.get('lazy', True))
            existing['proxies'] = list(grp['proxies'])
        else:
            final_groups = (final_groups or []) + [grp]

    if relay_added:
        _wire_group(relay_pool_group_for())
    if pool_group is not None:
        _upsert_url_test_group(pool_group)
        regional = list(pool_regional_groups or [])
        for rg in regional:
            _upsert_url_test_group(rg)
        _wire_target_after_auto([pool_group['name']] + [rg['name'] for rg in regional])
    if ingress_group is not None:
        _wire_group(ingress_group)
    if owner_feed_group is not None:
        _wire_group(owner_feed_group)
    elif owner_feed_target:
        _wire_target(owner_feed_target)
    tier_hidden: set = set()
    if free_tier_active and scope == 'full' and tier_policy is not None:
        new_picked, final_groups, final_rules, tier_hidden = apply_free_tier_policy(
            picked, final_groups or [], final_rules or [], tier_policy,
            relay_hops=relay_hops,
        )
        if not [p['name'] for p in new_picked]:
            raise ValueError('free-tier render produced zero nodes; refusing to publish')
        picked[:] = new_picked
        names = [p['name'] for p in picked]
    ensure_all_nodes_in_match_target(
        final_groups or [], final_rules or [], names,
        tuple(relay_hops | set(owner_feed_names) | tier_hidden))
    if free_tier_active and tier_policy is not None:
        match_target = _match_target(final_rules or [])
        for g in final_groups or []:
            if not isinstance(g, dict) or g.get('name') not in (match_target, 'AUTO'):
                continue
            for m in (g.get('proxies') or []):
                ms = str(m)
                if ms in tier_hidden or tier_policy.is_limited_node(ms):
                    raise ValueError(
                        f'free-tier leak gate: limited member {ms!r} appeared in group {g.get("name")!r}'
                    )
    if has_user_creds:
        final_rules = with_server_direct_rules(final_rules or [], picked)
    for g in final_groups or []:
        if (isinstance(g, dict) and g.get('name') == 'AUTO'
                and g.get('type') == 'url-test' and g.get('lazy') is None):
            g['lazy'] = True
    return final_groups, final_rules


def _serialize_and_gate_stage(
    picked: List[Dict[str, Any]],
    final_groups: Optional[List[Any]],
    final_rules: Optional[List[Any]],
    *,
    other_secrets: Optional[List[str]],
) -> str:
    import yaml

    public = build_clash_document(picked, final_groups, final_rules)
    body = yaml.safe_dump(public, allow_unicode=True, sort_keys=False, default_flow_style=False)
    if other_secrets:
        leaked = [s for s in other_secrets if len(s) >= 8 and s in body]
        if leaked:
            raise ValueError(
                'per-user leak gate: output contains other users\' credentials')
    return body


def _render(source_path: Path, share_nodes_path: Path, exclude_path: Path,
            out_path: Path, meta_path: Optional[Path], *,
            user_credentials: Optional[Dict[str, Any]] = None,
            cred_map: Optional[List[Dict[str, Any]]] = None,
            other_secrets: Optional[List[str]] = None,
            pool_dead_path: Optional[Path] = None,
            tier_policy_path: Optional[Path] = None,
            user_name: str = '',
            user_id: str = '',
            include_owner_only: bool = False,
            user_plan: str = 'paid',
            scope: str = 'whitelist',
            ingress_entries: Optional[List[Dict[str, Any]]] = None,
            owner_feed_proxies: Optional[List[Dict[str, Any]]] = None,
            owner_feed_config: Optional[_owner_feed.OwnerFeedConfig] = None,
            pool_feed_proxies: Optional[List[Dict[str, Any]]] = None,
            pool_feed_config: Optional[_pool_feed.PoolFeedConfig] = None,
            config: Optional[RenderConfig] = None,
            ) -> Dict[str, Any]:
    cfg = config or current_config(scope=scope)
    exclude = load_json_list(exclude_path)
    pool_dead = load_json_list(pool_dead_path) if pool_dead_path else []
    eff_tp = tier_policy_path if tier_policy_path is not None else (share_nodes_path.parent / 'tier-policy.json')
    if cfg.scope == 'full' and user_credentials is None:
        return _render_full_mirror(source_path, out_path, meta_path,
                                   exclude=exclude, pool_dead=pool_dead,
                                   include_owner_only=include_owner_only,
                                   tier_policy_path=eff_tp,
                                   config=cfg)

    tier_policy = load_tier_policy(eff_tp)
    source_bytes = source_path.read_bytes()
    doc = _sh.yaml_load(source_bytes)
    if not isinstance(doc, dict):
        raise ValueError(f'{source_path}: not a mapping')
    proxies = doc.get('proxies') or []
    whitelist = load_json_list(share_nodes_path)

    picked, public_groups, public_rules = _select_and_prune_stage(
        doc, proxies, whitelist, exclude, pool_dead,
        scope=cfg.scope, include_owner_only=include_owner_only,
        prefixes=_effective_owner_prefixes(cfg.owner_only_prefixes),
        tier_policy=tier_policy,
    )
    (
        picked, final_groups, final_rules, relay_dropped, relay_added,
        ingress_group, owner_feed_names, owner_feed_group, owner_feed_target,
        pool_group, pool_regional_groups,
    ) = _apply_user_overlays_stage(
        picked, public_groups, public_rules,
        user_credentials=user_credentials,
        cred_map=cred_map or [],
        user_name=user_name,
        user_id=user_id,
        include_owner_only=include_owner_only,
        user_plan=user_plan,
        tier_policy=tier_policy,
        ingress_entries=ingress_entries,
        owner_feed_proxies=owner_feed_proxies,
        owner_feed_config=owner_feed_config,
        pool_feed_proxies=pool_feed_proxies,
        pool_feed_config=pool_feed_config,
        exclude=exclude,
        config=cfg,
    )
    final_groups, final_rules = _assemble_groups_and_rules_stage(
        picked, final_groups, final_rules,
        scope=cfg.scope,
        relay_added=relay_added,
        ingress_group=ingress_group,
        owner_feed_names=owner_feed_names,
        owner_feed_group=owner_feed_group,
        owner_feed_target=owner_feed_target,
        pool_group=pool_group,
        pool_regional_groups=pool_regional_groups,
        has_user_creds=(user_credentials is not None),
        include_owner_only=include_owner_only,
        user_plan=user_plan,
        tier_policy=tier_policy,
    )
    body = _serialize_and_gate_stage(picked, final_groups, final_rules, other_secrets=other_secrets)
    body_bytes = body.encode('utf-8')
    sha = hashlib.sha256(body_bytes).hexdigest()

    meta = {
        'render_rev': cfg.render_rev,
        'scope': cfg.scope,
        'sha256': sha,
        'node_count': len(picked),
        'source_sha256': hashlib.sha256(source_bytes).hexdigest(),
        'source_node_count': len(proxies),
        'whitelist_count': len(whitelist),
        'relay_dropped': relay_dropped if (cfg.subscriber_relay and user_credentials is not None) else 0,
        'relay_added': relay_added,
        'generated_at': __json_ts__(),
    }
    _publish_output(out_path, meta_path, body_bytes, meta)
    return meta


def check_leaks(out_text: str, whitelist: List[str], proxies: List[Dict[str, Any]],
                scope: str = 'whitelist',
                tier_policy: Optional[TierPolicy] = None) -> List[str]:
    """Fail if non-shareable material appears in the public output."""
    bad: List[str] = []
    if scope == 'full':
        for name in (p.get('name') or '' for p in proxies):
            if any(name.startswith(pre) for pre in LOOP_GUARD_PREFIXES) and name in out_text:
                bad.append(f'loop-guard:{name}')
            if tier_policy is not None and name and tier_policy.is_owner_only_node(str(name)) and name in out_text:
                bad.append(f'owner-only-node:{name}')
        if tier_policy is not None:
            for gname in tier_policy.owner_only_groups:
                if gname and gname in out_text:
                    bad.append(f'owner-only-group:{gname}')
        return sorted(set(bad))
    wl = set(whitelist)
    secret_keys = ('uuid', 'password', 'public-key', 'private-key')
    for p in proxies:
        name = str(p.get('name') or '')
        if not name or name in wl:
            continue
        if name in out_text:
            bad.append(f'name:{name}')
        for k in secret_keys:
            v = p.get(k)
            if isinstance(v, str) and len(v) >= 8 and v in out_text:
                bad.append(f'secret:{k}:{name}')
        srv = str(p.get('server') or '')
        if srv.startswith('10.144.144.') and srv in out_text:
            bad.append(f'mesh-server:{name}')
    for pat in ('🏠home-win', '🏠家宽'):
        if pat in out_text:
            bad.append(f'home-broadband:{pat}')
    return sorted(set(bad))


def __json_ts__() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def main() -> int:
    import argparse

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--check-leaks', action='store_true',
                    help='fail if the output contains self-built/home nodes or their secrets')
    args = ap.parse_args()

    paths = default_paths()
    meta = render(paths['source'], paths['share_nodes'], paths['exclude'], paths['out'], paths['meta'],
                  pool_dead_path=paths['pool_dead'], tier_policy_path=paths['tier_policy'])
    print(json.dumps(meta, ensure_ascii=False))

    if args.check_leaks:
        src_doc = _sh.yaml_load(paths['source'].read_bytes())
        wl = load_json_list(paths['share_nodes'])
        out_text = paths['out'].read_text(encoding='utf-8')
        policy = load_tier_policy(paths['tier_policy'])
        bad = check_leaks(out_text, wl, src_doc.get('proxies') or [],
                          scope=share_scope(), tier_policy=policy)
        if bad:
            print('LEAK DETECTED:\n  ' + '\n  '.join(bad), file=sys.stderr)
            return 2
        print('leak check: clean')
    return 0


if __name__ == '__main__':
    sys.exit(main())
