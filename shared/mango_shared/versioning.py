"""Small helpers for versioned HTTP contract headers."""

from __future__ import annotations

import re
from typing import Optional

_VERSION_RE = re.compile(r"^(?P<name>[a-z0-9][a-z0-9-]*)\.v(?P<major>[1-9][0-9]*)$")


def parse_contract_version(value: Optional[str]) -> tuple[str, int] | None:
    """Return ``(contract_name, major)`` for a strict ``name.vN`` header."""
    if not isinstance(value, str):
        return None
    match = _VERSION_RE.fullmatch(value.strip().lower())
    if not match:
        return None
    return match.group("name"), int(match.group("major"))
