"""tests/test_backbone_entries.py - Backbone ingress registry (P0) coverage."""

from datetime import datetime, timedelta, timezone

from starlette.testclient import TestClient

import api.server
from core.backbone_models import EntryCreate
from core.storage import Storage
from core.store_entries import PUBLISH_TTL_SECONDS, publish_ttl_seconds

REALITY_KEY = "jNXHt1yRo0vDuchQlIP6Z0ZvjT3KtzVI-T4E7RoLJS0"
TOKEN = "admin-secret-01"
SERVICE_TOKEN = "backbone-secret"
OTHER_TOKEN = "other-secret"


def _client():
    return TestClient(api.server.app)


def _payload(entry_id="hk-1", **overrides):
    data = {
        "entry_id": entry_id,
        "region": "hk",
        "mesh_ip": "10.144.144.2",
        "protocol": "vless_reality",
        "server": "hk.example.com",
        "port": 443,
        "sni": "www.microsoft.com",
        "public_key": REALITY_KEY,
        "short_id": "a1b2c3d4",
        "enabled": True,
    }
    data.update(overrides)
    return data


def _admin_mode(monkeypatch):
    monkeypatch.setattr(api.server, "API_TOKEN", TOKEN)
    monkeypatch.setattr(api.server, "ADMIN_TOKEN", "")
    monkeypatch.setattr(api.server, "SERVICE_TOKENS", {})
    return {"Authorization": f"Bearer {TOKEN}"}


def test_persistence_across_storage_restarts(tmp_path):
    db = str(tmp_path / "persist.db")
    first = Storage(db_path=db)
    first.upsert_entry(EntryCreate(**_payload()))
    first.report_entry_health("hk-1", {"health": "healthy"})

    second = Storage(db_path=db)
    entry = second.get_entry("hk-1")
    assert entry is not None
    assert entry.enabled is True
    assert entry.health == "healthy"
    assert entry.created_at is not None

    # Reopening an already-created database must still create the table (migration path).
    legacy = Storage(db_path=str(tmp_path / "legacy.db"))
    assert legacy.get_entry("nope") is None


def test_crud_roundtrip(monkeypatch):
    headers = _admin_mode(monkeypatch)
    c = _client()
    payload = _payload()
    res = c.post("/v1/entries", json=payload, headers=headers)
    assert res.status_code == 200
    assert res.json()["health"] == "unprobed"
    assert res.json()["entry_id"] == "hk-1"

    res = c.get("/v1/entries", headers=headers)
    assert res.status_code == 200
    assert len(res.json()) == 1

    res = c.get("/v1/entries/hk-1", headers=headers)
    assert res.status_code == 200

    res = c.put("/v1/entries/hk-1", json={k: v for k, v in payload.items() if k != "entry_id"}, headers=headers)
    assert res.status_code == 200

    res = c.delete("/v1/entries/hk-1", headers=headers)
    assert res.status_code == 200
    assert res.json()["deleted"] is True
    res = c.get("/v1/entries/hk-1", headers=headers)
    assert res.status_code == 404


def test_invalid_parameters_extra_fields_and_bad_keys(monkeypatch):
    headers = _admin_mode(monkeypatch)
    c = _client()

    def post(override, expected=422):
        r = c.post("/v1/entries", json=_payload(**override), headers=headers)
        assert r.status_code == expected, (override, r.status_code, r.text)

    post({"port": 0})
    post({"port": 70000})
    post({"server": "https://hk.example.com"})
    post({"server": "hk.example.com:443"})
    post({"mesh_ip": "8.8.8.8"})
    post({"public_key": "short"})
    post({"public_key": REALITY_KEY, "protocol": "hysteria2"})
    post({"protocol": "vless_reality", "public_key": None})
    post({"sni": ""})
    # unknown field rejected (extra=forbid)
    body = _payload()
    body["uuid"] = "secret"
    r = c.post("/v1/entries", json=body, headers=headers)
    assert r.status_code == 422
    body = _payload()
    body["password"] = "secret"
    r = c.post("/v1/entries", json=body, headers=headers)
    assert r.status_code == 422


def test_hy2_requires_sni(monkeypatch):
    headers = _admin_mode(monkeypatch)
    c = _client()
    body = _payload(protocol="hysteria2", server="hy2.example.com", sni="hy2.example.com",
                   public_key=None, short_id=None, port=8443)
    r = c.post("/v1/entries", json=body, headers=headers)
    assert r.status_code == 200
    assert r.json()["protocol"] == "hysteria2"

    bad = dict(body)
    bad["sni"] = "1.2.3.4"
    r = c.post("/v1/entries", json=bad, headers=headers)
    assert r.status_code == 422


