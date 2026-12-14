"""Tests for Phase 4 unified observability summary, health events, metrics, and shared deploy bundling."""

import io
import json
import tarfile
from pathlib import Path

from starlette.testclient import TestClient

import api.server
from api.routes_observability import HealthEventStore
from core.export_selector import SHARE_ALLOW_TAG, SHARE_DENY_TAG
from core.metrics import MetricsCollector
from core.models import HealthStatus, ProxyNode
from core.router import Router
from core.storage import Storage
from scripts import deploy_pool


def _setup_app(tmp_path, monkeypatch, nodes):
    db_path = tmp_path / "obs.db"
    st = Storage(str(db_path))
    for n in nodes:
        st.upsert_node(n)
    rt = Router(st)
    store = HealthEventStore(maxlen=5)
    mc = MetricsCollector(st, health_event_store=store)
    monkeypatch.setattr(api.server, "storage", st)
    monkeypatch.setattr(api.server, "router", rt)
    monkeypatch.setattr(api.server, "metrics_collector", mc)
    monkeypatch.setattr(api.server, "_health_event_store", store, raising=False)
    monkeypatch.setattr(api.server, "API_TOKEN", "api-tok")
    monkeypatch.setattr(api.server, "ADMIN_TOKEN", "admin-tok")
    monkeypatch.setattr(api.server, "SERVICE_TOKENS", {"backbone": "bb-tok"})
    monkeypatch.setattr(api.server, "_EXPORT_RELAY_HOST", "10.144.144.32")
    monkeypatch.setattr(api.server, "_EXPORT_RELAY_PORT", 9101)
    monkeypatch.setattr(api.server, "_EXPORT_SECRET", "obs-export-secret-0123456789abcdef")
    monkeypatch.setattr(api.server, "_EXPORT_CLASH_EXCLUDE_NATIVE", True)
    monkeypatch.setattr(api.server, "_clash_export_cache", {}, raising=False)
    return st, TestClient(api.server.app)


