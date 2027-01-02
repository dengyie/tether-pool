"""Regression tests for scoped HMAC export credentials, shareability guards, and region balance."""

import asyncio
import base64
import itertools
import math

import pytest
from starlette.testclient import TestClient

import api.server
from api import clash_export_cache
from core.auth_utils import (
    EXPORT_TOKEN_PREFIX,
    derive_export_password,
    gateway_export_secret,
    verify_export_password,
)
from core.export_selector import (
    SHARE_ALLOW_TAG,
    SHARE_DENY_TAG,
    SelectionConfig,
    diversity_key_of,
    is_node_export_shareable,
    select_nodes,
    source_bucket_of,
)
from core.metrics import MetricsCollector
from core.models import HealthStatus, ProxyNode
from core.router import Router
from core.storage import Storage
from gateway.server import ForwardProxyGateway

_IP_SEQ = itertools.count(10)


def _node(
    name: str,
    *,
    region: str = "jp",
    egress_type: str = "clash_proxy",
    tags: list[str] | None = None,
    status: str = HealthStatus.HEALTHY.value,
    latency_ms: float = 150.0,
    fault_domain: str = "bridge-a",
    host: str = "10.144.144.9",
    port: int = 3100,
    exit_ip: str | None = None,
) -> ProxyNode:
    i = next(_IP_SEQ)
    return ProxyNode(
        name=name,
        host=host,
        port=port + i,
        region=region,
        egress_type=egress_type,
        tags=list(tags or []),
        status=status,
        latency_ms=latency_ms,
        fault_domain=fault_domain,
        exit_ip=exit_ip or f"203.0.113.{i % 240 + 1}",
    )


def test_derive_and_verify_export_password(monkeypatch):
    secret = "super-export-secret-0123456789abcdef"
    pw = derive_export_password(secret, "clash-01")
    assert pw.startswith(EXPORT_TOKEN_PREFIX)
    assert len(pw) == len(EXPORT_TOKEN_PREFIX) + 24
    assert pw == derive_export_password(secret, "clash-01")

    assert verify_export_password(secret, "clash-01", pw) is True
    assert verify_export_password(secret, "clash-02", pw) is False
    assert verify_export_password("wrong-secret", "clash-01", pw) is False
    assert verify_export_password(secret, "clash-01", "not_exp_" + pw[4:]) is False
    assert derive_export_password("", "clash-01") == ""

    monkeypatch.setenv("GATEWAY_EXPORT_SECRET", "  abc  ")
    assert gateway_export_secret() == "abc"


def test_shareability_guard_blocks_residential_private_cn_and_unapproved_native():
    cn = _node("cn-node", region="cn", egress_type="clash_proxy")
    res = _node("pigeonw-res", tags=["clash", "residential"], egress_type="clash_proxy")
    priv = _node("priv-node", tags=["private"], egress_type="clash_proxy")
    self_h = _node("self-h", tags=["self_hosted"], egress_type="clash_proxy")
    nat = _node("nat-v4", tags=["native"], egress_type="native_ipv4")
    shared_ok = _node("nat-allowed", tags=["native", SHARE_ALLOW_TAG], egress_type="native_ipv4")
    denied = _node("explicit-deny", tags=[SHARE_ALLOW_TAG, SHARE_DENY_TAG], egress_type="clash_proxy")
    normal_clash = _node("skyward-01", tags=["clash", "skyward"], egress_type="clash_proxy")

    assert is_node_export_shareable(cn) is False
    assert is_node_export_shareable(res) is False
    assert is_node_export_shareable(priv) is False
    assert is_node_export_shareable(self_h) is False
    assert is_node_export_shareable(nat, exclude_native=True) is False
    assert is_node_export_shareable(nat, exclude_native=False) is True
    assert is_node_export_shareable(shared_ok, exclude_native=True) is True
    assert is_node_export_shareable(denied, exclude_native=False) is False
    assert is_node_export_shareable(normal_clash, exclude_native=True) is True

    sel_share = select_nodes(
        [cn, res, priv, self_h, nat, shared_ok, denied, normal_clash],
        SelectionConfig(limit=10, exclude_residential=True, exclude_native=True),
    )
    assert [n.name for n in sel_share.nodes] == ["nat-allowed", "skyward-01"]


