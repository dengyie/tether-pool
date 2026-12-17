"""Tests for overseas residential & static-ISP support in Clash shared export."""

from __future__ import annotations

import asyncio
import base64
import itertools
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

import api.server
from api import clash_export_cache
from api.routes_export import _format_display_name
from mango_shared.region import (
    REGION_ALIASES,
    REGION_ZH_NAMES,
    flag_to_iso,
    iso_to_flag,
    region_clash_group,
    region_display_tag,
)
from core.auth_utils import derive_export_password
from core.export_selector import (
    DEFAULT_EXCLUDED_TAGS,
    PRIVATE_EXCLUDED_TAGS,
    RESIDENTIAL_TAGS,
    SHARE_ALLOW_TAG,
    SHARE_DENY_TAG,
    SelectionConfig,
    _dedupe,
    export_share_include_residential,
    is_node_export_shareable,
    is_residential_node,
    select_nodes,
)
from core.metrics import MetricsCollector
from core.models import HealthStatus, ProxyNode
from core.router import Router
from core.storage import Storage
from gateway.server import ForwardProxyGateway

_SEQ = itertools.count(1)


def _node(
    name: str,
    *,
    region: str = "us-west",
    egress_type: str = "clash_proxy",
    tags: list[str] | None = None,
    status: str = HealthStatus.HEALTHY.value,
    latency_ms: float = 200.0,
    latency_ewma: float | None = None,
    fault_domain: str | None = None,
    exit_ip: str | None = None,
) -> ProxyNode:
    i = next(_SEQ)
    return ProxyNode(
        name=name,
        host=f"10.180.{(i // 250) % 250}.{i % 250 + 1}",
        port=31000 + i,
        region=region,
        egress_type=egress_type,
        tags=list(tags or []),
        status=status,
        latency_ms=latency_ms,
        latency_ewma=latency_ewma,
        fault_domain=fault_domain or f"fd-{i}",
        exit_ip=exit_ip if exit_ip is not None else f"198.{(i // 240) + 51}.{(i // 240) % 250 + 1}.{i % 240 + 1}",
    )


def test_residential_constants_and_detector():
    assert PRIVATE_EXCLUDED_TAGS == frozenset({"private", "owner_only", "self_hosted"})
    assert RESIDENTIAL_TAGS == frozenset({"residential", "static-isp"})
    assert DEFAULT_EXCLUDED_TAGS == frozenset({"residential", "private", "owner_only", SHARE_DENY_TAG})

    assert is_residential_node(_node("r-tag", tags=["clash", "residential"])) is True
    assert is_residential_node(_node("isp-tag", tags=["Static-ISP"])) is True
    assert is_residential_node(_node("r-egress", egress_type="residential", tags=[])) is True
    assert is_residential_node(_node("normal", egress_type="clash_proxy", tags=["clash", "s8"])) is False
    assert is_residential_node(_node("native", egress_type="native_ipv4", tags=["native"])) is False


