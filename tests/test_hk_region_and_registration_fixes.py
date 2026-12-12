"""Regression tests for HK/alias region matching, registration ladder, relay hubs, and SDK parity."""

import importlib.util
from pathlib import Path
from unittest.mock import patch

import pytest
from starlette.testclient import TestClient

import api.server
try:
    from adapters.tetherpool_client import TetherPoolClient
except ModuleNotFoundError:
    _sdk_path = Path(__file__).resolve().parent.parent / "adapters" / "tetherpool_client.py"
    _spec = importlib.util.spec_from_file_location("tetherpool_client", _sdk_path)
    _mod = importlib.util.module_from_spec(_spec)
    assert _spec and _spec.loader
    _spec.loader.exec_module(_mod)
    TetherPoolClient = _mod.TetherPoolClient
from core.allocator import AllocationEngine
from core.backbone_models import EntryCreate
from core.backbone_p2_models import PolicyEvaluateRequest
from core.backbone_policy import (
    evaluate_backbone_policy,
    is_same_region,
    normalize_region_family,
)
from core.models import EgressType, HealthStatus, ProxyNode, Tier, TierPolicy
from core.router import Router
from core.storage import Storage


def _node(
    name: str,
    region: str = "hk",
    egress_type: str = EgressType.CLASH_PROXY.value,
    tier: str = Tier.STANDARD.value,
    status: str = HealthStatus.HEALTHY.value,
    exit_ip: str = "103.99.60.1",
    host: str = "10.144.144.9",
    port: int = 3300,
    quality_score: int = 60,
    latency_ms: float = 40.0,
) -> ProxyNode:
    return ProxyNode(
        name=name,
        host=host,
        port=port,
        region=region,
        egress_type=egress_type,
        tier=tier,
        status=status,
        exit_ip=exit_ip,
        quality_score=quality_score,
        latency_ms=latency_ms,
    )


def _seed_hk_pool(storage: Storage) -> None:
    storage.upsert_nodes([
        _node(
            "azure-hk-native-v4",
            region="hongkong",
            egress_type=EgressType.NATIVE_IPV4.value,
            tier=Tier.PREMIUM.value,
            exit_ip="104.208.65.233",
            host="10.144.144.2",
            port=10801,
            quality_score=95,
            latency_ms=30.0,
        ),
        _node(
            "clash-hk-std-01",
            region="hk",
            egress_type=EgressType.CLASH_PROXY.value,
            tier=Tier.STANDARD.value,
            exit_ip="103.99.60.16",
            port=3326,
        ),
        _node(
            "clash-hk-std-02",
            region="hk",
            egress_type=EgressType.CLASH_PROXY.value,
            tier=Tier.STANDARD.value,
            exit_ip="103.99.60.17",
            port=3327,
        ),
        _node(
            "us-west-prem",
            region="us-west",
            egress_type=EgressType.NATIVE_IPV4.value,
            tier=Tier.PREMIUM.value,
            exit_ip="34.4.222.203",
            host="10.144.144.11",
            port=10801,
            quality_score=90,
        ),
        _node(
            "cn-home-prem",
            region="cn",
            egress_type=EgressType.NATIVE_IPV4.value,
            tier=Tier.PREMIUM.value,
            exit_ip="183.193.162.243",
            host="10.144.144.20",
            port=10801,
            quality_score=95,
        ),
    ])


