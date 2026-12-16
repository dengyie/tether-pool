"""Regression tests for Milestone M15:
1. Share export scaled region_floors & misc deprioritization
2. Outlier-resistant P50/P90 latency telemetry (trends, summary, OpenAPI contract)
3. Geo self-healing (traditional Chinese, CN flag + SAR/TW precedence, misc->probe_region + guards)
"""

from __future__ import annotations

import itertools
import json
import math
import sqlite3
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

import api.server
from api import clash_export_cache, routes_observability
from api.routes_observability import HealthEventStore
from core.export_selector import floor_bucket_of, is_misc_region
from core.metrics import MetricsCollector
from core.models import EgressType, HealthStatus, ProbeResult, ProxyNode
from core.router import Router
from core.storage import Storage, region_from_country
from core.store_events import finite_latency_ms, finite_percentile, summarize_latencies
from core.subscription_parser import region_of

_SEQ = itertools.count(1)


def _node(
    name: str,
    *,
    region: str = "jp",
    egress_type: str = EgressType.CLASH_PROXY.value,
    tags: list[str] | None = None,
    status: str = HealthStatus.HEALTHY.value,
    latency_ms: float | None = 150.0,
    latency_ewma: float | None = None,
    fault_domain: str = "bridge-a",
    exit_ip: str | None = None,
) -> ProxyNode:
    i = next(_SEQ)
    return ProxyNode(
        name=name,
        host=f"10.88.{(i // 250) % 250}.{i % 250 + 1}",
        port=20000 + i,
        region=region,
        egress_type=egress_type,
        tags=list(tags or ["clash"]),
        status=status,
        latency_ms=latency_ms,
        latency_ewma=latency_ewma,
        fault_domain=fault_domain,
        exit_ip=exit_ip or f"198.{(i // 240) + 51}.{(i // 240) % 250 + 1}.{i % 240 + 1}",
    )


def _setup_obs(tmp_path, monkeypatch, nodes):
    db_path = tmp_path / "m15_obs.db"
    st = Storage(str(db_path))
    for n in nodes:
        st.upsert_node(n)
    rt = Router(st)
    store = HealthEventStore(maxlen=20)
    mc = MetricsCollector(st, health_event_store=store)
    monkeypatch.setattr(api.server, "storage", st)
    monkeypatch.setattr(api.server, "router", rt)
    monkeypatch.setattr(api.server, "metrics_collector", mc)
    monkeypatch.setattr(api.server, "_health_event_store", store, raising=False)
    monkeypatch.setattr(api.server, "API_TOKEN", "api-tok-m15")
    monkeypatch.setattr(api.server, "ADMIN_TOKEN", "admin-tok-m15")
    monkeypatch.setattr(api.server, "SERVICE_TOKENS", {"backbone": "bb-tok-m15"})
    monkeypatch.setattr(api.server, "_clash_export_cache", {}, raising=False)
    with routes_observability._TRENDS_CACHE_LOCK:
        routes_observability._TRENDS_CACHE.clear()
    return st, TestClient(api.server.app)


# ---------------------------------------------------------------------------
# 1. clash_export_cache scaled region_floors & share vs default mode isolation
# ---------------------------------------------------------------------------


def test_clash_export_cache_config_scaled_floors_and_mode_isolation():
    state = SimpleNamespace(PROBE_INTERVAL_SECONDS=300)

    # Non-share mode keeps legacy defaults
    default_cfg = clash_export_cache._config(state, (30, 65, None))
    assert default_cfg.deprioritize_misc is False
    assert default_cfg.region_floors == {}

    # Share mode: empty floors when limit < 4 or explicit region is given
    for small in (1, 2, 3):
        cfg_small = clash_export_cache._config(state, (small, 65, None, "share"))
        assert cfg_small.deprioritize_misc is True
        assert cfg_small.region_floors == {}

    cfg_region = clash_export_cache._config(state, (100, 65, "jp", "share"))
    assert cfg_region.deprioritize_misc is True
    assert cfg_region.region_floors == {}

    # Exact base floors at limit=100 (sum=55 <= 75)
    cfg_100 = clash_export_cache._config(state, (100, 65, None, "share"))
    assert cfg_100.deprioritize_misc is True
    assert cfg_100.region_floors == {
        "hk": 10, "jp": 10, "sg": 10, "us": 10, "eu": 8, "tw": 4, "kr": 3,
    }
    assert sum(cfg_100.region_floors.values()) == 55

    # Scaled floors across limits always enforce sum <= int(limit * 0.75)
    for lim in (4, 5, 10, 20, 30, 50, 100, 150, 200):
        cfg = clash_export_cache._config(state, (lim, 65, None, "share"))
        assert cfg.deprioritize_misc is True
        assert sum(cfg.region_floors.values()) <= int(lim * 0.75)
        assert all(v > 0 for v in cfg.region_floors.values())

    cfg_30 = clash_export_cache._config(state, (30, 65, None, "share"))
    assert cfg_30.region_floors == {"hk": 3, "jp": 3, "sg": 3, "us": 3, "eu": 2, "tw": 1, "kr": 1}


