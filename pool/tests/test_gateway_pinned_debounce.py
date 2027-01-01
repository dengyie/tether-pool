"""Tests for per-node debounce on gateway pinned connect-failed feedback."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

from core.models import EgressType, HealthStatus, ProxyNode
from gateway.errors import ERR_NO_HEALTHY_TARGET, UpstreamFailoverError
from gateway.server import ForwardProxyGateway


def _make_gateway(debounce_s: float):
    gw = ForwardProxyGateway.__new__(ForwardProxyGateway)
    gw._pinned_fail_feedback_ts = {}
    gw._pinned_fail_debounce = debounce_s
    gw.relay_total = {}
    gw.relay_nodes = {}
    gw.attempt_timeout = 1.0
    recorded = []

    gw.storage = SimpleNamespace(
        update_probe_result=lambda res: recorded.append(res),
        get_node=lambda name: _node(name),
    )
    gw.isolator = SimpleNamespace(
        note_success=lambda name: None,
        note_failure=lambda name: None,
    )
    gw._record_attempts = lambda n: None

    async def _refusal(reason):
        return None

    async def _fail_connect(**kwargs):
        raise ConnectionRefusedError(111, "Connection refused")

    gw._record_pinned_refusal = _refusal
    gw.connect_upstream_adaptive = _fail_connect
    return gw, recorded


def _node(name: str) -> ProxyNode:
    return ProxyNode(
        name=name,
        host="127.0.0.1",
        port=25982,
        protocol="socks5h",
        region="us-west",
        egress_type=EgressType.CLASH_PROXY.value,
        status=HealthStatus.HEALTHY.value,
    )


def test_should_record_pinned_failure_debounce():
    gw, _ = _make_gateway(0.08)
    assert gw._should_record_pinned_failure("n1") is True
    assert gw._should_record_pinned_failure("n1") is False
    assert gw._should_record_pinned_failure("n2") is True
    time.sleep(0.09)
    assert gw._should_record_pinned_failure("n1") is True


def test_should_record_pinned_failure_disabled_when_zero():
    gw, _ = _make_gateway(0.0)
    assert all(gw._should_record_pinned_failure("n1") for _ in range(5))


def test_open_pinned_upstream_debounces_concurrent_connect_failures():
    gw, recorded = _make_gateway(5.0)
    node = _node("clash-25982-sub-035")

    async def _run():
        for _ in range(5):
            try:
                await gw._open_pinned_upstream(node.name, "example.com", 443, "cpa")
            except UpstreamFailoverError as exc:
                assert exc.code == ERR_NO_HEALTHY_TARGET
            else:
                raise AssertionError("expected UpstreamFailoverError")

    asyncio.run(_run())
    assert len(recorded) == 1
    assert recorded[0].node_name == "clash-25982-sub-035"
    assert recorded[0].success is False