def test_list_nodes_and_bulk_disable_alias_symmetry(tmp_path):
    storage = Storage(db_path=str(tmp_path / "pool.db"))
    storage.upsert_nodes([
        _node("hk-1", region="hk", exit_ip="1.1.1.1"),
        _node("hk-2", region="hongkong", exit_ip="1.1.1.2"),
        _node("sg-1", region="sg", exit_ip="2.2.2.1"),
        _node("sg-2", region="singapore", exit_ip="2.2.2.2"),
        _node("jp-1", region="jp", exit_ip="3.3.3.1"),
        _node("jp-2", region="tokyo", exit_ip="3.3.3.2"),
        _node("us-1", region="us-west", exit_ip="4.4.4.1"),
        _node("us-2", region="usa", exit_ip="4.4.4.2"),
    ])

    for alias in ("hk", "hongkong", "hong_kong"):
        assert {n.name for n in storage.list_nodes(region=alias)} == {"hk-1", "hk-2"}
    for alias in ("sg", "singapore"):
        assert {n.name for n in storage.list_nodes(region=alias)} == {"sg-1", "sg-2"}
    for alias in ("jp", "tokyo"):
        assert {n.name for n in storage.list_nodes(region=alias)} == {"jp-1", "jp-2"}
    assert {n.name for n in storage.list_nodes(region="us")} == {"us-1", "us-2"}
    assert {n.name for n in storage.list_nodes(region="us-west")} == {"us-1"}

    api.server.storage.upsert_nodes([
        _node("api-hk-1", region="hk", exit_ip="1.1.1.3"),
        _node("api-hk-2", region="hongkong", exit_ip="1.1.1.4"),
    ])
    client = TestClient(api.server.app)

    res = client.get("/v1/nodes", params={"region": "hongkong", "status": "healthy"})
    assert res.status_code == 200
    assert {item["name"] for item in res.json()} >= {"api-hk-1", "api-hk-2"}

    res_disable = client.post("/v1/nodes/bulk-disable", json={"region": "hongkong"})
    assert res_disable.status_code == 200
    assert set(res_disable.json()["disabled"]) >= {"api-hk-1", "api-hk-2"}


def test_acquire_for_registration_hk_fallback_and_region_strict(tmp_path):
    storage = Storage(db_path=str(tmp_path / "reg.db"))
    _seed_hk_pool(storage)
    router = Router(storage=storage)

    # Call 1: hongkong + default premium -> picks azure-hk-native-v4
    l1 = router.acquire_for_registration(
        account_id="reg-1", target_service="muse2api", region="hongkong"
    )
    assert l1 is not None
    assert l1.node_name == "azure-hk-native-v4"
    assert l1.exit_ip == "104.208.65.233"

    # Call 2: hongkong + default premium -> falls back to clean HK standard, NOT 503 / US
    l2 = router.acquire_for_registration(
        account_id="reg-2", target_service="muse2api", region="hongkong"
    )
    assert l2 is not None
    assert l2.node_name in {"clash-hk-std-01", "clash-hk-std-02"}

    # Call 3: hk alias + default premium -> picks remaining clean HK standard IP
    l3 = router.acquire_for_registration(
        account_id="reg-3", target_service="muse2api", region="hk"
    )
    assert l3 is not None
    assert l3.node_name in {"clash-hk-std-01", "clash-hk-std-02"}
    assert l3.exit_ip != l2.exit_ip

    # Call 4 (region_strict=True): HK exhausted -> None, never leaks to US or CN
    l4_strict = router.acquire_for_registration(
        account_id="reg-4",
        target_service="muse2api",
        region="hk",
        region_strict=True,
    )
    assert l4_strict is None

    # Call 4 (region_strict=False, target_service="muse2api"): falls back to US, NEVER CN
    l4_open = router.acquire_for_registration(
        account_id="reg-4",
        target_service="muse2api",
        region="hk",
        region_strict=False,
    )
    assert l4_open is not None
    assert l4_open.node_name == "us-west-prem"

    # Tier="" works across HK tiers in fresh service namespace
    l_any = router.acquire_for_registration(
        account_id="reg-any",
        target_service="other_svc",
        region="hk",
        tier="",
        region_strict=True,
    )
    assert l_any is not None
    assert l_any.region in {"hk", "hongkong"}

    # API endpoint surfaces region_strict=true as HTTP 503 when HK is exhausted
    _seed_hk_pool(api.server.storage)
    client = TestClient(api.server.app)
    for i in range(3):
        r = client.post(
            "/v1/acquire_for_registration",
            params={
                "account_id": f"api-reg-{i}",
                "target_service": "muse2api_api",
                "region": "hongkong",
                "region_strict": True,
            },
        )
        assert r.status_code == 200
        assert r.json()["region"] in {"hk", "hongkong"}

    r_exhausted = client.post(
        "/v1/acquire_for_registration",
        params={
            "account_id": "api-reg-exhausted",
            "target_service": "muse2api_api",
            "region": "hk",
            "region_strict": True,
        },
    )
    assert r_exhausted.status_code == 503


