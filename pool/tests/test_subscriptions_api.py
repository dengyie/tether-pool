"""Tests for admin subscription registry, SSRF-safe preflight, probe-all, and job runner."""

from __future__ import annotations

import base64
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from starlette.testclient import TestClient

import api.server
from core.models import HealthStatus, ProxyNode
from core.storage import Storage
from core.subscription_registry import (
    SubscriptionJobManager,
    SubscriptionRegistry,
    preflight_subscription,
    validate_subscription_url,
)


def _setup_sub_app(tmp_path: Path, monkeypatch):
    secrets_file = tmp_path / "ip-pool-secrets.env"
    secrets_file.write_text(
        "# Core secrets\n"
        "IP_POOL_ADMIN_TOKEN=admin-secret-val\n"
        "SUB12_URL=https://alpha.example.test/sub?token=alpha_secret_token_999\n"
        "# DISABLED_DEAD_20261209 SUB14_URL=https://dead.example.test/sub?token=dead_secret_888\n"
        "SUB14_RELAY=HK-RELAY-1\n",
        encoding="utf-8",
    )
    bridge_cfg = tmp_path / "dynamic-sub-bridge.yaml"
    bridge_cfg.write_text(
        "proxies:\n"
        "  - {name: 'SKYWARD-RELAY', type: http, server: 1.2.3.4, port: 443}\n"
        "  - {name: 's12-HK-01', type: vless, server: 2.3.4.5, port: 443}\n"
        "listeners: []\n",
        encoding="utf-8",
    )
    meta_file = tmp_path / "sub_sources_meta.json"
    slots_file = tmp_path / "sub_slots.json"
    slots_file.write_text(
        json.dumps({"version": 1, "next_seq": 2, "slots": {"s12-HK-01": {"port": 25947, "seq": 0}}}),
        encoding="utf-8",
    )
    fails_file = tmp_path / "sub_source_fails.json"
    fails_file.write_text(json.dumps({"12": 1}), encoding="utf-8")
    jobs_file = tmp_path / "sub_refresh_jobs.json"
    cron_log = tmp_path / "sub_pool_refresh.log"
    cron_log.write_text(
        "starting refresh\n"
        "fetching https://alpha.example.test/api/v1/client/subscribe?token=topsecret123 failed\n",
        encoding="utf-8",
    )

    st = Storage(str(tmp_path / "sub_api.db"))
    st.upsert_node(
        ProxyNode(
            name="clash-25947-sub-000",
            host="127.0.0.1",
            port=25947,
            protocol="socks5h",
            region="hk",
            egress_type="clash_proxy",
            tags=["clash", "bridge", "sub", "s12", "vless"],
            status=HealthStatus.HEALTHY.value,
            latency_ms=42.5,
        )
    )

    reg = SubscriptionRegistry(
        secrets_file=secrets_file,
        meta_file=meta_file,
        slots_file=slots_file,
        fails_file=fails_file,
        bridge_cfg=bridge_cfg,
        backup_dir=tmp_path / "backups",
    )
    jobs = SubscriptionJobManager(
        jobs_file=jobs_file,
        cron_log_file=cron_log,
        secrets_file=secrets_file,
    )

    monkeypatch.setattr(api.server, "storage", st)
    monkeypatch.setattr(api.server, "subscription_registry", reg, raising=False)
    monkeypatch.setattr(api.server, "subscription_jobs", jobs, raising=False)
    monkeypatch.setattr(api.server, "_SUBSCRIPTION_RESOLVE_DNS", False, raising=False)
    monkeypatch.setattr(api.server, "API_TOKEN", "")
    monkeypatch.setattr(api.server, "ADMIN_TOKEN", "admin-tok")
    monkeypatch.setattr(api.server, "SERVICE_TOKENS", {"backbone": "bb-tok"})

    return {
        "client": TestClient(api.server.app),
        "storage": st,
        "registry": reg,
        "jobs": jobs,
        "secrets_file": secrets_file,
        "fails_file": fails_file,
        "meta_file": meta_file,
    }


