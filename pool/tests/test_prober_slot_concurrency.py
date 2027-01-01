"""Tests for per-subscription-slot probe concurrency throttling in Prober.probe_all."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from core.models import EgressType, HealthStatus, ProbeResult, ProxyNode
from core.prober import Prober, _parse_sub_slot_probe_concurrency, _sub_slot_tag


def _make_node(name: str, tags: list[str], port: int) -> ProxyNode:
    return ProxyNode(
        name=name,
        host="127.0.0.1",
        port=port,
        protocol="socks5h",
        region="us-west",
        egress_type=EgressType.CLASH_PROXY.value,
        tags=tags,
        status=HealthStatus.HEALTHY.value,
    )


def test_sub_slot_tag_extracts_exact_slot_tag():
    assert _sub_slot_tag(_make_node("n1", ["clash", "sub", "s16", "http"], 26001)) == "s16"
    assert _sub_slot_tag(_make_node("n2", ["clash", "S9"], 26002)) == "s9"
    assert _sub_slot_tag(_make_node("n3", ["clash", "skyward", "s16x"], 26003)) is None
    assert _sub_slot_tag(_make_node("n4", [], 26004)) is None


@pytest.mark.parametrize("raw,expected", [
    (None, 8),
    ("", 8),
    ("   ", 8),
    ("abc", 8),
    ("0", 8),
    ("-3", 8),
    ("1", 1),
    ("5", 5),
    ("12", 12),
])
def test_parse_sub_slot_probe_concurrency(monkeypatch, raw, expected):
    if raw is None:
        monkeypatch.delenv("IP_POOL_SUB_SLOT_PROBE_CONCURRENCY", raising=False)
    else:
        monkeypatch.setenv("IP_POOL_SUB_SLOT_PROBE_CONCURRENCY", raw)
    assert _parse_sub_slot_probe_concurrency(8) == expected


def test_probe_all_caps_concurrency_per_sub_slot(monkeypatch):
    monkeypatch.setenv("IP_POOL_SUB_SLOT_PROBE_CONCURRENCY", "2")
    nodes = [_make_node(f"s16-{i}", ["clash", "sub", "s16", "http"], 26100 + i) for i in range(6)]
    prober = Prober(storage=SimpleNamespace(list_nodes=lambda: nodes))

    in_flight = 0
    max_in_flight = 0

    async def fake_probe_node(node, retries=1, force=False):
        nonlocal in_flight, max_in_flight
        in_flight += 1
        max_in_flight = max(max_in_flight, in_flight)
        try:
            await asyncio.sleep(0.05)
            return ProbeResult(node_name=node.name, success=True, latency_ms=10.0, exit_ip="1.2.3.4")
        finally:
            in_flight -= 1

    monkeypatch.setattr(prober, "probe_node", fake_probe_node)
    results = asyncio.run(prober.probe_all(concurrency=50, nodes=nodes))
    assert len(results) == 6
    assert all(r.success for r in results)
    assert max_in_flight == 2


def test_probe_all_allows_distinct_sub_slots_concurrently(monkeypatch):
    monkeypatch.setenv("IP_POOL_SUB_SLOT_PROBE_CONCURRENCY", "2")
    nodes = [
        _make_node(f"s15-{i}", ["clash", "sub", "s15", "anytls"], 26200 + i) for i in range(4)
    ] + [
        _make_node(f"s16-{i}", ["clash", "sub", "s16", "http"], 26300 + i) for i in range(4)
    ]
    prober = Prober(storage=SimpleNamespace(list_nodes=lambda: nodes))

    per_slot = {"s15": 0, "s16": 0}
    max_per_slot = {"s15": 0, "s16": 0}
    total_in_flight = 0
    max_total = 0

    async def fake_probe_node(node, retries=1, force=False):
        nonlocal total_in_flight, max_total
        slot = _sub_slot_tag(node)
        assert slot in per_slot
        per_slot[slot] += 1
        max_per_slot[slot] = max(max_per_slot[slot], per_slot[slot])
        total_in_flight += 1
        max_total = max(max_total, total_in_flight)
        try:
            await asyncio.sleep(0.05)
            return ProbeResult(node_name=node.name, success=True, latency_ms=10.0, exit_ip="1.2.3.4")
        finally:
            per_slot[slot] -= 1
            total_in_flight -= 1

    monkeypatch.setattr(prober, "probe_node", fake_probe_node)
    results = asyncio.run(prober.probe_all(concurrency=50, nodes=nodes))
    assert len(results) == 8
    assert max_per_slot == {"s15": 2, "s16": 2}
    assert max_total == 4
