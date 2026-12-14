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