def test_subscription_routes_require_admin_not_service_token(tmp_path, monkeypatch):
    ctx = _setup_sub_app(tmp_path, monkeypatch)
    client = ctx["client"]

    assert client.get("/v1/subscriptions").status_code == 401
    assert (
        client.get("/v1/subscriptions", headers={"Authorization": "Bearer bb-tok"}).status_code
        == 401
    )
    assert (
        client.post(
            "/v1/subscriptions/refresh",
            json={"target": "sub"},
            headers={"Authorization": "Bearer bb-tok"},
        ).status_code
        == 401
    )

    res = client.get("/v1/subscriptions", headers={"Authorization": "Bearer admin-tok"})
    assert res.status_code == 200
    body = res.json()
    assert res.headers.get("X-Contract-Version") == "subscriptions.v1"
    assert body["summary"]["total_sources"] == 2
    assert body["summary"]["enabled_sources"] == 1
    assert body["available_relays"] == ["SKYWARD-RELAY"]
    # Raw URL secret must NEVER leak in HTTP response.
    raw_text = json.dumps(body, ensure_ascii=False)
    assert "alpha_secret_token_999" not in raw_text
    assert "dead_secret_888" not in raw_text
    assert "••••#" in raw_text
    ctx["storage"].close()


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://127.0.0.1:9100/v1/stats",
        "http://localhost/admin",
        "http://10.144.144.1/secrets",
        "http://169.254.169.254/latest/meta-data/",
        "http://100.64.0.5/internal",
        "http://[::1]:8080/test",
        "file:///etc/ip-pool-secrets.env",
        "https://sub.example.test/ok\nEXTRA_KEY=bad",
    ],
)
def test_ssrf_and_url_injection_blocked(bad_url):
    from core.subscription_registry import SubscriptionError

    with pytest.raises(SubscriptionError):
        validate_subscription_url(bad_url, resolve_dns=True)


def test_ssrf_redirect_to_loopback_blocked(monkeypatch):
    from core.subscription_registry import SubscriptionError

    monkeypatch.setattr(
        "core.subscription_registry.socket.getaddrinfo",
        lambda host, *args, **kwargs: (
            [(2, 1, 6, "", ("93.184.216.34", 443))]
            if "public.example.test" in str(host)
            else [(2, 1, 6, "", ("127.0.0.1", 9100))]
        ),
    )

    class _FakeResp:
        status = 302
        headers = {"Location": "http://127.0.0.1:9100/v1/nodes"}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, n=-1):
            return b""

    req = urllib.request.Request("https://public.example.test/sub?token=abc")
    setattr(req, "_ssrf_hops", 0)
    from core.subscription_registry import _SafeRedirectHandler

    handler = _SafeRedirectHandler(resolve_dns=True)
    with pytest.raises(SubscriptionError, match="blocked non-public"):
        handler.redirect_request(
            req,
            _FakeResp(),
            302,
            "Found",
            {"Location": "http://127.0.0.1:9100/v1/nodes"},
            "http://127.0.0.1:9100/v1/nodes",
        )


def test_preflight_parses_clash_yaml_and_base64_and_userinfo(tmp_path, monkeypatch):
    ctx = _setup_sub_app(tmp_path, monkeypatch)
    client = ctx["client"]

    yaml_payload = (
        "proxies:\n"
        "  - {name: '🇭🇰 香港 01', type: vless, server: 1.2.3.4, port: 443, uuid: u1}\n"
        "  - {name: '🇯🇵 日本 02', type: trojan, server: 1.2.3.5, port: 443, password: p1}\n"
        "  - {name: '剩余流量：120 GB', type: trojan, server: 1.2.3.4, port: 1000}\n"
        "  - {name: 'InvalidLocal', type: socks5, server: 127.0.0.1, port: 1}\n"
    ).encode("utf-8")

    monkeypatch.setattr(
        api.server,
        "_subscription_preflight_fetcher",
        lambda u: (
            200,
            {"Subscription-Userinfo": "upload=100; download=400; total=2000; expire=1893456000"},
            yaml_payload,
        ),
        raising=False,
    )

    res = client.post(
        "/v1/subscriptions/preflight",
        json={"url": "https://alpha.example.test/sub?token=alpha_secret_token_999"},
        headers={"Authorization": "Bearer admin-tok"},
    )
    assert res.status_code == 200
    data = res.json()
    assert data["ok"] is True
    assert data["format"] == "clash_yaml"
    assert data["valid_count"] == 2
    assert data["filtered_info_count"] == 1
    assert data["filtered_junk_count"] == 1
    assert data["duplicate_of"] == 12
    assert data["protocols"] == {"trojan": 1, "vless": 1}
    assert data["regions"] == {"hk": 1, "jp": 1}
    assert data["userinfo"]["remaining_bytes"] == 1500
    assert "alpha_secret_token_999" not in res.text

    # Also test Base64 URI list decoding + 410 dead link directly
    uris = (
        "trojan://pass1@1.2.3.4:443?sni=a.test#🇸🇬 SG-01\n"
        "hysteria2://pass2@1.2.3.5:8443?sni=b.test#🇺🇸 US-02\n"
        "trojan://x@1.2.3.6:443#套餐到期：2027-01-01\n"
    )
    b64_bytes = base64.b64encode(uris.encode("utf-8"))
    b64_res = preflight_subscription(
        "https://vendor.example.test/b64?token=secret_b64",
        resolve_dns=False,
        fetcher=lambda u: (200, {}, b64_bytes),
    )
    assert b64_res["ok"] is True
    assert b64_res["format"] == "base64_uri"
    assert b64_res["valid_count"] == 2
    assert b64_res["filtered_info_count"] == 1
    assert b64_res["regions"] == {"sg": 1, "us-west": 1}

    dead_res = preflight_subscription(
        "https://dead2.example.test/sub?token=abc",
        resolve_dns=False,
        fetcher=lambda u: (410, {}, b"gone"),
    )
    assert dead_res["ok"] is False
    assert dead_res["http_status"] == 410


