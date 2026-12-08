"""tests/test_backbone_p2_usage_reconcile.py - Backbone P2 usage metering, reconcile & metrics tests."""

from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

import api.server
from core.backbone_models import EntryCreate
from core.metrics import MetricsCollector
from core.models import ProxyNode


REALITY_KEY = "jNXHt1yRo0vDuchQlIP6Z0ZvjT3KtzVI-T4E7RoLJS0"
API_TOK = "global-api-secret"
ADMIN_TOK = "admin-secret"
BACKBONE_TOK = "backbone-secret"
OTHER_TOK = "other-secret"


def _client() -> TestClient:
    return TestClient(api.server.app)


def test_usage_and_reconcile_auth_fail_closed(monkeypatch):
    c = _client()
    ingest_body = {
        "batch_id": "b-auth-1",
        "records": [
            {
                "exit_node": "exit-1",
                "bytes_in": 100,
                "bytes_out": 200,
                "connections": 1,
                "entry_id": "hk-1",
            }
        ],
    }

    monkeypatch.setattr(api.server, "API_TOKEN", "")
    monkeypatch.setattr(api.server, "ADMIN_TOKEN", "")
    monkeypatch.setattr(api.server, "SERVICE_TOKENS", {})
    assert c.post("/v1/backbone/usage/ingest", json=ingest_body).status_code == 503
    assert c.get("/v1/backbone/usage/summary").status_code == 503
    assert c.get("/v1/backbone/reconcile").status_code == 503

    monkeypatch.setattr(api.server, "ADMIN_TOKEN", ADMIN_TOK)
    monkeypatch.setattr(api.server, "SERVICE_TOKENS", {"backbone": BACKBONE_TOK, "other": OTHER_TOK})

    assert c.post("/v1/backbone/usage/ingest", json=ingest_body).status_code == 401
    assert c.post(
        "/v1/backbone/usage/ingest",
        json=ingest_body,
        headers={"Authorization": f"Bearer {OTHER_TOK}"},
    ).status_code == 401

    r = c.post(
        "/v1/backbone/usage/ingest",
        json=ingest_body,
        headers={"Authorization": f"Bearer {BACKBONE_TOK}"},
    )
    assert r.status_code == 200
    assert r.json() == {"batch_id": "b-auth-1", "accepted": 1, "duplicate": False}

    assert c.get(
        "/v1/backbone/usage/summary",
        headers={"Authorization": f"Bearer {ADMIN_TOK}"},
    ).status_code == 200
    assert c.get(
        "/v1/backbone/reconcile",
        headers={"Authorization": f"Bearer {BACKBONE_TOK}"},
    ).status_code == 200


