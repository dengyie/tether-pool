"""Tests for Wave 3 share governance APIs, export telemetry, and deploy_pool."""

import io
import tarfile
from pathlib import Path

from starlette.testclient import TestClient

import api.server
from core.export_selector import SHARE_ALLOW_TAG, SHARE_DENY_TAG
from core.models import HealthStatus, ProxyNode
from core.router import Router
from core.storage import Storage
from scripts import deploy_pool


def _setup_app(tmp_path, monkeypatch, nodes):
    db_path = tmp_path / "gov.db"
    st = Storage(str(db_path))
    for n in nodes:
        st.upsert_node(n)
    rt = Router(st)
    monkeypatch.setattr(api.server, "storage", st)
    monkeypatch.setattr(api.server, "router", rt)
    monkeypatch.setattr(api.server, "API_TOKEN", "api-tok")
    monkeypatch.setattr(api.server, "ADMIN_TOKEN", "admin-tok")
    monkeypatch.setattr(api.server, "SERVICE_TOKENS", {"backbone": "bb-tok"})
    monkeypatch.setattr(api.server, "_EXPORT_RELAY_HOST", "10.144.144.32")
    monkeypatch.setattr(api.server, "_EXPORT_RELAY_PORT", 9101)
    monkeypatch.setattr(api.server, "_EXPORT_SECRET", "gov-export-secret-0123456789abcdef")
    monkeypatch.setattr(api.server, "_EXPORT_CLASH_EXCLUDE_NATIVE", True)
    monkeypatch.setattr(api.server, "_clash_export_cache", {}, raising=False)
    return st, TestClient(api.server.app)


def test_share_policy_admin_toggle_and_cache_invalidation(tmp_path, monkeypatch):
    nat = ProxyNode(
        name="gcp-tw-native-v4",
        host="10.144.144.20",
        port=443,
        region="tw",
        egress_type="native_ipv4",
        tags=["native", "gcp"],
        status=HealthStatus.HEALTHY.value,
        latency_ms=80.0,
        fault_domain="gcp-tw",
        exit_ip="34.81.171.226",
    )
    clash = ProxyNode(
        name="clash-jp-01",
        host="10.144.144.9",
        port=3101,
        region="jp",
        egress_type="clash_proxy",
        tags=["clash"],
        status=HealthStatus.HEALTHY.value,
        latency_ms=110.0,
        fault_domain="fd-jp",
        exit_ip="203.0.113.10",
    )
    _, client = _setup_app(tmp_path, monkeypatch, [nat, clash])

    # Backbone service token cannot mutate /v1/nodes/{name}/share-policy (admin only)
    unauth = client.post(
        "/v1/nodes/gcp-tw-native-v4/share-policy",
        json={"policy": "allow"},
        headers={"Authorization": "Bearer bb-tok"},
    )
    assert unauth.status_code == 401

    # Validation & missing node checks
    bad_val = client.post(
        "/v1/nodes/gcp-tw-native-v4/share-policy",
        json={"policy": "bogus"},
        headers={"Authorization": "Bearer admin-tok"},
    )
    assert bad_val.status_code == 422

    missing = client.post(
        "/v1/nodes/nonexistent/share-policy",
        json={"policy": "allow"},
        headers={"Authorization": "Bearer admin-tok"},
    )
    assert missing.status_code == 404

    # Cold share-mode export excludes native node initially
    r0 = client.get(
        "/v1/export/clash?mode=share&service=backbone",
        headers={"Authorization": "Bearer bb-tok"},
    )
    assert r0.status_code == 200
    assert [p["name"] for p in r0.json()["proxies"]] == ["clash-jp-01"]
    assert r0.json()["proxies"][0]["status"] == "healthy"
    assert r0.json()["proxies"][0]["latency_ms"] == 110.0

    # Admin sets gcp-tw-native-v4 -> allow: invalidates cache immediately
    allow_resp = client.post(
        "/v1/nodes/gcp-tw-native-v4/share-policy",
        json={"policy": "allow"},
        headers={"Authorization": "Bearer admin-tok"},
    )
    assert allow_resp.status_code == 200
    body = allow_resp.json()
    assert body["policy"] == "allow"
    assert SHARE_ALLOW_TAG in body["tags"]
    assert body["shareable_share_mode"] is True

    r1 = client.get(
        "/v1/export/clash?mode=share&service=backbone",
        headers={"Authorization": "Bearer bb-tok"},
    )
    assert r1.status_code == 200
    assert {p["name"] for p in r1.json()["proxies"]} == {"gcp-tw-native-v4", "clash-jp-01"}

    # Admin sets clash-jp-01 -> deny, then auto
    deny_resp = client.post(
        "/v1/nodes/clash-jp-01/share-policy",
        json={"policy": "deny"},
        headers={"Authorization": "Bearer admin-tok"},
    )
    assert deny_resp.status_code == 200
    assert SHARE_DENY_TAG in deny_resp.json()["tags"]
    assert deny_resp.json()["shareable_share_mode"] is False

    summary = client.get(
        "/v1/export/clash/share-summary?service=backbone",
        headers={"Authorization": "Bearer bb-tok"},
    )
    assert summary.status_code == 200
    sjson = summary.json()
    assert sjson["count"] == 1
    assert sjson["share_allow_nodes"] == ["gcp-tw-native-v4"]
    assert sjson["share_deny_nodes"] == ["clash-jp-01"]
    assert sjson["regions"] == {"tw": 1}
    member = sjson["members"][0]
    assert member["name"] == "gcp-tw-native-v4"
    assert member["latency_ms"] == 80.0
    assert "password" not in member
    assert "username" not in member
    assert "server" not in member
    assert "port" not in member

    auto_resp = client.post(
        "/v1/nodes/clash-jp-01/share-policy",
        json={"policy": "auto"},
        headers={"Authorization": "Bearer admin-tok"},
    )
    assert auto_resp.status_code == 200
    assert SHARE_DENY_TAG not in auto_resp.json()["tags"]
    assert auto_resp.json()["shareable_share_mode"] is True