def test_share_cache_end_to_end_us_starvation_and_misc_deprioritization(tmp_path):
    nodes = []
    # 60 fast misc nodes + 80 fast APAC nodes (score 92) vs 226 slower us-west nodes (score 67)
    for i in range(60):
        nodes.append(
            _node(
                f"misc-{i:02d}",
                region="misc",
                tags=["clash", f"s{(i % 6) + 1}"],
                latency_ms=80.0 + i,
                latency_ewma=80.0 + i,
            )
        )
    for reg, count in (("hk", 30), ("jp", 30), ("sg", 30), ("tw", 8), ("kr", 8)):
        for i in range(count):
            nodes.append(
                _node(
                    f"{reg}-{i:02d}",
                    region=reg,
                    tags=["clash", f"s{(i % 6) + 1}"],
                    latency_ms=130.0 + i,
                    latency_ewma=130.0 + i,
                )
            )
    for i in range(226):
        nodes.append(
            _node(
                f"usw-{i:03d}",
                region="us-west",
                tags=["clash", f"s{(i % 6) + 1}"],
                latency_ms=920.0 + (i % 40),
                latency_ewma=920.0 + (i % 40),
            )
        )
    for i, iso in enumerate(("de", "nl", "gb", "fr", "pl", "it", "es", "se", "ch", "fi")):
        nodes.append(
            _node(
                f"eu-{iso}",
                region=iso,
                tags=["clash", f"s{(i % 6) + 1}"],
                latency_ms=880.0 + i,
                latency_ewma=880.0 + i,
            )
        )

    st = Storage(str(tmp_path / "share_floors.db"))
    try:
        st.upsert_nodes(nodes)
        state = SimpleNamespace(storage=st, PROBE_INTERVAL_SECONDS=300)
        snap = clash_export_cache.get_export(state, limit=100, min_score=65, region=None, mode="share")
        assert len(snap.nodes) == 100
        assert all(not is_misc_region(n.region) for n in snap.nodes)
        buckets = {}
        for n in snap.nodes:
            fb = floor_bucket_of(n.region, ("hk", "jp", "sg", "us", "eu", "tw", "kr"))
            if fb:
                buckets[fb] = buckets.get(fb, 0) + 1
        assert buckets["us"] >= 10
        assert buckets["eu"] >= 8
        assert buckets["hk"] >= 10
        assert buckets["jp"] >= 10
        assert buckets["sg"] >= 10
        assert buckets["tw"] >= 4
        assert buckets["kr"] >= 3
    finally:
        st.close()


# ---------------------------------------------------------------------------
# 2. Outlier-resistant P50/P90 telemetry
# ---------------------------------------------------------------------------


def test_shared_percentile_helper_handles_empty_nonfinite_and_outliers():
    assert finite_latency_ms(True) is None
    assert finite_latency_ms(float("nan")) is None
    assert finite_latency_ms(float("inf")) is None
    assert finite_latency_ms(-1.0, non_negative=True) is None
    assert finite_percentile([], 0.5) is None
    assert finite_percentile([None, float("nan"), float("inf"), float("-inf"), "bad", -5.0, True], 0.9) is None
    assert summarize_latencies([]) == (None, None, None)
    assert summarize_latencies([None, "NaN", float("inf"), -10.0]) == (None, None, None)

    assert finite_percentile([42.0], 0.5) == 42.0
    assert finite_percentile([42.0], 0.9) == 42.0
    assert finite_percentile([40.0, 60.0], 0.5) == 50.0

    # 9 fast probes + 1 massive 10000ms outlier -> avg spikes, p50 & p90 stay bounded
    samples = [40.0, 42.0, 44.0, 45.0, 46.0, 48.0, 50.0, 52.0, 55.0, 10000.0, float("nan"), None]
    avg_ms, p50_ms, p90_ms = summarize_latencies(samples)
    assert avg_ms == 1042.2
    assert p50_ms == 47.0
    assert p90_ms == 1049.5
    # With 11 normal + 1 outlier, pos = 0.9 * 11 = 9.9 stays inside normal range
    _, p50_12, p90_12 = summarize_latencies([40.0] * 11 + [10000.0])
    assert p50_12 == 40.0
    assert p90_12 == 40.0


