"""tests/test_backbone_p2_matrix_policy.py - Backbone P2 latency matrix & policy engine tests."""

from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

import api.server
from core.backbone_models import EntryCreate
from core.backbone_p2_models import PolicyEvaluateRequest
from core.backbone_policy import (
    evaluate_backbone_policy,
    is_same_region,
    normalize_region_family,
)
from core.models import EgressType, HealthStatus, ProxyNode
from core.target_health import TargetHealthTracker


REALITY_KEY = "jNXHt1yRo0vDuchQlIP6Z0ZvjT3KtzVI-T4E7RoLJS0"
API_TOK = "global-api-secret"
ADMIN_TOK = "admin-only-secret"
BACKBONE_TOK = "backbone-agent-secret"
OTHER_TOK = "other-svc-secret"


def _client() -> TestClient:
    return TestClient(api.server.app)


def _seed_entry(storage, entry_id: str = "hk-1", region: str = "hk"):
    return storage.upsert_entry(
        EntryCreate(
            entry_id=entry_id,
            region=region,
            mesh_ip="10.144.144.2",
            protocol="vless_reality",
            server=f"{entry_id}.example.com",
            port=443,
            sni="www.microsoft.com",
            public_key=REALITY_KEY,
            short_id="a1b2c3d4",
            enabled=True,
        )
    )


def _seed_node(
    storage,
    name: str,
    region: str = "hk",
    egress_type: str = EgressType.NATIVE_IPV4.value,
    status: str = HealthStatus.HEALTHY.value,
    tier: str = "standard",
    quality_score: int = 50,
    latency_ms: float | None = 50.0,
    tags: list[str] | None = None,
    exit_ip: str = "203.0.113.10",
    port: int = 10801,
):
    node = ProxyNode(
        name=name,
        host="10.144.144.10",
        port=port,
        region=region,
        egress_type=egress_type,
        status=status,
        tier=tier,
        quality_score=quality_score,
        latency_ms=latency_ms,
        tags=tags or [],
        exit_ip=exit_ip,
    )
    storage.upsert_node(node)
    return node


def test_agent_auth_post_latency_with_admin_and_backbone_tokens_no_service_query(monkeypatch):
    """Explicit regression test for api/auth.py self-auth bypass on /v1/backbone/*:
    API_TOKEN='', ADMIN_TOKEN=<tok>, SERVICE_TOKENS={'backbone': <btok>} must allow
    POST /v1/backbone/latency with either ADMIN_TOKEN or backbone token (without ?service=),
    and reject other/wrong/empty tokens (401), returning 503 when unconfigured."""
    c = _client()
    payload = {
        "samples": [
            {"entry_id": "hk-1", "exit_node": "exit-hk-1", "rtt_ms": 18.5, "success_rate": 1.0}
        ]
    }

    # Unconfigured -> 503 fail-closed
    monkeypatch.setattr(api.server, "API_TOKEN", "")
    monkeypatch.setattr(api.server, "ADMIN_TOKEN", "")
    monkeypatch.setattr(api.server, "SERVICE_TOKENS", {})
    assert c.post("/v1/backbone/latency", json=payload).status_code == 503

    # Mixed admin + backbone service token, API_TOKEN=""
    monkeypatch.setattr(api.server, "API_TOKEN", "")
    monkeypatch.setattr(api.server, "ADMIN_TOKEN", ADMIN_TOK)
    monkeypatch.setattr(
        api.server,
        "SERVICE_TOKENS",
        {"backbone": BACKBONE_TOK, "other": OTHER_TOK},
    )

    r_adm = c.post(
        "/v1/backbone/latency",
        json=payload,
        headers={"Authorization": f"Bearer {ADMIN_TOK}"},
    )
    assert r_adm.status_code == 200
    assert r_adm.json() == {"upserted": 1}

    r_bb = c.post(
        "/v1/backbone/latency",
        json=payload,
        headers={"Authorization": f"Bearer {BACKBONE_TOK}"},
    )
    assert r_bb.status_code == 200
    assert r_bb.json() == {"upserted": 1}

    # Wrong / other / empty tokens -> 401
    assert c.post(
        "/v1/backbone/latency",
        json=payload,
        headers={"Authorization": f"Bearer {OTHER_TOK}"},
    ).status_code == 401
    assert c.post(
        "/v1/backbone/latency",
        json=payload,
        headers={"Authorization": "Bearer wrong-tok"},
    ).status_code == 401
    assert c.post("/v1/backbone/latency", json=payload).status_code == 401

    # Unknown /v1/backbone/* paths are NOT in _BACKBONE_SELF_AUTH_PATHS and stay blocked by middleware
    assert c.post("/v1/backbone/unknown", json={}).status_code == 401
    # /v1/entries remains admin-only (backbone service token cannot manage entries)
    assert c.get(
        "/v1/entries",
        headers={"Authorization": f"Bearer {BACKBONE_TOK}"},
    ).status_code == 401


