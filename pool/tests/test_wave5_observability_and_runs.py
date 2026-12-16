"""Tests for Wave 5 / M7 observability, trends, structured refresh runs & hygiene CLI."""

from __future__ import annotations

import json
import math
import os
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

import api.server
from api import routes_observability
from api.routes_observability import HealthEventStore
from core.backbone_models import EntryCreate, EntryHealthReport
from core.backbone_p2_models import LatencySampleInput
from core.export_selector import SHARE_ALLOW_TAG, SHARE_DENY_TAG
from core.metrics import MetricsCollector
from core.models import EgressType, HealthStatus, ProxyNode
from core.router import Router
from core.storage import Storage
from core.subscription_registry import SubscriptionJobManager, SubscriptionRegistry

POOL_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = POOL_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import sub_hygiene_cli  # noqa: E402


def _setup_obs_app(tmp_path: Path, monkeypatch, nodes):
    db_path = tmp_path / "wave5_obs.db"
    st = Storage(str(db_path))
    for node in nodes:
        st.upsert_node(node)
    rt = Router(st)
    store = HealthEventStore(maxlen=50)
    mc = MetricsCollector(st, health_event_store=store)

    reg = SubscriptionRegistry(
        secrets_file=tmp_path / "ip-pool-secrets.env",
        meta_file=tmp_path / "sub_sources_meta.json",
        slots_file=tmp_path / "sub_slots.json",
        fails_file=tmp_path / "sub_source_fails.json",
    )
    jobs = SubscriptionJobManager(
        jobs_file=tmp_path / "sub_refresh_jobs.json",
        runs_file=tmp_path / "sub_refresh_runs.jsonl",
        cron_log_file=tmp_path / "sub_pool_refresh.log",
        secrets_file=tmp_path / "ip-pool-secrets.env",
    )

    monkeypatch.setattr(api.server, "storage", st)
    monkeypatch.setattr(api.server, "router", rt)
    monkeypatch.setattr(api.server, "metrics_collector", mc)
    monkeypatch.setattr(api.server, "_health_event_store", store, raising=False)
    monkeypatch.setattr(api.server, "subscription_registry", reg, raising=False)
    monkeypatch.setattr(api.server, "subscription_jobs", jobs, raising=False)
    monkeypatch.setattr(api.server, "API_TOKEN", "api-tok-w5")
    monkeypatch.setattr(api.server, "ADMIN_TOKEN", "admin-tok-w5")
    monkeypatch.setattr(api.server, "SERVICE_TOKENS", {"backbone": "bb-tok-w5", "zcode-hub": "zcode-tok-w5"})
    monkeypatch.setattr(api.server, "_clash_export_cache", {}, raising=False)
    with routes_observability._TRENDS_CACHE_LOCK:
        routes_observability._TRENDS_CACHE.clear()
    return st, reg, jobs, TestClient(api.server.app)