def test_share_summary_fail_closed_auth(tmp_path, monkeypatch):
    clash = ProxyNode(
        name="clash-jp-auth-01",
        host="10.144.144.9",
        port=3101,
        region="jp",
        egress_type="clash_proxy",
        tags=["clash", "s8"],
        status=HealthStatus.HEALTHY.value,
        latency_ms=90.0,
        fault_domain="fd-jp",
        exit_ip="203.0.113.20",
    )
    st, client = _setup_app(tmp_path, monkeypatch, [clash])
    try:
        monkeypatch.setattr(api.server, "API_TOKEN", "")
        monkeypatch.setattr(api.server, "ADMIN_TOKEN", "admin-tok")
        monkeypatch.setattr(
            api.server,
            "SERVICE_TOKENS",
            {"backbone": "bb-tok", "other": "other-tok"},
        )

        # Anonymous, wrong token, and non-backbone service token all fail closed with 401
        assert client.get("/v1/export/clash/share-summary").status_code == 401
        assert client.get("/v1/export/clash/share-summary?service=backbone").status_code == 401
        assert client.get(
            "/v1/export/clash/share-summary",
            headers={"Authorization": "Bearer wrong-token"},
        ).status_code == 401
        assert client.get(
            "/v1/export/clash/share-summary",
            headers={"Authorization": "Bearer other-tok"},
        ).status_code == 401

        # ADMIN_TOKEN accepted with and without ?service=backbone
        r_admin_bare = client.get(
            "/v1/export/clash/share-summary",
            headers={"Authorization": "Bearer admin-tok"},
        )
        assert r_admin_bare.status_code == 200
        assert r_admin_bare.json()["count"] == 1

        r_admin_svc = client.get(
            "/v1/export/clash/share-summary?service=backbone",
            headers={"Authorization": "Bearer admin-tok"},
        )
        assert r_admin_svc.status_code == 200
        assert r_admin_svc.json()["count"] == 1

        # SERVICE_TOKENS["backbone"] accepted
        r_bb = client.get(
            "/v1/export/clash/share-summary",
            headers={"Authorization": "Bearer bb-tok"},
        )
        assert r_bb.status_code == 200
        assert r_bb.json()["count"] == 1

        # Empty token configuration fails closed with 503
        monkeypatch.setattr(api.server, "API_TOKEN", "")
        monkeypatch.setattr(api.server, "ADMIN_TOKEN", "")
        monkeypatch.setattr(api.server, "SERVICE_TOKENS", {})
        assert client.get("/v1/export/clash/share-summary").status_code == 503
    finally:
        st.close()


def test_deploy_pool_build_archive_is_clean_and_safe():
    repo_root = Path(__file__).resolve().parents[2]
    if not (repo_root / ".git").exists() or not (repo_root / "pool").is_dir():
        return
    raw, count, skipped, sha = deploy_pool.build_archive(repo_root)
    assert count > 50
    assert len(sha) == 40
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as tf:
        names = {m.name for m in tf.getmembers()}
        assert "api/server.py" in names
        assert "config/nodes.yaml" not in names
        assert "config/node_groups.yaml" not in names
        assert ".env" not in names
        for m in tf.getmembers():
            if m.name.endswith(".sh"):
                assert m.mode & 0o111 == 0o111
            if m.name.endswith(".py") or m.name.endswith(".sh"):
                data = tf.extractfile(m).read()
                assert b"\r" not in data, f"CR found in {m.name}"