def test_hub_candidates_and_rehome_cross_region_aliases(tmp_path):
    storage = Storage(db_path=str(tmp_path / "hub.db"))
    storage.upsert_nodes([
        _node("hub-hk", region="hk", exit_ip="10.0.0.1"),
        _node("hub-sg", region="sg", exit_ip="10.0.0.2"),
        _node("hub-jp", region="jp", exit_ip="10.0.0.3"),
        _node("hub-us", region="us-west", exit_ip="10.0.0.4"),
        _node("hub-de", region="de", exit_ip="10.0.0.5"),
        _node(
            "azure-hk-native-v4",
            region="hongkong",
            egress_type=EgressType.NATIVE_IPV4.value,
            tier=Tier.PREMIUM.value,
            host="10.144.144.2",
            port=10801,
            exit_ip="104.208.65.233",
        ),
    ])
    router = Router(storage=storage)

    hubs = {n.name for n in router._hub_candidates()}
    assert hubs == {"hub-hk", "hub-sg", "hub-jp", "hub-us"}

    hop = router.resolve_relay_hop(storage.get_node("azure-hk-native-v4"))
    assert hop is not None
    assert hop.name in hubs

    # Alias rehome hongkong -> hk is same-region (cross_region_rebind=False)
    storage2 = Storage(db_path=str(tmp_path / "rehome1.db"))
    storage2.upsert_nodes([
        _node(
            "hk-src",
            region="hongkong",
            egress_type=EgressType.CLASH_PROXY.value,
            tier=Tier.STANDARD.value,
            host="10.144.144.2",
            exit_ip="1.1.1.1",
        ),
        _node(
            "hk-dst",
            region="hk",
            egress_type=EgressType.CLASH_PROXY.value,
            tier=Tier.STANDARD.value,
            host="10.144.144.9",
            exit_ip="1.1.1.2",
        ),
    ])
    router2 = Router(storage=storage2)
    storage2.batch_save_allocations([("svc", "acct-1", "hk-src", "2026-12-13T00:00:00")])
    storage2.update_node_status("hk-src", HealthStatus.DEAD.value)
    res_same = router2.rehome_account_binding(
        account_id="acct-1",
        failed_node_name="hk-src",
        service="svc",
        trigger="probe_dead",
    )
    assert res_same["rehomed"] is True
    assert res_same["to_node"] == "hk-dst"
    assert res_same["cross_region_rebind"] is False

    # Rehome hongkong -> sg is truly cross-region (cross_region_rebind=True)
    storage3 = Storage(db_path=str(tmp_path / "rehome2.db"))
    storage3.upsert_nodes([
        _node(
            "hk-only",
            region="hongkong",
            egress_type=EgressType.CLASH_PROXY.value,
            tier=Tier.STANDARD.value,
            host="10.144.144.2",
            exit_ip="1.1.1.1",
        ),
        _node(
            "sg-fallback",
            region="sg",
            egress_type=EgressType.CLASH_PROXY.value,
            tier=Tier.STANDARD.value,
            host="10.144.144.9",
            exit_ip="2.2.2.2",
        ),
    ])
    router3 = Router(storage=storage3)
    storage3.batch_save_allocations([("svc", "acct-2", "hk-only", "2026-12-13T00:00:00")])
    storage3.update_node_status("hk-only", HealthStatus.DEAD.value)
    res_cross = router3.rehome_account_binding(
        account_id="acct-2",
        failed_node_name="hk-only",
        service="svc",
        trigger="probe_dead",
    )
    assert res_cross["rehomed"] is True
    assert res_cross["to_node"] == "sg-fallback"
    assert res_cross["cross_region_rebind"] is True