def test_trends_and_summary_p50_p90_and_empty_none(tmp_path, monkeypatch):
    # Empty pool & empty telemetry DB -> summary share_export and trends return None (not 0/NaN)
    st, client = _setup_obs(tmp_path, monkeypatch, [])
    try:
        fixed_now = datetime(2026, 12, 16, 15, 30, 0)
        empty_trends = st.get_telemetry_trends(hours=2, bucket_minutes=60, now=fixed_now)
        n_b = len(empty_trends["labels"])
        assert empty_trends["p50_latency_ms"] == [None] * n_b
        assert empty_trends["p90_latency_ms"] == [None] * n_b
        assert empty_trends["summary"]["current_p50_latency_ms"] is None
        assert empty_trends["summary"]["current_p90_latency_ms"] is None
        json.dumps(empty_trends, allow_nan=False)

        hdrs = {"Authorization": "Bearer bb-tok-m15"}
        s_empty = client.get("/v1/observability/summary", headers=hdrs)
        assert s_empty.status_code == 200
        se_empty = s_empty.json()["share_export"]
        assert se_empty["avg_latency_ms"] is None
        assert se_empty["p50_latency_ms"] is None
        assert se_empty["p90_latency_ms"] is None

        # Multi-bucket telemetry with empty middle bucket + outlier in latest bucket
        t_early = (fixed_now - timedelta(hours=2)).isoformat()
        t_curr = (fixed_now - timedelta(minutes=10)).isoformat()
        rows = [
            ("n1", 1, "1.1.1.1", 40.0, None, t_early),
            ("n2", 1, "1.1.1.2", 60.0, None, t_early),
        ]
        for idx in range(11):
            rows.append((f"cur-{idx}", 1, "2.2.2.2", 50.0 + idx, None, t_curr))
        rows.extend([
            ("cur-outlier", 1, "2.2.2.99", 9999.0, None, t_curr),
            ("cur-nan", 1, "2.2.2.98", "NaN", None, t_curr),
            ("cur-fail", 0, None, 5000.0, "timeout", t_curr),
        ])
        with st._get_telemetry_conn() as tconn:
            tconn.executemany(
                "INSERT INTO probe_history (node_name, success, exit_ip, latency_ms, error, probed_at) VALUES (?, ?, ?, ?, ?, ?)",
                rows,
            )

        trends = st.get_telemetry_trends(hours=2, bucket_minutes=60, now=fixed_now)
        assert trends["labels"] == ["13:00", "14:00", "15:00"]
        assert trends["p50_latency_ms"][0] == 50.0
        assert trends["p90_latency_ms"][0] == 58.0
        assert trends["p50_latency_ms"][1] is None
        assert trends["p90_latency_ms"][1] is None
        assert trends["p50_latency_ms"][2] == 55.5
        assert trends["p90_latency_ms"][2] < 100.0  # outlier-resistant despite 9999ms spike
        assert trends["avg_latency_ms"][2] > 800.0
        assert trends["summary"]["current_p50_latency_ms"] == trends["p50_latency_ms"][2]
        assert trends["summary"]["current_p90_latency_ms"] == trends["p90_latency_ms"][2]
        json.dumps(trends, allow_nan=False)

        # HTTP /v1/observability/trends carries p50/p90 fields
        now_live = datetime.now()
        with st._get_telemetry_conn() as tconn:
            tconn.execute(
                "INSERT INTO probe_history (node_name, success, exit_ip, latency_ms, error, probed_at) VALUES (?, ?, ?, ?, ?, ?)",
                ("live-ok", 1, "1.1.1.9", 72.0, None, (now_live - timedelta(minutes=2)).isoformat()),
            )
        t_http = client.get("/v1/observability/trends?hours=2&bucket_minutes=60", headers=hdrs)
        assert t_http.status_code == 200
        tj = t_http.json()
        assert "p50_latency_ms" in tj
        assert "p90_latency_ms" in tj
        assert tj["summary"]["current_p50_latency_ms"] == 72.0
        assert tj["summary"]["current_p90_latency_ms"] == 72.0

        # HTTP /v1/observability/summary share_export P50/P90 outlier resistance
        share_regions = ("hk", "sg", "tw")
        share_nodes = [
            _node(
                f"sh-{i:02d}",
                region=share_regions[i % len(share_regions)],
                tags=["clash", f"s{(i % 4) + 1}"],
                latency_ms=40.0 + i,
            )
            for i in range(11)
        ] + [
            _node("sh-outlier", region="jp", tags=["clash", "s4"], latency_ms=4000.0),
        ]
        st.upsert_nodes(share_nodes)
        clash_export_cache.invalidate(api.server)
        s_full = client.get("/v1/observability/summary?share_limit=20&share_min_score=0", headers=hdrs)
        assert s_full.status_code == 200
        se = s_full.json()["share_export"]
        assert se["count"] == 12
        assert se["p50_latency_ms"] == 45.5
        assert se["p90_latency_ms"] == 49.9
        assert se["avg_latency_ms"] > 350.0
        assert all(math.isfinite(se[k]) for k in ("avg_latency_ms", "p50_latency_ms", "p90_latency_ms"))

        # Fallback storage without get_telemetry_trends still matches contract shape
        minimal_storage = SimpleNamespace(
            list_nodes=lambda **kw: [],
            get_metrics_bindings_distribution=lambda: [],
            get_active_quarantines=lambda: [],
        )
        monkeypatch.setattr(api.server, "storage", minimal_storage)
        with routes_observability._TRENDS_CACHE_LOCK:
            routes_observability._TRENDS_CACHE.clear()
        t_fallback = client.get("/v1/observability/trends", headers=hdrs)
        assert t_fallback.status_code == 200
        tf = t_fallback.json()
        assert tf["p50_latency_ms"] == []
        assert tf["p90_latency_ms"] == []
        assert tf["summary"]["current_p50_latency_ms"] is None
        assert tf["summary"]["current_p90_latency_ms"] is None
    finally:
        st.close()