def test_config_change_resets_health_and_upsert_preserves_created_at(monkeypatch):
    headers = _admin_mode(monkeypatch)
    c = _client()
    c.post("/v1/entries", json=_payload(), headers=headers)
    c.post("/v1/entries/hk-1/health", json={"health": "healthy"}, headers=headers)
    before = c.get("/v1/entries/hk-1", headers=headers).json()
    assert before["health"] == "healthy"
    assert before["health_checked_at"] is not None

    # identical config: health preserved, created_at preserved
    same = {k: v for k, v in _payload().items() if k != "entry_id"}
    r = c.put("/v1/entries/hk-1", json=same, headers=headers)
    assert r.status_code == 200
    after_same = r.json()
    assert after_same["health"] == "healthy"
    assert after_same["health_checked_at"] == before["health_checked_at"]
    assert after_same["created_at"] == before["created_at"]

    # config change: health reset to unprobed, checked_at cleared, created_at preserved
    changed = dict(same, server="other.example.com")
    r = c.put("/v1/entries/hk-1", json=changed, headers=headers)
    assert r.status_code == 200
    after_change = r.json()
    assert after_change["health"] == "unprobed"
    assert after_change["health_checked_at"] is None
    assert after_change["created_at"] == before["created_at"]


def test_health_report_does_not_enable_disabled_entry(monkeypatch):
    headers = _admin_mode(monkeypatch)
    c = _client()
    payload = _payload(enabled=False)
    c.post("/v1/entries", json=payload, headers=headers)
    r = c.post("/v1/entries/hk-1/health", json={"health": "healthy"}, headers=headers)
    assert r.status_code == 200
    assert r.json()["enabled"] is False
    assert r.json()["health"] == "healthy"

    # manifest excludes disabled entries even when healthy
    r = c.get("/v1/backbone/entries", headers=headers)
    assert r.status_code == 200
    assert r.headers["X-Contract-Version"] == "ingress-manifest.v1"
    assert r.json() == []

    # enable via full PUT preserves health (same config)
    same = {k: v for k, v in payload.items() if k != "entry_id"}
    same["enabled"] = True
    r = c.put("/v1/entries/hk-1", json=same, headers=headers)
    assert r.status_code == 200
    assert r.json()["enabled"] is True
    assert r.json()["health"] == "healthy"

    r = c.get("/v1/backbone/entries", headers=headers)
    assert r.status_code == 200
    assert len(r.json()) == 1


def test_manifest_ttl_expiry(monkeypatch):
    headers = _admin_mode(monkeypatch)
    c = _client()
    c.post("/v1/entries", json=_payload(), headers=headers)
    c.post("/v1/entries/hk-1/health", json={"health": "healthy"}, headers=headers)

    # fresh: included
    r = c.get("/v1/backbone/entries", headers=headers)
    assert r.status_code == 200
    assert len(r.json()) == 1

    # expire health_checked_at by 301s
    storage = api.server.storage
    old = (datetime.now(timezone.utc) - timedelta(seconds=PUBLISH_TTL_SECONDS + 1)).isoformat()
    with storage._get_conn() as conn:
        conn.execute("UPDATE backbone_entries SET health_checked_at=? WHERE entry_id=?", (old, "hk-1"))

    r = c.get("/v1/backbone/entries", headers=headers)
    assert r.status_code == 200
    assert r.json() == []

    # dead entries never published even when fresh
    c.post("/v1/entries/hk-1/health", json={"health": "dead"}, headers=headers)
    r = c.get("/v1/backbone/entries", headers=headers)
    assert r.status_code == 200
    assert r.json() == []


def test_publish_ttl_env_override_is_clamped():
    assert publish_ttl_seconds({}) == PUBLISH_TTL_SECONDS
    assert publish_ttl_seconds({"IP_POOL_BACKBONE_PUBLISH_TTL": "600"}) == 600
    assert publish_ttl_seconds({"IP_POOL_BACKBONE_PUBLISH_TTL": "1"}) == 30
    assert publish_ttl_seconds({"IP_POOL_BACKBONE_PUBLISH_TTL": "999999"}) == 86400
    assert publish_ttl_seconds({"IP_POOL_BACKBONE_PUBLISH_TTL": "abc"}) == PUBLISH_TTL_SECONDS
    assert publish_ttl_seconds({"IP_POOL_BACKBONE_PUBLISH_TTL": ""}) == PUBLISH_TTL_SECONDS