def test_observability_nodes_auth_filters_presets_sort_pagination_and_zero_secrets(tmp_path, monkeypatch):
    nodes = [
        ProxyNode(
            name="clash-25947-sub-000",
            host="10.99.88.77",
            port=25947,
            region="hongkong",
            egress_type=EgressType.CLASH_PROXY.value,
            tags=["clash", "sub", "s12", SHARE_ALLOW_TAG],
            status=HealthStatus.HEALTHY.value,
            circuit_state=HealthStatus.HEALTHY.value,
            quality_score=92,
            latency_ms=42.5,
            consecutive_failures=0,
            exit_ip="203.0.113.11",
            fault_domain="fd-hk-sub",
            relay_mode="direct_only",
            last_probed_at="2026-12-16T10:00:00",
            last_probe_error="previous timeout https://sub.example.test/sub?token=SECRET_TOK_111",
        ),
        ProxyNode(
            name="clash-25948-sub-001",
            host="10.99.88.78",
            port=25948,
            region="jp",
            egress_type=EgressType.CLASH_PROXY.value,
            tags=["clash", "sub", "s14", SHARE_DENY_TAG],
            status=HealthStatus.DEGRADED.value,
            quality_score=55,
            latency_ms=280.4,
            consecutive_failures=3,
            exit_ip="203.0.113.14",
            fault_domain="fd-jp-sub",
            last_probed_at="2026-12-16T09:50:00",
            last_probe_error="502 bad gateway",
        ),
        ProxyNode(
            name="home-us-res-01",
            host="198.51.100.50",
            port=1080,
            region="us-west",
            egress_type=EgressType.NATIVE_IPV4.value,
            tags=["home", "residential"],
            tier="premium",
            status=HealthStatus.HEALTHY.value,
            quality_score=96,
            latency_ms=35.1,
            consecutive_failures=0,
            exit_ip="198.51.100.50",
            fault_domain="fd-home-us",
        ),
        ProxyNode(
            name="manual-sg-disabled",
            host="192.0.2.20",
            port=2080,
            region="singapore",
            egress_type=EgressType.NATIVE_IPV4.value,
            tags=["manual"],
            status=HealthStatus.DISABLED.value,
            quality_score=40,
            latency_ms=None,
            consecutive_failures=1,
            exit_ip="192.0.2.20",
            fault_domain="fd-sg-man",
        ),
        ProxyNode(
            name="skyward-de-ho",
            host="10.99.88.79",
            port=25501,
            region="de",
            egress_type=EgressType.CLASH_PROXY.value,
            tags=["skyward"],
            status=HealthStatus.HALF_OPEN.value,
            quality_score=64,
            latency_ms=110.0,
            consecutive_failures=2,
            exit_ip="203.0.113.99",
            fault_domain="fd-de-sky",
        ),
        ProxyNode(
            name="native-gb-dead",
            host="192.0.2.30",
            port=443,
            region="gb",
            egress_type=EgressType.NATIVE_IPV4.value,
            tags=["native"],
            status=HealthStatus.DEAD.value,
            quality_score=10,
            latency_ms=None,
            consecutive_failures=7,
            exit_ip="192.0.2.30",
            fault_domain="fd-gb-dead",
        ),
    ]
    st, reg, _jobs, client = _setup_obs_app(tmp_path, monkeypatch, nodes)
    try:
        with st._get_conn() as conn:
            conn.execute(
                "UPDATE nodes SET last_probe_error = ? WHERE name = ?",
                ("previous timeout https://sub.example.test/sub?token=SECRET_TOK_111", "clash-25947-sub-000"),
            )
            conn.execute(
                "UPDATE nodes SET last_probe_error = ? WHERE name = ?",
                ("502 bad gateway", "clash-25948-sub-001"),
            )
        reg.slots_file.write_text(
            json.dumps({
                "version": 1,
                "next_seq": 2,
                "slots": {
                    "s12-HK-VIP-01": {"port": 25947, "seq": 0},
                    "s14-JP-Line-02": {"port": 25948, "seq": 1},
                },
            }),
            encoding="utf-8",
        )
        st.batch_save_allocations([
            ("svc-alpha", "acc-1", "clash-25947-sub-000", "2026-12-16T01:00:00"),
            ("svc-alpha", "acc-2", "clash-25947-sub-000", "2026-12-16T01:01:00"),
            ("svc-beta", "acc-3", "home-us-res-01", "2026-12-16T01:02:00"),
        ])
        st.record_ban(
            service="svc-alpha",
            account="acc-1",
            node_name="clash-25947-sub-000",
            exit_ip="203.0.113.11",
            isp="testisp",
            reason="edge_block",
            quarantine_hours=24,
        )

        # Direct BindingStore GROUP BY helpers
        assert st.count_all_allocations_by_node() == {
            "clash-25947-sub-000": 2,
            "home-us-res-01": 1,
        }
        by_svc = st.count_all_allocations_by_service()
        assert list(by_svc.items()) == [("svc-alpha", 2), ("svc-beta", 1)]

        # Auth checks
        assert client.get("/v1/observability/nodes").status_code == 401
        assert client.get(
            "/v1/observability/nodes",
            headers={"Authorization": "Bearer wrong-token"},
        ).status_code == 401
        assert client.get(
            "/v1/observability/nodes",
            headers={"Authorization": "Bearer zcode-tok-w5"},
        ).status_code == 401

        for tok in ("admin-tok-w5", "bb-tok-w5", "api-tok-w5"):
            ok_res = client.get(
                "/v1/observability/nodes",
                headers={"Authorization": f"Bearer {tok}"},
            )
            assert ok_res.status_code == 200
            assert ok_res.headers.get("X-Contract-Version") == "health-events.v1"

        hdrs = {"Authorization": "Bearer bb-tok-w5"}

        # Pagination + global regions/sources collection
        p1 = client.get("/v1/observability/nodes?page=1&page_size=5", headers=hdrs).json()
        p2 = client.get("/v1/observability/nodes?page=2&page_size=5", headers=hdrs).json()
        p_over = client.get("/v1/observability/nodes?page=99&page_size=5", headers=hdrs).json()
        assert p1["ok"] is True
        assert p1["total"] == 6
        assert p1["total_pages"] == 2
        assert p1["page"] == 1
        assert len(p1["items"]) == 5
        assert p2["page"] == 2
        assert len(p2["items"]) == 1
        assert p_over["page"] == 2
        assert set(p1["regions"]) == {"de", "gb", "hk", "jp", "sg", "us-west"}
        assert set(p1["sources"]) == {"home", "manual", "other", "s12", "s14", "skyward"}

        # Zero-secret check + vendor/bindings/quarantine/redaction verification
        all_items = p1["items"] + p2["items"]
        serialized = json.dumps(all_items)
        assert "10.99.88.77" not in serialized
        assert "SECRET_TOK_111" not in serialized
        for item in all_items:
            for forbidden in ("host", "port", "password", "username", "token", "server", "probe_url"):
                assert forbidden not in item

        by_name = {it["name"]: it for it in all_items}
        hk_item = by_name["clash-25947-sub-000"]
        assert hk_item["region"] == "hk"
        assert hk_item["bindings_count"] == 2
        assert hk_item["is_quarantined"] is True
        assert hk_item["vendor_name"] == "s12-HK-VIP-01"
        assert hk_item["share_policy"] == "allow"
        assert hk_item["source"] == "s12"
        assert hk_item["relay_mode"] == "direct_only"
        assert hk_item["fault_domain"] == "fd-hk-sub"
        assert hk_item["circuit_state"] == "healthy"
        assert hk_item["last_probed_at"] == "2026-12-16T10:00:00"
        assert hk_item["last_error"] is not None
        assert "SECRET_TOK_111" not in hk_item["last_error"]

        # Region filter supports both canonical ('hk') and raw ('hongkong'), exact match ('us' != 'us-west')
        r_hk = client.get("/v1/observability/nodes?region=hk", headers=hdrs).json()
        r_hk_raw = client.get("/v1/observability/nodes?region=hongkong", headers=hdrs).json()
        r_us_exact = client.get("/v1/observability/nodes?region=us", headers=hdrs).json()
        assert [i["name"] for i in r_hk["items"]] == ["clash-25947-sub-000"]
        assert [i["name"] for i in r_hk_raw["items"]] == ["clash-25947-sub-000"]
        assert r_us_exact["total"] == 0
        # Global regions/sources stay full even when filtered
        assert set(r_hk["regions"]) == {"de", "gb", "hk", "jp", "sg", "us-west"}

        # q search matches vendor_name, fault_domain, exit_ip, source, never host
        assert [i["name"] for i in client.get("/v1/observability/nodes?q=VIP-01", headers=hdrs).json()["items"]] == [
            "clash-25947-sub-000"
        ]
        assert [i["name"] for i in client.get("/v1/observability/nodes?q=fd-de-sky", headers=hdrs).json()["items"]] == [
            "skyward-de-ho"
        ]
        assert [i["name"] for i in client.get("/v1/observability/nodes?q=203.0.113.14", headers=hdrs).json()["items"]] == [
            "clash-25948-sub-001"
        ]
        assert client.get("/v1/observability/nodes?q=10.99.88.77", headers=hdrs).json()["total"] == 0

        # Presets
        res_stand = client.get("/v1/observability/nodes?preset=residential_standalone", headers=hdrs).json()
        assert {i["name"] for i in res_stand["items"]} == {
            "home-us-res-01",
            "manual-sg-disabled",
            "skyward-de-ho",
            "native-gb-dead",
        }
        res_bound = client.get("/v1/observability/nodes?preset=bound", headers=hdrs).json()
        assert {i["name"] for i in res_bound["items"]} == {"clash-25947-sub-000", "home-us-res-01"}
        res_deg = client.get("/v1/observability/nodes?preset=degraded", headers=hdrs).json()
        assert {i["name"] for i in res_deg["items"]} == {
            "clash-25948-sub-001",
            "skyward-de-ho",
            "native-gb-dead",
        }
        res_dis = client.get("/v1/observability/nodes?preset=disabled", headers=hdrs).json()
        assert [i["name"] for i in res_dis["items"]] == ["manual-sg-disabled"]

        # Sorts
        s_lat = client.get("/v1/observability/nodes?sort=latency", headers=hdrs).json()["items"]
        assert [i["name"] for i in s_lat[:4]] == [
            "home-us-res-01",
            "clash-25947-sub-000",
            "skyward-de-ho",
            "clash-25948-sub-001",
        ]
        assert all(i["latency_ms"] is None for i in s_lat[4:])

        s_bind = client.get("/v1/observability/nodes?sort=bindings", headers=hdrs).json()["items"]
        assert [i["name"] for i in s_bind[:2]] == ["clash-25947-sub-000", "home-us-res-01"]

        s_fail = client.get("/v1/observability/nodes?sort=failures", headers=hdrs).json()["items"]
        assert [i["name"] for i in s_fail[:3]] == [
            "native-gb-dead",
            "clash-25948-sub-001",
            "skyward-de-ho",
        ]

        s_score = client.get("/v1/observability/nodes?sort=score", headers=hdrs).json()["items"]
        assert s_score[0]["name"] == "home-us-res-01"

        s_name = client.get("/v1/observability/nodes?sort=name", headers=hdrs).json()["items"]
        assert [i["name"] for i in s_name] == sorted(i["name"] for i in s_name)
    finally:
        st.close()