def test_shareability_with_exclude_residential_false_still_blocks_private_cn_native_deny():
    overseas_res = _node("us-res", region="us-west", tags=["residential"], egress_type="clash_proxy")
    overseas_isp = _node("lt-isp", region="lt", tags=["static-isp"], egress_type="clash_proxy")
    overseas_egress_res = _node("de-res", region="de", tags=[], egress_type="residential")

    cn_res = _node("cn-res", region="cn", tags=["residential"], egress_type="clash_proxy")
    cn_allow = _node("cn-allow", region="cn", tags=["residential", SHARE_ALLOW_TAG], egress_type="clash_proxy")
    self_hosted_res = _node("self-res", region="jp", tags=["self_hosted", "residential"], egress_type="clash_proxy")
    owner_res = _node("owner-res", region="jp", tags=["owner_only", "residential"], egress_type="clash_proxy")
    priv_res = _node("priv-res", region="jp", tags=["private", "residential"], egress_type="clash_proxy")
    priv_allow = _node("priv-allow", region="jp", tags=["private", "residential", SHARE_ALLOW_TAG], egress_type="clash_proxy")
    native_v4 = _node("nat-v4", region="us-west", tags=["residential"], egress_type="native_ipv4")
    native_isp_allow = _node("nat-isp-ok", region="lt", tags=["static-isp", SHARE_ALLOW_TAG], egress_type="native_ipv4")
    denied = _node("res-deny", region="us-west", tags=["static-isp", SHARE_ALLOW_TAG, SHARE_DENY_TAG], egress_type="clash_proxy")

    # exclude_residential=True blocks ordinary overseas residential unless share_allow
    assert is_node_export_shareable(overseas_res, exclude_residential=True) is False
    assert is_node_export_shareable(overseas_isp, exclude_residential=True) is False
    assert is_node_export_shareable(overseas_egress_res, exclude_residential=True) is False

    # exclude_residential=False admits overseas residential/static-isp
    assert is_node_export_shareable(overseas_res, exclude_residential=False, exclude_native=True) is True
    assert is_node_export_shareable(overseas_isp, exclude_residential=False, exclude_native=True) is True
    assert is_node_export_shareable(overseas_egress_res, exclude_residential=False, exclude_native=True) is True

    # Strict guards remain enforced even when exclude_residential=False
    assert is_node_export_shareable(cn_res, exclude_cn=True, exclude_residential=False) is False
    assert is_node_export_shareable(cn_allow, exclude_cn=True, exclude_residential=False) is False
    assert is_node_export_shareable(self_hosted_res, exclude_residential=False) is False
    assert is_node_export_shareable(owner_res, exclude_residential=False) is False
    assert is_node_export_shareable(priv_res, exclude_residential=False) is False
    assert is_node_export_shareable(native_v4, exclude_residential=False, exclude_native=True) is False
    assert is_node_export_shareable(denied, exclude_residential=False, exclude_native=False) is False

    # Explicit share_allow overrides private/native (still never overrides CN or share_deny)
    assert is_node_export_shareable(priv_allow, exclude_residential=False) is True
    assert is_node_export_shareable(native_isp_allow, exclude_residential=False, exclude_native=True) is True


