#!/usr/bin/env python3
"""Subscription format converters facade for mango-share (implementation in converters/)."""

from __future__ import annotations

from converters import (  # noqa: F401
    DEFAULT_TEST_URL,
    PRIVATE_CIDRS,
    Skipped,
    Unsupported,
    _parse_rule,
    _tls_from_proxy,
    _uri_for,
    to_qx,
    to_singbox,
    to_singbox_json,
    to_surge,
    to_uri_list,
)