def test_observability_trends_local_iso_index_and_ttl_cache(tmp_path, monkeypatch):
    st, _reg, _jobs, client = _setup_obs_app(tmp_path, monkeypatch, [])
    try:
        # Verify telemetry DB index idx_circuit_events_created_to exists
        with st._get_telemetry_conn() as tconn:
            idx_names = {r["name"] for r in tconn.execute("PRAGMA index_list(circuit_events)").fetchall()}
            assert "idx_circuit_events_created_to" in idx_names

        fixed_now = datetime(2026, 12, 16, 14, 30, 0)
        b_early = (fixed_now - timedelta(hours=3)).isoformat()
        b_late_space = (fixed_now - timedelta(minutes=20)).strftime("%Y-%m-%d %H:%M:%S")
        b_old = (fixed_now - timedelta(hours=30)).isoformat()

        with st._get_telemetry_conn() as tconn:
            tconn.executemany(
                "INSERT INTO probe_history (node_name, success, exit_ip, latency_ms, error, probed_at) VALUES (?, ?, ?, ?, ?, ?)",
                [
                    ("n1", 1, "1.1.1.1", 100.0, None, b_early),
                    ("n2", 0, None, 0.0, "timeout", b_early),
                    ("n1", 1, "1.1.1.1", 40.0, None, b_late_space),
                    ("n2", 1, "2.2.2.2", 60.0, None, b_late_space),
                    ("n-old", 0, None, 0.0, "old", b_old),
                ],
            )
            tconn.executemany(
                "INSERT INTO circuit_events (node_name, from_state, to_state, reason, created_at) VALUES (?, ?, ?, ?, ?)",
                [
                    ("n2", "healthy", "degraded", "slow", b_early),
                    ("n2", "degraded", "dead", "timeout", b_early),
                    ("n2", "dead", "healthy", "recovered", b_late_space),
                    ("n-old", "healthy", "dead", "ancient", b_old),
                ],
            )

        t24 = st.get_telemetry_trends(hours=24, bucket_minutes=60, now=fixed_now)
        assert len(t24["labels"]) == len(t24["probe_total"]) == len(t24["health_rate_pct"]) == len(t24["circuit_opens"])
        assert all(":" in lbl and "-" not in lbl for lbl in t24["labels"])  # %H:%M when hours<=24
        assert t24["summary"]["total_probes"] == 4
        assert t24["summary"]["total_circuit_transitions"] == 3
        assert t24["summary"]["total_circuit_opens"] == 1
        assert t24["summary"]["current_health_rate_pct"] == 100.0
        assert t24["summary"]["delta_health_rate_pct"] == 50.0  # 100.0 - 50.0
        assert t24["summary"]["current_avg_latency_ms"] == 50.0

        # hours > 24 formats labels as %m-%d %H:%M and clamps extremes
        t72 = st.get_telemetry_trends(hours=72, bucket_minutes=360, now=fixed_now)
        assert all("-" in lbl for lbl in t72["labels"])
        t_clamped = st.get_telemetry_trends(hours=999, bucket_minutes=999, now=fixed_now)
        assert t_clamped["summary"]["hours"] == 168
        assert t_clamped["summary"]["bucket_minutes"] == 360

        # HTTP endpoint auth + contract header + 60s TTL cache
        assert client.get("/v1/observability/trends").status_code == 401
        assert client.get(
            "/v1/observability/trends",
            headers={"Authorization": "Bearer zcode-tok-w5"},
        ).status_code == 401

        now_live = datetime.now()
        with st._get_telemetry_conn() as tconn:
            tconn.execute(
                "INSERT INTO probe_history (node_name, success, exit_ip, latency_ms, error, probed_at) VALUES (?, ?, ?, ?, ?, ?)",
                ("live-1", 1, "1.1.1.1", 55.0, None, (now_live - timedelta(minutes=5)).isoformat()),
            )

        mono_clock = {"t": 1000.0}
        monkeypatch.setattr(routes_observability.time, "monotonic", lambda: mono_clock["t"])
        hdrs = {"Authorization": "Bearer bb-tok-w5"}

        r1 = client.get("/v1/observability/trends?hours=24&bucket_minutes=60", headers=hdrs)
        assert r1.status_code == 200
        assert r1.headers.get("X-Contract-Version") == "health-events.v1"
        initial_total = r1.json()["summary"]["total_probes"]
        assert initial_total >= 1

        # Insert another probe; within 60s TTL cache must serve cached count
        with st._get_telemetry_conn() as tconn:
            tconn.execute(
                "INSERT INTO probe_history (node_name, success, exit_ip, latency_ms, error, probed_at) VALUES (?, ?, ?, ?, ?, ?)",
                ("live-2", 1, "1.1.1.2", 65.0, None, (now_live - timedelta(minutes=2)).isoformat()),
            )
        mono_clock["t"] = 1030.0
        r2 = client.get("/v1/observability/trends?hours=24&bucket_minutes=60", headers=hdrs)
        assert r2.status_code == 200
        assert r2.json()["summary"]["total_probes"] == initial_total

        # Advance beyond 60s TTL -> refreshes from DB
        mono_clock["t"] = 1061.0
        r3 = client.get("/v1/observability/trends?hours=24&bucket_minutes=60", headers=hdrs)
        assert r3.status_code == 200
        assert r3.json()["summary"]["total_probes"] == initial_total + 1
    finally:
        st.close()


