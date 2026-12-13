"""Diagnostic vocabulary mappings between pool and share health states.

Pool and share keep different probe paths and independent state machines.  These
helpers provide a common language for logs and runbooks; callers must not use
them to drive either service's transitions.
"""

from __future__ import annotations

from typing import Mapping, Optional

SHARE_HEALTH_TO_POOL: Mapping[str, str] = {
    "alive": "healthy",
    "suspect": "degraded",
    "dead": "dead",
    "unmanaged": "disabled",
}

# Pool has two states without a direct share equivalent.  HALF_OPEN is a live
# recovery trial and therefore appears as share's transient SUSPECT state;
# UNPROBED has no liveness evidence and is represented as UNMANAGED in a
# diagnostic view.  Neither mapping changes the source state machine.
POOL_HEALTH_TO_SHARE: Mapping[str, str] = {
    "healthy": "alive",
    "degraded": "suspect",
    "half_open": "suspect",
    "dead": "dead",
    "disabled": "unmanaged",
    "unprobed": "unmanaged",
}


def _map_health(
    value: str,
    mapping: Mapping[str, str],
    direction: str,
    *,
    default: Optional[str] = None,
) -> str:
    """Map one state, rejecting unknown values unless an explicit default is given."""
    if not isinstance(value, str):
        if default is not None:
            return default
        raise ValueError(f"{direction} health state must be a string: {value!r}")
    key = value.strip().lower()
    if key in mapping:
        return mapping[key]
    if default is not None:
        return default
    raise ValueError(f"unknown {direction} health state: {value!r}")


def map_share_health(value: str, *, default: Optional[str] = None) -> str:
    """Map a share ``alive/suspect/dead/unmanaged`` state to pool vocabulary."""
    return _map_health(value, SHARE_HEALTH_TO_POOL, "share", default=default)


def map_pool_health(value: str, *, default: Optional[str] = None) -> str:
    """Map a pool state to share's diagnostic vocabulary."""
    return _map_health(value, POOL_HEALTH_TO_SHARE, "pool", default=default)


__all__ = [
    "POOL_HEALTH_TO_SHARE",
    "SHARE_HEALTH_TO_POOL",
    "map_pool_health",
    "map_share_health",
]