def test_health_events_and_observability_summary(tmp_path, monkeypatch):
    nodes = [
        ProxyNode(
            name="clash-hk-01",
            host="10.144.144.9",
            port=3101,
            region="hongkong",
            egress_type="clash_proxy",
            tags=["clash", SHARE_ALLOW_TAG],
            status=HealthStatus.HEALTHY.value,
            latency_ms=42.0,
            fault_domain="fd-hk",
            exit_ip="203.0.113.11",
        ),
        ProxyNode(
            name="clash-us-02",
            host="10.144.144.9",
            port=3102,
            region="united-states",
            egress_type="clash_proxy",
            tags=["clash", SHARE_DENY_TAG],
            status=HealthStatus.HALF_OPEN.value,
            latency_ms=165.0,
            fault_domain="fd-us",
            exit_ip="203.0.113.12",
        ),
        ProxyNode(
            name="native-dead-03",
            host="10.144.144.20",
            port=443,
            region="jp",
            egress_type="native_ipv4",
            tags=["native"],
            status=HealthStatus.DEAD.value,
            latency_ms=None,
            fault_domain="gcp-jp",
        ),
    ]
    _, client = _setup_app(tmp_path, monkeypatch, nodes)

    # Unauthenticated calls fail closed
    assert client.get("/v1/observability/summary").status_code == 401
    assert client.get("/v1/health-events").status_code == 401
    assert client.post(
        "/v1/health-events",
        json={"name": "clash-hk-01", "source": "share", "status": "alive"},
    ).status_code == 401

    # Invalid health status rejected with 422
    bad = client.post(
        "/v1/health-events",
        json={"name": "clash-hk-01", "source": "share", "status": "bogus_state"},
        headers={"Authorization": "Bearer bb-tok"},
    )
    assert bad.status_code == 422

    # Post single share event & batch pool/entry events
    r1 = client.post(
        "/v1/health-events",
        json={"name": "clash-hk-01", "source": "share", "status": "alive", "latency_ms": 44.5},
        headers={"Authorization": "Bearer bb-tok"},
    )
    assert r1.status_code == 200
    assert r1.headers.get("X-Contract-Version") == "health-events.v1"
    assert r1.json()["accepted"] == 1

    r2 = client.post(
        "/v1/health-events",
        json={
            "events": [
                {"name": "clash-us-02", "source": "pool", "status": "half_open", "reason": "cooldown_probe"},
                {"name": "native-dead-03", "source": "pool", "status": "dead", "reason": "connect_timeout"},
                {"name": "huawei-sh-1", "source": "entry", "status": "degraded", "latency_ms": 95.0},
                {"name": "clash-hk-01", "source": "gateway", "status": "healthy"},
                {"name": "clash-us-02", "source": "share", "status": "suspect"},
            ]
        },
        headers={"Authorization": "Bearer api-tok"},
    )
    assert r2.status_code == 200
    assert r2.json()["accepted"] == 5
    # Ring buffer maxlen=5 caps buffered items while preserving counters
    assert r2.json()["buffer_size"] == 5

    ev_list = client.get(
        "/v1/health-events?source=pool&limit=10",
        headers={"Authorization": "Bearer bb-tok"},
    )
    assert ev_list.status_code == 200
    assert ev_list.headers.get("X-Contract-Version") == "health-events.v1"
    ej = ev_list.json()
    assert ej["count"] == 2
    assert ej["events"][0]["name"] == "native-dead-03"
    assert ej["events"][0]["share_status"] == "dead"
    assert ej["events"][1]["share_status"] == "suspect"

    summary = client.get(
        "/v1/observability/summary?include_events=true&events_limit=3",
        headers={"Authorization": "Bearer bb-tok"},
    )
    assert summary.status_code == 200
    assert summary.headers.get("X-Contract-Version") == "health-events.v1"
    sj = summary.json()
    assert sj["pool_health"]["total_nodes"] == 3
    assert sj["pool_health"]["by_status"]["healthy"] == 1
    assert sj["pool_health"]["by_status"]["half_open"] == 1
    assert sj["pool_health"]["by_status"]["dead"] == 1
    assert sj["pool_health"]["share_mapped"]["alive"] == 1
    assert sj["pool_health"]["share_mapped"]["suspect"] == 1
    assert sj["pool_health"]["share_mapped"]["dead"] == 1
    assert set(sj["regions"].keys()) == {"hk", "jp", "us"}
    assert sj["share_export"]["share_allow_nodes"] == ["clash-hk-01"]
    assert sj["share_export"]["share_deny_nodes"] == ["clash-us-02"]
    assert sj["health_events"]["buffered"] == 5
    assert len(sj["health_events"]["recent"]) == 3

    # Strict non-secret invariant on observability summary
    raw_summary = json.dumps(sj)
    assert "obs-export-secret" not in raw_summary
    assert "password" not in raw_summary
    assert "exp_" not in raw_summary

    metrics_resp = client.get("/metrics", headers={"Authorization": "Bearer api-tok"})
    assert metrics_resp.status_code == 200
    assert 'ip_pool_share_export_overrides{policy="allow"} 1' in metrics_resp.text
    assert 'ip_pool_share_export_overrides{policy="deny"} 1' in metrics_resp.text
    assert 'ip_pool_health_events_total{source="pool",status="suspect"} 1' in metrics_resp.text


def test_deploy_pool_bundles_mango_shared_without_crlf():
    repo_root = Path(__file__).resolve().parents[2]
    if not (repo_root / ".git").exists() or not (repo_root / "shared" / "mango_shared").is_dir():
        return
    raw, _count, _skipped, _sha = deploy_pool.build_archive(repo_root)
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as tf:
        names = {m.name for m in tf.getmembers()}
        assert "mango_shared/health_map.py" in names
        assert "mango_shared/region.py" in names
        assert "mango_shared/bytes_dir.py" in names
        assert "mango_shared/versioning.py" in names
        for name in ("mango_shared/health_map.py", "mango_shared/region.py", "api/server.py"):
            assert name in names
            assert b"\r" not in tf.extractfile(name).read()
