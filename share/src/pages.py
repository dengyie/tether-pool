#!/usr/bin/env python3
"""SSR page templates facade for mango-share (visible brand: mango-connect).

Templates and components live under ui/; this module preserves the flat
import surface used by server.py and tests.
"""

from __future__ import annotations

from ui.icons import _ICONS, icon as _icon  # noqa: F401
from ui.pages_admin import admin_page, audit_page  # noqa: F401
from ui.pages_ippool import ippool_page, ippool_public_page  # noqa: F401
from ui.pages_member import dashboard_page, nodes_page, reveal_page, usage_page  # noqa: F401
from ui.pages_public import clients_page, docs_page, landing_page, login_page  # noqa: F401
from ui.shell import VISIBLE_BRAND, _client_links, public_host  # noqa: F401
from ui.styles import _CSS  # noqa: F401
