"""
tests/test_export_clash.py - GET /v1/export/clash (best-node export for mihomo-suite)

Contract under test (2026-12-03 ip-pool -> clash 站订阅接入):
* only healthy nodes at/above min_score are exported
* (host, port) endpoint dedup keeps the best-score representative
* deterministic ranking: score desc, name asc tie-break
* limit caps the result and `truncated`/`total_qualified` report the cut
* region filter is exact-match
* auth: when API_TOKEN is set the endpoint requires Bearer like any /v1 route
"""

import pytest
from starlette.testclient import TestClient

import api.server
from core.models import ProxyNode, HealthStatus


def _node(name, host, port, score, region="us-west", status=HealthStatus.HEALTHY.value,
          tier="standard"):
    return ProxyNode(
        name=name, host=host, port=port, region=region,
        egress_type="native_ipv4", status=status,
        quality_score=score, tier=tier,
    )


@pytest.fixture
def client():
    return TestClient(api.server.app)


def _seed(*nodes):
    for n in nodes:
        api.server.storage.upsert_node(n)


def test_export_clash_basic_shape(client):
    _seed(_node("a", "10.144.144.3", 10801, 80))
    res = client.get("/v1/export/clash")
    assert res.status_code == 200
    data = res.json()
    assert data["count"] == 1
    assert data["truncated"] is False
    assert data["total_qualified"] == 1
    p = data["proxies"][0]
    assert p["name"] == "a"
    assert p["type"] == "socks5"
    assert p["server"] == "10.144.144.3"
    assert p["port"] == 10801
    assert p["score"] == 80


def test_export_clash_only_healthy_and_min_score(client):
    _seed(
        _node("low", "10.0.0.1", 1000, 69),                        # below default 70
        _node("unhealthy", "10.0.0.2", 1000, 95, status=HealthStatus.DEAD.value),
        _node("ok", "10.0.0.3", 1000, 70),
    )
    data = client.get("/v1/export/clash").json()
    names = [p["name"] for p in data["proxies"]]
    assert names == ["ok"]


def test_export_clash_min_score_query_override(client):
    _seed(_node("mid", "10.0.0.1", 1000, 75), _node("high", "10.0.0.2", 1001, 90))
    data = client.get("/v1/export/clash", params={"min_score": 80}).json()
    assert [p["name"] for p in data["proxies"]] == ["high"]
    assert data["min_score"] == 80


def test_export_clash_endpoint_dedup_keeps_best(client):
    # same (host, port) registered twice under different names: one entry only,
    # represented by the best-score node of that endpoint
    _seed(
        _node("dup-low", "10.0.0.1", 1080, 70),
        _node("dup-high", "10.0.0.1", 1080, 85),
        _node("other", "10.0.0.2", 1080, 60),
    )
    data = client.get("/v1/export/clash", params={"min_score": 0}).json()
    endpoints = [(p["server"], p["port"]) for p in data["proxies"]]
    assert len(endpoints) == len(set(endpoints))
    names = [p["name"] for p in data["proxies"]]
    # dup-high (85) represents the shared endpoint; dup-low (70) is suppressed
    assert names == ["dup-high", "other"]
    assert "dup-low" not in names


def test_export_clash_ranking_deterministic(client):
    _seed(
        _node("b-70", "10.0.0.1", 1001, 70),
        _node("a-70", "10.0.0.2", 1002, 70),
        _node("z-90", "10.0.0.3", 1003, 90),
    )
    data = client.get("/v1/export/clash").json()
    assert [p["name"] for p in data["proxies"]] == ["z-90", "a-70", "b-70"]


def test_export_clash_limit_and_truncated(client):
    for i in range(8):
        _seed(_node(f"n{i:02d}", f"10.0.1.{i}", 2000 + i, 70 + i))
    data = client.get("/v1/export/clash", params={"limit": 3}).json()
    assert data["count"] == 3
    assert data["limit"] == 3
    assert data["total_qualified"] == 8
    assert data["truncated"] is True
    # best first: n07 (77) .. n05 (75)
    assert [p["name"] for p in data["proxies"]] == ["n07", "n06", "n05"]


def test_export_clash_limit_bounds(client):
    assert client.get("/v1/export/clash", params={"limit": 0}).status_code == 422
    assert client.get("/v1/export/clash", params={"limit": 101}).status_code == 422


def test_export_clash_region_filter(client):
    _seed(
        _node("us1", "10.0.0.1", 1000, 90, region="us-west"),
        _node("jp1", "10.0.0.2", 1001, 85, region="tokyo"),
    )
    data = client.get("/v1/export/clash", params={"region": "tokyo"}).json()
    assert [p["name"] for p in data["proxies"]] == ["jp1"]


def test_export_clash_empty_pool_is_200(client):
    data = client.get("/v1/export/clash").json()
    assert data["count"] == 0
    assert data["proxies"] == []
    assert data["truncated"] is False


def test_export_clash_requires_token_when_configured(client, monkeypatch):
    monkeypatch.setattr(api.server, "API_TOKEN", "s3cret")
    assert client.get("/v1/export/clash").status_code == 401
    assert client.get("/v1/export/clash", headers={"Authorization": "Bearer wrong"}).status_code == 401
    res = client.get("/v1/export/clash", headers={"Authorization": "Bearer s3cret"})
    assert res.status_code == 200