# ---------------------------------------------------------------------------
# 3. Geo Self-Healing (subscription_parser + store_nodes)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name,expected",
    [
        # Traditional Chinese aliases
        ("台灣 01", "tw"),
        ("台北-BGP-02", "tw"),
        ("澳門 01", "mo"),
        ("韓國 01", "kr"),
        ("美國 01", "us-west"),
        ("英國 01", "gb"),
        ("德國 01", "de"),
        ("法國 01", "fr"),
        ("荷蘭 01", "nl"),
        # CN flag emoji with HK/TW/MO markers must NOT misclassify as cn
        ("🇨🇳 香港 01", "hk"),
        ("🇨🇳 Hong Kong BGP", "hk"),
        ("🇨🇳 Japan Taiwan", "tw"),
        ("🇨🇳 Tokyo Hong Kong", "hk"),
        ("🇨🇳 Singapore Macau", "mo"),
        ("🇨🇳 s12-HK_01", "hk"),
        ("🇨🇳 TW", "tw"),
        ("🇨🇳 TW 02", "tw"),
        ("🇨🇳 台灣 01", "tw"),
        ("🇨🇳 台北 01", "tw"),
        ("🇨🇳 Taipei 01", "tw"),
        ("🇨🇳 澳門", "mo"),
        ("🇨🇳 MO 01", "mo"),
        ("🇨🇳 Macau 01", "mo"),
        # Genuine mainland China with CN flag remains cn
        ("🇨🇳 北京", "cn"),
        ("🇨🇳 上海 CN2", "cn"),
        ("🇨🇳 China Mobile", "cn"),
        ("🇨🇳 中国电信", "cn"),
    ],
)
def test_region_of_traditional_chinese_and_cn_flag_sar_precedence(name, expected):
    assert region_of(name) == expected


@pytest.mark.parametrize("bad_region", ["", "misc", "MISC", "global", "unknown"])
def test_store_nodes_unclassified_region_heals_in_db_and_snapshot(tmp_path, bad_region):
    st = Storage(str(tmp_path / f"heal_{bad_region or 'empty'}.db"))
    try:
        node = ProxyNode(
            name="sub-misc-01",
            host="127.0.0.1",
            port=25950,
            protocol="socks5h",
            region=bad_region,
            egress_type=EgressType.CLASH_PROXY.value,
            tags=["clash", "bridge", "sub", "s12"],
            provider_region="",
        )
        st.upsert_node(node)
        # Prime in-memory snapshot before probe result to verify snapshot + DB stay in sync
        snap_before = st.list_nodes_snapshot()
        assert [n.region for n in snap_before if n.name == "sub-misc-01"] == [bad_region]

        st.update_probe_result(
            ProbeResult(
                node_name="sub-misc-01",
                success=True,
                exit_ip="203.0.113.77",
                latency_ms=110.0,
                country_code="US",
            )
        )

        db_node = st.get_node("sub-misc-01")
        assert db_node is not None
        assert db_node.region == "us-west"
        assert db_node.provider_region == "us-west"
        assert "geo-fixed" in db_node.tags

        snap_after = next(n for n in st.list_nodes_snapshot() if n.name == "sub-misc-01")
        assert snap_after.region == "us-west"
        assert snap_after.provider_region == "us-west"
        assert "geo-fixed" in snap_after.tags

        # Idempotent repeat probe does not duplicate tag or increment drift counter again
        st.update_probe_result(
            ProbeResult(
                node_name="sub-misc-01",
                success=True,
                exit_ip="203.0.113.77",
                latency_ms=105.0,
                country_code="US",
            )
        )
        db_again = st.get_node("sub-misc-01")
        assert db_again.tags.count("geo-fixed") == 1
        with sqlite3.connect(st.db_path) as conn:
            drift_sum = conn.execute(
                "SELECT COALESCE(SUM(value), 0) FROM runtime_metrics WHERE name = 'ip_pool_region_drift_fixed_total'"
            ).fetchone()[0]
        assert drift_sum == 1.0
    finally:
        st.close()