def test_region_cap_balances_export_across_regions():
    nodes = [
        _node(f"jp-{i:02d}", region="jp", fault_domain=f"fd-{i}", latency_ms=100 + i)
        for i in range(8)
    ] + [
        _node(f"hk-{i:02d}", region="hk", fault_domain=f"fd-{i}", latency_ms=200 + i)
        for i in range(3)
    ] + [
        _node(f"sg-{i:02d}", region="sg", fault_domain=f"fd-{i}", latency_ms=250 + i)
        for i in range(3)
    ]
    sel = select_nodes(nodes, SelectionConfig(limit=8, region_cap=3, fault_domain_cap=0))
    regions = {}
    for n in sel.nodes:
        regions[n.region] = regions.get(n.region, 0) + 1
    assert regions["jp"] == 3
    assert regions["hk"] == 3
    assert regions["sg"] == 2


def test_api_export_clash_share_mode_and_scoped_passwords(monkeypatch):
    master = "master-gw-secret-never-export"
    export_secret = "export-hmac-secret-9999"
    monkeypatch.setenv("GATEWAY_PASSWORD", master)
    monkeypatch.setenv("GATEWAY_EXPORT_SECRET", export_secret)
    monkeypatch.setattr(api.server, "_EXPORT_RELAY_HOST", "10.144.144.32")
    monkeypatch.setattr(api.server, "_EXPORT_RELAY_PORT", 9101)
    monkeypatch.setattr(api.server, "_EXPORT_SECRET", export_secret)

    api.server.storage.upsert_nodes([
        _node("skyward-hk-01", region="hk", tags=["clash"], egress_type="clash_proxy"),
        _node("pigeonw-res-01", region="th", tags=["clash", "residential"], egress_type="clash_proxy"),
        _node("gcp-tw-native-v4", region="tw", tags=["self_hosted", "native"], egress_type="native_ipv4"),
    ])

    client = TestClient(api.server.app)
    res = client.get("/v1/export/clash", params={"mode": "share"})
    assert res.status_code == 200
    assert res.headers.get("x-contract-version") == "clash-export.v1"
    assert master not in res.text

    data = res.json()
    names = [p["name"] for p in data["proxies"]]
    assert names == ["skyward-hk-01"]
    p = data["proxies"][0]
    assert p["display_name"] == "🇭🇰 香港 · skyward-hk-01"
    assert p["type"] == "http"
    assert p["auth_scope"] == "pinned_export"
    assert p["password"] == derive_export_password(export_secret, "skyward-hk-01")
    assert verify_export_password(export_secret, "skyward-hk-01", p["password"])


async def _send_connect(port: int, auth_user: str, auth_pass: str) -> bytes:
    token = base64.b64encode(f"{auth_user}:{auth_pass}".encode("utf-8")).decode("ascii")
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    req = (
        f"CONNECT example.com:443 HTTP/1.1\r\n"
        f"Host: example.com:443\r\n"
        f"Proxy-Authorization: Basic {token}\r\n\r\n"
    ).encode("ascii")
    writer.write(req)
    await writer.drain()
    resp = await asyncio.wait_for(reader.read(1024), timeout=5.0)
    writer.close()
    await writer.wait_closed()
    return resp


