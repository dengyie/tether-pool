"""tests/test_soak_iteration_fixes.py - Regression coverage for 2026-12-13 soak iteration."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import socket
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from api.lifecycle import sick_probe_sweep
from core.models import HealthStatus, ProbeResult, ProxyNode
from core.storage import Storage
from core.storage_base import canonical_region
import gateway.server as gw_server

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


def _load_script(name: str, rel_path: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


secrets_env = _load_script("secrets_env_iter2", "scripts/secrets_env.py")
hourly_check = _load_script("hourly_conn_check_iter2", "scripts/hourly_conn_check.py")


# ---------------------------------------------------------------------------
# 1. LF enforcement & zero CRLF across executable scripts/units
# ---------------------------------------------------------------------------


def test_gitattributes_enforces_lf_and_zero_crlf_in_runtime_scripts():
    ga = (ROOT.parent / ".gitattributes").read_text(encoding="utf-8")
    assert "*.sh text eol=lf" in ga
    assert "*.py text eol=lf" in ga
    assert "*.service text eol=lf" in ga
    assert "*.conf text eol=lf" in ga

    targets = (
        list((ROOT / "scripts").glob("*.sh"))
        + list((ROOT / "scripts").glob("*.py"))
        + list((ROOT / "scripts" / "backbone").glob("*.py"))
        + list((ROOT / "deploy" / "systemd").glob("*.service"))
        + list((ROOT / "deploy" / "supervisor").glob("*.conf"))
        + [ROOT / "start.sh"]
    )
    assert targets
    for path in targets:
        assert b"\r" not in path.read_bytes(), f"CR byte found in {path}"


# ---------------------------------------------------------------------------
# 2. CircuitBreaker DEAD -> HALF_OPEN -> DEAD preserves dead_since & bypasses allow_trip
# ---------------------------------------------------------------------------


def test_dead_half_open_preserves_dead_since_and_failed_canary_never_promotes_to_degraded(tmp_path):
    st = Storage(str(tmp_path / "cb.db"))
    anchor = (datetime.now() - timedelta(days=3)).isoformat()
    domain = "same-dead-host"

    # Seed 25 nodes so allow_trip mass/domain guards are active (>= 20)
    nodes = []
    for i in range(25):
        nodes.append(ProxyNode(
            name=f"n-{i:02d}",
            host=domain,
            port=10000 + i,
            region="us-west",
            egress_type="warp_ipv6",
            fault_domain=domain,
            status=HealthStatus.DEAD.value if i < 15 else HealthStatus.HEALTHY.value,
            dead_since=anchor if i < 15 else None,
            consecutive_failures=5 if i < 15 else 0,
        ))
    # One degraded node to prove fresh DEGRADED -> DEAD is still capped when domain > 50%
    nodes.append(ProxyNode(
        name="n-fresh-deg",
        host=domain,
        port=10099,
        region="us-west",
        egress_type="warp_ipv6",
        fault_domain=domain,
        status=HealthStatus.DEGRADED.value,
        consecutive_failures=1,
    ))
    st.upsert_nodes(nodes)

    # 2a. DEAD -> HALF_OPEN via combine_status_and_record_event and update_node_status preserves dead_since
    st.combine_status_and_record_event("n-00", HealthStatus.HALF_OPEN.value, HealthStatus.DEAD.value, "canary")
    ho0 = st.get_node("n-00")
    assert ho0 is not None and ho0.status == HealthStatus.HALF_OPEN.value
    assert ho0.dead_since == anchor

    st.update_node_status("n-01", HealthStatus.HALF_OPEN.value)
    ho1 = st.get_node("n-01")
    assert ho1 is not None and ho1.status == HealthStatus.HALF_OPEN.value
    assert ho1.dead_since == anchor

    # 2b. Failed HALF_OPEN canary must return to DEAD (NOT promoted to DEGRADED) and keep dead_since
    st.update_probe_result(ProbeResult(node_name="n-00", success=False, latency_ms=0.0, error="ConnectError"))
    after0 = st.get_node("n-00")
    assert after0 is not None
    assert after0.status == HealthStatus.DEAD.value
    assert after0.dead_since == anchor

    # 2c. Fresh DEGRADED -> DEAD still obeys domain 50% cap and stays DEGRADED with cooldown
    st.update_probe_result(ProbeResult(node_name="n-fresh-deg", success=False, latency_ms=0.0, error="ConnectError"))
    deg_after = st.get_node("n-fresh-deg")
    assert deg_after is not None and deg_after.status == HealthStatus.DEGRADED.value


@pytest.mark.asyncio
async def test_sick_probe_sweep_respects_next_probe_allowed_at(tmp_path):
    st = Storage(str(tmp_path / "sick.db"))
    future = (datetime.now() + timedelta(minutes=20)).isoformat()
    past = (datetime.now() - timedelta(minutes=1)).isoformat()
    st.upsert_nodes([
        ProxyNode(name="deg-cooled", host="1.1.1.1", port=1080, region="us-west", egress_type="clash_proxy", status=HealthStatus.DEGRADED.value, next_probe_allowed_at=future),
        ProxyNode(name="deg-due", host="1.1.1.2", port=1080, region="us-west", egress_type="clash_proxy", status=HealthStatus.DEGRADED.value, next_probe_allowed_at=past),
        ProxyNode(name="deg-fresh", host="1.1.1.3", port=1080, region="us-west", egress_type="clash_proxy", status=HealthStatus.DEGRADED.value, next_probe_allowed_at=None),
    ])

    probed_names = []

    class _FakeProber:
        async def probe_all(self, concurrency, nodes):
            probed_names.extend(n.name for n in nodes)
            return []

    lock = asyncio.Lock()
    state = SimpleNamespace(
        _probe_lock=lock,
        storage=st,
        prober=_FakeProber(),
        PROBE_SICK_CAP=50,
        PROBE_SICK_CONCURRENCY=10,
    )
    await sick_probe_sweep(state)
    assert set(probed_names) == {"deg-due", "deg-fresh"}


# ---------------------------------------------------------------------------
# 3. Extended REGION_ALIASES & Mesh dial concurrency gate + timeout
# ---------------------------------------------------------------------------


def test_extended_region_aliases_canonicalization():
    assert canonical_region("Norway") == "no"
    assert canonical_region("Canada") == "ca"
    assert canonical_region("United-States") == "us"
    assert canonical_region("us-west") == "us-west"
    assert canonical_region("us-east") == "us-east"


@pytest.mark.asyncio
async def test_gateway_mesh_dial_semaphore_caps_concurrent_handshakes(monkeypatch):
    assert gw_server.MESH_CHAIN_TIMEOUT >= 6.0

    gw = gw_server.ForwardProxyGateway.__new__(gw_server.ForwardProxyGateway)
    gw.attempt_timeout = 2.0
    gw._mesh_dial_concurrency = 2

    in_flight = 0
    max_in_flight = 0

    async def _fake_socks5(*args, **kwargs):
        nonlocal in_flight, max_in_flight
        in_flight += 1
        max_in_flight = max(max_in_flight, in_flight)
        await asyncio.sleep(0.03)
        in_flight -= 1
        return (object(), object())

    monkeypatch.setattr(gw_server, "socks5_connect_auth", _fake_socks5)
    node = ProxyNode(name="altare-sg-warp-01", host="10.144.144.94", port=10801, region="sg", egress_type="warp_ipv6")
    await asyncio.gather(*[gw.connect_upstream_adaptive(node, "example.com", 443) for _ in range(6)])
    assert max_in_flight == 2


# ---------------------------------------------------------------------------
# 4. secrets_env --scope backbone & hourly_conn_check hardening
# ---------------------------------------------------------------------------


def test_secrets_env_backbone_scope_allowlist():
    secrets = {
        "GATEWAY_PASSWORD": "gw-secret",
        "SUB42_URL": "https://sub.example/get?a=1&sid=2",
        "PIGEONW_SUB_URL": "https://p.example/sub",
        "IP_POOL_API_TOKEN": "api-t",
        "IP_POOL_ADMIN_TOKEN": "adm-t",
        "IP_POOL_SERVICE_TOKENS": "backbone=bb-t",
        "IP_POOL_API_BASE": "http://127.0.0.1:9100",
        "IP_POOL_BACKBONE_PROBE_CACHE_SECONDS": "600",
        "BACKBONE_EXTRA": "x",
    }
    bb = secrets_env.build_scoped_env(base_env={}, secrets=secrets, scope="backbone")
    assert "GATEWAY_PASSWORD" not in bb
    assert "SUB42_URL" not in bb
    assert "PIGEONW_SUB_URL" not in bb
    assert bb["IP_POOL_SERVICE_TOKENS"] == "backbone=bb-t"
    assert bb["IP_POOL_BACKBONE_PROBE_CACHE_SECONDS"] == "600"
    assert bb["BACKBONE_EXTRA"] == "x"


def test_hourly_conn_check_region_matches_buffered_probe_and_stdin_auth(monkeypatch):
    assert hourly_check.region_matches("us-east", "US")
    assert hourly_check.region_matches("us-central", "US")
    assert hourly_check.region_matches("norway", "NO")
    assert hourly_check.region_matches("singapore", "SG")
    assert hourly_check.region_matches("india", "IN")
    assert not hourly_check.region_matches("jp", "US")

    class _FakeSock:
        def __init__(self, chunks):
            self._buf = bytearray(chunks)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def settimeout(self, t):
            return None

        def sendall(self, data):
            return None

        def recv(self, n):
            out = bytes(self._buf[:n])
            del self._buf[:n]
            return out

    body = json.dumps({"query": "198.51.100.7", "countryCode": "NO"}).encode("utf-8")
    stream = (
        b"\x05\x00"
        + b"\x05\x00\x00\x03\x09localhost\x00\x50"
        + b"HTTP/1.0 200 OK\r\n\r\n"
        + body
    )
    monkeypatch.setattr(socket, "create_connection", lambda *a, **kw: _FakeSock(stream))
    ok, detail = hourly_check.socks5_probe("127.0.0.1", 1080, "norway", region_check=True)
    assert ok and detail == "198.51.100.7/NO"

    seen_calls = []
    monkeypatch.setenv("GATEWAY_PASSWORD", "super-secret-pw")
    monkeypatch.setattr(hourly_check, "GATEWAY_N", 1)

    def _fake_run(cmd, input=None, **kw):
        seen_calls.append((cmd, input))
        return subprocess.CompletedProcess(cmd, 0, stdout='{"query":"1.2.3.4"}', stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_run)
    assert hourly_check.gateway_probe() == 1
    assert len(seen_calls) == 1
    cmd_argv, stdin_cfg = seen_calls[0]
    assert "-K" in cmd_argv and "-" in cmd_argv
    assert all("super-secret-pw" not in arg and "Basic " not in arg for arg in cmd_argv)
    assert "Proxy-Authorization: Basic " in (stdin_cfg or "")
