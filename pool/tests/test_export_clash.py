"""
tests/test_export_clash.py - GET /v1/export/clash (best-node export for mihomo-suite)

Contract under test (2026-12-03 ip-pool -> clash 站订阅接入):
* only healthy nodes at/above min_score are exported
* (host, port) endpoint dedup keeps the best-score representative
* deterministic ranking: score desc, latency asc, name asc tie-break
* limit caps the result and `truncated`/`total_qualified` report the cut
* region filter is exact-match
* auth: when API_TOKEN is set the endpoint requires Bearer like any /v1 route
* 2026-12-04 口径裁定: 评分用 provenance-free export_score (延迟+稳定性+验真),
  池内 quality_score (含 provenance) 不参与导出排序/门槛
* 2026-12-10 §108 代际契约: 成员按 sweep 冻结 (同代内轮询不重排/不补位),
  CN 剔除, exit_ip 去重, fault-domain 上限, 每代新入 ≤5, 载荷带
  generation/membership_hash/composition 与出口画像字段
"""

import itertools

import pytest
from starlette.testclient import TestClient

import api.server
from api import clash_export_cache
from core.models import ProxyNode, HealthStatus

# Distinct egress per node: exit_ip dedupe is on by default, so tests that model
# several *different* exits must not accidentally share one loopback-looking IP.
_EXIT_IPS = itertools.count(1)


def _node(name, host, port, score, region="us-west", status=HealthStatus.HEALTHY.value,
          tier="standard", latency_ms=None, exit_ip=None,
          consecutive_failures=0):
    if exit_ip is None:
        # 1..250 wrap is far above the ~60 nodes any single test creates.
        exit_ip = f"203.0.113.{(next(_EXIT_IPS) - 1) % 250 + 1}"
    return ProxyNode(
        name=name, host=host, port=port, region=region,
        egress_type="native_ipv4", status=status,
        quality_score=score, tier=tier,
        latency_ms=latency_ms, exit_ip=exit_ip,
        consecutive_failures=consecutive_failures,
    )


@pytest.fixture
def client():
    return TestClient(api.server.app)


def _seed(*nodes):
    for n in nodes:
        api.server.storage.upsert_node(n)


def test_export_clash_basic_shape(client):
    _seed(_node("a", "10.144.144.3", 10801, 80, latency_ms=200))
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
    # score 是 export_score (无 provenance): healthy20+low25+exit10=55/60 -> 92
    assert p["score"] == 92


def test_export_clash_ignores_provenance_quality_score(client):
    # 2026-12-04 口径: quality_score (含 provenance) 不参与门槛与排序。
    # 自建高分 (quality_score=95) 但延迟烂 vs 第三方低分 (55) 但 RTT 快:
    # 导出只看 export_score -> 快的进, quality_score 95 的出局。
    # min_score 显式钉 70: 默认已按 §114 降到 65, 而 67 档（这里慢节点的分数）
    # 在新默认下本就可导出; 本测考的是 provenance 是否参与, 不是默认门槛。
    _seed(
        _node("selfhosted-slow", "10.0.0.1", 1000, 95, latency_ms=2000),   # (10+20+10)/60=67
        _node("thirdparty-fast", "10.0.0.2", 1001, 55, latency_ms=100),    # (30+20+10)/60=100
    )
    data = client.get("/v1/export/clash", params={"min_score": 70}).json()
    assert [p["name"] for p in data["proxies"]] == ["thirdparty-fast"]
    assert data["proxies"][0]["score"] == 100


def test_export_clash_only_healthy_and_min_score(client):
    _seed(
        _node("low", "10.0.0.1", 1000, 69, latency_ms=2000),               # 67
        _node("unhealthy", "10.0.0.2", 1000, 95, status=HealthStatus.DEAD.value),
        _node("ok", "10.0.0.3", 1000, 70, latency_ms=200),                 # 92
    )
    data = client.get("/v1/export/clash", params={"min_score": 70}).json()
    names = [p["name"] for p in data["proxies"]]
    assert names == ["ok"]