@pytest.mark.parametrize(
    "locked_tag",
    ["geo-locked", "region-override", "private", "residential", "geo-fixed", "manual-geo-fixed", "GEO-LOCKED"],
)
def test_store_nodes_locked_tags_prevent_misc_reclassification(tmp_path, locked_tag):
    st = Storage(str(tmp_path / f"locked_{locked_tag}.db"))
    try:
        node = ProxyNode(
            name="locked-misc-01",
            host="127.0.0.1",
            port=25951,
            protocol="socks5h",
            region="misc",
            egress_type=EgressType.CLASH_PROXY.value,
            tags=["clash", locked_tag],
            provider_region="misc",
        )
        st.upsert_node(node)
        st.list_nodes_snapshot()

        st.update_probe_result(
            ProbeResult(
                node_name="locked-misc-01",
                success=True,
                exit_ip="203.0.113.88",
                latency_ms=90.0,
                country_code="JP",
            )
        )

        db_node = st.get_node("locked-misc-01")
        assert db_node.region == "misc"
        assert db_node.provider_region == "misc"
        if locked_tag != "geo-fixed":
            assert "geo-fixed" not in db_node.tags
        snap_node = next(n for n in st.list_nodes_snapshot() if n.name == "locked-misc-01")
        assert snap_node.region == "misc"
    finally:
        st.close()


@pytest.mark.parametrize("sentinel_cc", ["XX", "xx", "zz", "ZZ", "T1", "t1", "XA", "xb"])
def test_sentinel_country_codes_never_pin_misc_nodes(tmp_path, sentinel_cc):
    assert region_from_country(sentinel_cc) is None
    st = Storage(str(tmp_path / f"sentinel_{sentinel_cc}.db"))
    try:
        st.upsert_node(
            ProxyNode(
                name="misc-sentinel-01",
                host="127.0.0.1",
                port=25952,
                protocol="socks5h",
                region="misc",
                egress_type=EgressType.CLASH_PROXY.value,
                tags=["clash", "sub", "s12"],
                provider_region="misc",
            )
        )
        st.list_nodes_snapshot()
        st.update_probe_result(
            ProbeResult(
                node_name="misc-sentinel-01",
                success=True,
                exit_ip="203.0.113.99",
                latency_ms=100.0,
                country_code=sentinel_cc,
            )
        )
        db_node = st.get_node("misc-sentinel-01")
        assert db_node is not None
        assert db_node.region == "misc"
        assert db_node.provider_region == "misc"
        assert "geo-fixed" not in db_node.tags
        snap_node = next(n for n in st.list_nodes_snapshot() if n.name == "misc-sentinel-01")
        assert snap_node.region == "misc"
    finally:
        st.close()


def test_observability_rejects_negative_latencies_uniformly(tmp_path, monkeypatch):
    neg_node = _node("neg-lat-01", region="hk", tags=["clash", "s1"], latency_ms=-12.5)
    st, client = _setup_obs(tmp_path, monkeypatch, [neg_node])
    try:
        hdrs = {"Authorization": "Bearer bb-tok-m15"}
        nodes_res = client.get("/v1/observability/nodes", headers=hdrs)
        assert nodes_res.status_code == 200
        assert nodes_res.json()["items"][0]["latency_ms"] is None

        sum_res = client.get("/v1/observability/summary?share_min_score=0", headers=hdrs)
        assert sum_res.status_code == 200
        se = sum_res.json()["share_export"]
        assert se["selected_nodes"][0]["latency_ms"] is None
        assert se["avg_latency_ms"] is None
        assert se["p50_latency_ms"] is None
        assert se["p90_latency_ms"] is None
    finally:
        st.close()
