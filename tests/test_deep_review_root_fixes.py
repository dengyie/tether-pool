"""tests/test_deep_review_root_fixes.py - Regression coverage for 2026-12-12 deep review root fixes."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import api.clash_export_cache as export_cache
import api.server as api_server
from api.lifecycle import apply_config_settings, load_initial_nodes, node_lifecycle_janitor_sweep
from core.allocator import AllocationEngine
from core.export_selector import SelectionConfig, _dedupe, select_nodes
from core.metrics import MetricsCollector
from core.models import HealthStatus, ProxyNode
from core.router import Router
from core.storage import Storage
from core.yaml_util import quote_numeric_like_strings, yaml_safe_dump, yaml_safe_load
from gateway.metrics_collector import GatewayMetricsCollector
from gateway.server import ForwardProxyGateway

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


def _load_script(name: str, rel_path: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


secrets_env = _load_script("secrets_env_mod", "scripts/secrets_env.py")
refresh_common = _load_script("refresh_common_mod", "scripts/refresh_common.py")
sub_refresh = _load_script("sub_refresh_mod", "scripts/sub_pool_refresh.py")
bridge_probe = _load_script("bridge_probe_mod", "scripts/bridge_probe.py")
pipeline_js = _load_script("pipeline_js_mod", "scripts/pipeline_js.py")
render_policy = _load_script("render_policy_mod", "scripts/backbone/render_ingress_policy.py")
latency_prober = _load_script("latency_prober_mod", "scripts/backbone/latency_prober.py")


# ---------------------------------------------------------------------------
# 1. Scoped secrets loader & gateway fail-closed auth
# ---------------------------------------------------------------------------


def test_secrets_env_preserves_unquoted_ampersand_and_scopes(tmp_path):
    env_file = tmp_path / "ip-pool-secrets.env"
    env_file.write_text(
        'GATEWAY_PASSWORD="pw-123"\n'
        "IP_POOL_ADMIN_TOKEN=adm-123\n"
        "IP_POOL_SERVICE_TOKENS=svcA=tA,backbone=tb\n"
        "SUB42_URL=https://sub.example.com/get?token=abc&sid=99&flag=1\n"
        "PIGEONW_SUB_URL='https://p.example/sub?x=1&y=2'\n",
        encoding="utf-8",
    )
    parsed = secrets_env.parse_env_file(env_file)
    assert parsed["SUB42_URL"] == "https://sub.example.com/get?token=abc&sid=99&flag=1"
    assert "sid" not in parsed

    core_env = secrets_env.build_scoped_env(
        base_env={"IP_POOL_EXPORT_RELAY_HOST": "10.0.0.2"}, secrets=parsed, scope="core"
    )
    assert core_env["GATEWAY_PASSWORD"] == "pw-123"
    assert core_env["IP_POOL_ADMIN_TOKEN"] == "adm-123"
    assert core_env["MALLOC_ARENA_MAX"] == "2"
    assert "SUB42_URL" not in core_env
    assert "PIGEONW_SUB_URL" not in core_env

    mesh_env = secrets_env.build_scoped_env(base_env={}, secrets=parsed, scope="mesh-chain")
    assert "GATEWAY_PASSWORD" not in mesh_env
    assert "IP_POOL_ADMIN_TOKEN" not in mesh_env
    assert "SUB42_URL" not in mesh_env
    assert mesh_env["MALLOC_ARENA_MAX"] == "2"

    ref_env = secrets_env.build_scoped_env(base_env={}, secrets=parsed, scope="refresh")
    assert ref_env["SUB42_URL"] == "https://sub.example.com/get?token=abc&sid=99&flag=1"
    assert ref_env["PIGEONW_SUB_URL"] == "https://p.example/sub?x=1&y=2"
    assert "GATEWAY_PASSWORD" not in ref_env


def test_secrets_env_gateway_password_check_only_enforced_when_exposed(monkeypatch):
    monkeypatch.delenv("IP_POOL_EMBED_GATEWAY", raising=False)
    monkeypatch.delenv("GATEWAY_HOST", raising=False)
    monkeypatch.delenv("GATEWAY_PASSWORD", raising=False)
    assert secrets_env.validate_embedded_gateway_password({"IP_POOL_EMBED_GATEWAY": "1", "GATEWAY_HOST": "0.0.0.0"}) is not None
    assert secrets_env.validate_embedded_gateway_password({"IP_POOL_EMBED_GATEWAY": "1", "GATEWAY_HOST": "127.0.0.1"}) is None
    # Loopback local-dev --check-only passes without password; explicit --check-gateway-password or exposed host fails
    assert secrets_env.main(["--scope", "core", "--secrets-file", "/nonexistent-xyz", "--check-only"]) == 0
    assert secrets_env.main(["--scope", "core", "--secrets-file", "/nonexistent-xyz", "--check-gateway-password", "--check-only"]) == 1
    monkeypatch.setenv("IP_POOL_EMBED_GATEWAY", "1")
    monkeypatch.setenv("GATEWAY_HOST", "0.0.0.0")
    assert secrets_env.main(["--scope", "core", "--secrets-file", "/nonexistent-xyz", "--check-only"]) == 1
    monkeypatch.setenv("GATEWAY_PASSWORD", "pw-ok")
    assert secrets_env.main(["--scope", "core", "--secrets-file", "/nonexistent-xyz", "--check-only"]) == 0
    assert secrets_env.main(["--scope", "core", "--secrets-file", "/nonexistent-xyz", "--check-gateway-password", "--check-only"]) == 0


@pytest.mark.asyncio
async def test_gateway_refuses_non_loopback_without_password(tmp_path, monkeypatch):
    monkeypatch.delenv("GATEWAY_PASSWORD", raising=False)
    monkeypatch.delenv("IP_POOL_ALLOW_UNAUTHENTICATED_GATEWAY", raising=False)
    storage = Storage(str(tmp_path / "gw.db"))
    router = Router(storage)
    gw = ForwardProxyGateway(router=router, storage=storage, host="0.0.0.0", port=0)
    gw.password = None
    with pytest.raises(RuntimeError, match="GATEWAY_PASSWORD"):
        await gw.start()


# ---------------------------------------------------------------------------
# 2. YAML quoting, refresh bridge-first transaction & bridge probe
# ---------------------------------------------------------------------------


def test_quote_numeric_like_strings_survives_yaml_roundtrip():
    data = {
        "proxies": [
            {
                "name": "NO",
                "password": "01234",
                "username": "yes",
                "short-id": "906152e4",
                "port": 443,
                "udp": False,
            }
        ]
    }
    dumped = yaml_safe_dump(quote_numeric_like_strings(data), allow_unicode=True, sort_keys=False)
    loaded = yaml_safe_load(dumped)
    p = loaded["proxies"][0]
    assert p["name"] == "NO" and isinstance(p["name"], str)
    assert p["password"] == "01234" and isinstance(p["password"], str)
    assert p["username"] == "yes" and isinstance(p["username"], str)
    assert p["short-id"] == "906152e4" and isinstance(p["short-id"], str)
    assert p["port"] == 443 and p["udp"] is False


def test_sub_refresh_error_guard_and_slot_state_hardening(tmp_path):
    with pytest.raises(sub_refresh.PermanentSubError):
        sub_refresh._raise_on_subscription_error("token is error")
    # Valid YAML subscription containing a proxy named after a token error must pass
    yaml_sub = "proxies:\n  - name: Invalid Token Test\n    type: socks5\n    server: 1.1.1.1\n    port: 1080\n" + (" " * 600)
    sub_refresh._raise_on_subscription_error(yaml_sub)

    bad_slots = tmp_path / "slots.json"
    bad_slots.write_text('{"version": 1, "next_seq": 5, "slots": ["corrupt"]}', encoding="utf-8")
    loaded = sub_refresh.load_slot_state(bad_slots)
    assert loaded == {"version": 1, "next_seq": 5, "slots": {}}


def test_deploy_bridge_then_core_skips_nodes_write_on_listener_failure(monkeypatch):
    events = []
    monkeypatch.setattr(refresh_common, "restart_bridge_only", lambda: events.append("bridge"))
    monkeypatch.setattr(refresh_common, "wait_for_listeners", lambda *a, **kw: 0)
    monkeypatch.setattr(refresh_common, "reload_core_config", lambda *a, **kw: events.append("reload") or True)
    monkeypatch.setattr(refresh_common, "_restart_core_only", lambda *a, **kw: events.append("core_restart"))

    with pytest.raises(refresh_common.ListenerVerificationError):
        refresh_common.deploy_bridge_then_core(
            [25001, 25002],
            2,
            lambda: events.append("commit_nodes"),
            timeout_s=0.1,
        )
    assert events == ["bridge"]


def test_bridge_probe_socket_atyp_empty_cc_and_segment_check(monkeypatch):
    class _FakeSock:
        def __init__(self, chunks):
            self._buf = bytearray(chunks)

        def settimeout(self, t):
            return None

        def sendall(self, data):
            return None

        def recv(self, n):
            out = bytes(self._buf[:n])
            del self._buf[:n]
            return out

    # SOCKS5 greeting + domain ATYP (3) reply ("localhost", len 9) + HTTP JSON with empty countryCode
    http_body = json.dumps({"query": "198.51.100.2", "countryCode": ""}).encode("utf-8")
    stream = (
        b"\x05\x00"
        + b"\x05\x00\x00\x03\x09localhost\x00\x50"
        + b"HTTP/1.0 200 OK\r\n\r\n"
        + http_body
    )
    assert bridge_probe._probe_socket(_FakeSock(stream)) == ("198.51.100.2", None)
    assert pipeline_js.group_kind({"bridge_core": {"type": "static-standalone-mihomo"}}) == "standalone"


# ---------------------------------------------------------------------------
# 3. Lifecycle validation, geo-fixed preservation, canonical_region, janitor
# ---------------------------------------------------------------------------


def test_apply_config_settings_rejects_booleans_nan_and_out_of_range(monkeypatch):
    for key in (
        "IP_POOL_PROBE_INTERVAL",
        "IP_POOL_PROBE_TIMEOUT",
        "IP_POOL_PROBE_CONCURRENCY",
        "IP_POOL_PROBE_HISTORY_KEEP_DAYS",
    ):
        monkeypatch.delenv(key, raising=False)
    state = SimpleNamespace(
        PROBE_INTERVAL_SECONDS=300,
        PROBE_CONCURRENCY=50,
        PROBE_HISTORY_KEEP_DAYS=7,
        DEFAULT_PROBE_TIMEOUT=12.0,
        prober=SimpleNamespace(timeout=12.0),
    )
    apply_config_settings(state, {"settings": {
        "probe_interval_seconds": True,
        "probe_timeout_seconds": float("nan"),
        "probe_concurrency": -5,
        "probe_history_keep_days": 9999,
    }})
    assert state.PROBE_INTERVAL_SECONDS == 300
    assert state.prober.timeout == 12.0
    assert state.PROBE_CONCURRENCY == 50
    assert state.PROBE_HISTORY_KEEP_DAYS == 7


def test_geo_fixed_tag_and_canonical_region_preserved_across_reload(tmp_path):
    cfg = tmp_path / "nodes.yaml"
    cfg.write_text(
        "nodes:\n"
        "  - name: jp-exit-1\n"
        "    host: 203.0.113.10\n"
        "    port: 1080\n"
        "    protocol: socks5h\n"
        "    region: tokyo\n"
        "    egress_type: clash_proxy\n",
        encoding="utf-8",
    )
    storage = Storage(str(tmp_path / "pool.db"))
    storage.upsert_nodes([
        ProxyNode(
            name="jp-exit-1",
            host="203.0.113.10",
            port=1080,
            protocol="socks5h",
            region="jp",
            provider_region="tokyo",
            egress_type="clash_proxy",
            tags=["geo-fixed"],
            status=HealthStatus.HEALTHY.value,
        )
    ])
    state = SimpleNamespace(
        CONFIG_FILE=cfg,
        storage=storage,
        prober=SimpleNamespace(),
        MIN_CONFIG_NODES_FOR_PRUNE=100,
    )
    load_initial_nodes(state)
    loaded = storage.get_node("jp-exit-1")
    assert loaded is not None
    assert loaded.region == "jp"
    assert "geo-fixed" in loaded.tags

    alloc = AllocationEngine(storage)
    cands = alloc._get_eligible_nodes(region="tokyo", region_strict=True)
    assert [n.name for n in cands] == ["jp-exit-1"]


def test_janitor_releases_stale_promises_before_eviction_and_rehomes_dead(tmp_path):
    storage = Storage(str(tmp_path / "jan.db"))
    storage.upsert_nodes([
        ProxyNode(
            name="node-dead-drifted",
            host="203.0.113.20",
            port=1080,
            region="jp",
            egress_type="native_ipv4",
            status=HealthStatus.DEAD.value,
        ),
        ProxyNode(
            name="node-healthy-sg",
            host="203.0.113.21",
            port=1081,
            region="sg",
            egress_type="native_ipv4",
            status=HealthStatus.HEALTHY.value,
        ),
    ])
    storage.batch_save_allocations(
        [("svc", "acct-1", "node-dead-drifted", "2026-12-01T00:00:00")],
        constraints_by_account={("svc", "acct-1"): {"region": "hk", "region_strict": False}},
    )
    router = Router(storage)
    state = SimpleNamespace(
        storage=storage,
        router=router,
        prober=SimpleNamespace(forget_node_lock=lambda n: None),
        CONFIG_FILE=tmp_path / "missing.yaml",
        JANITOR_EVICT_DAYS=7,
        JANITOR_RATIO_FREEZE=False,
        JANITOR_FREEZE_HOURS=24,
        JANITOR_RATIO_MIN_AGE_MIN=60,
        JANITOR_RATIO_WINDOW_DAYS=7,
        JANITOR_RATIO_MIN_PROBES=10,
        JANITOR_RATIO_MAX_OK=0.1,
        JANITOR_THAW_HOURS=6,
    )
    res = node_lifecycle_janitor_sweep(state)
    assert res["region_promises_released"] == 1
    alloc = storage.get_allocation("svc", "acct-1")
    assert alloc is not None and alloc["node_name"] == "node-healthy-sg"


# ---------------------------------------------------------------------------
# 4. Clash selector, export cache, metrics formatting, gateway buffer
# ---------------------------------------------------------------------------


def test_export_selector_incumbent_dedupe_and_intra_domain_upgrade():
    incumbent = ProxyNode(
        name="n-inc", host="10.0.0.1", port=1001, region="jp",
        egress_type="clash_proxy", status="healthy", latency_ewma=500.0,
        exit_ip="198.51.100.5", fault_domain="fd-a",
    )
    challenger_same_band = ProxyNode(
        name="n-chal", host="10.0.0.2", port=1002, region="jp",
        egress_type="clash_proxy", status="healthy", latency_ewma=350.0,
        exit_ip="198.51.100.5", fault_domain="fd-b",
    )
    cfg = SelectionConfig(limit=10, min_score=65)
    deduped = _dedupe([challenger_same_band, incumbent], cfg, frozenset({"n-inc"}))
    assert [n.name for n in deduped] == ["n-inc"]

    # Pass 3: full fault domain ("fd-full", cap=1) allows intra-domain upgrade
    fd_inc = ProxyNode(
        name="fd-inc", host="10.0.0.3", port=1003, region="sg",
        egress_type="clash_proxy", status="healthy", latency_ewma=1200.0,
        exit_ip="198.51.100.6", fault_domain="fd-full",
    )
    fd_better = ProxyNode(
        name="fd-better", host="10.0.0.4", port=1004, region="sg",
        egress_type="clash_proxy", status="healthy", latency_ewma=100.0,
        exit_ip="198.51.100.7", fault_domain="fd-full",
    )
    other_weak = ProxyNode(
        name="other-weak", host="10.0.0.5", port=1005, region="sg",
        egress_type="clash_proxy", status="healthy", latency_ewma=1500.0,
        exit_ip="198.51.100.8", fault_domain="fd-other",
    )
    sel = select_nodes(
        [fd_inc, fd_better, other_weak],
        SelectionConfig(limit=2, min_score=65, fault_domain_cap=1, max_new=5),
        prev_names=["fd-inc", "other-weak"],
    )
    assert [n.name for n in sel.nodes] == ["fd-better", "other-weak"]


def test_clash_export_cache_lru_region_and_empty_ttl(tmp_path):
    storage = Storage(str(tmp_path / "exp.db"))
    storage.upsert_nodes([
        ProxyNode(
            name="jp-1", host="10.0.0.1", port=1001, region="jp",
            egress_type="clash_proxy", status="healthy", latency_ewma=100.0,
            exit_ip="203.0.113.5",
        ),
        ProxyNode(
            name="sg-1", host="10.0.0.2", port=1002, region="sg",
            egress_type="clash_proxy", status="healthy", latency_ewma=100.0,
            exit_ip="203.0.113.6",
        ),
    ])
    state = SimpleNamespace(storage=storage, PROBE_INTERVAL_SECONDS=300)
    snap_default = export_cache.get_export(state, 30, 65, "  ")
    assert snap_default.newcomers == 0
    # Populate 20 custom region/limit keys; DEFAULT_KEY must stay pinned
    for i in range(20):
        export_cache.get_export(state, 10 + i, 65, "jp")
    cache = state._clash_export_cache
    assert export_cache.DEFAULT_KEY in cache
    assert len(cache) <= export_cache._MAX_CACHED_KEYS

    # Mid-generation removal recomputes hash
    storage.update_node("sg-1", {"status": HealthStatus.DEAD.value})
    snap_live = export_cache.get_export(state, 30, 65, None)
    assert len(snap_live.nodes) == 1
    assert snap_live.membership_hash != snap_default.membership_hash


def test_metrics_omits_empty_braces_and_gateway_buffers_pinned_refusals(tmp_path):
    storage = Storage(str(tmp_path / "met.db"))
    storage.incr_metric("ip_pool_export_newcomers_total", {}, 3.0)
    storage.set_metric("ip_pool_export_members", {}, 12.0)
    collector = MetricsCollector(storage)
    body = collector.generate_metrics()
    assert "ip_pool_export_newcomers_total 3" in body
    assert "ip_pool_export_members 12" in body
    assert "{}" not in body

    gw = ForwardProxyGateway.__new__(ForwardProxyGateway)
    gw.storage = storage
    gw.router = None
    gw.isolator = None
    gw.attempt_timeout = 1.0
    gw._metrics_collector = GatewayMetricsCollector(gw)
    asyncio.run(gw._record_pinned_refusal("connect_failed"))
    assert ("ip_pool_gateway_pinned_unavailable_total", {"reason": "connect_failed"}, 1.0) in gw._metrics_buffer


# ---------------------------------------------------------------------------
# 5. Auth scope bypasses & backbone scripts
# ---------------------------------------------------------------------------


def test_auth_blocks_case_chunked_and_oversized_scope_bypass(monkeypatch):
    monkeypatch.setattr(api_server, "SERVICE_TOKENS", {"grok2api": "tok-grok"})
    monkeypatch.setattr(api_server, "API_TOKEN", "")
    monkeypatch.setattr(api_server, "ADMIN_TOKEN", "")
    client = TestClient(api_server.app)

    headers_tok = {"Authorization": "Bearer tok-grok"}
    # Case-insensitive JSON content-type mismatch must fail closed
    resp_case = client.post(
        "/v1/allocate?service=grok2api",
        content=b'{"service":"other-svc"}',
        headers={**headers_tok, "Content-Type": "Application/JSON; charset=utf-8"},
    )
    assert resp_case.status_code == 401

    # Chunked POST without Content-Length with mismatched body scope must fail closed
    def _chunked_mismatch():
        yield b'{"service":"other-svc"}'

    resp_chunked = client.post(
        "/v1/allocate?service=grok2api",
        content=_chunked_mismatch(),
        headers={**headers_tok, "Content-Type": "application/json"},
    )
    assert resp_chunked.status_code == 401

    # Oversized mutating JSON body under scoped service token must fail closed
    big_pad = "x" * (270 * 1024)
    resp_big = client.post(
        "/v1/allocate?service=grok2api",
        content=json.dumps({"service": "grok2api", "pad": big_pad}).encode("utf-8"),
        headers={**headers_tok, "Content-Type": "application/json"},
    )
    assert resp_big.status_code == 401


def test_backbone_policy_refuses_direct_and_latency_prober_fetches_all(monkeypatch, tmp_path):
    empty_yaml = render_policy.render_policy_yaml("hk-1", "standard", [])
    assert "DIRECT" not in empty_yaml
    assert "- REJECT" in empty_yaml

    calls = []

    def fake_req(url, token, timeout, payload=None):
        calls.append(url)
        if "/v1/entries" in url and "/v1/backbone/entries" not in url:
            import urllib.error
            raise urllib.error.HTTPError(url, 401, "Unauthorized", {}, None)
        if "/v1/backbone/entries" in url:
            return [{"entry_id": "hk-1", "server": "1.2.3.4"}]
        if "/v1/nodes" in url:
            return [
                {"name": "lb", "host": "127.0.0.1", "port": 1080},
                {"name": "ext", "host": "198.51.100.1", "port": 1080},
            ]
        return {}

    monkeypatch.setattr(latency_prober, "_request", fake_req)
    eids = latency_prober._resolve_entry_ids("http://127.0.0.1:9100", "tok", 2.0, None, False)
    assert eids == ["hk-1"]
    nodes = latency_prober._fetch_exit_nodes("http://127.0.0.1:9100", "tok", 2.0, 1, False)
    assert any("limit=0" in u for u in calls if "/v1/nodes" in u)
    assert [n["name"] for n in nodes] == ["ext"]