def test_prioritize_share_allow_dedupe_pass0_and_pass4():
    shared_ip = "203.0.113.77"
    s28_fast = _node(
        "s28-dup",
        region="lt",
        tags=["clash", "s28"],
        latency_ms=100.0,
        latency_ewma=100.0,
        exit_ip=shared_ip,
    )  # score 92
    isp_allow = _node(
        "lt-static-isp",
        region="lt",
        tags=["static-isp", SHARE_ALLOW_TAG],
        latency_ms=1200.0,
        latency_ewma=1200.0,
        exit_ip=shared_ip,
    )  # score 67

    cfg = SelectionConfig(
        limit=10,
        min_score=65,
        exclude_residential=True,
        exclude_native=True,
        prioritize_share_allow=True,
        deprioritize_misc=True,
    )

    # Cold start (empty prev_names): share_allow beats faster duplicate-IP s28 entry
    deduped_cold = _dedupe([s28_fast, isp_allow], cfg, frozenset())
    assert [n.name for n in deduped_cold] == ["lt-static-isp"]

    # Warm sweep (s28_fast was incumbent!): share_allow newcomer still wins exit_ip dedupe
    deduped_warm = _dedupe([s28_fast, isp_allow], cfg, frozenset({"s28-dup"}))
    assert [n.name for n in deduped_warm] == ["lt-static-isp"]

    # Preserves misc/score/prev_names ordering when neither or both have share_allow (same 83 band)
    inc_a = _node("inc-a", region="jp", tags=["clash"], latency_ms=500.0, exit_ip="198.51.100.200")
    chal_b = _node("chal-b", region="jp", tags=["clash"], latency_ms=350.0, exit_ip="198.51.100.200")
    assert [n.name for n in _dedupe([chal_b, inc_a], cfg, frozenset({"inc-a"}))] == ["inc-a"]

    misc_allow = _node("misc-allow", region="misc", tags=[SHARE_ALLOW_TAG], latency_ms=100.0, exit_ip="198.51.100.201")
    jp_allow = _node("jp-allow", region="jp", tags=[SHARE_ALLOW_TAG], latency_ms=1200.0, exit_ip="198.51.100.201")
    assert [n.name for n in _dedupe([misc_allow, jp_allow], cfg, frozenset())] == ["jp-allow"]

    # Pass 0 reserves share_allow nodes ahead of faster non-share_allow nodes, up to share_allow_cap=25 at limit=100
    allow_nodes = [
        _node(f"allow-{i:02d}", region="lt", tags=["static-isp", SHARE_ALLOW_TAG], latency_ms=1200.0 + i)
        for i in range(30)
    ]  # score 67
    fast_regular = [
        _node(f"reg-{i:02d}", region="jp", tags=["clash", f"s{(i % 5) + 1}"], latency_ms=100.0 + i)
        for i in range(100)
    ]  # score 92
    cfg_100 = SelectionConfig(
        limit=100,
        min_score=65,
        fault_domain_cap=0,
        region_cap=0,
        max_new=5,
        prioritize_share_allow=True,
    )
    gen1 = select_nodes(allow_nodes + fast_regular, cfg_100)
    allow_selected = [n for n in gen1.nodes if SHARE_ALLOW_TAG in n.tags]
    assert len(gen1.nodes) == 100
    assert len(allow_selected) == 25  # share_allow_cap = int(100 * 0.25) = 25; excess 5 lose to score-92 regular

    # Pass 4 protects share_allow incumbents (score 67) from score-100 non-share_allow challengers
    ultra_regular = [_node(f"ultra-{i:02d}", region="sg", tags=["clash"], latency_ms=50.0 + i) for i in range(10)]
    gen2 = select_nodes(allow_nodes + fast_regular + ultra_regular, cfg_100, prev_names=gen1.names)
    allow_after = [n for n in gen2.nodes if SHARE_ALLOW_TAG in n.tags]
    assert len(allow_after) == 25
    assert sum(1 for n in gen2.nodes if n.name.startswith("ultra-")) == 5

    # A faster share_allow challenger (score 92) CAN upgrade a slower share_allow incumbent (score 67)
    fast_allow = _node("allow-fast", region="ro", tags=["static-isp", SHARE_ALLOW_TAG], latency_ms=100.0)
    gen3 = select_nodes(allow_nodes + fast_regular + [fast_allow], cfg_100, prev_names=gen1.names)
    assert "allow-fast" in gen3.names