def test_manifest_excludes_private_and_credentials(monkeypatch):
    headers = _admin_mode(monkeypatch)
    c = _client()
    c.post("/v1/entries", json=_payload(), headers=headers)
    c.post("/v1/entries/hk-1/health", json={"health": "healthy"}, headers=headers)
    r = c.get("/v1/backbone/entries", headers=headers)
    assert r.status_code == 200
    assert len(r.json()) == 1
    entry = r.json()[0]
    assert set(entry.keys()) == {"entry_id", "region", "protocol", "server", "port", "sni", "public_key", "short_id"}
    assert "mesh_ip" not in entry
    assert "health" not in entry
    assert "health_checked_at" not in entry
    assert "password" not in entry
    assert "uuid" not in entry


def test_service_token_cannot_manage_and_manifest_auth(monkeypatch):
    # service token can read manifest, but cannot manage entries
    monkeypatch.setattr(api.server, "API_TOKEN", "")
    monkeypatch.setattr(api.server, "ADMIN_TOKEN", "")
    monkeypatch.setattr(api.server, "SERVICE_TOKENS", {"backbone": SERVICE_TOKEN, "other": OTHER_TOKEN})
    c = _client()
    h_backbone = {"Authorization": f"Bearer {SERVICE_TOKEN}"}

    # create an entry directly via storage so manifest is non-empty
    api.server.storage.upsert_entry(EntryCreate(**_payload()))
    api.server.storage.report_entry_health("hk-1", {"health": "healthy"})

    # management endpoints reject service tokens (middleware admin path)
    r = c.post("/v1/entries", json=_payload(entry_id="x"), headers=h_backbone)
    assert r.status_code == 401
    r = c.get("/v1/entries", headers=h_backbone)
    assert r.status_code == 401
    r = c.delete("/v1/entries/hk-1", headers=h_backbone)
    assert r.status_code == 401

    # manifest allows backbone service token
    r = c.get("/v1/backbone/entries", headers=h_backbone)
    assert r.status_code == 200
    assert len(r.json()) == 1

    # wrong/other/no token rejected
    r = c.get("/v1/backbone/entries", headers={"Authorization": f"Bearer {OTHER_TOKEN}"})
    assert r.status_code == 401
    r = c.get("/v1/backbone/entries", headers={"Authorization": "Bearer wrong"})
    assert r.status_code == 401
    r = c.get("/v1/backbone/entries")
    assert r.status_code == 401


def test_failclosed_503_when_no_tokens_configured(monkeypatch):
    monkeypatch.setattr(api.server, "API_TOKEN", "")
    monkeypatch.setattr(api.server, "ADMIN_TOKEN", "")
    monkeypatch.setattr(api.server, "SERVICE_TOKENS", {})
    c = _client()
    assert c.get("/v1/entries").status_code == 503
    assert c.post("/v1/entries", json=_payload()).status_code == 503
    assert c.get("/v1/backbone/entries").status_code == 503


def test_admin_token_manages_but_manifest_needs_global_or_backbone(monkeypatch):
    monkeypatch.setattr(api.server, "API_TOKEN", "")
    monkeypatch.setattr(api.server, "ADMIN_TOKEN", TOKEN)
    monkeypatch.setattr(api.server, "SERVICE_TOKENS", {})
    c = _client()
    headers = {"Authorization": f"Bearer {TOKEN}"}
    r = c.post("/v1/entries", json=_payload(), headers=headers)
    assert r.status_code == 200

    # admin token cannot read the public manifest (documented restriction)
    r = c.get("/v1/backbone/entries", headers=headers)
    assert r.status_code == 503

    # unauthenticated read also fails closed
    r = c.get("/v1/backbone/entries")
    assert r.status_code == 503