def test_summary_enrichment_bindings_tombstones_and_backbone_zero_secret(tmp_path, monkeypatch):
    node = ProxyNode(
        name="clash-hk-01",
        host="10.144.144.9",
        port=3101,
        region="hongkong",
        egress_type="clash_proxy",
        tags=["clash", SHARE_ALLOW_TAG],
        status=HealthStatus.HEALTHY.value,
        latency_ms=42.0,
        exit_ip="203.0.113.11",
    )
    st, _reg, _jobs, client = _setup_obs_app(tmp_path, monkeypatch, [node])
    try:
        hdrs = {"Authorization": "Bearer bb-tok-w5"}

        # Missing node_tombstones table returns empty gracefully
        assert st.list_tombstones() == []
        s0 = client.get("/v1/observability/summary", headers=hdrs)
        assert s0.status_code == 200
        assert s0.json()["tombstones"] == {"total": 0, "recent": []}
        assert s0.json()["bindings"]["by_service"] == {}

        # Bindings by service
        st.batch_save_allocations([
            ("svc-b", "a1", "clash-hk-01", "2026-12-16T01:00:00"),
            ("svc-a", "a2", "clash-hk-01", "2026-12-16T01:01:00"),
            ("svc-a", "a3", "clash-hk-01", "2026-12-16T01:02:00"),
        ])

        # Tombstones (>30 to verify limit=30 + total=35)
        for i in range(35):
            st.record_tombstone(f"dead-node-{i:02d}", f"dead_7d_{i}")

        # Backbone entries (1 published, 1 disabled/dead)
        st.upsert_entry(EntryCreate(
            entry_id="hk-edge-1",
            region="hongkong",
            mesh_ip="10.20.0.1",
            protocol="vless_reality",
            server="198.51.100.10",
            port=443,
            sni="cdn.example.test",
            public_key="AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
            short_id="abcd1234",
            enabled=True,
        ))
        st.report_entry_health("hk-edge-1", EntryHealthReport(health="healthy"))

        st.upsert_entry(EntryCreate(
            entry_id="jp-edge-2",
            region="jp",
            mesh_ip="10.20.0.2",
            protocol="hysteria2",
            server="198.51.100.20",
            port=8443,
            sni="jp.example.test",
            enabled=False,
        ))
        st.report_entry_health("jp-edge-2", EntryHealthReport(health="dead"))

        # 20 latency samples -> top 15 ascending by rtt_ms
        samples = [
            LatencySampleInput(
                entry_id="hk-edge-1",
                exit_node=f"exit-{i:02d}",
                rtt_ms=float(200 - i * 5),
                success_rate=0.95,
            )
            for i in range(20)
        ]
        st.upsert_latency_samples(samples)

        res = client.get("/v1/observability/summary", headers=hdrs)
        assert res.status_code == 200
        sj = res.json()

        assert list(sj["bindings"]["by_service"].items()) == [("svc-a", 2), ("svc-b", 1)]
        assert sj["tombstones"]["total"] == 35
        assert len(sj["tombstones"]["recent"]) == 30
        assert {"name", "reason", "evicted_at"}.issubset(sj["tombstones"]["recent"][0].keys())

        bb = sj["backbone"]
        assert bb["entries_total"] == 2
        assert bb["entries_published"] == 1
        assert bb["latency_pairs"] == 20
        entries_by_id = {e["entry_id"]: e for e in bb["entries"]}
        assert entries_by_id["hk-edge-1"]["published"] is True
        assert entries_by_id["hk-edge-1"]["region"] == "hk"
        assert entries_by_id["jp-edge-2"]["published"] is False
        for e in bb["entries"]:
            for forbidden in ("private_key", "mesh_ip", "server", "public_key", "short_id"):
                assert forbidden not in e

        raw_bb = json.dumps(bb["entries"])
        for leak in ("10.20.0.1", "198.51.100.10", "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA", "abcd1234"):
            assert leak not in raw_bb

        assert len(bb["top_latency"]) == 15
        rtts = [row["rtt_ms"] for row in bb["top_latency"]]
        assert rtts == sorted(rtts)
        assert rtts[0] == 105.0
        assert bb["top_latency"][0]["loss_rate"] == pytest.approx(0.05, abs=1e-4)

        # Verify /v1/nodes/{name}/revive still keeps nodes.yaml security guard intact
        cfg_file = tmp_path / "nodes.yaml"
        cfg_file.write_text("nodes: []\n", encoding="utf-8")
        monkeypatch.setattr(api.server, "CONFIG_FILE", str(cfg_file))
        rev_res = client.post(
            "/v1/nodes/dead-node-01/revive",
            headers={"Authorization": "Bearer admin-tok-w5"},
        )
        assert rev_res.status_code == 404
        assert "dead-node-01" in st.get_tombstones()

        # Minimal mock storage fallback must not crash summary
        minimal_storage = SimpleNamespace(
            list_nodes=lambda **kw: [node],
            get_metrics_bindings_distribution=lambda: [],
            get_active_quarantines=lambda: [],
        )
        monkeypatch.setattr(api.server, "storage", minimal_storage)
        monkeypatch.setattr(api.server, "router", Router(st))
        res_min = client.get("/v1/observability/summary", headers=hdrs)
        assert res_min.status_code == 200
        assert res_min.json()["bindings"]["by_service"] == {}
        assert res_min.json()["tombstones"] == {"total": 0, "recent": []}
        assert res_min.json()["backbone"]["entries"] == []
        assert res_min.json()["backbone"]["top_latency"] == []
    finally:
        st.close()