def test_latency_matrix_upsert_list_prune_and_validation(monkeypatch, storage):
    monkeypatch.setattr(api.server, "API_TOKEN", API_TOK)
    monkeypatch.setattr(api.server, "ADMIN_TOKEN", "")
    monkeypatch.setattr(api.server, "SERVICE_TOKENS", {})
    c = _client()
    headers = {"Authorization": f"Bearer {API_TOK}"}

    r = c.post(
        "/v1/backbone/latency",
        json={
            "samples": [
                {"entry_id": "hk-1", "exit_node": "n1", "rtt_ms": 12.0, "success_rate": 1.0},
                {"entry_id": "hk-1", "exit_node": "n2", "rtt_ms": 45.0, "success_rate": 0.9},
            ]
        },
        headers=headers,
    )
    assert r.status_code == 200
    assert r.json()["upserted"] == 2

    r_upd = c.post(
        "/v1/backbone/latency",
        json={
            "samples": [
                {"entry_id": "hk-1", "exit_node": "n1", "rtt_ms": 9.5, "success_rate": 0.98},
                {"entry_id": "us-1", "exit_node": "n1", "rtt_ms": 135.0, "success_rate": 1.0},
            ]
        },
        headers=headers,
    )
    assert r_upd.status_code == 200
    assert r_upd.json()["upserted"] == 2

    cells = c.get("/v1/backbone/latency?entry_id=hk-1", headers=headers)
    assert cells.status_code == 200
    data = cells.json()
    assert len(data) == 2
    by_node = {row["exit_node"]: row for row in data}
    assert by_node["n1"]["rtt_ms"] == 9.5
    assert by_node["n1"]["success_rate"] == 0.98
    assert by_node["n2"]["rtt_ms"] == 45.0

    old_ts = (datetime.now(timezone.utc) - timedelta(seconds=3600)).isoformat()
    with storage._get_conn() as conn:
        conn.execute(
            "UPDATE backbone_latency_matrix SET measured_at = ? WHERE entry_id = ? AND exit_node = ?",
            (old_ts, "hk-1", "n2"),
        )

    fresh = c.get("/v1/backbone/latency?entry_id=hk-1&max_age_seconds=600", headers=headers)
    assert fresh.status_code == 200
    assert [row["exit_node"] for row in fresh.json()] == ["n1"]

    pruned = storage.prune_stale_latency(max_age_seconds=1800)
    assert pruned == 1
    remaining = storage.list_latency_matrix()
    assert {(row.entry_id, row.exit_node) for row in remaining} == {("hk-1", "n1"), ("us-1", "n1")}

    for bad in (
        {"samples": []},
        {"samples": [{"entry_id": "hk-1", "exit_node": "n1", "rtt_ms": 0, "success_rate": 1.0}]},
        {"samples": [{"entry_id": "hk-1", "exit_node": "n1", "rtt_ms": 10, "success_rate": 1.1}]},
        {"samples": [{"entry_id": "hk-1", "exit_node": "n1", "rtt_ms": 10, "success_rate": 1.0, "extra": 1}]},
        {"samples": [{"entry_id": "hk-1", "exit_node": "n1", "rtt_ms": 10, "success_rate": 1.0}], "extra": True},
    ):
        assert c.post("/v1/backbone/latency", json=bad, headers=headers).status_code == 422


def test_region_family_helpers():
    assert normalize_region_family("cn-south") == "cn"
    assert normalize_region_family("cn_direct") == "cn"
    assert normalize_region_family("China") == "cn"
    assert normalize_region_family("us-west") == "us"
    assert normalize_region_family("US-East") == "us"
    assert normalize_region_family("HK") == "hk"
    assert normalize_region_family("") == ""

    assert is_same_region("us-west", "us-east") is True
    assert is_same_region("cn-direct", "cn") is True
    assert is_same_region("hk", "HK") is True
    assert is_same_region("hk", "us-west") is False
    assert is_same_region("", "hk") is False
    assert is_same_region("", "") is False


