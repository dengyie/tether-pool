#!/usr/bin/env python3
"""CLI tool: generate sing-box inbound segments and user records for a backbone entry.

Security boundary:
- Private keys (--reality-private-key) must be passed via env SHARE_REALITY_PRIVATE_KEY
  or --stdin securely. They are NEVER stored on disk or written to stdout logs.
- Public key and public parameters are safe to publish.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List

# Ensure src/ is importable (scripts/backbone/entry_config.py -> project root/src)
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'src'))
from users import load as load_users, _node_uuid


def parse_listen_addr(addr: str) -> tuple[str, int]:
    """Parse host:port or port-only string (e.g. 0.0.0.0:443, [::]:443, :443, 443)."""
    addr = addr.strip()
    if ':' in addr:
        host, port_str = addr.rsplit(':', 1)
        host = host.strip().strip('[]') or '0.0.0.0'
        port = int(port_str)
    else:
        host = '0.0.0.0'
        port = int(addr)
    if not 1 <= port <= 65535:
        raise ValueError(f'port out of range: {port}')
    return host, port


def generate(users_records: List[Dict[str, Any]], args: argparse.Namespace) -> Dict[str, Any]:
    """Generate sing-box configuration fragment dictionary."""
    listen_host, listen_port = parse_listen_addr(args.listen_addr)
    if args.listen_addr == '0.0.0.0:443' and getattr(args, 'port', 443) != 443:
        listen_port = int(args.port)
        if not 1 <= listen_port <= 65535:
            raise ValueError(f'port out of range: {listen_port}')
    entry_id = args.entry_id
    protocol = args.protocol

    # Filter active users
    active_users = [r for r in users_records if r.get('status') == 'active']
    
    # Optional --only-users filter
    if args.only_users:
        allowed = {u.strip().lower() for u in args.only_users.split(',') if u.strip()}
        active_users = [r for r in active_users if str(r.get('username', '')).lower() in allowed]

    # Build sing-box users list
    sb_users: List[Dict[str, Any]] = []
    for u in active_users:
        uid_str = str(u['id'])
        uname = str(u.get('username', ''))
        node_uuid = _node_uuid(uid_str, entry_id)
        
        if protocol == 'vless_reality':
            sb_users.append({
                "name": uname,
                "uuid": node_uuid,
            })
        elif protocol == 'hysteria2':
            sb_users.append({
                "name": uname,
                "password": node_uuid,
            })

    # Build inbound object
    inbound: Dict[str, Any] = {
        "type": protocol if protocol != 'vless_reality' else 'vless',
        "tag": f"ingress-{entry_id}",
        "listen": listen_host,
        "listen_port": listen_port,
        "users": sb_users,
    }

    if protocol == 'vless_reality':
        private_key = args.reality_private_key or os.environ.get('SHARE_REALITY_PRIVATE_KEY', '')
        if not private_key:
            raise ValueError("vless_reality requires a private key (via --reality-private-key or SHARE_REALITY_PRIVATE_KEY env)")
        
        short_id = args.reality_short_id or ''
        
        inbound["tls"] = {
            "enabled": True,
            "server_name": args.sni,
            "reality": {
                "enabled": True,
                "handshake": {
                    "server": args.sni,
                    "server_port": 443
                },
                "private_key": private_key,
                "short_id": [short_id] if short_id else []
            }
        }
    elif protocol == 'hysteria2':
        inbound["tls"] = {
            "enabled": True,
            "server_name": args.sni,
        }

    # Complete configuration structure
    config: Dict[str, Any] = {
        "inbounds": [inbound],
        "experimental": {
            "v2ray_api": {
                "listen": "127.0.0.1:10085",
                "stats": {
                    "enabled": True,
                    "inbounds": [f"ingress-{entry_id}"],
                    "users": [u["name"] for u in sb_users],
                },
            }
        }
    }

    return config


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--users-file', required=True, help='Path to users.json')
    ap.add_argument('--entry-id', required=True, help='Backbone entry ID (e.g. us-west-01)')
    ap.add_argument('--protocol', required=True, choices=['vless_reality', 'hysteria2'], help='Inbound protocol')
    ap.add_argument('--server', required=True, help='Server host address')
    ap.add_argument('--port', type=int, default=443, help='Inbound listen port')
    ap.add_argument('--sni', required=True, help='SNI / handshake server name')
    ap.add_argument('--reality-public-key', help='Reality public key (optional verification)')
    ap.add_argument('--reality-private-key', '--stdin', dest='read_private_key_stdin',
                    action='store_true',
                    help='Read the reality private key from stdin (never argv; '
                         'SHARE_REALITY_PRIVATE_KEY env also accepted)')
    ap.add_argument('--reality-short-id', help='Reality short ID hex')
    ap.add_argument('--only-users', help='Comma-separated allowed usernames (scoped inbound)')
    ap.add_argument('--all-users', action='store_true',
                    help='Explicitly include every active user. An inbound carrying the '
                         'whole user table is a conscious scale decision (sing-box keeps '
                         'them all in memory and re-reads the list on reload), so it must '
                         'be opted into rather than being the default.')
    ap.add_argument('--listen-addr', default='0.0.0.0:443', help='Inbound listen address (host:port or port)')

    args = ap.parse_args()

    # A pilot entry usually serves a handful of users; silently generating an
    # inbound with the entire user table is the failure mode we want loud.
    if not args.only_users and not args.all_users:
        print('Error: pass --only-users <names> for a scoped inbound, or '
              '--all-users to accept the whole active user table', file=sys.stderr)
        return 2

    # Secure private-key intake: stdin flag or env, never argv parity. Never written
    # to disk; only injected into the generated JSON's reality block.
    args.reality_private_key = None
    if args.read_private_key_stdin:
        args.reality_private_key = sys.stdin.read().strip()

    # Load users records
    users_path = Path(args.users_file)
    if not users_path.exists():
        print(f"Error: users file not found: {users_path}", file=sys.stderr)
        return 1

    try:
        users_records = load_users(users_path)
    except Exception as e:
        print(f"Error loading users file: {e}", file=sys.stderr)
        return 1

    # Generate config
    try:
        cfg_dict = generate(users_records, args)
    except Exception as e:
        print(f"Error generating config: {e}", file=sys.stderr)
        return 1

    # Print JSON output to stdout
    print(json.dumps(cfg_dict, ensure_ascii=False, indent=2))

    # Print summary to stderr
    inbound_meta = cfg_dict['inbounds'][0]
    user_count = len(inbound_meta.get('users', []))
    proto = inbound_meta.get('type')
    priv_key_len = len(args.reality_private_key or os.environ.get('SHARE_REALITY_PRIVATE_KEY', ''))
    
    print(f"[entry_config] generated {proto} inbound for entry '{args.entry_id}': "
          f"{user_count} active users included, private_key_len={priv_key_len}", file=sys.stderr)

    return 0


if __name__ == '__main__':
    sys.exit(main())