def test_jobs_recent_runs_reads_and_redacts_jsonl(tmp_path, monkeypatch):
    runs_file = tmp_path / "sub_refresh_runs.jsonl"
    monkeypatch.setenv("IP_POOL_SUB_RUNS_FILE", str(runs_file))

    from core.subscription_parser import redact_secrets

    lines = []
    for idx in range(20):
        rec = {
            "finished_at": f"2026-12-16T00:{idx:02d}:00Z",
            "mode": "targeted" if idx % 2 else "full",
            "target_slots": [12] if idx % 2 else None,
            "sources_count": 2,
            "proxies_merged": 10 + idx,
            "alive_count": 8,
            "deployed_count": 8,
            "reused": 7,
            "new": 1,
            "released": 0,
            "geo_fixed": 0,
            "dangling_cleaned": 0,
            "duration_s": 1.25,
            "rc": 0,
            "zero_alive_slots": [],
            "note": redact_secrets("https://secret.example.test/sub?token=LEAK_ME_999"),
        }
        lines.append(json.dumps(rec, sort_keys=True))
    # Append one unredacted string + one corrupt line to ensure SubscriptionJobManager sanitizes & skips safely
    lines.append(json.dumps({
        "finished_at": "2026-12-16T00:59:00Z",
        "mode": "full",
        "target_slots": None,
        "sources_count": 2,
        "proxies_merged": 99,
        "alive_count": 9,
        "deployed_count": 9,
        "reused": 8,
        "new": 1,
        "released": 0,
        "geo_fixed": 0,
        "dangling_cleaned": 0,
        "duration_s": 2.0,
        "rc": 0,
        "zero_alive_slots": [],
        "note": "raw https://evil.example.test/sub?token=RAW_LEAK_777",
    }))
    lines.append("{broken json line")
    runs_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

    st, _reg, _jobs, client = _setup_obs_app(tmp_path, monkeypatch, [])
    try:
        mgr = SubscriptionJobManager(
            jobs_file=tmp_path / "sub_refresh_jobs.json",
            cron_log_file=tmp_path / "sub_pool_refresh.log",
            secrets_file=tmp_path / "ip-pool-secrets.env",
        )
        assert mgr.runs_file == runs_file
        monkeypatch.setattr(api.server, "subscription_jobs", mgr, raising=False)

        job_res = client.get(
            "/v1/subscriptions/jobs",
            headers={"Authorization": "Bearer admin-tok-w5"},
        )
        assert job_res.status_code == 200
        assert job_res.headers.get("X-Contract-Version") == "subscriptions.v1"
        recent = job_res.json()["recent_runs"]
        assert len(recent) == 15
        assert recent[0]["proxies_merged"] == 99
        assert "RAW_LEAK_777" not in recent[0]["note"]
        assert recent[1]["proxies_merged"] == 29
        assert recent[-1]["proxies_merged"] == 16
    finally:
        st.close()