def test_residential_floor_pass05_pass4_and_composition():
    # 3 share_allow static-ISP + 20 regular residential + 100 fast datacenter clash_proxy
    allow_isp = [
        _node(f"isp-allow-{i}", region="lt", tags=["static-isp", SHARE_ALLOW_TAG], latency_ms=1100.0 + i)
        for i in range(3)
    ]
    res_pool = [
        _node(f"res-{i:02d}", region="de", tags=["residential"], latency_ms=1300.0 + i)
        for i in range(20)
    ]
    dc_fast = [
        _node(f"dc-{i:03d}", region="jp", tags=["clash", f"s{(i % 6) + 1}"], latency_ms=100.0 + i)
        for i in range(100)
    ]

    cfg = SelectionConfig(
        limit=100,
        min_score=65,
        exclude_residential=False,
        exclude_native=True,
        fault_domain_cap=0,
        region_cap=0,
        max_new=5,
        prioritize_share_allow=True,
        residential_floor=15,
    )
    gen1 = select_nodes(allow_isp + res_pool + dc_fast, cfg)
    assert len(gen1.nodes) == 100
    # 3 Pass 0 residential + 12 Pass 0.5 residential = 15 total
    assert gen1.composition["residential_count"] == 15
    assert all(f"isp-allow-{i}" in gen1.names for i in range(3))

    # Pass 4 protects residential_floor incumbents (score 67) from faster non-residential challengers,
    # even when region_floors={} and deprioritize_misc=False.
    # 1) Same-band (92) non-res challengers come BEFORE res-upgrade (score 92) in qualified:
    #    they cannot beat dc_fast (92) and must NOT break early before res-upgrade (92 > res 67).
    non_res_same_band = [_node(f"dc-same-{i}", region="hk", tags=["clash"], latency_ms=150.0 + i) for i in range(4)]
    res_upgrade = _node("res-upgrade", region="fr", tags=["residential"], latency_ms=250.0)  # score 92
    gen2 = select_nodes(
        allow_isp + res_pool + dc_fast + non_res_same_band + [res_upgrade],
        cfg,
        prev_names=gen1.names,
    )
    assert gen2.composition["residential_count"] == 15
    assert "res-upgrade" in gen2.names
    assert not any(n.name.startswith("dc-same-") for n in gen2.nodes)

    # 2) Score-100 non-res challengers can displace dc_fast (92) up to max_new, never dropping res_count < 15.
    non_res_ultra = [_node(f"dc-ultra-{i}", region="hk", tags=["clash"], latency_ms=50.0 + i) for i in range(8)]
    gen3 = select_nodes(
        allow_isp + res_pool + dc_fast + non_res_ultra,
        cfg,
        prev_names=gen1.names,
    )
    assert gen3.composition["residential_count"] == 15
    assert sum(1 for n in gen3.nodes if n.name.startswith("dc-ultra-")) == 5


def test_export_share_include_residential_helper_and_cache_config(monkeypatch, tmp_path):
    monkeypatch.delenv("IP_POOL_EXPORT_SHARE_INCLUDE_RESIDENTIAL", raising=False)
    empty_state = SimpleNamespace(PROBE_INTERVAL_SECONDS=300)
    assert export_share_include_residential(empty_state) is False

    for truthy in ("1", "true", "YES", "On"):
        monkeypatch.setenv("IP_POOL_EXPORT_SHARE_INCLUDE_RESIDENTIAL", truthy)
        assert export_share_include_residential(empty_state) is True

    monkeypatch.setenv("IP_POOL_EXPORT_SHARE_INCLUDE_RESIDENTIAL", "0")
    assert export_share_include_residential(empty_state) is False

    # State attribute takes precedence over env
    state_true = SimpleNamespace(_EXPORT_CLASH_SHARE_INCLUDE_RESIDENTIAL=True, PROBE_INTERVAL_SECONDS=300)
    assert export_share_include_residential(state_true) is True
    monkeypatch.setenv("IP_POOL_EXPORT_SHARE_INCLUDE_RESIDENTIAL", "1")
    state_false = SimpleNamespace(_EXPORT_CLASH_SHARE_INCLUDE_RESIDENTIAL=False, PROBE_INTERVAL_SECONDS=300)
    assert export_share_include_residential(state_false) is False

    # Cache config: flag OFF
    cfg_off = clash_export_cache._config(state_false, (100, 65, None, "share"))
    assert cfg_off.prioritize_share_allow is True
    assert cfg_off.exclude_residential is True
    assert cfg_off.residential_floor == 0
    assert sum(cfg_off.region_floors.values()) == 55

    # Cache config: flag ON -> limit=100 gives residential_floor=15 and sum <= 75
    cfg_on_100 = clash_export_cache._config(state_true, (100, 65, None, "share"))
    assert cfg_on_100.prioritize_share_allow is True
    assert cfg_on_100.exclude_residential is False
    assert cfg_on_100.residential_floor == 15
    assert sum(cfg_on_100.region_floors.values()) == 55
    assert sum(cfg_on_100.region_floors.values()) + cfg_on_100.residential_floor == 70 <= 75

    # Region-scoped or limit < 4 keeps residential_floor == 0
    assert clash_export_cache._config(state_true, (100, 65, "lt", "share")).residential_floor == 0
    assert clash_export_cache._config(state_true, (3, 65, None, "share")).residential_floor == 0

    # Scaled floor sum invariant across all limits >= 4
    for lim in (4, 5, 6, 10, 20, 30, 50, 100, 150, 200):
        cfg = clash_export_cache._config(state_true, (lim, 65, None, "share"))
        assert cfg.residential_floor >= 1
        assert cfg.residential_floor <= max(1, int(lim * 0.20))
        assert sum(cfg.region_floors.values()) + cfg.residential_floor <= int(lim * 0.75)

    # Toggling _EXPORT_CLASH_SHARE_INCLUDE_RESIDENTIAL on state invalidates stale share cache automatically
    st = Storage(str(tmp_path / "toggle_res.db"))
    try:
        st.upsert_nodes([
            _node("jp-clash", region="jp", tags=["clash", "s8"], latency_ms=100.0),
            _node("lt-res", region="lt", tags=["static-isp"], latency_ms=900.0),
            _node("cn-res-bad", region="cn", tags=["residential"], latency_ms=50.0),
            _node("self-res-bad", region="de", tags=["self_hosted", "residential"], latency_ms=50.0),
        ])
        dyn_state = SimpleNamespace(
            storage=st,
            PROBE_INTERVAL_SECONDS=300,
            _EXPORT_CLASH_SHARE_INCLUDE_RESIDENTIAL=False,
        )
        snap_off = clash_export_cache.get_export(dyn_state, limit=30, min_score=65, region=None, mode="share")
        assert [n.name for n in snap_off.nodes] == ["jp-clash"]
        assert snap_off.composition["residential_count"] == 0

        dyn_state._EXPORT_CLASH_SHARE_INCLUDE_RESIDENTIAL = True
        snap_on = clash_export_cache.get_export(dyn_state, limit=30, min_score=65, region=None, mode="share")
        assert [n.name for n in snap_on.nodes] == ["jp-clash", "lt-res"]
        assert snap_on.composition["residential_count"] == 1
    finally:
        st.close()


