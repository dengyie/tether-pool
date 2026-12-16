"""Isolated SSR entry template for the IP-Pool Autonomous Maintenance Console."""

from __future__ import annotations

from typing import Any, Dict

from ui.shell import VISIBLE_BRAND, _shell


def ippool_page(csrf: str, overview: Dict[str, Any], *, actor: str = "") -> str:
    """Render the dedicated isolated IP-Pool console HTML shell."""
    csrf_str = str(csrf or "")
    payload = {
        "page": "ippool",
        "role": "admin",
        "actor": str(actor or ""),
        "logoutCsrf": csrf_str,
        "csrf": csrf_str,
        "overview": overview or {},
    }
    return _shell(f"{VISIBLE_BRAND} · IP-Pool 运维台", payload)


def ippool_public_page(
    showcase: Dict[str, Any],
    *,
    role: str = "anon",
    logout_csrf: str = "",
) -> str:
    """Render the sanitized public/member IP-Pool showcase dashboard without admin state."""
    norm_role = role if role in ("user", "admin") else "anon"
    payload = {
        "page": "ippool-public",
        "role": norm_role,
        "logoutCsrf": str(logout_csrf or "") if norm_role in ("user", "admin") else "",
        "showcase": showcase or {},
    }
    return _shell(f"{VISIBLE_BRAND} · 实时节点数据看板", payload)