def test_sub_refresh_runs_jsonl_and_jobs_recent_runs(tmp_path, monkeypatch):
    pytest.importorskip("fcntl")
    import sub_pool_refresh as spr

    runs_file = tmp_path / "sub_refresh_runs.jsonl"
    monkeypatch.setenv("IP_POOL_SUB_RUNS_FILE", str(runs_file))

    # 55 entries -> capped to newest 50, secrets redacted, LF-only
    for idx in range(55):
        spr.record_refresh_run_summary({
            "finished_at": f"2026-12-16T00:{idx:02d}:00Z",
            "mode": "targeted" if idx % 2 else "full",
            "target_slots": [12] if idx % 2 else None,
            "sources_count": 2,
            "proxies_merged": 10 + idx,
            "alive_count": 8,
            "deployed_count": 8,
            "reused": 7,
            "new": 1,
            "released": 0,
            "geo_fixed": 0,
            "dangling_cleaned": 0,
            "duration_s": 1.25,
            "rc": 0,
            "zero_alive_slots": [],
            "note": "https://secret.example.test/sub?token=LEAK_ME_999",
        })

    raw_bytes = runs_file.read_bytes()
    assert b"\r" not in raw_bytes
    assert b"LEAK_ME_999" not in raw_bytes
    lines = [ln for ln in raw_bytes.decode("utf-8").splitlines() if ln.strip()]
    assert len(lines) == 50
    assert json.loads(lines[-1])["proxies_merged"] == 64

    # Corrupt line is skipped cleanly by SubscriptionJobManager.get_jobs().recent_runs
    with runs_file.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write("{broken json line\n")

    st, _reg, jobs, client = _setup_obs_app(tmp_path, monkeypatch, [])
    try:
        assert jobs.runs_file == runs_file
        job_res = client.get(
            "/v1/subscriptions/jobs",
            headers={"Authorization": "Bearer admin-tok-w5"},
        )
        assert job_res.status_code == 200
        assert job_res.headers.get("X-Contract-Version") == "subscriptions.v1"
        recent = job_res.json()["recent_runs"]
        assert len(recent) == 15
        assert recent[0]["proxies_merged"] == 64
        assert recent[-1]["proxies_merged"] == 50

        # End-to-end sub_pool_refresh.main() failure + success summary recording
        for key in list(os.environ):
            if key.startswith("SUB") and (key.endswith("_URL") or key.endswith("_RELAY")):
                monkeypatch.delenv(key, raising=False)
        monkeypatch.setenv("SUB12_URL", "https://s12.example.test/sub?token=tok12")
        monkeypatch.setenv("SUB43_URL", "https://s43.example.test/sub?token=tok43")

        cfg = tmp_path / "dynamic-sub-bridge.yaml"
        cfg_dir = tmp_path / "dynamic-sub-bridge"
        cfg_dir.mkdir(exist_ok=True)
        nodes_yaml = tmp_path / "nodes.yaml"
        db_path = tmp_path / "spr_runs.db"
        meta_path = tmp_path / "sub_sources_meta.json"
        slots_path = tmp_path / "sub_slots.json"
        fails_path = tmp_path / "sub_source_fails.json"
        main_runs = tmp_path / "sub_refresh_runs.jsonl"
        monkeypatch.setenv("IP_POOL_SUB_RUNS_FILE", str(main_runs))
        main_runs.unlink(missing_ok=True)

        cfg.write_text(
            "proxies:\n"
            "  - {name: s12-HK-01, type: vless, server: 2.2.2.2, port: 443, uuid: u12}\n"
            "listeners:\n"
            "  - {name: sub-bridge-000, type: socks, port: 25947, listen: 127.0.0.1, proxy: s12-HK-01, udp: false}\n",
            encoding="utf-8",
        )
        nodes_yaml.write_text(
            "nodes:\n"
            "  - {name: clash-25947-sub-000, host: 127.0.0.1, port: 25947, protocol: socks5h, region: hk, egress_type: clash_proxy, tags: [clash, bridge, sub, s12], vendor_name: s12-HK-01}\n",
            encoding="utf-8",
        )
        slots_path.write_text(
            json.dumps({"version": 1, "next_seq": 1, "slots": {"s12-HK-01": {"port": 25947, "seq": 0}}}),
            encoding="utf-8",
        )
        Storage(str(db_path)).close()

        monkeypatch.setattr(spr, "CFG", cfg)
        monkeypatch.setattr(spr, "CFG_DIR", cfg_dir)
        monkeypatch.setattr(spr, "NODES", nodes_yaml)
        monkeypatch.setattr(spr, "DB", db_path)
        monkeypatch.setattr(spr, "LOCK", tmp_path / "spr.lock")
        monkeypatch.setattr(spr, "BACKUP_DIR", tmp_path / "backups")
        monkeypatch.setattr(spr, "SUB_META_STATE", meta_path)
        monkeypatch.setattr(spr, "SLOTS_STATE", slots_path)
        monkeypatch.setattr(spr, "FAILS_STATE", fails_path)
        monkeypatch.setattr(spr, "_restart_services", lambda: None)
        monkeypatch.setattr(
            spr,
            "validate_mihomo_staged",
            lambda *a, **k: SimpleNamespace(returncode=0, stdout="configuration test is successful", stderr=""),
        )
        import atomic_yaml
        import refresh_common
        monkeypatch.setattr(atomic_yaml, "BRIDGE_WRITER_LOCK", str(tmp_path / "bw.lock"))
        monkeypatch.setattr(refresh_common, "wait_for_listeners", lambda ports, min_up, timeout_s=30.0: len(ports))

        # 1) Targeted failure run (all sources fail)
        monkeypatch.setattr(spr, "fetch_and_parse", lambda url: (_ for _ in ()).throw(RuntimeError(f"boom {url}")))
        rc_fail = spr.main(["--slots", "43"])
        assert rc_fail == 1

        # 2) Targeted success run
        monkeypatch.setattr(
            spr,
            "fetch_and_parse",
            lambda url: [{"name": "JP-new-01", "type": "vless", "server": "4.4.4.4", "port": 443, "uuid": "u43"}],
        )
        monkeypatch.setattr(
            spr,
            "probe_via_listeners",
            lambda proxies, extra_proxies=None: [(0, dict(proxies[0]), "198.51.100.43", "JP")],
        )
        rc_ok = spr.main(["--slots", "43"])
        assert rc_ok == 0

        recorded = [json.loads(ln) for ln in main_runs.read_text(encoding="utf-8").splitlines() if ln.strip()]
        assert len(recorded) == 2
        fail_rec, ok_rec = recorded[0], recorded[1]
        assert fail_rec["mode"] == "targeted"
        assert fail_rec["target_slots"] == [43]
        assert fail_rec["rc"] == 1
        assert fail_rec["zero_alive_slots"] == [43]
        assert fail_rec["deployed_count"] == 0

        assert ok_rec["mode"] == "targeted"
        assert ok_rec["target_slots"] == [43]
        assert ok_rec["rc"] == 0
        assert ok_rec["alive_count"] == 1
        assert ok_rec["deployed_count"] == 1
        assert ok_rec["zero_alive_slots"] == []
        assert ok_rec["duration_s"] >= 0.0
    finally:
        st.close()