def test_display_name_flags_and_export_api_fields(tmp_path, monkeypatch):
    expected_new_tags = {
        "lt": "🇱🇹 立陶宛", "ro": "🇷🇴 罗马尼亚", "cz": "🇨🇿 捷克", "hu": "🇭🇺 匈牙利",
        "at": "🇦🇹 奥地利", "be": "🇧🇪 比利时", "dk": "🇩🇰 丹麦", "ie": "🇮🇪 爱尔兰",
        "pt": "🇵🇹 葡萄牙", "gr": "🇬🇷 希腊", "ua": "🇺🇦 乌克兰", "co": "🇨🇴 哥伦比亚",
        "ae": "🇦🇪 阿联酋", "ar": "🇦🇷 阿根廷", "cl": "🇨🇱 智利", "za": "🇿🇦 南非",
        "nz": "🇳🇿 新西兰",
    }
    for code, tag in expected_new_tags.items():
        assert region_display_tag(code) == tag
        isp_node = _node(f"isp-{code}", region=code, tags=["static-isp"])
        assert _format_display_name(isp_node) == f"{tag} · 🏠家宽 · isp-{code}"

    normal_jp = _node("jp-normal", region="jp", tags=["clash"])
    assert _format_display_name(normal_jp) == "🇯🇵 日本 · jp-normal"
    egress_res_ro = _node("ro-home", region="ro", egress_type="residential", tags=[])
    assert _format_display_name(egress_res_ro) == "🇷🇴 罗马尼亚 · 🏠家宽 · ro-home"

    st = Storage(str(tmp_path / "api_res.db"))
    try:
        st.upsert_nodes([
            _node("lt-isp-01", region="lt", tags=["static-isp"], latency_ms=850.0),
            _node("jp-dc-01", region="jp", tags=["clash", "s8"], latency_ms=120.0),
            _node("self-res-01", region="de", tags=["self_hosted", "residential"], latency_ms=90.0),
        ])
        monkeypatch.setattr(api.server, "storage", st)
        monkeypatch.setattr(api.server, "router", Router(st))
        monkeypatch.setattr(api.server, "metrics_collector", MetricsCollector(st))
        monkeypatch.setattr(api.server, "API_TOKEN", "")
        monkeypatch.setattr(api.server, "ADMIN_TOKEN", "admin-tok-res")
        monkeypatch.setattr(api.server, "SERVICE_TOKENS", {"backbone": "bb-tok-res"})
        monkeypatch.setattr(api.server, "_EXPORT_CLASH_SHARE_INCLUDE_RESIDENTIAL", True)
        monkeypatch.setattr(api.server, "_clash_export_cache", {}, raising=False)

        client = TestClient(api.server.app)

        # share-policy reflects _EXPORT_CLASH_SHARE_INCLUDE_RESIDENTIAL=True
        pol_res = client.post(
            "/v1/nodes/lt-isp-01/share-policy",
            json={"policy": "auto"},
            headers={"Authorization": "Bearer admin-tok-res"},
        )
        assert pol_res.status_code == 200
        assert pol_res.json()["shareable_share_mode"] is True

        pol_self = client.post(
            "/v1/nodes/self-res-01/share-policy",
            json={"policy": "auto"},
            headers={"Authorization": "Bearer admin-tok-res"},
        )
        assert pol_self.status_code == 200
        assert pol_self.json()["shareable_share_mode"] is False

        exp = client.get("/v1/export/clash", params={"mode": "share"})
        assert exp.status_code == 200
        edata = exp.json()
        assert edata["composition"]["residential_count"] == 1
        by_name = {p["name"]: p for p in edata["proxies"]}
        assert set(by_name) == {"jp-dc-01", "lt-isp-01"}
        assert by_name["lt-isp-01"]["display_name"] == "🇱🇹 立陶宛 · 🏠家宽 · lt-isp-01"
        assert by_name["lt-isp-01"]["residential"] is True
        assert by_name["jp-dc-01"]["display_name"] == "🇯🇵 日本 · jp-dc-01"
        assert by_name["jp-dc-01"]["residential"] is False

        summary = client.get(
            "/v1/export/clash/share-summary",
            headers={"Authorization": "Bearer bb-tok-res"},
        )
        assert summary.status_code == 200
        s_by_name = {m["name"]: m for m in summary.json()["members"]}
        assert s_by_name["lt-isp-01"]["residential"] is True
        assert s_by_name["lt-isp-01"]["display_name"] == "🇱🇹 立陶宛 · 🏠家宽 · lt-isp-01"
        assert s_by_name["jp-dc-01"]["residential"] is False
    finally:
        st.close()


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
async def test_gateway_scoped_export_residential_flag_respects_hard_blocks(tmp_path, monkeypatch):
    db_path = str(tmp_path / "gw_res.db")
    master = "master-gw-res-0123"
    export_secret = "export-secret-res-0123"
    monkeypatch.setenv("GATEWAY_PASSWORD", master)
    monkeypatch.setenv("GATEWAY_EXPORT_SECRET", export_secret)

    storage = Storage(db_path=db_path)
    router = Router(storage)
    storage.upsert_nodes([
        _node("overseas-res", region="th", tags=["clash", "residential"], egress_type="clash_proxy"),
        _node("overseas-isp", region="lt", tags=["static-isp"], egress_type="clash_proxy"),
        _node("overseas-egress-res", region="de", tags=[], egress_type="residential"),
        _node("cn-res", region="cn", tags=["residential"], egress_type="clash_proxy"),
        _node("priv-res", region="jp", tags=["private", "residential"], egress_type="clash_proxy"),
        _node("self-res", region="jp", tags=["self_hosted", "residential"], egress_type="clash_proxy"),
        _node("owner-res", region="jp", tags=["owner_only", "residential"], egress_type="clash_proxy"),
        _node("native-res", region="us-west", tags=["residential"], egress_type="native_ipv4"),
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
        # Flag OFF (default): overseas residential returns 503
        monkeypatch.setenv("IP_POOL_EXPORT_SHARE_INCLUDE_RESIDENTIAL", "0")
        for node_name in ("overseas-res", "overseas-isp", "overseas-egress-res"):
            pw = derive_export_password(export_secret, node_name)
            resp = await _send_connect(port, f"clash-export__node_{node_name}", pw)
            assert b"503 Service Unavailable" in resp

        # Flag ON: overseas residential allowed (200), CN / private / self_hosted / owner_only / native remain 503
        monkeypatch.setenv("IP_POOL_EXPORT_SHARE_INCLUDE_RESIDENTIAL", "1")
        for allowed_name in ("overseas-res", "overseas-isp", "overseas-egress-res"):
            pw = derive_export_password(export_secret, allowed_name)
            resp = await _send_connect(port, f"clash-export__node_{allowed_name}", pw)
            assert b"200 Connection Established" in resp, allowed_name

        for blocked_name in ("cn-res", "priv-res", "self-res", "owner-res", "native-res"):
            pw = derive_export_password(export_secret, blocked_name)
            resp = await _send_connect(port, f"clash-export__node_{blocked_name}", pw)
            assert b"503 Service Unavailable" in resp, blocked_name
    finally:
        server.close()
        await server.wait_closed()
        storage.close()


def test_shared_region_converters_display_tags_and_clash_groups():
    assert iso_to_flag("jp") == "🇯🇵"
    assert iso_to_flag(" US ") == "🇺🇸"
    assert iso_to_flag("us-west") == ""
    assert iso_to_flag("1a") == ""
    assert iso_to_flag(None) == ""

    assert flag_to_iso("🇯🇵") == "JP"
    assert flag_to_iso(" 🇺🇸 ") == "US"
    assert flag_to_iso("🇪🇺") == "EU"
    assert flag_to_iso("🌐") == ""
    assert flag_to_iso("🇯🇵🇺🇸") == ""
    assert flag_to_iso("JP") == ""
    assert flag_to_iso(None) == ""

    # Every alias resolves and produces a Chinese display tag + Clash group
    for alias, canon in REGION_ALIASES.items():
        tag = region_display_tag(alias)
        assert tag == region_display_tag(canon)
        assert " " in tag
        assert region_clash_group(alias) == region_clash_group(canon)

    # All 58+ live regions & global codes have Chinese labels and expected Clash groups
    expected_groups = {
        "hk": "🇭🇰 香港",
        "jp": "🇯🇵 日本",
        "sg": "🇸🇬 新加坡",
        "us": "🇺🇸 美国",
        "us-west": "🇺🇸 美国",
        "us-east": "🇺🇸 美国",
        "us-central": "🇺🇸 美国",
        "us-w": "🇺🇸 美国",
        "us-e": "🇺🇸 美国",
        "us-c": "🇺🇸 美国",
        "tw": "🇹🇼 台湾",
        "kr": "🇰🇷 韩国",
        "eu": "🇪🇺 欧洲",
        "eu-west": "🇪🇺 欧洲",
        "de": "🇪🇺 欧洲",
        "nl": "🇪🇺 欧洲",
        "gb": "🇪🇺 欧洲",
        "uk": "🇪🇺 欧洲",
        "fr": "🇪🇺 欧洲",
        "it": "🇪🇺 欧洲",
        "es": "🇪🇺 欧洲",
        "pt": "🇪🇺 欧洲",
        "pl": "🇪🇺 欧洲",
        "ch": "🇪🇺 欧洲",
        "se": "🇪🇺 欧洲",
        "no": "🇪🇺 欧洲",
        "fi": "🇪🇺 欧洲",
        "dk": "🇪🇺 欧洲",
        "ie": "🇪🇺 欧洲",
        "at": "🇪🇺 欧洲",
        "be": "🇪🇺 欧洲",
        "cz": "🇪🇺 欧洲",
        "ro": "🇪🇺 欧洲",
        "hu": "🇪🇺 欧洲",
        "gr": "🇪🇺 欧洲",
        "bg": "🇪🇺 欧洲",
        "lt": "🇪🇺 欧洲",
        "lv": "🇪🇺 欧洲",
        "ee": "🇪🇺 欧洲",
        "sk": "🇪🇺 欧洲",
        "si": "🇪🇺 欧洲",
        "hr": "🇪🇺 欧洲",
        "al": "🇪🇺 欧洲",
        "rs": "🇪🇺 欧洲",
        "ba": "🇪🇺 欧洲",
        "me": "🇪🇺 欧洲",
        "mk": "🇪🇺 欧洲",
        "lu": "🇪🇺 欧洲",
        "is": "🇪🇺 欧洲",
        "md": "🇪🇺 欧洲",
        "ua": "🇪🇺 欧洲",
        "ru": "🇪🇺 欧洲",
        "id": "🌏 东南亚/南亚",
        "th": "🌏 东南亚/南亚",
        "vn": "🌏 东南亚/南亚",
        "my": "🌏 东南亚/南亚",
        "ph": "🌏 东南亚/南亚",
        "in": "🌏 东南亚/南亚",
        "bd": "🌏 东南亚/南亚",
        "pk": "🌏 东南亚/南亚",
        "kh": "🌏 东南亚/南亚",
        "la": "🌏 东南亚/南亚",
        "mm": "🌏 东南亚/南亚",
        "lk": "🌏 东南亚/南亚",
        "np": "🌏 东南亚/南亚",
        "ca": "🌎 美洲",
        "mx": "🌎 美洲",
        "br": "🌎 美洲",
        "ar": "🌎 美洲",
        "cl": "🌎 美洲",
        "co": "🌎 美洲",
        "pe": "🌎 美洲",
        "ve": "🌎 美洲",
        "ec": "🌎 美洲",
        "gt": "🌎 美洲",
        "py": "🌎 美洲",
        "pa": "🌎 美洲",
        "cr": "🌎 美洲",
        "uy": "🌎 美洲",
        "au": "🌍 其他地区",
        "nz": "🌍 其他地区",
        "tr": "🌍 其他地区",
        "il": "🌍 其他地区",
        "ae": "🌍 其他地区",
        "sa": "🌍 其他地区",
        "kz": "🌍 其他地区",
        "za": "🌍 其他地区",
        "ke": "🌍 其他地区",
        "ly": "🌍 其他地区",
        "eg": "🌍 其他地区",
        "ng": "🌍 其他地区",
        "ma": "🌍 其他地区",
        "cm": "🌍 其他地区",
        "mo": "🌍 其他地区",
        "cn": "🌍 其他地区",
        "global": "🌍 其他地区",
        "misc": "🌍 其他地区",
        "unknown": "🌍 其他地区",
    }
    assert set(REGION_ZH_NAMES).issubset(set(expected_groups))
    for code, expected_group in expected_groups.items():
        assert region_clash_group(code) == expected_group, code
        if code != "eu-west":
            zh = REGION_ZH_NAMES[code]
            tag = region_display_tag(code)
            assert tag.endswith(zh), (code, tag, zh)
    assert region_display_tag(None) == "🌐 全球"
    assert region_display_tag("") == "🌐 全球"
    assert region_display_tag("misc") == "🌐 其他"
    assert region_display_tag("unknown") == "🌐 其他"
    assert region_display_tag("eu") == "🇪🇺 欧洲"
    assert region_display_tag("us-west") == "🇺🇸 美国-美西"
    assert region_display_tag("kazakhstan") == "🇰🇿 哈萨克斯坦"