def test_export_clash_default_min_score_admits_overseas_band(client):
    """§114: 默认 65 —— 67 档 (海外节点) 可导出, 但 50 档仍被挡。

    70 曾卡在 83/67 两档之间, 导致所有海外节点 (到 tebi 的 RTT 必 >700ms)
    无法导出, `region=us-east` 在生产上恒为空。
    """
    _seed(
        _node("home", "10.0.0.1", 1000, 80, latency_ms=200),               # 92
        _node("overseas", "10.0.0.2", 1001, 80, region="us-east", latency_ms=2000),  # 67
        _node("hopeless", "10.0.0.3", 1002, 80, latency_ms=6000),          # 50
    )
    data = client.get("/v1/export/clash").json()
    assert [p["name"] for p in data["proxies"]] == ["home", "overseas"]
    assert data["total_qualified"] == 2

    # The §114 motivation: region-scoped pulls are no longer empty.
    east = client.get("/v1/export/clash", params={"region": "us-east"}).json()
    assert [p["name"] for p in east["proxies"]] == ["overseas"]


def test_export_clash_min_score_query_override(client):
    _seed(
        _node("mid", "10.0.0.1", 1000, 75, latency_ms=500),                # (20+20+10)/60=83
        _node("high", "10.0.0.2", 1001, 90, latency_ms=100),               # 100
    )
    data = client.get("/v1/export/clash", params={"min_score": 90}).json()
    assert [p["name"] for p in data["proxies"]] == ["high"]
    assert data["min_score"] == 90


def test_export_clash_endpoint_dedup_keeps_best(client):
    # same (host, port) registered twice under different names: one entry only,
    # represented by the best-export-score node of that endpoint
    _seed(
        _node("dup-low", "10.0.0.1", 1080, 70, latency_ms=500),            # 83
        _node("dup-high", "10.0.0.1", 1080, 85, latency_ms=200),           # 92
        _node("other", "10.0.0.2", 1080, 60, latency_ms=500),              # 83
    )
    data = client.get("/v1/export/clash", params={"min_score": 0}).json()
    endpoints = [(p["server"], p["port"]) for p in data["proxies"]]
    assert len(endpoints) == len(set(endpoints))
    names = [p["name"] for p in data["proxies"]]
    # dup-high (92) represents the shared endpoint; dup-low (83) is suppressed
    assert names == ["dup-high", "other"]
    assert "dup-low" not in names


def test_export_clash_ranking_deterministic(client):
    _seed(
        _node("b-70", "10.0.0.1", 1001, 70, latency_ms=500),
        _node("a-70", "10.0.0.2", 1002, 70, latency_ms=500),
        _node("z-90", "10.0.0.3", 1003, 90, latency_ms=100),
    )
    data = client.get("/v1/export/clash").json()
    assert [p["name"] for p in data["proxies"]] == ["z-90", "a-70", "b-70"]


def test_export_clash_limit_and_truncated(client):
    for i in range(8):
        _seed(_node(f"n{i:02d}", f"10.0.1.{i}", 2000 + i, 70 + i, latency_ms=500))
    data = client.get("/v1/export/clash", params={"limit": 3}).json()
    assert data["count"] == 3
    assert data["limit"] == 3
    assert data["total_qualified"] == 8
    assert data["truncated"] is True
    # export_score 同分 (83) 时按 name 升序 tie-break
    assert [p["name"] for p in data["proxies"]] == ["n00", "n01", "n02"]


def test_export_clash_limit_bounds(client):
    assert client.get("/v1/export/clash", params={"limit": -1}).status_code == 422
    assert client.get("/v1/export/clash", params={"limit": 0}).status_code == 200
    assert client.get("/v1/export/clash", params={"limit": 2000}).status_code == 200
    assert client.get("/v1/export/clash", params={"limit": 2001}).status_code == 422