def test_mixed_tokens_manifest_scope_matrix(monkeypatch):
    """Mixed deployment (global + service tokens): global or ?service=backbone
    service token reads the manifest; another service's token does not; the
    admin token manages entries but is not a manifest credential."""
    monkeypatch.setattr(api.server, "API_TOKEN", "api-tok")
    monkeypatch.setattr(api.server, "ADMIN_TOKEN", "adm-tok")
    monkeypatch.setattr(api.server, "SERVICE_TOKENS", {"backbone": SERVICE_TOKEN, "other": OTHER_TOKEN})
    c = _client()
    api.server.storage.upsert_entry(EntryCreate(**_payload()))
    api.server.storage.report_entry_health("hk-1", {"health": "healthy"})

    r = c.get("/v1/backbone/entries?service=backbone", headers={"Authorization": f"Bearer {SERVICE_TOKEN}"})
    assert r.status_code == 200 and len(r.json()) == 1
    r = c.get("/v1/backbone/entries", headers={"Authorization": "Bearer api-tok"})
    assert r.status_code == 200 and len(r.json()) == 1
    r = c.get("/v1/backbone/entries?service=backbone", headers={"Authorization": f"Bearer {OTHER_TOKEN}"})
    assert r.status_code == 401
    r = c.get("/v1/backbone/entries", headers={"Authorization": f"Bearer {OTHER_TOKEN}"})
    assert r.status_code == 401

    # admin token manages, but is not a manifest credential
    r = c.post("/v1/entries", json=_payload(entry_id="x"), headers={"Authorization": "Bearer adm-tok"})
    assert r.status_code == 200
    r = c.get("/v1/backbone/entries", headers={"Authorization": "Bearer adm-tok"})
    assert r.status_code == 401


def test_legacy_db_missing_table_is_migrated(tmp_path):
    """A database created before the registry existed gains backbone_entries on Storage init."""
    import sqlite3

    db = str(tmp_path / "legacy.db")
    conn = sqlite3.connect(db)
    conn.executescript(
        "CREATE TABLE nodes (name TEXT PRIMARY KEY, host TEXT, port INTEGER, protocol TEXT,"
        " region TEXT, egress_type TEXT, tags TEXT DEFAULT '[]', weight INTEGER DEFAULT 100,"
        " exit_ip TEXT, latency_ms REAL, status TEXT DEFAULT 'unprobed',"
        " fail_count INTEGER DEFAULT 0, last_probed_at TEXT);"
    )
    conn.commit()
    conn.close()

    storage = Storage(db_path=db)
    assert storage.get_entry("nope") is None
    created = storage.upsert_entry(EntryCreate(**_payload()))
    assert created.entry_id == "hk-1"


def test_api_token_manifest_auth(monkeypatch):
    monkeypatch.setattr(api.server, "API_TOKEN", TOKEN)
    monkeypatch.setattr(api.server, "ADMIN_TOKEN", "")
    monkeypatch.setattr(api.server, "SERVICE_TOKENS", {})
    c = _client()
    api.server.storage.upsert_entry(EntryCreate(**_payload()))
    api.server.storage.report_entry_health("hk-1", {"health": "healthy"})
    headers = {"Authorization": f"Bearer {TOKEN}"}
    r = c.get("/v1/backbone/entries", headers=headers)
    assert r.status_code == 200
    assert len(r.json()) == 1
    r = c.get("/v1/backbone/entries")
    assert r.status_code == 401


def test_list_limit_cap(monkeypatch):
    headers = _admin_mode(monkeypatch)
    c = _client()
    for i in range(3):
        c.post("/v1/entries", json=_payload(entry_id=f"e-{i}"), headers=headers)
    r = c.get("/v1/entries?limit=2", headers=headers)
    assert r.status_code == 200
    assert len(r.json()) == 2
    r = c.get("/v1/entries?limit=0", headers=headers)
    assert r.status_code == 422
    r = c.get("/v1/entries?limit=501", headers=headers)
    assert r.status_code == 422

    for i in range(3):
        assert c.post(f"/v1/entries/e-{i}/health", json={"health": "degraded"}, headers=headers).status_code == 200
    assert len(c.get("/v1/backbone/entries?limit=2", headers=headers).json()) == 2
    assert c.get("/v1/backbone/entries?limit=501", headers=headers).status_code == 422


def test_health_report_404_for_missing(monkeypatch):
    headers = _admin_mode(monkeypatch)
    c = _client()
    r = c.post("/v1/entries/nope/health", json={"health": "healthy"}, headers=headers)
    assert r.status_code == 404
    r = c.put("/v1/entries/nope", json={k: v for k, v in _payload().items() if k != "entry_id"}, headers=headers)
    # PUT is upsert: creating via PUT is allowed
    assert r.status_code == 200
    r = c.delete("/v1/entries/nope2", headers=headers)
    assert r.status_code == 404