def test_usage_ingest_idempotency_accumulation_and_pruning(monkeypatch, storage):
    monkeypatch.setattr(api.server, "API_TOKEN", API_TOK)
    monkeypatch.setattr(api.server, "ADMIN_TOKEN", "")
    monkeypatch.setattr(api.server, "SERVICE_TOKENS", {})
    c = _client()
    headers = {"Authorization": f"Bearer {API_TOK}"}

    old_ingested_at = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
    with storage._get_telemetry_conn() as tconn:
        tconn.execute(
            "INSERT INTO backbone_usage_batches (batch_id, ingested_at, record_count) VALUES (?, ?, ?)",
            ("ancient-batch", old_ingested_at, 1),
        )

    payload1 = {
        "batch_id": "  batch-001  ",
        "date_utc": "2026-12-08",
        "records": [
            {"exit_node": "ex-hk-1", "bytes_in": 1000, "bytes_out": 2000, "connections": 3, "entry_id": "hk-1"},
            {"exit_node": "ex-us-1", "bytes_in": 500, "bytes_out": 700, "connections": 1, "entry_id": "us-1"},
        ],
    }
    r1 = c.post("/v1/backbone/usage/ingest", json=payload1, headers=headers)
    assert r1.status_code == 200
    assert r1.json() == {"batch_id": "batch-001", "accepted": 2, "duplicate": False}

    r1_dup = c.post("/v1/backbone/usage/ingest", json=payload1, headers=headers)
    assert r1_dup.status_code == 200
    assert r1_dup.json() == {"batch_id": "batch-001", "accepted": 0, "duplicate": True}

    with storage._get_telemetry_conn() as tconn:
        row = tconn.execute(
            "SELECT 1 FROM backbone_usage_batches WHERE batch_id = ?",
            ("ancient-batch",),
        ).fetchone()
        assert row is None

    payload2 = {
        "batch_id": "batch-002",
        "date_utc": "2026-12-08",
        "records": [
            {"exit_node": "ex-hk-1", "bytes_in": 250, "bytes_out": 750, "connections": 2, "entry_id": "hk-1"},
        ],
    }
    r2 = c.post("/v1/backbone/usage/ingest", json=payload2, headers=headers)
    assert r2.status_code == 200
    assert r2.json() == {"batch_id": "batch-002", "accepted": 1, "duplicate": False}

    summary = c.get("/v1/backbone/usage/summary?date_utc=2026-12-08", headers=headers)
    assert summary.status_code == 200
    sdata = summary.json()
    assert sdata["date_utc"] == "2026-12-08"
    assert sdata["total_bytes_in"] == 1750
    assert sdata["total_bytes_out"] == 3450
    assert sdata["total_connections"] == 6
    assert len(sdata["rows"]) == 2
    assert sdata["rows"][0]["exit_node"] == "ex-hk-1"
    assert sdata["rows"][0]["bytes_in"] == 1250
    assert sdata["rows"][0]["bytes_out"] == 2750
    assert sdata["rows"][0]["connections"] == 5

    filtered = c.get(
        "/v1/backbone/usage/summary?date_utc=2026-12-08&entry_id=us-1",
        headers=headers,
    )
    assert filtered.status_code == 200
    assert filtered.json()["total_bytes_in"] == 500
    assert len(filtered.json()["rows"]) == 1

    assert c.post(
        "/v1/backbone/usage/ingest",
        json={"batch_id": "   ", "records": payload2["records"]},
        headers=headers,
    ).status_code == 422
    assert c.post(
        "/v1/backbone/usage/ingest",
        json={"batch_id": "b-bad-date", "date_utc": "2026-02-30", "records": payload2["records"]},
        headers=headers,
    ).status_code == 422
    assert c.get("/v1/backbone/usage/summary?date_utc=2026-02-30", headers=headers).status_code == 422
    assert c.get("/v1/backbone/reconcile?date_utc=2026-02-30", headers=headers).status_code == 422