@pytest.mark.asyncio
async def test_gateway_enforces_scoped_export_credentials(tmp_path, monkeypatch):
    db_path = str(tmp_path / "gw_scoped.db")
    master = "master-secret-abc"
    export_secret = "export-secret-xyz"
    monkeypatch.setenv("GATEWAY_PASSWORD", master)
    monkeypatch.setenv("GATEWAY_EXPORT_SECRET", export_secret)

    storage = Storage(db_path=db_path)
    router = Router(storage)
    storage.upsert_nodes([
        _node("clash-hk-01", region="hk", tags=["clash"], egress_type="clash_proxy"),
        _node("home-win-native-v4", region="cn", tags=["self_hosted", "residential"], egress_type="native_ipv4"),
        _node("pigeonw-res-01", region="th", tags=["clash", "residential"], egress_type="clash_proxy"),
        _node("gcp-tw-native-v4", region="tw", tags=["self_hosted", "native"], egress_type="native_ipv4"),
    ])

    gateway = ForwardProxyGateway(storage, router, host="127.0.0.1", port=0)

    async def _fake_connect(*, node, target_host, target_port, allow_emergency_bridge=False):
        r = asyncio.StreamReader()
        r.feed_eof()

        class _DummyWriter:
            def is_closing(self):
                return True

            def close(self):
                pass

            async def wait_closed(self):
                pass

        return (node, r, _DummyWriter())

    monkeypatch.setattr(gateway, "connect_upstream_adaptive", _fake_connect)
    monkeypatch.setattr(gateway, "_relay_and_monitor", lambda *a, **kw: asyncio.sleep(0))

    server = await asyncio.start_server(gateway.handle_client, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        good_pw = derive_export_password(export_secret, "clash-hk-01")
        # 1. Valid scoped token for matching shareable pinned node -> 200
        ok_resp = await _send_connect(port, "clash-export__node_clash-hk-01", good_pw)
        assert b"200 Connection Established" in ok_resp

        # 2. Same exp_* used for another pinned_node -> 407
        swap_resp = await _send_connect(port, "clash-export__node_home-win-native-v4", good_pw)
        assert b"407 Proxy Authentication Required" in swap_resp

        # 3. Exp_* used for non-pinned dynamic routing -> 407
        dyn_resp = await _send_connect(port, "attacker__region_cn", good_pw)
        assert b"407 Proxy Authentication Required" in dyn_resp

        # 4. Exp_* with mutation flags rebind_true or non-default service -> 407
        reb_resp = await _send_connect(port, "clash-export__node_clash-hk-01__rebind_true", good_pw)
        assert b"407 Proxy Authentication Required" in reb_resp
        svc_resp = await _send_connect(port, "clash-export__node_clash-hk-01__service_zcode-hub", good_pw)
        assert b"407 Proxy Authentication Required" in svc_resp

        # 5. Even with valid exp_* derived for forbidden nodes -> 503 export_forbidden
        for forbidden in ("home-win-native-v4", "pigeonw-res-01", "gcp-tw-native-v4"):
            fpw = derive_export_password(export_secret, forbidden)
            fresp = await _send_connect(port, f"clash-export__node_{forbidden}", fpw)
            assert b"503 Service Unavailable" in fresp

        # 6. Master GATEWAY_PASSWORD still allowed for all internal routes
        mresp = await _send_connect(port, "clash-export__node_home-win-native-v4", master)
        assert b"200 Connection Established" in mresp
    finally:
        server.close()
        await server.wait_closed()
        storage.close()


def test_shareability_guard_warp_and_source_bucket_diversity():
    warp = _node("warp-jp", region="jp", egress_type="warp_ipv6", tags=["warp"])
    warp_allow = _node("warp-ok", region="jp", egress_type="warp_ipv6", tags=["warp", SHARE_ALLOW_TAG])
    warp_deny = _node("warp-deny", region="jp", egress_type="warp_ipv6", tags=[SHARE_ALLOW_TAG, SHARE_DENY_TAG])

    assert is_node_export_shareable(warp) is True
    assert is_node_export_shareable(warp, exclude_warp=False) is True
    assert is_node_export_shareable(warp, exclude_warp=True) is False
    assert is_node_export_shareable(warp_allow, exclude_warp=True) is True
    assert is_node_export_shareable(warp_deny, exclude_warp=True) is False

    n_slot = _node("sub-1", tags=["clash", "sub", "s8"], fault_domain="huawei-sub-bridge")
    n_named = _node("sky-1", tags=["clash", "skyward"], fault_domain="huawei-sub-bridge")
    n_prefix_sub = _node("pref-1", tags=["sub:partner-a"], fault_domain="fd-x")
    n_prefix_src = _node("pref-2", tags=["source:vendor-b"], fault_domain="fd-y")
    n_plain = _node("plain-1", tags=["clash"], fault_domain="huawei-sub-bridge")

    assert source_bucket_of(n_slot) == "sub:s8"
    assert source_bucket_of(n_named) == "sub:skyward"
    assert source_bucket_of(n_prefix_sub) == "sub:partner-a"
    assert source_bucket_of(n_prefix_src) == "source:vendor-b"
    assert source_bucket_of(n_plain) == "fd:huawei-sub-bridge"

    assert diversity_key_of(n_slot, use_source_diversity=False) == "huawei-sub-bridge"
    assert diversity_key_of(n_slot, use_source_diversity=True) == "sub:s8"


def test_share_mode_source_diversity_expands_beyond_30_and_caps_same_source_flood(tmp_path):
    regions = ["jp", "hk", "sg", "us-west", "de"]
    sources = ["s8", "s28", "skyward", "teleapisub"]

    # 80 clash_proxy nodes sharing one bridge fault_domain across 4 sources & 5 regions
    nodes = []
    for src in sources:
        for i in range(20):
            nodes.append(
                _node(
                    f"{src}-{i:02d}",
                    region=regions[i % len(regions)],
                    egress_type="clash_proxy",
                    tags=["clash", src],
                    fault_domain="huawei-sub-bridge",
                    latency_ms=150.0 + i,
                )
            )
    # Excluded nodes + 1 share_allow warp_ipv6 override
    nodes.extend([
        _node("warp-blocked", region="jp", egress_type="warp_ipv6", tags=["warp"], latency_ms=120.0),
        _node("warp-allowed", region="de", egress_type="warp_ipv6", tags=["warp", SHARE_ALLOW_TAG], fault_domain="fd-warp", latency_ms=120.0),
        _node("priv-blocked", region="jp", tags=["private"], egress_type="clash_proxy", latency_ms=110.0),
        _node("res-blocked", region="jp", tags=["residential"], egress_type="clash_proxy", latency_ms=110.0),
        _node("self-blocked", region="jp", tags=["self_hosted"], egress_type="clash_proxy", latency_ms=110.0),
        _node("nat-blocked", region="jp", egress_type="native_ipv4", tags=["native"], latency_ms=110.0),
        _node("cn-blocked", region="cn", tags=["clash", "s8"], egress_type="clash_proxy", latency_ms=110.0),
    ])

    st = Storage(str(tmp_path / "share_expand.db"))
    try:
        st.upsert_nodes(nodes)
        state = type("_S", (), {"storage": st, "PROBE_INTERVAL_SECONDS": 300})()
        snap = clash_export_cache.get_export(state, limit=100, min_score=65, region=None, mode="share")
        names = {n.name for n in snap.nodes}
        assert len(snap.nodes) > 30
        assert len(snap.nodes) == 81
        assert "warp-allowed" in names
        for blocked in (
            "warp-blocked",
            "priv-blocked",
            "res-blocked",
            "self-blocked",
            "nat-blocked",
            "cn-blocked",
        ):
            assert blocked not in names
        for src in sources:
            assert snap.composition["sources"][f"sub:{src}"] <= math.ceil(100 * 0.22)
        for reg, cnt in snap.composition["regions"].items():
            assert cnt <= math.ceil(100 * 0.20), reg

        # Same-source flood: 40 s8 nodes + 10 s28 nodes at limit=100 -> s8 capped at 22
        flood_nodes = [
            _node(
                f"flood-s8-{i:02d}",
                region=regions[i % len(regions)],
                egress_type="clash_proxy",
                tags=["clash", "s8"],
                fault_domain="huawei-sub-bridge",
                latency_ms=150.0 + i,
            )
            for i in range(40)
        ] + [
            _node(
                f"other-s28-{i:02d}",
                region=regions[i % len(regions)],
                egress_type="clash_proxy",
                tags=["clash", "s28"],
                fault_domain="huawei-sub-bridge",
                latency_ms=150.0 + i,
            )
            for i in range(10)
        ] + [
            _node("cn-200", region="cn", tags=["clash", "s8"], egress_type="clash_proxy", latency_ms=100.0),
            _node("priv-200", region="jp", tags=["private"], egress_type="clash_proxy", latency_ms=100.0),
            _node("res-200", region="jp", tags=["residential"], egress_type="clash_proxy", latency_ms=100.0),
            _node("self-200", region="jp", tags=["self_hosted"], egress_type="clash_proxy", latency_ms=100.0),
            _node("nat-200", region="jp", egress_type="native_ipv4", tags=["native"], latency_ms=100.0),
        ]
        st_flood = Storage(str(tmp_path / "flood.db"))
        try:
            st_flood.upsert_nodes(flood_nodes)
            state_flood = type("_S", (), {"storage": st_flood, "PROBE_INTERVAL_SECONDS": 300})()
            snap_flood = clash_export_cache.get_export(state_flood, limit=100, min_score=65, region=None, mode="share")
            assert snap_flood.composition["sources"]["sub:s8"] == 22
            assert snap_flood.composition["sources"]["sub:s28"] == 10
            assert len(snap_flood.nodes) == 32

            # At limit=200, blocked categories remain strictly excluded
            snap_200 = clash_export_cache.get_export(state_flood, limit=200, min_score=65, region=None, mode="share")
            names_200 = {n.name for n in snap_200.nodes}
            for blocked in ("cn-200", "priv-200", "res-200", "self-200", "nat-200"):
                assert blocked not in names_200
        finally:
            st_flood.close()
    finally:
        st.close()


def test_api_export_clash_share_limit_150_and_observability_summary_100(tmp_path, monkeypatch):
    st = Storage(str(tmp_path / "track_c_api.db"))
    try:
        regions = ["jp", "hk", "sg", "tw", "us-west", "us-east", "de", "gb"]
        sources = ["s8", "s12", "s28", "skyward", "teleapisub", "freebatch"]
        nodes = []
        for idx in range(160):
            nodes.append(
                _node(
                    f"sub-node-{idx:03d}",
                    region=regions[idx % len(regions)],
                    egress_type="clash_proxy",
                    tags=["clash", sources[idx % len(sources)]],
                    fault_domain="huawei-sub-bridge",
                    latency_ms=140.0 + (idx % 30),
                )
            )
        nodes.extend([
            _node("api-warp-01", region="jp", egress_type="warp_ipv6", tags=["warp"], latency_ms=110.0),
            _node("api-nat-01", region="jp", egress_type="native_ipv4", tags=["native"], latency_ms=110.0),
            _node("api-res-01", region="jp", egress_type="clash_proxy", tags=["residential"], latency_ms=110.0),
            _node("api-priv-01", region="jp", egress_type="clash_proxy", tags=["private"], latency_ms=110.0),
            _node("api-self-01", region="jp", egress_type="clash_proxy", tags=["self_hosted"], latency_ms=110.0),
            _node("api-cn-01", region="cn", egress_type="clash_proxy", tags=["clash", "s8"], latency_ms=110.0),
        ])
        st.upsert_nodes(nodes)

        rt = Router(st)
        mc = MetricsCollector(st)
        monkeypatch.setattr(api.server, "storage", st)
        monkeypatch.setattr(api.server, "router", rt)
        monkeypatch.setattr(api.server, "metrics_collector", mc)
        monkeypatch.setattr(api.server, "API_TOKEN", "")
        monkeypatch.setattr(api.server, "ADMIN_TOKEN", "admin-tok-c")
        monkeypatch.setattr(api.server, "SERVICE_TOKENS", {"backbone": "bb-tok-c"})
        monkeypatch.setattr(api.server, "_EXPORT_RELAY_HOST", "10.144.144.32")
        monkeypatch.setattr(api.server, "_EXPORT_RELAY_PORT", 9101)
        monkeypatch.setattr(api.server, "_EXPORT_SECRET", "track-c-secret-0123456789abcdef")
        monkeypatch.setattr(api.server, "_clash_export_cache", {}, raising=False)

        client = TestClient(api.server.app)

        # Share policy endpoint marks warp_ipv6 unshareable in share mode unless allow
        pol_auto = client.post(
            "/v1/nodes/api-warp-01/share-policy",
            json={"policy": "auto"},
            headers={"Authorization": "Bearer admin-tok-c"},
        )
        assert pol_auto.status_code == 200
        assert pol_auto.json()["shareable_share_mode"] is False

        res_150 = client.get("/v1/export/clash", params={"mode": "share", "limit": 150})
        assert res_150.status_code == 200
        d150 = res_150.json()
        assert d150["count"] > 30
        assert d150["count"] == 150
        assert d150["composition"]["sources"]
        for cnt in d150["composition"]["sources"].values():
            assert cnt <= math.ceil(150 * 0.22)
        for cnt in d150["composition"]["regions"].values():
            assert cnt <= math.ceil(150 * 0.20)
        exported_names = {p["name"] for p in d150["proxies"]}
        for excluded in ("api-warp-01", "api-nat-01", "api-res-01", "api-priv-01", "api-self-01", "api-cn-01"):
            assert excluded not in exported_names

        assert client.get("/v1/export/clash", params={"mode": "share", "limit": 2001}).status_code == 422
        assert client.get("/v1/export/clash", params={"mode": "share", "limit": 0}).status_code == 200
        assert client.get("/v1/export/clash", params={"mode": "share", "limit": 2000}).status_code == 200

        obs_100 = client.get(
            "/v1/observability/summary?share_limit=100",
            headers={"Authorization": "Bearer bb-tok-c"},
        )
        assert obs_100.status_code == 200
        sh = obs_100.json()["share_export"]
        assert sh["limit"] == 100
        assert sh["count"] == 100
        assert sh["sources"]
        assert sum(sh["sources"].values()) == 100

        assert client.get(
            "/v1/observability/summary?share_limit=0",
            headers={"Authorization": "Bearer bb-tok-c"},
        ).status_code == 200
        assert client.get(
            "/v1/observability/summary?share_limit=2000",
            headers={"Authorization": "Bearer bb-tok-c"},
        ).status_code == 200
        assert client.get(
            "/v1/observability/summary?share_limit=2001",
            headers={"Authorization": "Bearer bb-tok-c"},
        ).status_code == 422
    finally:
        st.close()


def test_source_diversity_upgrade_swap_and_share_env_overrides(tmp_path):
    # Pass 3 upgrade swap under use_source_diversity=True replaces weakest node in same source bucket
    s8_a = _node("s8-a", region="jp", tags=["clash", "s8"], fault_domain="huawei-sub-bridge", latency_ms=500.0)
    s8_b = _node("s8-b", region="hk", tags=["clash", "s8"], fault_domain="huawei-sub-bridge", latency_ms=550.0)
    s28_a = _node("s28-a", region="sg", tags=["clash", "s28"], fault_domain="huawei-sub-bridge", latency_ms=600.0)
    s28_b = _node("s28-b", region="de", tags=["clash", "s28"], fault_domain="huawei-sub-bridge", latency_ms=650.0)
    cfg = SelectionConfig(limit=4, fault_domain_cap=2, max_new=2, use_source_diversity=True)
    gen1 = select_nodes([s8_a, s8_b, s28_a, s28_b], cfg)
    assert [n.name for n in gen1.nodes] == ["s8-a", "s8-b", "s28-a", "s28-b"]

    # s8-fast (score 92) beats weakest (s28-b, score 83), must displace s8-b inside sub:s8 rather than s28-b
    s8_fast = _node("s8-fast", region="tw", tags=["clash", "s8"], fault_domain="huawei-sub-bridge", latency_ms=100.0)
    gen2 = select_nodes([s8_a, s8_b, s28_a, s28_b, s8_fast], cfg, prev_names=gen1.names)
    assert {n.name for n in gen2.nodes} == {"s8-fast", "s8-a", "s28-a", "s28-b"}
    assert gen2.composition["sources"] == {"sub:s8": 2, "sub:s28": 2}

    # State-level _EXPORT_CLASH_SHARE_SOURCE_CAP & _EXPORT_CLASH_SHARE_EXCLUDE_WARP overrides
    # Put s8-2 in jp alongside s8-0 so every_region_min=1 (jp, hk, de) does not force 3 slots in sub:s8.
    st = Storage(str(tmp_path / "share_overrides.db"))
    try:
        st.upsert_nodes([
            _node("s8-0", region="jp", tags=["clash", "s8"], latency_ms=150.0),
            _node("s8-1", region="hk", tags=["clash", "s8"], latency_ms=160.0),
            _node("s8-2", region="jp", tags=["clash", "s8"], latency_ms=170.0),
            _node("warp-0", region="de", egress_type="warp_ipv6", tags=["warp"], latency_ms=120.0),
        ])
        state = type(
            "_S",
            (),
            {
                "storage": st,
                "PROBE_INTERVAL_SECONDS": 300,
                "_EXPORT_CLASH_SHARE_SOURCE_CAP": 2,
                "_EXPORT_CLASH_SHARE_EXCLUDE_WARP": False,
            },
        )()
        snap = clash_export_cache.get_export(state, limit=30, min_score=65, region=None, mode="share")
        names = {n.name for n in snap.nodes}
        assert "warp-0" in names
        assert snap.composition["sources"]["sub:s8"] == 2
        assert len(snap.nodes) == 3
    finally:
        st.close()


def test_share_mode_limit_zero_exports_all_qualified_and_policy_invalidates(tmp_path, monkeypatch):
    st = Storage(str(tmp_path / "share_unbounded.db"))
    try:
        # 260 healthy clash_proxy nodes heavily skewed into 2 sources & 2 hot regions (jp/hk)
        # plus 1 slow cold-region node (kz @ 2700ms) and 3 defective/slow hot nodes.
        nodes = []
        for i in range(260):
            reg = "jp" if i < 180 else "hk"
            src = "s8" if i < 200 else "s28"
            nodes.append(
                _node(
                    f"hot-{i:03d}",
                    region=reg,
                    egress_type="clash_proxy",
                    tags=["clash", src],
                    fault_domain="bridge",
                    latency_ms=120.0 + (i % 80),
                    exit_ip=f"198.51.{i // 250 + 1}.{i % 250 + 1}",
                )
            )
        # Bypass _node's `exit_ip or ...` fallback explicitly via ProxyNode for empty exit_ip
        no_exit_node = ProxyNode(
            name="bad-no-exit",
            host="10.144.144.9",
            port=39001,
            region="sg",
            egress_type="clash_proxy",
            tags=["clash", "s8"],
            status=HealthStatus.HEALTHY.value,
            latency_ms=100.0,
            fault_domain="bridge",
            exit_ip="",
        )
        flapping_node = ProxyNode(
            name="bad-flapping",
            host="10.144.144.9",
            port=39002,
            region="sg",
            egress_type="clash_proxy",
            tags=["clash", "s8"],
            status=HealthStatus.HEALTHY.value,
            latency_ms=100.0,
            fault_domain="bridge",
            exit_ip="203.0.113.250",
            consecutive_failures=1,
        )
        hot_slow = _node("hot-slow-jp", region="jp", tags=["clash", "s8"], latency_ms=2600.0)
        cold_kz = _node("cold-kz", region="kz", tags=["clash", "s8"], latency_ms=2700.0)
        st.upsert_nodes(nodes + [no_exit_node, flapping_node, hot_slow, cold_kz])

        monkeypatch.setattr(api.server, "storage", st)
        monkeypatch.setattr(api.server, "router", Router(st))
        monkeypatch.setattr(api.server, "metrics_collector", MetricsCollector(st))
        monkeypatch.setattr(api.server, "API_TOKEN", "")
        monkeypatch.setattr(api.server, "_EXPORT_CLASH_SHARE_MAX_LATENCY_MS", 2000.0)
        monkeypatch.setattr(api.server, "_EXPORT_CLASH_SHARE_RESIDENTIAL_MAX_LATENCY_MS", 3500.0)
        monkeypatch.setattr(api.server, "_clash_export_cache", {}, raising=False)

        client = TestClient(api.server.app)
        res = client.get("/v1/export/clash", params={"mode": "share", "limit": 0})
        assert res.status_code == 200
        body = res.json()
        assert body["limit"] == 0
        # 260 hot nodes + 1 cold-kz fallback = 261 (no region/source cap truncation!)
        assert body["count"] == 261
        exported = {p["name"] for p in body["proxies"]}
        assert "cold-kz" in exported
        assert "bad-no-exit" not in exported
        assert "bad-flapping" not in exported
        assert "hot-slow-jp" not in exported

        # Tightening _EXPORT_CLASH_SHARE_MAX_LATENCY_MS invalidates share cache automatically
        monkeypatch.setattr(api.server, "_EXPORT_CLASH_SHARE_MAX_LATENCY_MS", 150.0)
        res2 = client.get("/v1/export/clash", params={"mode": "share", "limit": 0})
        assert res2.status_code == 200
        body2 = res2.json()
        assert body2["count"] < 261
        assert "cold-kz" in {p["name"] for p in body2["proxies"]}
    finally:
        st.close()


def test_parse_latency_cap_env_and_case_insensitive_share_tags(tmp_path, monkeypatch):
    key = "_TEST_SHARE_LATENCY_CAP"
    monkeypatch.delenv(key, raising=False)
    assert api.server._parse_latency_cap_env(key, 2000.0) == 2000.0
    for bad in ("", "   ", "invalid", "-10", "nan", "inf"):
        monkeypatch.setenv(key, bad)
        assert api.server._parse_latency_cap_env(key, 2000.0) == 2000.0, bad
    monkeypatch.setenv(key, "0")
    assert api.server._parse_latency_cap_env(key, 2000.0) == 0.0
    monkeypatch.setenv(key, "1500")
    assert api.server._parse_latency_cap_env(key, 2000.0) == 1500.0

    st = Storage(str(tmp_path / "case_tags.db"))
    try:
        st.upsert_nodes([
            _node("allow-upper", region="jp", tags=["clash", " SHARE_ALLOW "], latency_ms=250.0),
            _node("deny-mixed", region="sg", tags=["clash", "Share_Deny"], latency_ms=120.0),
            _node("plain-ok", region="hk", tags=["clash"], latency_ms=100.0),
        ])
        monkeypatch.setattr(api.server, "storage", st)
        monkeypatch.setattr(api.server, "router", Router(st))
        monkeypatch.setattr(api.server, "metrics_collector", MetricsCollector(st))
        monkeypatch.setattr(api.server, "API_TOKEN", "")
        monkeypatch.setattr(api.server, "ADMIN_TOKEN", "admin-tok-case")
        monkeypatch.setattr(api.server, "SERVICE_TOKENS", {"backbone": "bb-tok-case"})
        monkeypatch.setattr(api.server, "_clash_export_cache", {}, raising=False)

        client = TestClient(api.server.app)
        s_res = client.get(
            "/v1/export/clash/share-summary",
            params={"limit": 0},
            headers={"Authorization": "Bearer bb-tok-case"},
        )
        assert s_res.status_code == 200
        s_body = s_res.json()
        assert s_body["share_allow_nodes"] == ["allow-upper"]
        assert s_body["share_deny_nodes"] == ["deny-mixed"]

        o_res = client.get(
            "/v1/observability/summary?share_limit=0",
            headers={"Authorization": "Bearer bb-tok-case"},
        )
        assert o_res.status_code == 200
        o_sh = o_res.json()["share_export"]
        assert o_sh["share_allow_nodes"] == ["allow-upper"]
        assert o_sh["share_deny_nodes"] == ["deny-mixed"]
    finally:
        st.close()


def test_share_mode_target_health_and_fault_domain_gate_invalidates_cache(tmp_path, monkeypatch):
    st = Storage(str(tmp_path / "share_cf_gate.db"))
    try:
        st.upsert_nodes([
            _node("clean-us", region="us-west", fault_domain="huawei-teleapisub-bridge", latency_ms=900.0),
            _node("bad-google", region="jp", fault_domain="huawei-teleapisub-bridge", latency_ms=800.0),
            _node("brd-s16", region="de", fault_domain="sub-s16", latency_ms=600.0),
            _node("brd-allow", region="gb", fault_domain="sub-s16", tags=["clash", "share_allow"], latency_ms=700.0),
        ])

        class _FakeTargetHealth:
            def __init__(self, bad_map):
                self._bad = bad_map

            def cached_bad_nodes(self, cls):
                return set(self._bad.get(cls, ()))

        fake_th = _FakeTargetHealth({"google": {"bad-google"}, "openai": set(), "claude": set()})
        fake_gw = type("_GW", (), {"target_health": fake_th})()
        state = type(
            "_S",
            (),
            {
                "storage": st,
                "PROBE_INTERVAL_SECONDS": 300,
                "embedded_gateway": fake_gw,
                "_EXPORT_CLASH_SHARE_EXCLUDE_FAULT_DOMAINS": ("sub-s16",),
                "_EXPORT_CLASH_SHARE_TARGET_HEALTH_CLASSES": ("google", "openai", "claude"),
                "_EXPORT_CLASH_SHARE_MAX_LATENCY_MS": 1500.0,
                "_EXPORT_CLASH_SHARE_RESIDENTIAL_MAX_LATENCY_MS": 2000.0,
            },
        )()

        snap1 = clash_export_cache.get_export(state, limit=0, min_score=65, region=None, mode="share")
        assert {n.name for n in snap1.nodes} == {"clean-us", "brd-allow"}
        assert snap1.served_from_cache is False

        # Second call with same bad set serves from cache
        snap2 = clash_export_cache.get_export(state, limit=0, min_score=65, region=None, mode="share")
        assert snap2.served_from_cache is True

        # Transitioning TargetHealth bad set automatically invalidates cache via policy_sig
        fake_th._bad["claude"] = {"clean-us"}
        fake_th._bad["google"] = set()
        snap3 = clash_export_cache.get_export(state, limit=0, min_score=65, region=None, mode="share")
        assert snap3.served_from_cache is False
        assert {n.name for n in snap3.nodes} == {"bad-google", "brd-allow"}
    finally:
        st.close()