def test_policy_filters_routing_and_scoring(monkeypatch, storage):
    monkeypatch.setattr(api.server, "API_TOKEN", "")
    monkeypatch.setattr(api.server, "ADMIN_TOKEN", "")
    monkeypatch.setattr(api.server, "SERVICE_TOKENS", {"backbone": BACKBONE_TOK})
    c = _client()
    headers = {"Authorization": f"Bearer {BACKBONE_TOK}"}

    assert c.get("/v1/backbone/policy?entry_id=missing", headers=headers).status_code == 404
    assert c.post("/v1/backbone/policy/evaluate", json={"entry_id": "missing"}, headers=headers).status_code == 404

    _seed_entry(storage, entry_id="us-entry", region="us-east")

    _seed_node(storage, "dead-node", region="us-west", status="dead", port=10801)
    _seed_node(storage, "frozen-status", region="us-west", status="frozen", port=10802)
    _seed_node(storage, "frozen-tag", region="us-west", status="healthy", tags=["frozen"], port=10803)
    _seed_node(storage, "disabled-node", region="us-west", status="disabled", port=10804)
    _seed_node(storage, "cn-exit", region="cn-direct", status="healthy", latency_ms=20.0, port=10805)
    _seed_node(storage, "warp-exit", region="us-west", egress_type="warp_ipv6", status="healthy", latency_ms=15.0, port=10806)
    _seed_node(storage, "zero-succ", region="us-west", status="healthy", latency_ms=10.0, port=10807)
    _seed_node(storage, "banned-exit", region="us-west", status="healthy", latency_ms=10.0, exit_ip="198.51.100.5", port=10808)
    _seed_node(storage, "us-std", region="us-west", tier="standard", quality_score=70, latency_ms=40.0, exit_ip="203.0.113.20", port=10809)
    _seed_node(storage, "us-prem", region="us-west", tier="premium", quality_score=90, latency_ms=30.0, exit_ip="203.0.113.21", port=10810)
    _seed_node(storage, "jp-prem", region="jp", tier="premium", quality_score=95, latency_ms=25.0, exit_ip="203.0.113.22", port=10811)

    storage.record_ban(
        service="muse2api",
        account="acc-1",
        node_name="banned-exit",
        exit_ip="198.51.100.5",
        isp=None,
        reason="edge_405_html",
        quarantine_hours=24,
    )

    storage.upsert_latency_samples([
        {"entry_id": "us-entry", "exit_node": "zero-succ", "rtt_ms": 5.0, "success_rate": 0.0},
        {"entry_id": "us-entry", "exit_node": "us-std", "rtt_ms": 12.0, "success_rate": 1.0},
        {"entry_id": "us-entry", "exit_node": "us-prem", "rtt_ms": 14.0, "success_rate": 1.0},
        {"entry_id": "us-entry", "exit_node": "jp-prem", "rtt_ms": 999.0, "success_rate": 1.0},
    ])
    old_ts = (datetime.now(timezone.utc) - timedelta(seconds=1200)).isoformat()
    with storage._get_conn() as conn:
        conn.execute(
            "UPDATE backbone_latency_matrix SET measured_at = ? WHERE entry_id = ? AND exit_node = ?",
            (old_ts, "us-entry", "jp-prem"),
        )

    res = c.get(
        "/v1/backbone/policy",
        params={
            "entry_id": "us-entry",
            "user_tier": "premium",
            "target_region": "us-west",
            "target_service": "muse2api",
            "egress_type": "native_ipv4",
            "limit": 10,
            "max_latency_age_seconds": 600,
        },
        headers=headers,
    )
    assert res.status_code == 200
    body = res.json()
    assert body["entry_id"] == "us-entry"
    assert body["entry_region"] == "us-east"
    names = [item["node_name"] for item in body["candidates"]]
    assert names == ["us-prem", "us-std", "jp-prem"]

    by_name = {item["node_name"]: item for item in body["candidates"]}
    assert by_name["us-prem"]["route_via"] == "direct"
    assert by_name["us-prem"]["dialer_hint"] == "DIRECT"
    assert by_name["us-prem"]["effective_rtt_ms"] == 14.0
    assert "route_direct_same_region" in by_name["us-prem"]["reasons"]
    assert "tier_match:premium" in by_name["us-prem"]["reasons"]

    assert by_name["jp-prem"]["route_via"] == "mesh"
    assert by_name["jp-prem"]["dialer_hint"] == "EasyTier-mesh-socks"
    assert by_name["jp-prem"]["effective_rtt_ms"] == 25.0
    assert "probe_rtt_fallback:25.0ms" in by_name["jp-prem"]["reasons"]

    res_post = c.post(
        "/v1/backbone/policy/evaluate",
        json={
            "entry_id": "us-entry",
            "user_tier": "standard",
            "limit": 2,
        },
        headers=headers,
    )
    assert res_post.status_code == 200
    assert len(res_post.json()["candidates"]) == 2

    tracker = TargetHealthTracker(bad_streak=1)
    tracker.record("us-prem", "openai", ok=False, error="403")
    dec = evaluate_backbone_policy(
        storage,
        PolicyEvaluateRequest(entry_id="us-entry", target_service="openai", egress_type="native_ipv4"),
        target_health=tracker,
    )
    dec_names = [cand.node_name for cand in dec.candidates]
    assert "us-prem" not in dec_names
    assert "cn-exit" in dec_names