def test_export_clash_region_filter(client):
    _seed(
        _node("us1", "10.0.0.1", 1000, 90, region="us-west", latency_ms=200),
        _node("jp1", "10.0.0.2", 1001, 85, region="tokyo", latency_ms=200),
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


def test_export_clash_relay_rewrite_when_host_configured(client, monkeypatch):
    """设 IP_POOL_EXPORT_RELAY_HOST 后: 条目改写为中继网关 HTTP 代理
    (type=http, 网关入站是 forward-proxy 非 SOCKS5), username 是纯路由元数据
    (dunder node_ 凭据, 网关 parse_proxy_credentials 可解析 pinned_node),
    udp=false (网关 HTTP 入站不承载 UDP relay)。"""
    monkeypatch.setattr(api.server, "_EXPORT_RELAY_HOST", "10.144.144.32")
    monkeypatch.setattr(api.server, "_EXPORT_RELAY_PORT", 9101)
    _seed(_node("relay-me", "127.0.0.1", 26704, 80, latency_ms=200))
    res = client.get("/v1/export/clash")
    assert res.status_code == 200
    p = res.json()["proxies"][0]
    assert p["server"] == "10.144.144.32"
    assert p["port"] == 9101
    assert p["type"] == "http"
    assert p["udp"] is False
    assert p["username"] == "clash-export__node_relay-me"

    # 用户名必须能被网关凭据解析器还原出 pinned_node (导出↔网关契约)
    from gateway.auth import parse_proxy_credentials
    parsed = parse_proxy_credentials(p["username"])
    assert parsed.pinned_node == "relay-me"


def test_export_clash_never_leaks_gateway_password(client, monkeypatch):
    """2026-12-04 口径: 导出体是路由元数据, 绝不携带 GATEWAY_PASSWORD ——
    密码由 tebi 受信任 import 侧本地读取 secret 补入。即使网关密码已设,
    响应中也无 password 字段、无明文 secret。"""
    monkeypatch.setattr(api.server, "_EXPORT_RELAY_HOST", "10.144.144.32")
    monkeypatch.setattr(api.server, "_EXPORT_RELAY_PORT", 9101)
    monkeypatch.setenv("GATEWAY_PASSWORD", "gw-pass-topsecret-123")
    _seed(_node("np", "127.0.0.1", 26704, 80, latency_ms=200))
    res = client.get("/v1/export/clash")
    p = res.json()["proxies"][0]
    assert "password" not in p
    assert "gw-pass-topsecret-123" not in res.text


def test_export_clash_relay_rewrite_encodes_special_node_names(client, monkeypatch):
    """编码契约: 节点名含 `__`/`%`/空格/`_`/大写时, username 里的 pinned token
    必须被编码成 dunder 切分安全的形式, 且网关解析器能完整还原原节点名。"""
    monkeypatch.setattr(api.server, "_EXPORT_RELAY_HOST", "10.144.144.32")
    monkeypatch.setattr(api.server, "_EXPORT_RELAY_PORT", 9101)
    tricky = "clash__25980 sub%033-X_9"
    _seed(_node(tricky, "127.0.0.1", 26704, 80, latency_ms=200))
    p = client.get("/v1/export/clash").json()["proxies"][0]

    # 编码值内不得出现字面 `_` (否则 dunder 按 `node_` 前缀/`__` 切分会截断)
    token = p["username"].split("__node_", 1)[1]
    assert "_" not in token
    from gateway.auth import parse_proxy_credentials
    parsed = parse_proxy_credentials(p["username"])
    assert parsed.pinned_node == tricky


def test_export_clash_no_relay_rewrite_by_default(client, monkeypatch):
    """未设 IP_POOL_EXPORT_RELAY_HOST (默认) 维持原样导出, 无凭据字段。"""
    monkeypatch.setattr(api.server, "_EXPORT_RELAY_HOST", "")
    monkeypatch.delenv("GATEWAY_PASSWORD", raising=False)
    _seed(_node("direct-me", "127.0.0.1", 26704, 80, latency_ms=200))
    p = client.get("/v1/export/clash").json()["proxies"][0]
    assert p["server"] == "127.0.0.1"
    assert p["port"] == 26704
    assert p["type"] == "socks5"
    assert "username" not in p
    assert "password" not in p


# ---------------------------------------------------------------------------
# 2026-12-10 §108: generation cache, payload metadata, composition policy
# ---------------------------------------------------------------------------


def test_export_clash_payload_carries_generation_and_egress_fields(client):
    _seed(_node("meta", "10.9.0.1", 1080, 80, latency_ms=200, exit_ip="198.51.100.7"))
    data = client.get("/v1/export/clash").json()

    assert data["generation"] >= 1
    assert data["generated_at"]                      # ISO timestamp of the generation
    assert len(data["membership_hash"]) == 16
    assert data["eligible"] == 1
    assert set(data["composition"]) == {
        "regions", "egress_types", "fault_domains", "sources", "ipv4_capable",
        "residential_count",
    }
    assert data["composition"]["ipv4_capable"] == 1

    p = data["proxies"][0]
    assert p["egress_type"] == "native_ipv4"
    assert p["exit_ip"] == "198.51.100.7"
    assert p["fault_domain"] == "10.9.0.1"           # explicit fault_domain empty -> host


def test_export_clash_generation_frozen_within_sweep(client):
    """A probe write mid-generation must not reorder or re-score the payload."""
    _seed(*[
        _node(f"n{i:02d}", f"10.9.1.{i}", 1080 + i, 80, latency_ms=500)
        for i in range(5)
    ])
    first = client.get("/v1/export/clash").json()
    names = [p["name"] for p in first["proxies"]]
    scores = [p["score"] for p in first["proxies"]]

    # Sweep-style mid-generation write: n04 becomes the fastest node in the pool.
    with api.server.storage._get_conn() as conn:
        conn.execute("UPDATE nodes SET latency_ms = 120 WHERE name = 'n04'")

    second = client.get("/v1/export/clash").json()
    assert second["generation"] == first["generation"]
    assert [p["name"] for p in second["proxies"]] == names
    assert [p["score"] for p in second["proxies"]] == scores
    assert second["membership_hash"] == first["membership_hash"]


def test_export_clash_drops_unservable_member_until_next_generation(client):
    _seed(
        _node("keep", "10.9.2.1", 1080, 80, latency_ms=500),
        _node("drop", "10.9.2.2", 1081, 80, latency_ms=500),
    )
    first = client.get("/v1/export/clash").json()
    assert first["count"] == 2

    with api.server.storage._get_conn() as conn:
        conn.execute("UPDATE nodes SET status = 'dead' WHERE name = 'drop'")

    mid = client.get("/v1/export/clash").json()
    assert mid["generation"] == first["generation"]     # no mid-generation refill
    assert [p["name"] for p in mid["proxies"]] == ["keep"]

    # The next sweep-end generation re-selects from healthy rows only.
    snap = clash_export_cache.refresh_generation(api.server, "test")
    assert snap.generation > first["generation"]
    assert [n.name for n in snap.nodes] == ["keep"]


def test_export_clash_newcomer_budget_bounds_churn(client):
    """10 better nodes appear: at most 5 displace incumbents in one generation."""
    for i in range(30):
        _seed(_node(f"old{i:02d}", f"10.10.0.{i}", 3000 + i, 80, latency_ms=500))
    first = client.get("/v1/export/clash").json()
    assert [p["name"] for p in first["proxies"]] == [f"old{i:02d}" for i in range(30)]

    for i in range(10):
        _seed(_node(f"new{i:02d}", f"10.11.0.{i}", 4000 + i, 80, latency_ms=100))

    snap = clash_export_cache.refresh_generation(api.server, "test")
    assert snap.generation > first["generation"]
    assert len(snap.nodes) == 30
    assert snap.newcomers == 5
    names = [n.name for n in snap.nodes]
    assert sum(1 for n in names if n.startswith("new")) == 5
    assert sum(1 for n in names if n.startswith("old")) == 25
    # The five challengers are the best-scoring ones, in quality order.
    assert names[:5] == [f"new{i:02d}" for i in range(5)]


def test_export_clash_excludes_cn_by_default(client, monkeypatch):
    _seed(
        _node("cn-fast", "10.12.0.1", 1080, 80, region="cn", latency_ms=100),
        _node("us-slow", "10.12.0.2", 1081, 80, region="us-west", latency_ms=500),
    )
    names = [p["name"] for p in client.get("/v1/export/clash").json()["proxies"]]
    assert names == ["us-slow"]

    monkeypatch.setattr(api.server, "_EXPORT_CLASH_EXCLUDE_CN", False)
    clash_export_cache.reset(api.server)
    names = [p["name"] for p in client.get("/v1/export/clash").json()["proxies"]]
    assert names == ["cn-fast", "us-slow"]


def test_export_clash_generation_metrics_rendered(client):
    _seed(_node("met", "10.13.0.1", 1080, 80, latency_ms=200))
    client.get("/v1/export/clash")
    text = client.get("/metrics").text

    assert "ip_pool_export_members" in text
    assert "ip_pool_export_eligible" in text
    assert 'ip_pool_export_generation_total{trigger="cold"}' in text
    assert "ip_pool_export_newcomers_total" in text


def test_export_clash_filtered_generation_does_not_overwrite_default_gauges(client):
    """§114 P2-2: 无 label 的 gauge 描述的是 sweep 刷新的默认代际。

    带 region/min_score/limit 的过滤请求会自建代际、成员少得多；若它也写这些
    gauge，`ip_pool_export_members` 就会在默认值与被过滤的小集合之间跳动，
    值班时无从判断当前值对应哪组参数。过滤代际仍递增带 trigger 的 counter，
    但不得覆盖默认代际的无 label gauge。
    """
    _seed(
        _node("home", "10.15.0.1", 1080, 80, latency_ms=200),                     # 92
        _node("east1", "10.15.0.2", 1081, 80, region="us-east", latency_ms=2000),  # 67
        _node("east2", "10.15.0.3", 1082, 80, region="us-east", latency_ms=2000),  # 67
    )

    def _gauge(name):
        for m in api.server.storage.get_runtime_metrics():
            if m["name"] == name and m["labels"] == {}:
                return m["value"]
        return None

    default = client.get("/v1/export/clash").json()
    assert default["count"] == 3
    assert _gauge("ip_pool_export_members") == 3
    assert _gauge("ip_pool_export_eligible") == 3

    # A region-scoped pull builds its own generation (2 members); it must not
    # clobber the default generation's gauge with the smaller value.
    east = client.get("/v1/export/clash", params={"region": "us-east"}).json()
    assert east["count"] == 2
    assert _gauge("ip_pool_export_members") == 3
    assert _gauge("ip_pool_export_eligible") == 3


def test_list_nodes_by_names_returns_only_requested(storage):
    storage.upsert_node(_node("want-a", "10.14.0.1", 1080, 80, latency_ms=200))
    storage.upsert_node(_node("want-b", "10.14.0.2", 1081, 80, latency_ms=200))
    storage.upsert_node(_node("other", "10.14.0.3", 1082, 80, latency_ms=200))

    got = storage.list_nodes_by_names(["want-b", "want-a", "missing"])
    assert [n.name for n in got] == ["want-a", "want-b"]
    assert storage.list_nodes_by_names([]) == []