def test_sub_hygiene_cli_dry_run_apply_and_missing_db(tmp_path, capsys):
    now = datetime.now(timezone.utc).timestamp()
    old_created = datetime.fromtimestamp(now - 72 * 3600, tz=timezone.utc).isoformat().replace("+00:00", "Z")
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    secrets_file = tmp_path / "ip-pool-secrets.env"
    secret_tok = "HYGIENE_CLI_SECRET_TOKEN_XYZ"
    lines = [
        f"SUB12_URL=https://s12.example.test/sub?token={secret_tok}12",
        f"SUB14_URL=https://s14.example.test/sub?token={secret_tok}14",
    ]
    for slot in range(20, 26):
        lines.append(f"SUB{slot}_URL=https://s{slot}.example.test/sub?token={secret_tok}{slot}")
    secrets_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

    (data_dir / "sub_source_fails.json").write_text(json.dumps({"12": 6}), encoding="utf-8")
    (data_dir / "sub_sources_meta.json").write_text(
        json.dumps({
            "version": 1,
            "sources": {
                "12": {"label": "DeadSlot12", "created_at": old_created, "zero_healthy_streak": 4},
                "14": {"label": "OkSlot14", "created_at": old_created, "zero_healthy_streak": 0},
                "20": {"label": "OkSlot20", "created_at": old_created, "zero_healthy_streak": 0},
                "21": {"label": "OkSlot21", "created_at": old_created, "zero_healthy_streak": 0},
                "22": {"label": "OkSlot22", "created_at": old_created, "zero_healthy_streak": 0},
                "23": {"label": "OkSlot23", "created_at": old_created, "zero_healthy_streak": 0},
                "24": {"label": "OkSlot24", "created_at": old_created, "zero_healthy_streak": 0},
                "25": {"label": "OkSlot25", "created_at": old_created, "zero_healthy_streak": 0},
            },
        }),
        encoding="utf-8",
    )

    # 1) Missing DB works gracefully in dry-run (default)
    rc_dry = sub_hygiene_cli.main([
        "--secrets-file", str(secrets_file),
        "--data-dir", str(data_dir),
        "--json",
    ])
    assert rc_dry == 0
    out_dry = capsys.readouterr().out
    assert secret_tok not in out_dry
    dry_report = json.loads(out_dry)
    assert dry_report["dry_run"] is True
    assert dry_report["would_disable_slots"] == [12]
    assert dry_report["disabled_slots"] == []
    env_dry = secrets_file.read_text(encoding="utf-8")
    assert env_dry.startswith("SUB12_URL=")
    assert "DISABLED_HYGIENE_" not in env_dry

    # 2) With real DB via subprocess + --apply
    db_file = data_dir / "ip_pool.db"
    st = Storage(str(db_file))
    st.close()

    proc = subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / "sub_hygiene_cli.py"),
            "--secrets-file", str(secrets_file),
            "--data-dir", str(data_dir),
            "--apply",
            "--min-remaining-enabled", "5",
            "--json",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert secret_tok not in proc.stdout
    assert secret_tok not in proc.stderr
    apply_report = json.loads(proc.stdout)
    assert apply_report["dry_run"] is False
    assert apply_report["disabled_slots"] == [12]
    assert apply_report["remaining_enabled"] == 7
    env_after = secrets_file.read_text(encoding="utf-8")
    assert "DISABLED_HYGIENE_" in env_after
    assert env_after.startswith("SUB14_URL=")

    # 3) Verify run_overnight_refresh.sh hygiene hook & LF endings
    overnight_bytes = (SCRIPTS_DIR / "run_overnight_refresh.sh").read_bytes()
    assert b"\r" not in overnight_bytes
    overnight_text = overnight_bytes.decode("utf-8")
    assert "set -u" in overnight_text
    assert "SUB_OVERNIGHT_HYGIENE" in overnight_text
    assert "sub_hygiene_cli.py" in overnight_text


def test_telemetry_trends_empty_single_bucket_and_malformed_rows(tmp_path):
    st = Storage(str(tmp_path / "trends_edge.db"))
    try:
        fixed_now = datetime(2026, 12, 16, 14, 30, 0)

        # 1) Empty telemetry DB -> cleanly zeroed series
        empty = st.get_telemetry_trends(hours=24, bucket_minutes=60, now=fixed_now)
        assert len(empty["labels"]) > 0
        n_b = len(empty["labels"])
        for key in (
            "probe_total",
            "probe_ok",
            "health_rate_pct",
            "avg_latency_ms",
            "circuit_transitions",
            "circuit_opens",
        ):
            assert len(empty[key]) == n_b
            assert all(v == 0 for v in empty[key])
        assert empty["summary"]["total_probes"] == 0
        assert empty["summary"]["current_health_rate_pct"] == 0.0
        assert empty["summary"]["delta_health_rate_pct"] == 0.0
        assert empty["summary"]["current_avg_latency_ms"] == 0.0
        assert empty["summary"]["total_circuit_transitions"] == 0
        assert empty["summary"]["total_circuit_opens"] == 0

        # 2) Single-bucket window (hours=1, bucket_minutes=60 and single-bucket 120) + malformed/future/non-finite rows
        valid_ts = (fixed_now - timedelta(minutes=10)).isoformat()
        future_ts = (fixed_now + timedelta(hours=1)).isoformat()
        with st._get_telemetry_conn() as tconn:
            tconn.executemany(
                "INSERT INTO probe_history (node_name, success, exit_ip, latency_ms, error, probed_at) VALUES (?, ?, ?, ?, ?, ?)",
                [
                    ("good-1", 1, "1.1.1.1", 40.0, None, valid_ts),
                    ("inf-1", 1, "1.1.1.1", float("inf"), None, valid_ts),
                    ("ninf-1", 1, "1.1.1.1", float("-inf"), None, valid_ts),
                    ("nan-str", 1, "1.1.1.1", "NaN", None, valid_ts),
                    ("inf-str", 1, "1.1.1.1", "Inf", None, valid_ts),
                    ("bad-lat", 1, "1.1.1.1", "not-a-float", None, valid_ts),
                    ("neg-lat", 1, "1.1.1.1", -25.0, None, valid_ts),
                    ("bad-ts-1", 1, "1.1.1.1", 10.0, None, "not-a-timestamp"),
                    ("bad-ts-2", 1, "1.1.1.1", 10.0, None, "short"),
                    ("bad-ts-3", 1, "1.1.1.1", 10.0, None, "2026-99-99T00:00:00"),
                    ("future-1", 1, "1.1.1.1", 10.0, None, future_ts),
                ],
            )
            tconn.executemany(
                "INSERT INTO circuit_events (node_name, from_state, to_state, reason, created_at) VALUES (?, ?, ?, ?, ?)",
                [
                    ("bad-c", "healthy", "dead", "err", "broken-ts"),
                    ("future-c", "healthy", "dead", "err", future_ts),
                ],
            )

        t_1h_60 = st.get_telemetry_trends(hours=1, bucket_minutes=60, now=fixed_now)
        assert t_1h_60["labels"] == ["13:00", "14:00"]
        assert t_1h_60["summary"]["total_probes"] == 7
        assert t_1h_60["summary"]["current_avg_latency_ms"] == 40.0
        assert t_1h_60["summary"]["delta_health_rate_pct"] == 0.0
        assert t_1h_60["summary"]["total_circuit_transitions"] == 0
        assert all(math.isfinite(v) for v in t_1h_60["avg_latency_ms"])
        json.dumps(t_1h_60, allow_nan=False)

        t_single = st.get_telemetry_trends(hours=1, bucket_minutes=360, now=fixed_now)
        assert len(t_single["labels"]) == 1
        assert t_single["summary"]["total_probes"] == 7
        assert t_single["summary"]["current_avg_latency_ms"] == 40.0
        assert t_single["summary"]["delta_health_rate_pct"] == 0.0
        json.dumps(t_single, allow_nan=False)
    finally:
        st.close()