def test_subscription_crud_monotonic_slot_rotation_and_purge(tmp_path, monkeypatch):
    ctx = _setup_sub_app(tmp_path, monkeypatch)
    client = ctx["client"]
    secrets_file = ctx["secrets_file"]
    hdrs = {"Authorization": "Bearer admin-tok"}

    # Monotonic slot: SUB12 & SUB14 exist -> next slot MUST be 15 (no reuse of disabled SUB14)
    add_res = client.post(
        "/v1/subscriptions",
        json={
            "url": "https://newsub.example.test/api/sub?token=super_secret_new_111",
            "label": "NewVendor",
            "notes": "APAC ISP",
            "relay": "SKYWARD-RELAY",
            "region_override": "jp",
            "enabled": True,
        },
        headers=hdrs,
    )
    assert add_res.status_code == 201
    created = add_res.json()["source"]
    assert created["slot"] == 15
    assert created["env_key"] == "SUB15_URL"
    assert created["label"] == "NewVendor"
    assert created["relay"] == "SKYWARD-RELAY"
    assert created["region_override"] == "jp"
    assert "super_secret_new_111" not in add_res.text

    env_text = secrets_file.read_text(encoding="utf-8")
    assert "SUB15_URL=https://newsub.example.test/api/sub?token=super_secret_new_111" in env_text
    assert "SUB15_RELAY=SKYWARD-RELAY" in env_text
    assert list((tmp_path / "backups").glob("ip-pool-secrets.env.*"))

    # Duplicate URL rejected with 409
    dup_res = client.post(
        "/v1/subscriptions",
        json={"url": "https://newsub.example.test/api/sub?token=super_secret_new_111"},
        headers=hdrs,
    )
    assert dup_res.status_code == 409

    # Disable SUB15 -> comments out both _URL and _RELAY
    dis_res = client.patch("/v1/subscriptions/15", json={"enabled": False}, headers=hdrs)
    assert dis_res.status_code == 200
    assert dis_res.json()["source"]["enabled"] is False
    env_after_dis = secrets_file.read_text(encoding="utf-8")
    assert "DISABLED_WEB_" in env_after_dis
    assert "\nSUB15_URL=" not in env_after_dis

    # Rotate SUB12 URL -> clears fail streak for slot 12
    assert json.loads(ctx["fails_file"].read_text(encoding="utf-8")).get("12") == 1
    rot_res = client.patch(
        "/v1/subscriptions/12",
        json={"url": "https://alpha2.example.test/sub?token=rotated_tok_222", "label": "AlphaV2"},
        headers=hdrs,
    )
    assert rot_res.status_code == 200
    assert rot_res.json()["source"]["fail_streak"] == 0
    assert "rotated_tok_222" not in rot_res.text

    # Soft delete and purge SUB15
    del_res = client.delete("/v1/subscriptions/15?purge=true", headers=hdrs)
    assert del_res.status_code == 200
    assert del_res.json()["purged"] is True
    assert "SUB15_URL" not in secrets_file.read_text(encoding="utf-8")


