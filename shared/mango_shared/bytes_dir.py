"""Backbone traffic direction vocabulary."""

from __future__ import annotations


def usage_payload(up: int, down: int) -> dict[str, int]:
    """Translate share's client directions to pool's ingress fields."""
    if isinstance(up, bool) or isinstance(down, bool):
        raise TypeError("byte counts must be integers")
    if not isinstance(up, int) or not isinstance(down, int):
        raise TypeError("byte counts must be integers")
    if up < 0 or down < 0:
        raise ValueError("byte counts must be non-negative")
    return {"bytes_out": up, "bytes_in": down}