def test_gateway_shared_contract_and_reconcile(monkeypatch, storage):
    monkeypatch.setattr(api.server, "API_TOKEN", API_TOK)
    monkeypatch.setattr(api.server, "ADMIN_TOKEN", "")
    monkeypatch.setattr(api.server, "SERVICE_TOKENS", {})
    c = _client()
    headers = {"Authorization": f"Bearer {API_TOK}"}

    empty_rec = c.get("/v1/backbone/reconcile?date_utc=2026-12-01", headers=headers)
    assert empty_rec.status_code == 200
    assert empty_rec.json()["drift_bytes"] == 0
    assert empty_rec.json()["drift_ratio"] == 0.0
    assert empty_rec.json()["alert"] is False

    assert storage.record_gateway_exit_usage([], date_utc="2026-12-08") == 0

    storage.ingest_exit_usage(
        "ing-1",
        [
            {"exit_node": "ex-1", "bytes_in": 3000, "bytes_out": 3000, "connections": 4, "entry_id": "hk-1"},
            {"exit_node": "ex-2", "bytes_in": 2000, "bytes_out": 2000, "connections": 2, "entry_id": "us-1"},
        ],
        date_utc="2026-12-08",
    )

    up1 = storage.record_gateway_exit_usage(
        [("ex-1", 2900, 2900, 4), ("ex-2", 1000, 1000, 1)],
        date_utc="2026-12-08",
    )
    up2 = storage.record_gateway_exit_usage(
        [("ex-2", 1000, 1000, 1)],
        date_utc="2026-12-08",
    )
    assert up1 == 2
    assert up2 == 1

    rec_ok = c.get("/v1/backbone/reconcile?date_utc=2026-12-08&drift_threshold=0.05", headers=headers)
    assert rec_ok.status_code == 200
    rdata = rec_ok.json()
    assert rdata["ingress_total_bytes"] == 10000
    assert rdata["exit_total_bytes"] == 9800
    assert rdata["drift_bytes"] == 200
    assert rdata["drift_ratio"] == 0.02
    assert rdata["alert"] is False
    assert {e["entry_id"] for e in rdata["by_entry"]} == {"hk-1", "us-1", "gateway"}
    assert {x["exit_node"] for x in rdata["by_exit"]} == {"ex-1", "ex-2"}

    rec_alert = c.get("/v1/backbone/reconcile?date_utc=2026-12-08&drift_threshold=0.01", headers=headers)
    assert rec_alert.status_code == 200
    assert rec_alert.json()["alert"] is True


def test_prometheus_backbone_metrics_and_safe_guard(monkeypatch, storage):
    monkeypatch.setattr(api.server, "API_TOKEN", "")
    monkeypatch.setattr(api.server, "ADMIN_TOKEN", "")
    monkeypatch.setattr(api.server, "SERVICE_TOKENS", {})
    c = _client()

    storage.upsert_node(
        ProxyNode(
            name="m-ex-1",
            host="10.144.144.20",
            port=10801,
            region="hk",
            egress_type="native_ipv4",
            status="healthy",
            latency_ms=20.0,
        )
    )
    storage.upsert_entry(
        EntryCreate(
            entry_id="hk-pub",
            region="hk",
            mesh_ip="10.144.144.2",
            protocol="vless_reality",
            server="hk.example.com",
            port=443,
            sni="www.microsoft.com",
            public_key=REALITY_KEY,
            short_id="a1b2c3d4",
            enabled=True,
        )
    )
    storage.report_entry_health("hk-pub", {"health": "healthy"})
    storage.upsert_entry(
        EntryCreate(
            entry_id="hk-disabled",
            region="hk",
            mesh_ip="10.144.144.3",
            protocol="hysteria2",
            server="hy2.example.com",
            port=8443,
            sni="hy2.example.com",
            enabled=False,
        )
    )
    storage.upsert_latency_samples([
        {"entry_id": "hk-pub", "exit_node": "m-ex-1", "rtt_ms": 15.0, "success_rate": 1.0}
    ])
    storage.record_gateway_exit_usage([("m-ex-1", 1234, 5678, 2)])

    res = c.get("/metrics")
    assert res.status_code == 200
    text = res.text
    assert "ip_pool_backbone_entries_total 2" in text
    assert "ip_pool_backbone_entries_published 1" in text
    assert "ip_pool_backbone_latency_pairs 1" in text
    assert 'ip_pool_backbone_exit_bytes_total{direction="in",entry_id="gateway"} 1234' in text
    assert 'ip_pool_backbone_exit_bytes_total{direction="out",entry_id="gateway"} 5678' in text

    class MinimalStorage:
        def get_metrics_node_distribution(self):
            return []
        def get_metrics_bindings_distribution(self):
            return []
        def get_metrics_probe_latencies(self):
            return []
        def get_metrics_circuit_transitions(self):
            return []
        def get_runtime_metrics(self):
            return []
        def get_active_quarantines(self):
            return []

    out = MetricsCollector(MinimalStorage()).generate_metrics()
    assert "ip_pool_up 1" in out
    assert "ip_pool_backbone_entries_total" not in out