def test_probe_all_auto_disables_dead_and_expired_sources(tmp_path, monkeypatch):
    ctx = _setup_sub_app(tmp_path, monkeypatch)
    client = ctx["client"]
    hdrs = {"Authorization": "Bearer admin-tok"}

    # Add two more enabled slots: slot 15 (dead 410) and slot 16 (expired userinfo)
    client.post(
        "/v1/subscriptions",
        json={"url": "https://dead410.example.test/sub?token=t410", "label": "Dead410"},
        headers=hdrs,
    )
    client.post(
        "/v1/subscriptions",
        json={"url": "https://expired.example.test/sub?token=texp", "label": "ExpiredPlan"},
        headers=hdrs,
    )

    good_yaml = b"proxies:\n  - {name: 'HK-Good', type: vless, server: 1.1.1.1, port: 443}\n"
    past_expire = int(time.time()) - 3600

    def _batch_fetcher(u: str):
        if "dead410" in u:
            return 410, {}, b"frozen"
        if "expired" in u:
            return 200, {"Subscription-Userinfo": f"upload=1; download=1; total=100; expire={past_expire}"}, good_yaml
        return 200, {"Subscription-Userinfo": f"upload=1; download=1; total=1000; expire={int(time.time()) + 86400}"}, good_yaml

    monkeypatch.setattr(api.server, "_subscription_preflight_fetcher", _batch_fetcher, raising=False)

    res = client.post(
        "/v1/subscriptions/probe-all",
        json={"auto_disable_dead": True},
        headers=hdrs,
    )
    assert res.status_code == 200
    body = res.json()
    assert body["probed"] == 3
    assert body["ok_count"] == 1
    assert body["failed_count"] == 2
    assert body["dead_slots"] == [15]
    assert body["expired_slots"] == [16]
    assert body["auto_disabled_slots"] == [15, 16]

    env_text = ctx["secrets_file"].read_text(encoding="utf-8")
    assert "DISABLED_AUTO_" in env_text
    assert "\nSUB12_URL=" in env_text


def test_single_flight_refresh_job_and_redacted_logs(tmp_path, monkeypatch):
    ctx = _setup_sub_app(tmp_path, monkeypatch)
    client = ctx["client"]
    hdrs = {"Authorization": "Bearer admin-tok"}

    script = (
        "import time, sys; "
        "print('fetching https://vendor.example.test/sub?token=leak_me_not_123'); "
        "sys.stdout.flush(); "
        "time.sleep(0.25); "
        "print('deployed ok')"
    )
    monkeypatch.setattr(
        api.server,
        "_subscription_refresh_cmd_override",
        ([sys.executable, "-c", script], dict(os.environ)),
        raising=False,
    )

    r1 = client.post("/v1/subscriptions/refresh", json={"target": "sub"}, headers=hdrs)
    assert r1.status_code == 202
    assert r1.json()["job"]["status"] == "running"

    r2 = client.post("/v1/subscriptions/refresh", json={"target": "sub"}, headers=hdrs)
    assert r2.status_code == 409

    deadline = time.time() + 5.0
    final_jobs = None
    while time.time() < deadline:
        jr = client.get("/v1/subscriptions/jobs", headers=hdrs)
        assert jr.status_code == 200
        final_jobs = jr.json()
        if not final_jobs["running"]:
            break
        time.sleep(0.05)

    assert final_jobs is not None
    assert final_jobs["running"] is False
    latest = final_jobs["jobs"][0]
    assert latest["status"] == "succeeded"
    joined = "\n".join(latest["log_lines"])
    assert "leak_me_not_123" not in joined
    assert "vendor.example.test/***" in joined
    assert "topsecret123" not in "\n".join(final_jobs["cron_log_tail"])


def test_sub_pool_refresh_merges_meta_region_overrides(tmp_path, monkeypatch):
    pytest.importorskip("fcntl")
    scripts_dir = Path(__file__).resolve().parents[1] / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    import sub_pool_refresh as spr

    meta_path = tmp_path / "sub_sources_meta.json"
    meta_path.write_text(
        json.dumps({"version": 1, "sources": {"39": {"region_override": "sg"}, "35": {"region_override": "-"}}}),
        encoding="utf-8",
    )
    orig = dict(spr.SOURCE_REGION_OVERRIDE)
    try:
        merged = spr.merge_meta_region_overrides(meta_path)
        assert merged.get("s39") == "sg"
        assert "s35" not in merged
    finally:
        spr.SOURCE_REGION_OVERRIDE.clear()
        spr.SOURCE_REGION_OVERRIDE.update(orig)


def test_subscription_job_manager_runs_sub_refresh_unbuffered(tmp_path):
    from core.subscription_registry import SubscriptionJobManager

    mgr = SubscriptionJobManager(
        jobs_file=tmp_path / "jobs.json",
        cron_log_file=tmp_path / "cron.log",
        secrets_file=tmp_path / "secrets.env",
    )
    cmd, _env = mgr._build_command("sub")
    assert cmd[-2:] == ["-u", str(mgr.pool_root / "scripts" / "sub_pool_refresh.py")]
