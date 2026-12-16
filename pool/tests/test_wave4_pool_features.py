"""Tests for Wave 4 features across M2.1, M2.2, M3.1-M3.3, M4.1, and M4.2."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from starlette.testclient import TestClient

import api.server
from api import clash_export_cache
from api.routes_observability import HealthEventStore, record_pool_health_transition
from core.export_selector import SHARE_ALLOW_TAG, SHARE_DENY_TAG
from core.metrics import MetricsCollector
from core.models import EgressType, HealthStatus, ProxyNode
from core.prober import Prober
from core.router import Router
from core.storage import Storage
from core.subscription_registry import SubscriptionJobManager, SubscriptionRegistry
from scripts import reclaim_telemetry_db
from scripts.backbone import check_outbox_cutover


def _setup_sub_registry(tmp_path: Path, monkeypatch, *, extra_slots: int = 0):
    lines = [
        "# Core secrets",
        "SUB12_URL=https://s12.example.test/sub?token=sec12",
        "SUB14_URL=https://s14.example.test/sub?token=sec14",
        "# DISABLED_OLD_20261201 SUB15_URL=https://s15.example.test/sub?token=sec15",
    ]
    for idx in range(20, 20 + extra_slots):
        lines.append(f"SUB{idx}_URL=https://s{idx}.example.test/sub?token=sec{idx}")
    secrets_file = tmp_path / "ip-pool-secrets.env"
    secrets_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

    meta_file = tmp_path / "sub_sources_meta.json"
    slots_file = tmp_path / "sub_slots.json"
    fails_file = tmp_path / "sub_source_fails.json"
    bridge_cfg = tmp_path / "dynamic-sub-bridge.yaml"
    bridge_cfg.write_text("proxies: []\nlisteners: []\n", encoding="utf-8")
    jobs_file = tmp_path / "sub_refresh_jobs.json"
    cron_log = tmp_path / "sub_pool_refresh.log"

    st = Storage(str(tmp_path / "w4.db"))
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
    monkeypatch.setattr(api.server, "SERVICE_TOKENS", {"backbone": "bb-tok", "zcode-hub": "zcode-tok"})
    return {
        "client": TestClient(api.server.app),
        "storage": st,
        "registry": reg,
        "jobs": jobs,
        "secrets_file": secrets_file,
        "meta_file": meta_file,
        "fails_file": fails_file,
    }


def test_refresh_slots_api_validation_command_and_meta_summary(tmp_path, monkeypatch):
    ctx = _setup_sub_registry(tmp_path, monkeypatch)
    try:
        ctx["meta_file"].write_text(
            json.dumps({
                "version": 1,
                "sources": {
                    "12": {"label": "HealthySub", "zero_healthy_streak": 0, "last_healthy_at": "2026-12-16T00:00:00Z"},
                    "14": {"label": "ZeroSub", "zero_healthy_streak": 3, "last_healthy_at": None},
                },
            }),
            encoding="utf-8",
        )
        client = ctx["client"]
        hdrs = {"Authorization": "Bearer admin-tok"}

        listed = client.get("/v1/subscriptions", headers=hdrs)
        assert listed.status_code == 200
        ljson = listed.json()
        assert ljson["summary"]["warning_sources"] == 1  # slot 14 has zero_healthy_streak >= 3
        by_slot = {s["slot"]: s for s in ljson["sources"]}
        assert by_slot[12]["zero_healthy_streak"] == 0
        assert by_slot[12]["last_healthy_at"] == "2026-12-16T00:00:00Z"
        assert by_slot[14]["zero_healthy_streak"] == 3
        assert by_slot[14]["last_healthy_at"] is None

        # Validation failures -> 422
        assert client.post(
            "/v1/subscriptions/refresh",
            json={"target": "overnight", "slots": [12]},
            headers=hdrs,
        ).status_code == 422
        assert client.post(
            "/v1/subscriptions/refresh",
            json={"target": "sub", "slots": [999]},
            headers=hdrs,
        ).status_code == 422
        assert client.post(
            "/v1/subscriptions/refresh",
            json={"target": "sub", "slots": [15]},  # disabled
            headers=hdrs,
        ).status_code == 422
        assert client.post(
            "/v1/subscriptions/refresh",
            json={"target": "sub", "slots": [0]},
            headers=hdrs,
        ).status_code == 422
        assert client.post(
            "/v1/subscriptions/refresh",
            json={"target": "sub", "slots": [True]},
            headers=hdrs,
        ).status_code == 422

        # Command builder appends --slots csv
        cmd, _ = ctx["jobs"]._build_command("sub", slots=[12, 14])
        assert cmd[-4:] == ["-u", str(ctx["jobs"].pool_root / "scripts" / "sub_pool_refresh.py"), "--slots", "12,14"]

        # Valid deduplicated/sorted trigger
        monkeypatch.setattr(
            api.server,
            "_subscription_refresh_cmd_override",
            ([sys.executable, "-c", "print('ok')"], dict(os.environ)),
            raising=False,
        )
        r = client.post(
            "/v1/subscriptions/refresh",
            json={"target": "sub", "slots": [14, 12, 14]},
            headers=hdrs,
        )
        assert r.status_code == 202
        assert r.json()["job"]["slots"] == [12, 14]
        deadline = time.time() + 5.0
        while time.time() < deadline:
            if not client.get("/v1/subscriptions/jobs", headers=hdrs).json()["running"]:
                break
            time.sleep(0.05)
    finally:
        ctx["storage"].close()


def test_subscriptions_hygiene_dry_run_guardrails_and_apply(tmp_path, monkeypatch):
    ctx = _setup_sub_registry(tmp_path, monkeypatch, extra_slots=6)
    try:
        now = time.time()
        old_created = datetime.fromtimestamp(now - 72 * 3600, tz=timezone.utc).isoformat().replace("+00:00", "Z")
        new_created = datetime.fromtimestamp(now - 2 * 3600, tz=timezone.utc).isoformat().replace("+00:00", "Z")
        past_expire = int(now - 3600)

        # Total enabled slots = 2 (12, 14) + 6 (20..25) = 8 enabled
        # Slot 12: permanent 410 + old -> top severity
        # Slot 14: fail_streak=6 + old -> second severity
        # Slot 20: zero_healthy_streak=4 + old -> third severity
        # Slot 21: expired userinfo + old -> fourth severity (with permanent/expired flag!)
        # Slot 22: new import (2h ago) with fail_streak=10 -> skipped_too_new!
        # Slots 23, 24, 25: healthy
        ctx["fails_file"].write_text(json.dumps({"14": 6, "22": 10}), encoding="utf-8")
        ctx["meta_file"].write_text(
            json.dumps({
                "version": 1,
                "sources": {
                    "12": {
                        "label": "Dead410",
                        "created_at": old_created,
                        "last_probe": {"ok": False, "http_status": 410},
                    },
                    "14": {
                        "label": "FailStreak6",
                        "created_at": old_created,
                        "zero_healthy_streak": 1,
                    },
                    "20": {
                        "label": "ZeroHealthy4",
                        "created_at": old_created,
                        "zero_healthy_streak": 4,
                    },
                    "21": {
                        "label": "ExpiredSub",
                        "created_at": old_created,
                        "last_probe": {"ok": False, "http_status": 200, "userinfo": {"expire_ts": past_expire}},
                    },
                    "22": {
                        "label": "BrandNewImport",
                        "created_at": new_created,
                        "zero_healthy_streak": 5,
                    },
                    "23": {"label": "Ok23", "created_at": old_created, "zero_healthy_streak": 0},
                    "24": {"label": "Ok24", "created_at": old_created, "zero_healthy_streak": 0},
                    "25": {"label": "Ok25", "created_at": old_created, "zero_healthy_streak": 0},
                },
            }),
            encoding="utf-8",
        )

        client = ctx["client"]
        hdrs = {"Authorization": "Bearer admin-tok"}

        # Extra unknown field rejected by extra="forbid"
        assert client.post(
            "/v1/subscriptions/hygiene",
            json={"dry_run": True, "bogus": 1},
            headers=hdrs,
        ).status_code == 422

        # With min_remaining_enabled=6 out of 8 enabled -> max_disables = 2!
        # Slot 22 is skipped_too_new; slots 12, 21, 14, 20 qualify -> top 2 would_disable, other 2 skipped_guardrail
        dry = client.post(
            "/v1/subscriptions/hygiene",
            json={
                "dry_run": True,
                "min_fail_streak": 5,
                "min_zero_healthy_streak": 3,
                "min_age_hours": 48,
                "min_remaining_enabled": 6,
            },
            headers=hdrs,
        )
        assert dry.status_code == 200
        djson = dry.json()
        assert djson["dry_run"] is True
        assert djson["evaluated"] == 8
        assert djson["skipped_too_new"] == [22]
        assert djson["disabled_slots"] == []
        assert djson["disabled_count"] == 0
        assert len(djson["would_disable_slots"]) == 2
        assert len(djson["skipped_guardrail"]) == 2
        assert djson["candidate_count"] == 4
        assert djson["remaining_enabled"] == 6
        # Top severity must include permanent_http_410 (12) and plan_expired (21)
        assert set(djson["would_disable_slots"]) == {12, 21}
        assert set(djson["skipped_guardrail"]) == {14, 20}
        # Secrets untouched in dry_run
        assert "\nSUB12_URL=" in ctx["secrets_file"].read_text(encoding="utf-8")

        # Apply mode disables ONLY the guardrail-allowed 2 slots (12 and 21)
        applied = client.post(
            "/v1/subscriptions/hygiene",
            json={
                "dry_run": False,
                "min_fail_streak": 5,
                "min_zero_healthy_streak": 3,
                "min_age_hours": 48,
                "min_remaining_enabled": 6,
            },
            headers=hdrs,
        )
        assert applied.status_code == 200
        ajson = applied.json()
        assert ajson["dry_run"] is False
        assert ajson["disabled_count"] == 2
        assert set(ajson["disabled_slots"]) == {12, 21}
        assert ajson["remaining_enabled"] == 6
        env_text = ctx["secrets_file"].read_text(encoding="utf-8")
        assert "DISABLED_HYGIENE_" in env_text
        assert "SUB12_URL=https://s12.example.test/sub?token=sec12" in env_text  # preserved in comment
        assert "\nSUB14_URL=" in env_text  # protected by guardrail
        assert "\nSUB22_URL=" in env_text  # protected by min_age_hours
        meta_after = json.loads(ctx["meta_file"].read_text(encoding="utf-8"))
        assert "HYGIENE:" in meta_after["sources"]["12"]["disabled_reason"]
    finally:
        ctx["storage"].close()


def test_share_policy_batch_and_selected_nodes_non_secret(tmp_path, monkeypatch):
    st = Storage(str(tmp_path / "m3.db"))
    try:
        st.upsert_node(ProxyNode(
            name="clash-hk-01", host="10.144.144.9", port=3101, region="hongkong",
            egress_type="clash_proxy", tags=["clash", "s12"], status=HealthStatus.HEALTHY.value,
            latency_ms=42.0, fault_domain="fd-hk", exit_ip="203.0.113.11",
        ))
        st.upsert_node(ProxyNode(
            name="gcp-tw-native-v4", host="10.144.144.20", port=443, region="tw",
            egress_type="native_ipv4", tags=["native", "gcp"], status=HealthStatus.HEALTHY.value,
            latency_ms=80.0, fault_domain="gcp-tw", exit_ip="34.81.171.226",
        ))
        rt = Router(st)
        store = HealthEventStore(maxlen=20)
        mc = MetricsCollector(st, health_event_store=store)
        monkeypatch.setattr(api.server, "storage", st)
        monkeypatch.setattr(api.server, "router", rt)
        monkeypatch.setattr(api.server, "metrics_collector", mc)
        monkeypatch.setattr(api.server, "_health_event_store", store, raising=False)
        monkeypatch.setattr(api.server, "API_TOKEN", "")
        monkeypatch.setattr(api.server, "ADMIN_TOKEN", "admin-tok")
        monkeypatch.setattr(api.server, "SERVICE_TOKENS", {"backbone": "bb-tok"})
        monkeypatch.setattr(api.server, "_EXPORT_CLASH_EXCLUDE_NATIVE", True)
        monkeypatch.setattr(api.server, "_clash_export_cache", {}, raising=False)

        client = TestClient(api.server.app)

        # Service token forbidden on batch share-policy
        assert client.post(
            "/v1/nodes/share-policy/batch",
            json={"items": [{"name": "clash-hk-01", "policy": "deny"}]},
            headers={"Authorization": "Bearer bb-tok"},
        ).status_code == 401

        inv_calls = {"n": 0}
        orig_inv = clash_export_cache.invalidate

        def _counting_invalidate(state):
            inv_calls["n"] += 1
            return orig_inv(state)

        monkeypatch.setattr(clash_export_cache, "invalidate", _counting_invalidate)

        # Missing-only batch does NOT invalidate cache
        r_missing = client.post(
            "/v1/nodes/share-policy/batch",
            json={"items": [{"name": "does-not-exist", "policy": "allow"}]},
            headers={"Authorization": "Bearer admin-tok"},
        )
        assert r_missing.status_code == 200
        assert r_missing.json() == {"updated_count": 0, "not_found": ["does-not-exist"], "results": []}
        assert inv_calls["n"] == 0

        # Batch update sets allow on native & deny on clash-hk-01, invalidating ONCE
        r_batch = client.post(
            "/v1/nodes/share-policy/batch",
            json={
                "items": [
                    {"name": "gcp-tw-native-v4", "policy": "allow"},
                    {"name": "clash-hk-01", "policy": "deny"},
                    {"name": "ghost-node", "policy": "auto"},
                ]
            },
            headers={"Authorization": "Bearer admin-tok"},
        )
        assert r_batch.status_code == 200
        bjson = r_batch.json()
        assert bjson["updated_count"] == 2
        assert bjson["not_found"] == ["ghost-node"]
        assert inv_calls["n"] == 1
        assert {r["name"]: r["share_policy"] for r in bjson["results"]} == {
            "gcp-tw-native-v4": "allow",
            "clash-hk-01": "deny",
        }
        assert SHARE_ALLOW_TAG in st.get_node("gcp-tw-native-v4").tags
        assert SHARE_DENY_TAG in st.get_node("clash-hk-01").tags

        # Observability summary exposes non-secret selected_nodes
        summary = client.get("/v1/observability/summary", headers={"Authorization": "Bearer bb-tok"})
        assert summary.status_code == 200
        selected = summary.json()["share_export"]["selected_nodes"]
        assert len(selected) == 1
        item = selected[0]
        assert item["name"] == "gcp-tw-native-v4"
        assert item["region"] == "tw"
        assert item["status"] == "healthy"
        assert item["share_status"] == "alive"
        assert item["share_policy"] == "allow"
        assert item["source"] == "other"
        assert isinstance(item["export_score"], int)
        for secret_key in ("host", "port", "password", "username", "token", "server"):
            assert secret_key not in item
    finally:
        st.close()


def test_prober_health_transition_hook_emits_pool_events(tmp_path):
    st = Storage(str(tmp_path / "prober_hook.db"))
    try:
        node = ProxyNode(
            name="hook-hk-01", host="127.0.0.1", port=25999, region="hk",
            egress_type=EgressType.CLASH_PROXY.value, status=HealthStatus.UNPROBED.value,
        )
        st.upsert_node(node)
        state_holder = SimpleNamespace(_health_event_store=HealthEventStore(maxlen=20))

        # 1. Success transition: unprobed -> healthy
        p = Prober(
            st,
            on_health_transition=lambda ev, res: record_pool_health_transition(state_holder, ev, res),
        )

        class _FakeResp:
            status_code = 200
            text = "ip=203.0.113.55\nloc=HK\n"

        class _FakeClient:
            async def get(self, url):
                return _FakeResp()

        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def _fake_use_client(*args, **kwargs):
            yield _FakeClient()

        p._use_client = _fake_use_client
        res_ok = asyncio.run(p.probe_node(node, retries=0, force=True))
        assert res_ok.success is True

        evs, _ = state_holder._health_event_store.query(source="pool", limit=10)
        assert len(evs) == 1
        assert evs[0]["name"] == "hook-hk-01"
        assert evs[0]["pool_status"] == "healthy"
        assert evs[0]["share_status"] == "alive"

        # 2. Failure transition: healthy -> degraded
        @asynccontextmanager
        async def _fake_fail_client(*args, **kwargs):
            class _Fail:
                async def get(self, url):
                    raise RuntimeError("connect failed https://sub.example.test/sub?token=secret999")
            yield _Fail()

        p._use_client = _fake_fail_client
        healthy_node = st.get_node("hook-hk-01")
        res_fail = asyncio.run(p.probe_node(healthy_node, retries=0, force=True))
        assert res_fail.success is False

        evs2, _ = state_holder._health_event_store.query(source="pool", limit=10)
        assert len(evs2) == 2
        assert evs2[0]["pool_status"] in ("degraded", "dead")
        assert "secret999" not in evs2[0]["reason"]

        # 3. Callback exceptions must never fail probe_node
        def _boom_cb(ev, res):
            raise RuntimeError("callback crash")

        p_safe = Prober(st, on_health_transition=_boom_cb)
        p_safe._use_client = _fake_use_client
        res_safe = asyncio.run(p_safe.probe_node(st.get_node("hook-hk-01"), retries=0, force=True))
        assert res_safe.success is True

        # 4. No-op transition (from_state == to_state) is ignored
        assert record_pool_health_transition(
            state_holder,
            SimpleNamespace(node_name="x", from_state="healthy", to_state="healthy", reason="noop"),
        ) is False
    finally:
        st.close()


def test_admin_token_authorized_on_feedback_bans_and_release_only(tmp_path, monkeypatch):
    st = Storage(str(tmp_path / "auth_bans.db"))
    try:
        st.upsert_node(ProxyNode(
            name="ban-hk-01", host="127.0.0.1", port=25010, region="hk",
            egress_type=EgressType.CLASH_PROXY.value, status=HealthStatus.HEALTHY.value,
            exit_ip="203.0.113.10",
        ))
        st.record_ban(
            service="zcode-hub",
            account="acc-1",
            node_name="ban-hk-01",
            exit_ip="203.0.113.10",
            isp="testisp",
            reason="edge_405_html",
            quarantine_hours=24,
        )
        monkeypatch.setattr(api.server, "storage", st)
        monkeypatch.setattr(api.server, "API_TOKEN", "")
        monkeypatch.setattr(api.server, "ADMIN_TOKEN", "admin-tok")
        monkeypatch.setattr(api.server, "SERVICE_TOKENS", {"zcode-hub": "zcode-tok", "other": "other-tok"})

        client = TestClient(api.server.app)

        # ADMIN_TOKEN can list bans and release quarantines
        bans_admin = client.get("/v1/feedback/bans", headers={"Authorization": "Bearer admin-tok"})
        assert bans_admin.status_code == 200
        assert len(bans_admin.json()) == 1

        # ADMIN_TOKEN must NOT authorize POST /v1/feedback/ban (service-reporting path)
        ban_by_admin = client.post(
            "/v1/feedback/ban",
            json={"service": "zcode-hub", "account": "acc-2", "node_id": "ban-hk-01", "reason": "edge_405_html"},
            headers={"Authorization": "Bearer admin-tok"},
        )
        assert ban_by_admin.status_code == 401

        # Service token still works on /v1/feedback/ban, /v1/feedback/bans, and /release for own service
        ban_by_svc = client.post(
            "/v1/feedback/ban",
            json={"service": "zcode-hub", "account": "acc-2", "node_id": "ban-hk-01", "reason": "edge_405_html"},
            headers={"Authorization": "Bearer zcode-tok"},
        )
        assert ban_by_svc.status_code == 202

        assert client.get(
            "/v1/feedback/bans?service=zcode-hub",
            headers={"Authorization": "Bearer zcode-tok"},
        ).status_code == 200

        # Cross-service release with wrong token rejected
        assert client.post(
            "/v1/feedback/ban/release?service=zcode-hub&node_id=ban-hk-01",
            headers={"Authorization": "Bearer other-tok"},
        ).status_code == 401

        # Release via ADMIN_TOKEN succeeds
        rel_admin = client.post(
            "/v1/feedback/ban/release?service=zcode-hub&node_id=ban-hk-01",
            headers={"Authorization": "Bearer admin-tok"},
        )
        assert rel_admin.status_code == 200
        assert rel_admin.json()["success"] is True

        # Re-ban and release via service token also succeeds
        st.record_ban(
            service="zcode-hub", account="acc-3", node_name="ban-hk-01",
            exit_ip="203.0.113.10", isp="testisp", reason="edge_405_html", quarantine_hours=24,
        )
        rel_svc = client.post(
            "/v1/feedback/ban/release?service=zcode-hub&node_id=ban-hk-01",
            headers={"Authorization": "Bearer zcode-tok"},
        )
        assert rel_svc.status_code == 200
        assert rel_svc.json()["success"] is True
    finally:
        st.close()


def test_telemetry_incremental_vacuum_and_reclaim_script(tmp_path, capsys):
    # 1. Fresh DB enables INCREMENTAL auto_vacuum (= 2) and incremental_vacuum on prune
    db_path = tmp_path / "fresh.db"
    st = Storage(str(db_path))
    try:
        with st._get_telemetry_conn() as tconn:
            av = tconn.execute("PRAGMA auto_vacuum;").fetchone()[0]
            assert av == 2
            old_ts = (datetime.now() - timedelta(days=30)).isoformat()
            tconn.executemany(
                "INSERT INTO probe_history (node_name, success, exit_ip, latency_ms, error, probed_at) VALUES (?, ?, ?, ?, ?, ?)",
                [(f"n-{i}", 0, "1.1.1.1", 100.0, "timeout " + "x" * 200, old_ts) for i in range(500)],
            )
            tconn.executemany(
                "INSERT INTO circuit_events (node_name, from_state, to_state, reason, created_at) VALUES (?, ?, ?, ?, ?)",
                [(f"n-{i}", "healthy", "dead", "err " + "y" * 200, old_ts) for i in range(300)],
            )
        pruned = st.prune_event_tables(keep_days=7)
        assert pruned["probe_history"] == 500
        assert pruned["circuit_events"] == 300
        with st._get_telemetry_conn() as tconn:
            freelist_after = tconn.execute("PRAGMA freelist_count;").fetchone()[0]
            assert freelist_after == 0
    finally:
        st.close()

    # 2. Legacy DB with auto_vacuum=0 and freelist pages -> dry-run preserves, apply converts & shrinks
    legacy_db = tmp_path / "legacy.telemetry.db"
    conn = sqlite3.connect(str(legacy_db))
    conn.execute("CREATE TABLE probe_history (id INTEGER PRIMARY KEY, payload TEXT);")
    conn.executemany("INSERT INTO probe_history (payload) VALUES (?)", [("x" * 500,) for _ in range(1000)])
    conn.execute("DELETE FROM probe_history WHERE id <= 900;")
    conn.commit()
    assert conn.execute("PRAGMA auto_vacuum;").fetchone()[0] == 0
    assert conn.execute("PRAGMA freelist_count;").fetchone()[0] > 0
    conn.close()

    rc_dry = reclaim_telemetry_db.main(["--db", str(legacy_db), "--dry-run"])
    assert rc_dry == 0
    dry_out = json.loads(capsys.readouterr().out)
    assert dry_out["dry_run"] is True
    assert dry_out["before"]["auto_vacuum"] == 0
    assert dry_out["before"]["freelist_count"] > 0
    assert dry_out["after"] is None

    rc_apply = reclaim_telemetry_db.main(["--db", str(legacy_db), "--apply"])
    assert rc_apply == 0
    app_out = json.loads(capsys.readouterr().out)
    assert app_out["applied"] is True
    assert app_out["before"]["quick_check"] == "ok"
    assert app_out["after"]["quick_check"] == "ok"
    assert app_out["after"]["auto_vacuum"] == 2
    assert app_out["after"]["freelist_count"] == 0
    assert app_out["reclaimed_bytes"] > 0

    # Missing DB -> exit 1
    assert reclaim_telemetry_db.main(["--db", str(tmp_path / "missing.db")]) == 1
    capsys.readouterr()


def test_reconcile_min_drift_bytes_and_cutover_query_param(tmp_path, monkeypatch):
    st = Storage(str(tmp_path / "reconcile_min_drift.db"))
    try:
        monkeypatch.setattr(api.server, "storage", st)
        monkeypatch.setattr(api.server, "API_TOKEN", "api-tok")
        monkeypatch.setattr(api.server, "ADMIN_TOKEN", "")
        monkeypatch.setattr(api.server, "SERVICE_TOKENS", {})
        client = TestClient(api.server.app)
        hdrs = {"Authorization": "Bearer api-tok"}

        # Low-traffic day: 31,175B vs 36,369B -> drift_bytes = -5,194, drift_ratio ~ 14.28%
        st.ingest_exit_usage(
            "b-low-1",
            [{"exit_node": "ex-1", "bytes_in": 15000, "bytes_out": 16175, "connections": 1, "entry_id": "hk-1"}],
            date_utc="2026-12-16",
        )
        st.record_gateway_exit_usage(
            [("ex-1", 18000, 18369, 1, "gateway:hk-1")],
            date_utc="2026-12-16",
        )

        # Default min_drift_bytes=0 preserves strict alert=True
        r0 = client.get("/v1/backbone/reconcile?date_utc=2026-12-16&drift_threshold=0.05", headers=hdrs)
        assert r0.status_code == 200
        assert r0.json()["drift_bytes"] == -5194
        assert r0.json()["alert"] is True

        # With min_drift_bytes=65536 noise floor, low-traffic drift is suppressed (alert=False)
        r_floor = client.get(
            "/v1/backbone/reconcile?date_utc=2026-12-16&drift_threshold=0.05&min_drift_bytes=65536",
            headers=hdrs,
        )
        assert r_floor.status_code == 200
        assert r_floor.json()["alert"] is False

        # High-traffic drift >= 65536 still triggers alert=True
        st.ingest_exit_usage(
            "b-high-1",
            [{"exit_node": "ex-1", "bytes_in": 100000, "bytes_out": 100000, "connections": 5, "entry_id": "hk-1"}],
            date_utc="2026-12-17",
        )
        st.record_gateway_exit_usage(
            [("ex-1", 10000, 10000, 1, "gateway:hk-1")],
            date_utc="2026-12-17",
        )
        r_high = client.get(
            "/v1/backbone/reconcile?date_utc=2026-12-17&drift_threshold=0.05&min_drift_bytes=65536",
            headers=hdrs,
        )
        assert r_high.status_code == 200
        assert r_high.json()["alert"] is True
    finally:
        st.close()

    # Verify check_outbox_cutover.py passes min_drift_bytes (default 65536) and records it in report
    seen_queries = []

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            return

        def do_GET(self):
            parsed = urlsplit(self.path)
            if parsed.path == "/health":
                body = json.dumps({
                    "ok": True,
                    "uptime_s": 50 * 3600,
                    "usage_outbox": {"enabled": True, "pending": 0, "quarantined": 0},
                }).encode("utf-8")
            elif parsed.path == "/v1/backbone/reconcile":
                qs = parse_qs(parsed.query)
                seen_queries.append(qs)
                body = json.dumps({
                    "date_utc": (qs.get("date_utc") or [""])[0],
                    "ingress_total_bytes": 31175,
                    "exit_total_bytes": 36369,
                    "drift_bytes": -5194,
                    "drift_ratio": 0.1428,
                    "alert": False,
                }).encode("utf-8")
            else:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{srv.server_port}"
        rc, report = check_outbox_cutover.evaluate_cutover(
            share_health_url=f"{base}/health",
            pool_api_base=base,
            token="",
        )
        assert rc == 0
        assert report["min_drift_bytes"] == 65536
        assert all(q.get("min_drift_bytes") == ["65536"] for q in seen_queries)

        seen_queries.clear()
        rc2, report2 = check_outbox_cutover.evaluate_cutover(
            share_health_url=f"{base}/health",
            pool_api_base=base,
            token="",
            min_drift_bytes=1024,
        )
        assert rc2 == 0
        assert report2["min_drift_bytes"] == 1024
        assert all(q.get("min_drift_bytes") == ["1024"] for q in seen_queries)
    finally:
        srv.shutdown()
        srv.server_close()


def test_hygiene_created_at_legacy_malformed_recent_and_locked_floor(tmp_path, monkeypatch):
    ctx = _setup_sub_registry(tmp_path, monkeypatch, extra_slots=6)
    try:
        now = time.time()
        old_created = datetime.fromtimestamp(now - 72 * 3600, tz=timezone.utc).isoformat().replace("+00:00", "Z")
        new_created = datetime.fromtimestamp(now - 2 * 3600, tz=timezone.utc).isoformat().replace("+00:00", "Z")

        # Enabled slots = 8: 12, 14, 20, 21, 22, 23, 24, 25
        # - Slot 12: legacy (no created_at) with fail_streak=6 -> MUST be eligible & disabled!
        # - Slot 14: malformed created_at with fail_streak=6 -> MUST be protected in skipped_too_new!
        # - Slot 20: recent created_at (2h) with fail_streak=6 -> protected in skipped_too_new!
        # - Slot 21: old created_at with fail_streak=6 -> eligible & disabled!
        # - Slots 22..25: healthy
        ctx["fails_file"].write_text(json.dumps({"12": 6, "14": 6, "20": 6, "21": 6}), encoding="utf-8")
        ctx["meta_file"].write_text(
            json.dumps({
                "version": 1,
                "sources": {
                    "14": {"label": "MalformedCreated", "created_at": "not-an-iso-timestamp"},
                    "20": {"label": "RecentCreated", "created_at": new_created},
                    "21": {"label": "OldCreated", "created_at": old_created},
                },
            }),
            encoding="utf-8",
        )

        # Running probe_all_sources on legacy slot 12 (dead 410) vs healthy 22..25 must NOT fabricate created_at!
        good_yaml = b"proxies:\n  - {name: 'HK-Ok', type: vless, server: 1.1.1.1, port: 443}\n"

        def _hygiene_probe_fetcher(u: str):
            if "s12." in u:
                return 410, {}, b"gone"
            return 200, {}, good_yaml

        ctx["registry"].probe_all_sources(
            ctx["storage"],
            auto_disable_dead=False,
            resolve_dns=False,
            fetcher=_hygiene_probe_fetcher,
            now_ts=now,
        )
        meta_after_probe = json.loads(ctx["meta_file"].read_text(encoding="utf-8"))
        assert meta_after_probe["sources"]["12"].get("created_at") is None

        res = ctx["registry"].evaluate_and_clean_hygiene(
            ctx["storage"],
            dry_run=True,
            min_fail_streak=5,
            min_zero_healthy_streak=3,
            min_age_hours=48,
            min_remaining_enabled=5,
            now_ts=now,
        )
        assert set(res["skipped_too_new"]) == {14, 20}
        assert set(res["would_disable_slots"]) == {12, 21}

        # Verify concurrent delete_source + hygiene apply under _locked() never violates floor
        # Disable 2 healthy slots (24, 25) while hygiene thread awaits lock (min_remaining_enabled=5):
        # 8 - 2 = 6 left, so hygiene can disable at most 1 (leaving >= 5 enabled).
        entered_lock = threading.Event()
        hygiene_result = {}

        def _run_hygiene():
            entered_lock.wait(timeout=2.0)
            hygiene_result["res"] = ctx["registry"].evaluate_and_clean_hygiene(
                ctx["storage"],
                dry_run=False,
                min_fail_streak=5,
                min_zero_healthy_streak=3,
                min_age_hours=48,
                min_remaining_enabled=5,
                now_ts=now,
            )

        t = threading.Thread(target=_run_hygiene, daemon=True)
        with ctx["registry"]._lock:
            entered_lock.set()
            t.start()
            time.sleep(0.05)
            ctx["registry"].delete_source(ctx["storage"], 24, purge=False)
            ctx["registry"].delete_source(ctx["storage"], 25, purge=False)
        t.join(timeout=5.0)
        h = hygiene_result["res"]
        assert h["evaluated"] == 6
        assert h["disabled_count"] == 1
        assert h["remaining_enabled"] == 5
        listed = ctx["registry"].list_sources(ctx["storage"])
        assert listed["summary"]["enabled_sources"] >= 5
    finally:
        ctx["storage"].close()


def test_observability_summary_min_drift_bytes_default_env_and_query(tmp_path, monkeypatch):
    st = Storage(str(tmp_path / "obs_drift.db"))
    try:
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        st.ingest_exit_usage(
            "obs-b1",
            [{"exit_node": "ex-1", "bytes_in": 15000, "bytes_out": 16175, "connections": 1, "entry_id": "hk-1"}],
            date_utc=today,
        )
        st.record_gateway_exit_usage(
            [("ex-1", 18000, 18369, 1, "gateway:hk-1")],
            date_utc=today,
        )
        rt = Router(st)
        store = HealthEventStore(maxlen=10)
        mc = MetricsCollector(st, health_event_store=store)
        monkeypatch.setattr(api.server, "storage", st)
        monkeypatch.setattr(api.server, "router", rt)
        monkeypatch.setattr(api.server, "metrics_collector", mc)
        monkeypatch.setattr(api.server, "_health_event_store", store, raising=False)
        monkeypatch.setattr(api.server, "API_TOKEN", "")
        monkeypatch.setattr(api.server, "ADMIN_TOKEN", "admin-tok")
        monkeypatch.setattr(api.server, "SERVICE_TOKENS", {"backbone": "bb-tok"})
        monkeypatch.delenv("IP_POOL_RECONCILE_MIN_DRIFT_BYTES", raising=False)

        client = TestClient(api.server.app)
        hdrs = {"Authorization": "Bearer bb-tok"}

        # Default floor 65536 suppresses 5,194B drift
        r_default = client.get("/v1/observability/summary", headers=hdrs)
        assert r_default.status_code == 200
        rec_default = r_default.json()["backbone"]["reconcile"]
        assert rec_default["min_drift_bytes"] == 65536
        assert rec_default["alert"] is False

        # Env override IP_POOL_RECONCILE_MIN_DRIFT_BYTES=1024 triggers alert
        monkeypatch.setenv("IP_POOL_RECONCILE_MIN_DRIFT_BYTES", "1024")
        r_env = client.get("/v1/observability/summary", headers=hdrs)
        assert r_env.status_code == 200
        rec_env = r_env.json()["backbone"]["reconcile"]
        assert rec_env["min_drift_bytes"] == 1024
        assert rec_env["alert"] is True

        # Query param overrides env
        r_query = client.get("/v1/observability/summary?min_drift_bytes=8192", headers=hdrs)
        assert r_query.status_code == 200
        rec_query = r_query.json()["backbone"]["reconcile"]
        assert rec_query["min_drift_bytes"] == 8192
        assert rec_query["alert"] is False
    finally:
        st.close()


def test_feedback_bans_rejects_unauthenticated_when_tokens_configured(tmp_path, monkeypatch):
    st = Storage(str(tmp_path / "bans_auth_failclosed.db"))
    try:
        st.upsert_node(ProxyNode(
            name="ban-hk-01", host="127.0.0.1", port=25010, region="hk",
            egress_type=EgressType.CLASH_PROXY.value, status=HealthStatus.HEALTHY.value,
            exit_ip="203.0.113.10",
        ))
        st.record_ban(
            service="zcode-hub", account="acc-1", node_name="ban-hk-01",
            exit_ip="203.0.113.10", isp="testisp", reason="edge_405_html", quarantine_hours=24,
        )
        monkeypatch.setattr(api.server, "storage", st)
        monkeypatch.setattr(api.server, "API_TOKEN", "")
        monkeypatch.setattr(api.server, "ADMIN_TOKEN", "admin-tok")
        monkeypatch.setattr(api.server, "SERVICE_TOKENS", {"zcode-hub": "zcode-tok"})

        client = TestClient(api.server.app)

        # Unauthenticated GET /v1/feedback/bans MUST return 401 (both bare and with ?service=)
        assert client.get("/v1/feedback/bans").status_code == 401
        assert client.get("/v1/feedback/bans?service=zcode-hub").status_code == 401
        assert client.get("/v1/feedback/bans?service=unlisted").status_code == 401
        # Service token without ?service= cannot dump all services' bans
        assert client.get("/v1/feedback/bans", headers={"Authorization": "Bearer zcode-tok"}).status_code == 401
        # Wrong service scope rejected
        assert client.get(
            "/v1/feedback/bans?service=other",
            headers={"Authorization": "Bearer zcode-tok"},
        ).status_code == 401
        # Admin token or matching service token succeeds
        assert client.get("/v1/feedback/bans", headers={"Authorization": "Bearer admin-tok"}).status_code == 200
        assert client.get(
            "/v1/feedback/bans?service=zcode-hub",
            headers={"Authorization": "Bearer zcode-tok"},
        ).status_code == 200

        # Admin-only deployment (SERVICE_TOKENS={}) also blocks unauthenticated GET /v1/feedback/bans
        monkeypatch.setattr(api.server, "SERVICE_TOKENS", {})
        assert client.get("/v1/feedback/bans").status_code == 401
        assert client.get("/v1/feedback/bans", headers={"Authorization": "Bearer admin-tok"}).status_code == 200
    finally:
        st.close()


def test_share_policy_batch_deduplicates_names_last_wins(tmp_path, monkeypatch):
    st = Storage(str(tmp_path / "batch_dedupe.db"))
    try:
        st.upsert_node(ProxyNode(
            name="dup-hk-01", host="10.144.144.9", port=3101, region="hk",
            egress_type="clash_proxy", tags=["clash"], status=HealthStatus.HEALTHY.value,
        ))
        monkeypatch.setattr(api.server, "storage", st)
        monkeypatch.setattr(api.server, "API_TOKEN", "")
        monkeypatch.setattr(api.server, "ADMIN_TOKEN", "admin-tok")
        monkeypatch.setattr(api.server, "SERVICE_TOKENS", {})
        monkeypatch.setattr(api.server, "_clash_export_cache", {}, raising=False)

        client = TestClient(api.server.app)
        res = client.post(
            "/v1/nodes/share-policy/batch",
            json={
                "items": [
                    {"name": "dup-hk-01", "policy": "allow"},
                    {"name": "ghost-node", "policy": "allow"},
                    {"name": "dup-hk-01", "policy": "deny"},
                    {"name": "ghost-node", "policy": "deny"},
                ]
            },
            headers={"Authorization": "Bearer admin-tok"},
        )
        assert res.status_code == 200
        body = res.json()
        assert body["updated_count"] == 1
        assert body["not_found"] == ["ghost-node"]
        assert len(body["results"]) == 1
        assert body["results"][0]["name"] == "dup-hk-01"
        assert body["results"][0]["share_policy"] == "deny"
        node = st.get_node("dup-hk-01")
        assert SHARE_DENY_TAG in node.tags
        assert SHARE_ALLOW_TAG not in node.tags
    finally:
        st.close()


def test_reclaim_telemetry_db_backup_strict_wal_and_after_quick_check(tmp_path, monkeypatch, capsys):
    db_path = tmp_path / "tel.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("CREATE TABLE probe_history (id INTEGER PRIMARY KEY, payload TEXT);")
    conn.executemany("INSERT INTO probe_history (payload) VALUES (?)", [("x" * 300,) for _ in range(200)])
    conn.execute("DELETE FROM probe_history WHERE id <= 150;")
    conn.commit()
    conn.close()

    # 1. --backup-to writes consistent backup before VACUUM
    backup_path = tmp_path / "backups" / "tel.bak.db"
    rc_ok = reclaim_telemetry_db.main([
        "--db", str(db_path),
        "--apply",
        "--backup-to", str(backup_path),
    ])
    assert rc_ok == 0
    out_ok = json.loads(capsys.readouterr().out)
    assert out_ok["backup_path"] == str(backup_path)
    assert backup_path.is_file()
    bconn = sqlite3.connect(str(backup_path))
    assert bconn.execute("SELECT COUNT(*) FROM probe_history").fetchone()[0] == 50
    bconn.close()

    # 2. Locked/busy WAL checkpoint fails closed (exit 1) instead of swallowing OperationalError
    def _fail_wal(_conn):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(reclaim_telemetry_db, "_checkpoint_wal_strict", _fail_wal)
    rc_locked = reclaim_telemetry_db.main(["--db", str(db_path), "--apply"])
    assert rc_locked == 1
    assert "database is locked" in json.loads(capsys.readouterr().out)["error"]

    # 3. Post-VACUUM quick_check failure fails closed (exit 1)
    monkeypatch.undo()
    orig_inspect = reclaim_telemetry_db._inspect_telemetry_db
    calls = {"n": 0}

    def _bad_after_inspect(c, p):
        calls["n"] += 1
        res = orig_inspect(c, p)
        if calls["n"] >= 2:
            res["quick_check"] = "corrupt page 1"
        return res

    monkeypatch.setattr(reclaim_telemetry_db, "_inspect_telemetry_db", _bad_after_inspect)
    rc_bad_qc = reclaim_telemetry_db.main(["--db", str(db_path), "--apply"])
    assert rc_bad_qc == 1
    assert "Post-VACUUM PRAGMA quick_check failed" in json.loads(capsys.readouterr().out)["error"]