def test_record_refresh_run_summary_env_override_lock_beside_runs_file(tmp_path, monkeypatch):
    flock_calls = []
    fake_fcntl = SimpleNamespace(
        LOCK_EX=2,
        LOCK_UN=8,
        flock=lambda fd, op: flock_calls.append(op),
    )
    try:
        import fcntl  # noqa: F401
    except ImportError:
        monkeypatch.setitem(sys.modules, "fcntl", fake_fcntl)

    import sub_pool_refresh as spr

    # Ensure no other path override is active; override ONLY IP_POOL_SUB_RUNS_FILE.
    monkeypatch.setattr(spr, "SUB_META_STATE", spr._DEFAULT_SUB_META_STATE)
    monkeypatch.setattr(spr, "SUB_RUNS_STATE", spr._DEFAULT_SUB_RUNS_STATE)
    monkeypatch.setattr(spr, "FAILS_STATE", spr._DEFAULT_FAILS_STATE)
    for env_key in ("IP_POOL_SUB_META_FILE", "IP_POOL_DATA_DIR"):
        monkeypatch.delenv(env_key, raising=False)

    runs_dir = tmp_path / "runs_only_dir"
    runs_file = runs_dir / "sub_refresh_runs.jsonl"
    monkeypatch.setenv("IP_POOL_SUB_RUNS_FILE", str(runs_file))

    seen_hints = []
    orig_lock = spr._sub_registry_lock

    def _spy_lock(meta_path=None):
        seen_hints.append(meta_path)
        return orig_lock(meta_path)

    monkeypatch.setattr(spr, "_sub_registry_lock", _spy_lock)
    monkeypatch.setattr(spr, "fcntl", fake_fcntl)

    # Guard against any attempt to mkdir /opt/ip-pool/data during lock creation.
    orig_mkdir = Path.mkdir

    def _guarded_mkdir(self, *args, **kwargs):
        if str(self).replace("\\", "/").startswith("/opt/ip-pool"):
            raise AssertionError(f"unexpected access to default path {self}")
        return orig_mkdir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", _guarded_mkdir)

    cleaned = spr.record_refresh_run_summary({
        "finished_at": "2026-12-16T12:00:00Z",
        "mode": "full",
        "sources_count": 1,
        "proxies_merged": 5,
        "alive_count": 4,
        "deployed_count": 4,
        "reused": 4,
        "new": 0,
        "released": 0,
        "geo_fixed": 0,
        "dangling_cleaned": 0,
        "duration_s": 0.5,
        "rc": 0,
        "zero_alive_slots": [],
        "note": "https://secret.example.test/sub?token=LEAK_LOCK_TEST",
    })

    assert "LEAK_LOCK_TEST" not in cleaned["note"]
    assert seen_hints == [runs_file.with_name("sub_sources_meta.json")]
    assert (runs_dir / ".sub_registry.lock").is_file()
    assert runs_file.is_file()
    assert flock_calls == [fake_fcntl.LOCK_EX, fake_fcntl.LOCK_UN]


def test_observability_source_tags_case_insensitive_and_non_finite_latency_guarded(tmp_path, monkeypatch):
    nodes = [
        ProxyNode(
            name="fb-hk-01",
            host="10.99.88.1",
            port=25951,
            region="hk",
            egress_type=EgressType.CLASH_PROXY.value,
            tags=["Clash", "FreeBatch"],
            status=HealthStatus.HEALTHY.value,
            latency_ms=80.0,
            exit_ip="203.0.113.51",
        ),
        ProxyNode(
            name="pa-jp-01",
            host="10.99.88.2",
            port=25952,
            region="jp",
            egress_type=EgressType.CLASH_PROXY.value,
            tags=["ProxyA"],
            status=HealthStatus.HEALTHY.value,
            latency_ms=float("inf"),
            exit_ip="203.0.113.52",
        ),
        ProxyNode(
            name="upper-s28-sg",
            host="10.99.88.3",
            port=25953,
            region="sg",
            egress_type=EgressType.CLASH_PROXY.value,
            tags=["S28"],
            status=HealthStatus.HEALTHY.value,
            latency_ms=float("nan"),
            exit_ip="203.0.113.53",
        ),
    ]
    st, _reg, _jobs, client = _setup_obs_app(tmp_path, monkeypatch, nodes)
    try:
        hdrs = {"Authorization": "Bearer bb-tok-w5"}
        obs_nodes = client.get("/v1/observability/nodes", headers=hdrs)
        assert obs_nodes.status_code == 200
        nj = obs_nodes.json()
        by_name = {item["name"]: item for item in nj["items"]}
        assert by_name["fb-hk-01"]["source"] == "freebatch"
        assert by_name["fb-hk-01"]["latency_ms"] == 80.0
        assert by_name["pa-jp-01"]["source"] == "proxya"
        assert by_name["pa-jp-01"]["latency_ms"] is None
        assert by_name["upper-s28-sg"]["source"] == "s28"
        assert by_name["upper-s28-sg"]["latency_ms"] is None

        summary = client.get("/v1/observability/summary?share_min_score=0", headers=hdrs)
        assert summary.status_code == 200
        sj = summary.json()
        assert sj["regions"]["jp"]["avg_latency_ms"] is None
        assert sj["regions"]["sg"]["avg_latency_ms"] is None
        assert sj["regions"]["hk"]["avg_latency_ms"] == 80.0
        sel_by_name = {item["name"]: item for item in sj["share_export"]["selected_nodes"]}
        assert sel_by_name["fb-hk-01"]["source"] == "freebatch"
        assert sel_by_name["pa-jp-01"]["source"] == "proxya"
        assert sel_by_name["pa-jp-01"]["latency_ms"] is None
        assert sel_by_name["upper-s28-sg"]["source"] == "s28"
        assert sel_by_name["upper-s28-sg"]["latency_ms"] is None
    finally:
        st.close()