def test_backbone_policy_and_allocator_region_aliases(tmp_path):
    assert normalize_region_family("hongkong") == "hk"
    assert normalize_region_family("singapore") == "sg"
    assert normalize_region_family("tokyo") == "jp"
    assert normalize_region_family("united_states") == "us"
    assert is_same_region("hk", "hongkong") is True

    storage = Storage(db_path=str(tmp_path / "policy.db"))
    storage.upsert_entry(
        EntryCreate(
            entry_id="hk-azure-1",
            region="hk",
            mesh_ip="10.144.144.2",
            protocol="vless_reality",
            server="104.208.65.233",
            port=56667,
            sni="apple.com",
            public_key="jNXHt1yRo0vDuchQlIP6Z0ZvjT3KtzVI-T4E7RoLJS0",
            short_id="1234abcd",
            enabled=True,
        )
    )
    storage.upsert_nodes([
        _node(
            "azure-hk-native-v4",
            region="hongkong",
            egress_type=EgressType.NATIVE_IPV4.value,
            tier=Tier.PREMIUM.value,
            exit_ip="104.208.65.233",
            quality_score=95,
            latency_ms=20.0,
        ),
        _node(
            "clash-hk-std-01",
            region="hk",
            egress_type=EgressType.CLASH_PROXY.value,
            tier=Tier.STANDARD.value,
            exit_ip="103.99.60.16",
            quality_score=70,
            latency_ms=30.0,
        ),
    ])

    dec = evaluate_backbone_policy(
        storage,
        PolicyEvaluateRequest(entry_id="hk-azure-1", target_region="hongkong", limit=10),
    )
    by_name = {c.node_name: c for c in dec.candidates}
    assert by_name["azure-hk-native-v4"].route_via == "direct"
    assert by_name["azure-hk-native-v4"].dialer_hint == "DIRECT"
    assert "target_region_exact:hk" in by_name["clash-hk-std-01"].reasons

    # Allocator interleaves hk and hongkong in a single canonical bucket
    _seed_hk_pool(storage)
    storage.upsert_node(_node("sg-std-01", region="sg", exit_ip="5.5.5.1"))
    alloc = AllocationEngine(storage=storage)
    eligible = alloc._get_eligible_nodes(
        egress_preference=None,
        region=None,
        tier_policy=TierPolicy.STANDARD_FIRST.value,
    )
    # First round of canonical buckets has hk/hongkong once, sg once, not hk twice before sg
    names = [n.name for n in eligible]
    assert "clash-hk-std-01" in names
    assert "clash-hk-std-02" in names
    assert "sg-std-01" in names
    first_hk = min(names.index("clash-hk-std-01"), names.index("clash-hk-std-02"))
    second_hk = max(names.index("clash-hk-std-01"), names.index("clash-hk-std-02"))
    assert first_hk < names.index("sg-std-01") < second_hk


def test_sdk_client_registration_and_battery_service_mirror():
    client = TetherPoolClient(api_base="http://127.0.0.1:9100", api_token="tok")
    calls = []

    def _fake_request(method, path, params=None, data=None, idempotent=False):
        calls.append((method, path, params, data, idempotent))
        return {"ok": True}

    with patch.object(client, "_http_request", side_effect=_fake_request):
        client.acquire_for_registration(
            account_id="acct-1",
            target_service="muse2api",
            cooldown=900,
            region="hongkong",
            egress_type="clash_proxy",
            tier="standard",
            region_strict=True,
        )
        client.report_battery_error(
            account_id="acct-1",
            error_type="rate_limited_429",
            service="muse2api",
            node_name="clash-hk-std-01",
        )

    assert len(calls) == 2
    m1, p1, params1, _, idem1 = calls[0]
    assert (m1, p1, idem1) == ("POST", "/v1/acquire_for_registration", False)
    assert params1["target_service"] == "muse2api"
    assert params1["service"] == "muse2api"
    assert params1["region"] == "hongkong"
    assert params1["region_strict"] is True

    m2, p2, _, data2, idem2 = calls[1]
    assert (m2, p2, idem2) == ("POST", "/v1/battery/event", False)
    assert data2["target_service"] == "muse2api"
    assert data2["service"] == "muse2api"
