"""Regression tests for scoped HMAC export credentials, shareability guards, and region balance."""

import asyncio
import base64
import itertools

import pytest
from starlette.testclient import TestClient

import api.server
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
    is_node_export_shareable,
    select_nodes,
)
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
    assert p["display_name"] == "🇭🇰 HK · skyward-hk-01"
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
