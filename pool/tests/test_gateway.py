"""
tests/test_gateway.py - Unit tests for Local Unified Forward Proxy Gateway (:9101)
"""

import asyncio
import base64
import tempfile
import os
import pytest
from core.models import ProxyNode, EgressType, HealthStatus
from core.storage import Storage
from core.router import Router
from gateway.server import ForwardProxyGateway, parse_host_port
import gateway.server as gateway_mod


@pytest.fixture
def temp_gateway():
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        db_path = f.name
    storage = Storage(db_path=db_path)
    router = Router(storage)
    gateway = ForwardProxyGateway(storage, router, host="127.0.0.1", port=0)
    yield gateway, storage, router
    if os.path.exists(db_path):
        from tests.conftest import cleanup_sqlite_artifacts
        cleanup_sqlite_artifacts(db_path)


def test_extract_routing_headers(temp_gateway):
    gateway, storage, router = temp_gateway

    # 1. Custom headers
    h1 = {
        "x-account-id": "alice_test",
        "x-region": "tokyo",
        "x-egress-type": "warp_ipv6",
        "x-service": "grok2api"
    }
    acc, reg, egr, svc = gateway._extract_routing_headers(h1, "127.0.0.1")
    assert acc == "alice_test"
    assert reg == "tokyo"
    assert egr == "warp_ipv6"
    assert svc == "grok2api"

    # 2. Proxy-Authorization Basic header
    auth_str = base64.b64encode(b"bob_user:password123").decode("utf-8")
    h2 = {
        "proxy-authorization": f"Basic {auth_str}",
        "x-region": "singapore"
    }
    acc2, reg2, egr2, svc2 = gateway._extract_routing_headers(h2, "127.0.0.1")
    assert acc2 == "bob_user"
    assert reg2 == "singapore"
    # No implicit egress default: an omitted type must not re-point an existing binding
    assert egr2 is None
    assert svc2 is None

    # 3. Anonymous fallback generates distributed ephemeral id
    h3 = {}
    acc3, reg3, egr3, svc3 = gateway._extract_routing_headers(h3, "192.168.1.50")
    assert acc3.startswith("anon_")
    assert len(acc3) > 5
    assert svc3 is None


@pytest.mark.asyncio
async def test_gateway_connect_no_nodes(temp_gateway):
    """When pool has no nodes, gateway should reply with 503 Service Unavailable"""
    gateway, storage, router = temp_gateway

    # Start gateway on a free port
    server = await asyncio.start_server(gateway.handle_client, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]

    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(b"CONNECT example.com:443 HTTP/1.1\r\nHost: example.com:443\r\n\r\n")
    await writer.drain()

    resp = await reader.read(1024)
    writer.close()
    await writer.wait_closed()
    server.close()
    await server.wait_closed()

    assert b"503 Service Unavailable" in resp


@pytest.mark.asyncio
async def test_gateway_retries_on_upstream_connect_failure(temp_gateway, monkeypatch):
    """A request-time connect failure must be recorded as a probe failure and the
    request retried on a different node instead of returning 502 for a whole interval."""
    gateway, storage, router = temp_gateway
    # 本测试验证「网关失败写库反馈」路径; 2026-11-27 起对 mesh 网段节点默认抑制
    # 反馈 (链路级失败不写库), fixture host 恰在 mesh 网段 —— 显式关掉抑制。
    monkeypatch.setattr(gateway_mod, "SUPPRESS_MESH_FEEDBACK", False)

    for i in range(2):
        storage.upsert_node(ProxyNode(
            name=f"gw-retry-{i}",
            host="10.144.144.3",
            port=10881 + i,
            region="tokyo",
            egress_type=EgressType.WARP_IPV6.value,
            status=HealthStatus.HEALTHY.value,
            exit_ip=f"2a09:bac5:9::{i}",
        ))

    # A local stand-in for the tunnelled origin
    async def echo_handler(reader, writer):
        while True:
            data = await reader.read(4096)
            if not data:
                break
            writer.write(data)
            await writer.drain()
        writer.close()

    echo_server = await asyncio.start_server(echo_handler, "127.0.0.1", 0)
    echo_port = echo_server.sockets[0].getsockname()[1]

    attempts = []
    captured = {}
    real_connect = gateway.connect_upstream_adaptive

    async def flaky_connect(node, target_host, target_port, timeout=15.0):
        attempts.append(node.name)
        if len(attempts) == 1:
            raise OSError("simulated mesh failure")
        reader, writer = await asyncio.open_connection("127.0.0.1", echo_port)
        captured["writer"] = writer
        return reader, writer

    monkeypatch.setattr(gateway, "connect_upstream_adaptive", flaky_connect)

    server = await asyncio.start_server(gateway.handle_client, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]

    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(
        b"CONNECT example.com:443 HTTP/1.1\r\n"
        b"Host: example.com:443\r\n"
        b"X-Account-Id: retry-acct\r\n\r\n"
    )
    await writer.drain()

    resp = await reader.readuntil(b"\r\n\r\n")
    assert b"200 Connection Established" in resp
    assert attempts == ["gw-retry-0", "gw-retry-1"] or (
        len(attempts) == 2 and attempts[0] != attempts[1]
    )

    # The failing node was reported to the circuit breaker immediately
    failed = storage.get_node(attempts[0])
    assert failed.consecutive_failures >= 1
    assert failed.status == HealthStatus.DEGRADED.value

    # Tunnel is functional end-to-end
    writer.write(b"ping-through-tunnel")
    await writer.drain()
    assert await reader.read(64) == b"ping-through-tunnel"

    # Disconnect: the upstream socket must be released, not leaked
    writer.close()
    await writer.wait_closed()
    await asyncio.sleep(0.1)
    assert captured["writer"].is_closing()

    server.close()
    await server.wait_closed()
    echo_server.close()
    await echo_server.wait_closed()
    assert real_connect is not None


@pytest.mark.asyncio
async def test_gateway_pinned_node_routing(temp_gateway, monkeypatch):
    """验证带有 node_<name> 凭据的请求能成功打到指定节点, 且不触发常规 acquire/rehome。"""
    gateway, storage, router = temp_gateway

    storage.upsert_node(ProxyNode(
        name="target-node-99",
        host="10.144.144.99",
        port=10899,
        region="tokyo",
        egress_type=EgressType.WARP_IPV6.value,
        status=HealthStatus.HEALTHY.value,
        exit_ip="2a09:bac5:9::99",
    ))

    async def echo_handler(reader, writer):
        data = await reader.read(4096)
        writer.write(data)
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    echo_server = await asyncio.start_server(echo_handler, "127.0.0.1", 0)
    echo_port = echo_server.sockets[0].getsockname()[1]

    connected_nodes = []
    async def fake_connect(node, target_host, target_port, timeout=15.0,
                           allow_emergency_bridge=True):
        connected_nodes.append(node.name)
        return await asyncio.open_connection("127.0.0.1", echo_port)

    monkeypatch.setattr(gateway, "connect_upstream_adaptive", fake_connect)

    server = await asyncio.start_server(gateway.handle_client, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]

    # 用 Basic auth 传递 node_target-node-99 凭据
    auth_str = base64.b64encode(b"ip-pool-client__node_target-node-99:secret").decode()
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(
        b"CONNECT example.com:443 HTTP/1.1\r\n"
        b"Host: example.com:443\r\n"
        + ("Proxy-Authorization: Basic " + auth_str + "\r\n\r\n").encode()
    )
    await writer.drain()

    resp = await reader.readuntil(b"\r\n\r\n")
    assert b"200 Connection Established" in resp
    assert connected_nodes == ["target-node-99"]

    writer.close()
    await writer.wait_closed()
    server.close()
    await server.wait_closed()
    echo_server.close()
    await echo_server.wait_closed()


def test_extract_routing_headers_no_implicit_egress_default(temp_gateway):
    """An omitted egress type must not silently re-point a stored binding."""
    gateway, _storage, _router = temp_gateway
    acc, region, egress, service = gateway._extract_routing_headers({}, "127.0.0.1")
    assert egress is None
    assert service is None


def test_extract_routing_headers_pinned_survives_account_header(temp_gateway):
    """双头并存回归: X-Account-Id 存在时 Basic 用户名仍必须解析出 pinned_node,
    否则 pinned 请求被静默降级为普通粘性路由 (出口偷换)。其余元数据维持头优先。"""
    gateway, _storage, _router = temp_gateway
    auth_str = base64.b64encode(b"clash-export__node_pin-x-1:secret").decode()
    ctx = gateway._extract_routing_headers({
        "x-account-id": "explicit-acct",
        "proxy-authorization": f"Basic {auth_str}",
    }, "127.0.0.1")
    assert ctx.pinned_node == "pin-x-1"   # pinned 不被 X-Account-Id 抢占丢弃
    assert ctx.account_id == "explicit-acct"  # 其余元数据头优先不变


def test_parse_proxy_credentials_pinned_node(temp_gateway):
    """三种参数化格式都解析出 pinned_node; plain 格式无键不误触发。"""
    from gateway.auth import parse_proxy_credentials

    # dunder (导出使用的主格式): 节点名含 `-`/数字必须完整保留
    p = parse_proxy_credentials("clash-export__node_clash-25980-sub-033")
    assert p.pinned_node == "clash-25980-sub-033"
    assert p.account_id == "clash-export"

    # query 格式
    p2 = parse_proxy_credentials("acct01?node=clash-25980-sub-033&region=tokyo")
    assert p2.pinned_node == "clash-25980-sub-033"
    assert p2.region == "tokyo"

    # dashkv 格式: node 值含 `-` 不得被 split("-") 截断
    p3 = parse_proxy_credentials("account=acct01-node=clash-25980-sub-033-region=tokyo")
    assert p3.pinned_node == "clash-25980-sub-033"

    # plain 账号名不受影响
    p4 = parse_proxy_credentials("bot_user_01")
    assert p4.pinned_node is None
    assert p4.account_id == "bot_user_01"


def test_parse_proxy_credentials_pinned_node_encoding_contract(temp_gateway):
    """编码契约 (与 api/server._encode_pinned_node 配对): 编码值 unquote 还原;
    特殊字符节点名在 dunder 切分下不截断; 空 token 保持 "" 供网关 fail-closed。"""
    import urllib.parse
    from gateway.auth import parse_proxy_credentials

    # 特殊字符节点名经导出侧编码后必须完整还原
    for tricky in ("clash__25980 sub%033-X_9", "a__b", "50%off node", "UPPER-case.x"):
        encoded = urllib.parse.quote(tricky, safe="").replace("_", "%5F")
        p = parse_proxy_credentials(f"clash-export__node_{encoded}")
        assert p.pinned_node == tricky, tricky

    # 空 token: pinned_node 为 "" (不是 None) —— 网关据此 fail-closed
    p_empty = parse_proxy_credentials("clash-export__node_")
    assert p_empty.pinned_node == ""

    # query 格式同样走 unquote
    p_q = parse_proxy_credentials("acct01?node=my%20node")
    assert p_q.pinned_node == "my node"


@pytest.mark.parametrize("username", [
    "clash-export__node_",
    "acct?node=",
    "account=acct-node=",
    "account=acct-node=-region=tokyo",
    "node=",
])
def test_parse_empty_node_token_is_present(username):
    from gateway.auth import parse_proxy_credentials

    assert parse_proxy_credentials(username).pinned_node == ""


@pytest.mark.asyncio
async def test_gateway_pinned_node_never_switches(temp_gateway, monkeypatch):
    """pinned 节点拨号失败必须 5xx, 且绝不尝试其它节点 (逐节点独立出口语义)。"""
    gateway, storage, router = temp_gateway
    # 断言「probe 失败计数已写」依赖写库反馈路径; fixture host 在 mesh 网段,
    # 默认反馈抑制会跳过写库 —— 显式关闭 (2026-11-27 抑制语义见 gateway/server.py)。
    monkeypatch.setattr(gateway_mod, "SUPPRESS_MESH_FEEDBACK", False)
    for i in range(2):
        storage.upsert_node(ProxyNode(
            name=f"pin-a-{i}",
            host="10.144.144.99",
            port=10891 + i,
            region="tokyo",
            egress_type=EgressType.WARP_IPV6.value,
            status=HealthStatus.HEALTHY.value,
        ))

    tried = []
    async def always_fail(node, target_host, target_port, timeout=15.0,
                          allow_emergency_bridge=True):
        tried.append(node.name)
        raise OSError("simulated pinned failure")

    monkeypatch.setattr(gateway, "connect_upstream_adaptive", always_fail)

    server = await asyncio.start_server(gateway.handle_client, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]

    auth_str = base64.b64encode(b"pinned-client__node_pin-a-0:secret").decode()
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(
        b"CONNECT example.com:443 HTTP/1.1\r\n"
        b"Host: example.com:443\r\n"
        + ("Proxy-Authorization: Basic " + auth_str + "\r\n\r\n").encode()
    )
    await writer.drain()
    resp = await reader.read(1024)

    assert b"50" in resp.split(b"\r\n")[0]  # 502/503
    assert tried == ["pin-a-0"]  # 只试了钉住节点一次, 没有切到 pin-a-1

    # 失败可观测性: probe 失败计数已写 (断路器可见), 但绑定表无 pinned 账号
    await asyncio.sleep(0.1)
    failed = storage.get_node("pin-a-0")
    assert failed.consecutive_failures >= 1

    writer.close()
    await writer.wait_closed()
    server.close()
    await server.wait_closed()


@pytest.mark.asyncio
async def test_gateway_pinned_node_dead_fails_closed(temp_gateway):
    """pinned 节点 dead/disabled 时必须失败, 不得静默落到健康节点。"""
    gateway, storage, router = temp_gateway
    storage.upsert_node(ProxyNode(
        name="pin-dead",
        host="10.144.144.99",
        port=10895,
        region="tokyo",
        egress_type=EgressType.WARP_IPV6.value,
        status=HealthStatus.DEAD.value,
    ))
    storage.upsert_node(ProxyNode(
        name="pin-healthy-bait",
        host="10.144.144.99",
        port=10896,
        region="tokyo",
        egress_type=EgressType.WARP_IPV6.value,
        status=HealthStatus.HEALTHY.value,
    ))

    tried = []
    async def spy_connect(node, target_host, target_port, timeout=15.0,
                          allow_emergency_bridge=True):
        tried.append(node.name)
        raise OSError("must not be reached")

    gateway.connect_upstream_adaptive = spy_connect

    server = await asyncio.start_server(gateway.handle_client, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]

    auth_str = base64.b64encode(b"pinned-client__node_pin-dead:secret").decode()
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(
        b"CONNECT example.com:443 HTTP/1.1\r\n"
        b"Host: example.com:443\r\n"
        + ("Proxy-Authorization: Basic " + auth_str + "\r\n\r\n").encode()
    )
    await writer.drain()
    resp = await reader.read(1024)

    assert b"50" in resp.split(b"\r\n")[0]
    assert tried == []  # 连拨号都没发生, 更不可能落到 pin-healthy-bait

    writer.close()
    await writer.wait_closed()
    server.close()
    await server.wait_closed()


@pytest.mark.asyncio
async def test_gateway_pinned_empty_token_fails_closed(temp_gateway, monkeypatch):
    """空 node token (如被截断的 "clash-export__node_") 必须 fail-closed 503,
    绝不能静默降级为普通 acquire 路由 (把钉住请求偷换到任意健康出口)。"""
    gateway, storage, router = temp_gateway
    # 池里有健康节点: 若实现错误地走普通路由, 会拨号成功返回 200
    storage.upsert_node(ProxyNode(
        name="bait-healthy",
        host="10.144.144.99",
        port=10897,
        region="tokyo",
        egress_type=EgressType.WARP_IPV6.value,
        status=HealthStatus.HEALTHY.value,
    ))

    tried = []
    acquired = []
    async def spy_connect(node, target_host, target_port, timeout=15.0,
                          allow_emergency_bridge=True):
        tried.append(node.name)
        raise OSError("must not be reached")

    orig_acquire = router.acquire_for_account
    def spy_acquire(*a, **kw):
        acquired.append(kw.get("account_id"))
        return orig_acquire(*a, **kw)

    monkeypatch.setattr(gateway, "connect_upstream_adaptive", spy_connect)
    monkeypatch.setattr(router, "acquire_for_account", spy_acquire)

    server = await asyncio.start_server(gateway.handle_client, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]

    auth_str = base64.b64encode(b"clash-export__node_:secret").decode()
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(
        b"CONNECT example.com:443 HTTP/1.1\r\n"
        b"Host: example.com:443\r\n"
        + ("Proxy-Authorization: Basic " + auth_str + "\r\n\r\n").encode()
    )
    await writer.drain()
    resp = await reader.read(1024)

    assert b"503 Service Unavailable" in resp.split(b"\r\n")[0]
    assert tried == []      # 没拨任何节点
    assert acquired == []   # 也没走普通 acquire 路由

    writer.close()
    await writer.wait_closed()
    server.close()
    await server.wait_closed()


@pytest.mark.asyncio
async def test_gateway_pinned_forbids_emergency_bridge(temp_gateway, monkeypatch):
    """pinned 路径必须以 allow_emergency_bridge=False 拨号; 直连与级联中继
    全败时禁止「以 relay hop 直接作出口」的应急桥 (那会换出口 IP)。"""
    gateway, storage, router = temp_gateway
    storage.upsert_node(ProxyNode(
        name="pin-emerg",
        host="10.144.144.99",
        port=10898,
        region="tokyo",
        egress_type=EgressType.WARP_IPV6.value,
        status=HealthStatus.HEALTHY.value,
    ))

    captured_flags = []
    async def fail_all(node, target_host, target_port, timeout=15.0,
                       allow_emergency_bridge=True):
        captured_flags.append(allow_emergency_bridge)
        raise OSError("direct and relay both down")

    monkeypatch.setattr(gateway, "connect_upstream_adaptive", fail_all)

    server = await asyncio.start_server(gateway.handle_client, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]

    auth_str = base64.b64encode(b"clash-export__node_pin-emerg:secret").decode()
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(
        b"CONNECT example.com:443 HTTP/1.1\r\n"
        b"Host: example.com:443\r\n"
        + ("Proxy-Authorization: Basic " + auth_str + "\r\n\r\n").encode()
    )
    await writer.drain()
    resp = await reader.read(1024)

    assert b"50" in resp.split(b"\r\n")[0]
    assert captured_flags == [False]  # pinned 拨号明确禁用应急桥

    writer.close()
    await writer.wait_closed()
    server.close()
    await server.wait_closed()


@pytest.mark.asyncio
async def test_gateway_pinned_node_emergency_bridge_disabled_unit(temp_gateway, monkeypatch):
    """connect_upstream_adaptive 单元契约: allow_emergency_bridge=False 时,
    direct + 级联 relay 全败必须 raise, 不得落到以 relay hop 作出口的应急桥;
    默认 True 时应急桥仍可用 (常规路径行为不变)。"""
    gateway, storage, router = temp_gateway
    # 2026-12-05 起 mesh 网段节点在 connect_upstream_adaptive 头部直接走本地
    # chain 短路 (不走 direct/relay/应急桥三腿) —— 本测试验证的正是三腿契约,
    # 节点 host 必须在 mesh 网段之外。
    node = ProxyNode(
        name="pin-unit",
        host="172.16.7.99",
        port=10893,
        region="tokyo",
        egress_type=EgressType.WARP_IPV6.value,
        status=HealthStatus.HEALTHY.value,
        relay_mode="relay_fallback",
        relay_hop_node="hop-node",
    )
    hop = ProxyNode(
        name="hop-node",
        host="10.144.144.1",
        port=10894,
        region="hk",
        egress_type=EgressType.WARP_IPV6.value,
        status=HealthStatus.HEALTHY.value,
    )
    monkeypatch.setattr(router, "resolve_relay_hop", lambda n: hop)

    calls = []
    async def fail_direct(host, port_, th, tp, timeout=15.0):
        calls.append(("direct", host))
        raise OSError("direct down")
    async def fail_relay(*a, **kw):
        calls.append(("relay", kw.get("relay_host") or (a[0] if a else None)))
        raise OSError("relay down")

    monkeypatch.setattr(gateway_mod, "socks5_connect", fail_direct)
    monkeypatch.setattr(gateway_mod, "socks5_relay_connect", fail_relay)

    # pinned 语义: 禁应急桥 -> raise, 绝不把 relay hop 当出口
    with pytest.raises(OSError):
        await gateway.connect_upstream_adaptive(
            node, "example.com", 443, allow_emergency_bridge=False)

    # 常规路径 (默认): 应急桥仍开放 —— 第三腿 direct(relay_hop) 被调用。
    # 选择性替身: 只有 relay hop 主机成功 (模拟应急桥腿), 其余 direct 腿照旧失败。
    async def selective_connect(host, port_, th, tp, timeout=15.0):
        if host == hop.host:
            calls.append(("emergency", host))
            return "sentinel-streams"
        calls.append(("direct", host))
        raise OSError("direct down")
    monkeypatch.setattr(gateway_mod, "socks5_connect", selective_connect)
    res = await gateway.connect_upstream_adaptive(node, "example.com", 443)
    assert res == "sentinel-streams"

    kinds = [c[0] for c in calls]
    # 禁桥路径: direct -> relay 级联 -> raise (无第三腿);
    # 默认路径: direct -> relay 级联 -> emergency (relay hop 作出口)。
    assert kinds == ["direct", "relay", "direct", "relay", "emergency"]
    # 应急桥以 relay hop 为出口 (这正是 pinned 路径禁止的那条腿)
    assert calls[-1] == ("emergency", hop.host)


@pytest.mark.asyncio
async def test_gateway_pinned_wrong_password_407_no_dial(temp_gateway, monkeypatch):
    """网关鉴权 × pinned: 密码错误时 407 且绝不拨号/不路由 —— pinned 凭据
    不能成为绕过共享密码门的旁路。"""
    gateway, storage, router = temp_gateway
    monkeypatch.setenv("GATEWAY_PASSWORD", "s3cret")
    gw2 = ForwardProxyGateway(storage, router, host="127.0.0.1", port=0)
    storage.upsert_node(ProxyNode(
        name="pin-auth",
        host="10.144.144.99",
        port=10899,
        region="tokyo",
        egress_type=EgressType.WARP_IPV6.value,
        status=HealthStatus.HEALTHY.value,
    ))

    tried = []
    async def spy_connect(node, target_host, target_port, timeout=15.0,
                          allow_emergency_bridge=True):
        tried.append(node.name)
        raise OSError("must not be reached")
    monkeypatch.setattr(gw2, "connect_upstream_adaptive", spy_connect)

    class FakeWriter:
        def __init__(self):
            self.buffer = b""
            self.closed = False
        def write(self, data): self.buffer += data
        async def drain(self): pass
        def close(self): self.closed = True
        def get_extra_info(self, k): return ("127.0.0.1", 9999)

    class FakeReader:
        def __init__(self, payload): self._payload = payload
        async def readuntil(self, sep):
            idx = self._payload.index(sep) + len(sep)
            data, self._payload = self._payload[:idx], self._payload[idx:]
            return data

    bad = base64.b64encode(b"clash-export__node_pin-auth:WRONG").decode()
    payload = (b"CONNECT example.com:443 HTTP/1.1\r\nHost: example.com:443\r\n"
               b"Proxy-Authorization: Basic " + bad.encode() + b"\r\n\r\n")
    fw = FakeWriter()
    await gw2.handle_client(FakeReader(payload), fw)

    assert b"407" in fw.buffer
    assert tried == []  # 鉴权失败, 拨号从未发生


def test_parse_host_port():
    # 1. Standard host:port
    h, p = parse_host_port("example.com:443")
    assert h == "example.com"
    assert p == 443

    # 2. Host without port (default fallback)
    h, p = parse_host_port("example.com", default_port=80)
    assert h == "example.com"
    assert p == 80

    # 3. IPv6 with port
    h, p = parse_host_port("[2001:db8::1]:8443")
    assert h == "2001:db8::1"
    assert p == 8443

    # 4. IPv6 without port (bracketed)
    h, p = parse_host_port("[2001:db8::1]", default_port=80)
    assert h == "2001:db8::1"
    assert p == 80

    # 5. IPv6 without port (unbracketed)
    h, p = parse_host_port("2001:db8::1", default_port=80)
    assert h == "2001:db8::1"
    assert p == 80

    # 6. Invalid port
    with pytest.raises(ValueError):
        parse_host_port("example.com:invalid_port")


@pytest.mark.asyncio
async def test_gateway_connect_malformed_target(temp_gateway):
    """When client sends a malformed CONNECT target, gateway replies with 400 Bad Request"""
    gateway, storage, router = temp_gateway

    # Insert a dummy healthy node so 503 is not triggered
    storage.upsert_node(ProxyNode(
        name="gw-test-node",
        host="10.144.144.3",
        port=10881,
        region="tokyo",
        egress_type=EgressType.WARP_IPV6.value,
        status=HealthStatus.HEALTHY.value
    ))

    server = await asyncio.start_server(gateway.handle_client, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]

    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(b"CONNECT example.com:invalid_port HTTP/1.1\r\nHost: example.com\r\n\r\n")
    await writer.drain()

    resp = await reader.read(1024)
    writer.close()
    await writer.wait_closed()
    server.close()
    await server.wait_closed()

    assert b"400 Bad Request" in resp


@pytest.mark.asyncio
async def test_gateway_rejects_transfer_encoding_before_opening_upstream(temp_gateway, monkeypatch):
    gateway, _storage, _router = temp_gateway
    opened = False

    async def unexpected_open(*args, **kwargs):
        nonlocal opened
        opened = True
        raise AssertionError("upstream must not be opened for unsupported framing")

    monkeypatch.setattr(gateway, "_open_upstream_or_respond", unexpected_open)
    server = await asyncio.start_server(gateway.handle_client, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(
        b"POST http://example.com/upload HTTP/1.1\r\n"
        b"Host: example.com\r\n"
        b"Transfer-Encoding : chunked\r\n\r\n"
    )
    await writer.drain()
    response = await reader.read(1024)
    writer.close()
    await writer.wait_closed()
    server.close()
    await server.wait_closed()

    assert b"400 Bad Request" in response
    assert not opened


def test_relay_counters_and_metrics_rendering(temp_gateway):
    """Per-account relay counters aggregate anon ids under one label and the
    /metrics rendering is valid Prometheus text (ops attribution feature)."""
    gateway, storage, router = temp_gateway

    gateway._record_relay("oc2api_Fk8KFb", "sg-warp-01", "example.com:443")
    gateway._record_relay("oc2api_Fk8KFb", "sg-warp-01", "example.com:443")
    gateway._record_relay("anon_abcdef12", "sg-warp-01", "example.com:443")

    assert gateway.relay_total["oc2api_Fk8KFb"] == 2
    assert gateway.relay_total["anon"] == 1

    body = gateway.render_metrics().decode()
    assert '# TYPE tetherpool_gateway_relay_total counter' in body
    assert 'tetherpool_gateway_relay_total{account="oc2api_Fk8KFb"} 2' in body
    assert 'tetherpool_gateway_relay_total{account="anon"} 1' in body
    # anon uuid ids must never leak as individual labels
    assert "anon_abcdef12" not in body


def test_gateway_password_gate(temp_gateway, monkeypatch):
    """GATEWAY_PASSWORD 设定后：密码错/缺 → 拒；对 → 放行；未设定 → 维持旧行为。"""
    gateway, storage, router = temp_gateway
    monkeypatch.setenv("GATEWAY_PASSWORD", "s3cret")
    gw2 = ForwardProxyGateway(storage, router, host="127.0.0.1", port=0)
    assert gw2.password == "s3cret"
    assert gw2._password_ok("Basic " + base64.b64encode(b"acct:s3cret").decode())
    assert not gw2._password_ok("Basic " + base64.b64encode(b"acct:wrong").decode())
    assert not gw2._password_ok("Basic " + base64.b64encode(b"acct").decode())
    assert not gw2._password_ok("Basic !!!notb64!!!")
    assert not gw2._password_ok("")
    # 非 ASCII (坏字节经 utf-8 replace 变 U+FFFD): 必须 False, 不得抛 TypeError
    assert not gw2._password_ok("Basic " + base64.b64encode(b"\xff\xfe:pass").decode())
    # 默认（未设 env）: password None, 检查恒 False 但 handle_client 不会走到（门关闭）
    monkeypatch.delenv("GATEWAY_PASSWORD")
    gw3 = ForwardProxyGateway(storage, router, host="127.0.0.1", port=0)
    assert gw3.password is None


def test_gateway_metrics_exempt_from_password(temp_gateway, monkeypatch):
    """review 缺口回归: /metrics 免密必须真实可达 (含 query 串), 其他路径仍被门拦。"""
    gateway, storage, router = temp_gateway
    monkeypatch.setenv("GATEWAY_PASSWORD", "s3cret")
    gw2 = ForwardProxyGateway(storage, router, host="127.0.0.1", port=0)
    assert gw2._metrics_exempt("GET", "/metrics")
    assert gw2._metrics_exempt("GET", "/metrics?x=1")
    assert not gw2._metrics_exempt("GET", "/metrics/")       # 路径变形不豁免
    assert not gw2._metrics_exempt("POST", "/metrics")
    assert not gw2._metrics_exempt("CONNECT", "/metrics")
    assert not gw2._metrics_exempt("GET", "/other")


def test_gateway_plain_http_407(temp_gateway, monkeypatch):
    """review 缺口回归: 非 CONNECT (明文 HTTP) 请求错密码也必须 407。"""
    import asyncio
    gateway, storage, router = temp_gateway
    monkeypatch.setenv("GATEWAY_PASSWORD", "s3cret")
    gw2 = ForwardProxyGateway(storage, router, host="127.0.0.1", port=0)

    class FakeWriter:
        def __init__(self):
            self.buffer = b""
            self.closed = False
        def write(self, data): self.buffer += data
        async def drain(self): pass
        def close(self): self.closed = True
        def get_extra_info(self, k): return ("127.0.0.1", 9999)

    class FakeReader:
        def __init__(self, payload): self._payload = payload
        async def readuntil(self, sep):
            idx = self._payload.index(sep) + len(sep)
            data, self._payload = self._payload[:idx], self._payload[idx:]
            return data

    bad = b"Basic " + base64.b64encode(b"acct:wrong")
    payload = (b"GET http://example.com/ HTTP/1.1\r\nHost: example.com\r\n"
               b"Proxy-Authorization: " + bad + b"\r\n\r\n")
    fw = FakeWriter()
    asyncio.run(gw2.handle_client(FakeReader(payload), fw))
    assert b"407" in fw.buffer and fw.closed


def test_gateway_password_gate_end_to_end(temp_gateway, monkeypatch):
    """handle_client 层：密码错/缺 → 407 且不拨上游；/metrics 免密；密码对 → 正常路由。"""
    import asyncio
    gateway, storage, router = temp_gateway
    monkeypatch.setenv("GATEWAY_PASSWORD", "s3cret")
    gw2 = ForwardProxyGateway(storage, router, host="127.0.0.1", port=0)

    class FakeWriter:
        def __init__(self):
            self.buffer = b""
            self.closed = False
        def write(self, data): self.buffer += data
        async def drain(self): pass
        def close(self): self.closed = True
        def get_extra_info(self, k): return ("127.0.0.1", 9999)

    class FakeReader:
        def __init__(self, payload): self._payload = payload
        async def readuntil(self, sep):
            idx = self._payload.index(sep) + len(sep)
            data, self._payload = self._payload[:idx], self._payload[idx:]
            return data

    async def run(auth_bytes):
        fw = FakeWriter()
        if auth_bytes is None:
            payload = b"CONNECT api.ipify.org:443 HTTP/1.1\r\nHost: api.ipify.org:443\r\n\r\n"
        else:
            payload = (b"CONNECT api.ipify.org:443 HTTP/1.1\r\nHost: api.ipify.org:443\r\n"
                       b"Proxy-Authorization: Basic " + auth_bytes + b"\r\n\r\n")
        await gw2.handle_client(FakeReader(payload), fw)
        return fw

    async def scenario():
        wrong = await run(base64.b64encode(b"acct:wrong"))
        assert b"407" in wrong.buffer and wrong.closed
        missing = await run(None)
        assert b"407" in missing.buffer
        right = await run(base64.b64encode(b"acct:s3cret"))
        # 密码对 → 不 407；空池拨号失败应给出 503/502/5xx 或错误行, 而非鉴权拒
        assert b"407" not in right.buffer

    asyncio.run(scenario())


# ---------------- 流中级 EOF 反馈 (2026-11-18): outcome 分类 + 节点级阈值 ----------------

def _socketpair_streams():
    import socket as _socket
    a, b = _socket.socketpair()
    return a, b


class _FakeWriter:
    """pump_streams 只需 write/drain/can_write_eof/write_eof/close/wait_closed."""
    def __init__(self):
        self.closed = False
    def write(self, data):
        pass
    async def drain(self):
        pass
    def can_write_eof(self):
        return True
    def write_eof(self):
        pass
    def close(self):
        self.closed = True
    async def wait_closed(self):
        pass


class _FakeReader:
    """按序产出 chunk (异常对象即抛出), 耗尽后 b"" EOF; _hang=True 则永久挂起."""
    def __init__(self, chunks=(), hang=False):
        self._chunks = list(chunks)
        self._hang = hang
    async def read(self, n):
        if self._chunks:
            c = self._chunks.pop(0)
            if isinstance(c, Exception):
                raise c
            return c
        if self._hang:
            await asyncio.Event().wait()  # 永不就绪 (仅被 cancel 打断)
        return b""


@pytest.mark.asyncio
async def test_pump_streams_outcome_upstream_reset():
    """上游在客户端活跃时异常重置 (RST) -> outcome=upstream_reset (唯一反馈信号)."""
    outcome = await asyncio.wait_for(
        gateway_mod.pump_streams(_FakeReader(hang=True), _FakeWriter(),
                                 _FakeReader([ConnectionResetError("rst")]), _FakeWriter()),
        timeout=12)
    assert outcome == "upstream_reset"


@pytest.mark.asyncio
async def test_pump_streams_outcome_upstream_eof_not_counted():
    """上游 clean FIN 先到 (keep-alive 常规生命周期) -> upstream_eof, 不得反馈 (P0 根修)."""
    outcome = await asyncio.wait_for(
        gateway_mod.pump_streams(_FakeReader(hang=True), _FakeWriter(),
                                 _FakeReader([b""], hang=False), _FakeWriter()),
        timeout=12)
    assert outcome == "upstream_eof"


@pytest.mark.asyncio
async def test_pump_streams_outcome_client_first():
    """客户端先收尾 -> outcome=client_first (正常完成)."""
    outcome = await asyncio.wait_for(
        gateway_mod.pump_streams(_FakeReader([b""], hang=False), _FakeWriter(),
                                 _FakeReader(hang=True), _FakeWriter()),
        timeout=12)
    assert outcome == "client_first"


@pytest.mark.asyncio
async def test_midstream_eof_threshold_records_probe_failure(temp_gateway, monkeypatch):
    """滚动窗口 4 次过早断开 -> 恰好写一次探活失败 (fail_count+1), 写后清零."""
    gateway, storage, router = temp_gateway
    # mesh 反馈抑制会让本测试的 mesh 网段节点写库被跳过 —— 本测试测的就是写库路径。
    monkeypatch.setattr(gateway_mod, "SUPPRESS_MESH_FEEDBACK", False)
    storage.upsert_node(ProxyNode(
        name="midstream-victim", host="10.144.144.3", port=10881,
        region="tokyo", egress_type=EgressType.WARP_IPV6.value,
        status=HealthStatus.HEALTHY.value,
    ))
    for _ in range(gateway.MIDSTREAM_EOF_THRESHOLD - 1):
        gateway._handle_midstream_eol("midstream-victim", "upstream_reset")
    assert storage.get_node("midstream-victim").fail_count == 0  # 阈值前不动
    gateway._handle_midstream_eol("midstream-victim", "upstream_reset")  # 第 4 次
    await asyncio.sleep(0.1)  # to_thread 写入落地
    victim = storage.get_node("midstream-victim")
    assert victim.fail_count == 1
    # 写后清零: 再来 1 次不再立即写入 (需重新累积)
    gateway._handle_midstream_eol("midstream-victim", "upstream_reset")
    await asyncio.sleep(0.1)
    assert storage.get_node("midstream-victim").fail_count == 1


@pytest.mark.asyncio
async def test_midstream_eof_non_reset_outcomes_never_feedback(temp_gateway):
    """keep-alive clean FIN / 客户端中止 / 双侧异常 -> 永不写探活失败 (P0 根修)."""
    gateway, storage, _router = temp_gateway
    storage.upsert_node(ProxyNode(
        name="innocent-node", host="10.144.144.3", port=10882,
        region="tokyo", egress_type=EgressType.WARP_IPV6.value,
        status=HealthStatus.HEALTHY.value,
    ))
    for outcome in ("upstream_eof", "client_first", "client_error", "both_error"):
        for _ in range(gateway.MIDSTREAM_EOF_THRESHOLD + 2):
            gateway._handle_midstream_eol("innocent-node", outcome)
    await asyncio.sleep(0.1)
    assert storage.get_node("innocent-node").fail_count == 0


# ---------------------------------------------------------------- pump_streams 分类学 (2026-11-19 review)

class _TaxReader:
    def __init__(self, chunks=(), hang=False, read_fail=False):
        self._chunks = list(chunks)
        self._hang = hang
        self._read_fail = read_fail
    async def read(self, n):
        if self._read_fail:
            raise ConnectionResetError("peer RST")
        if self._hang:
            await asyncio.sleep(999)
        if not self._chunks:
            return b""
        return self._chunks.pop(0)

class _TaxWriter:
    def __init__(self, write_fail=False):
        self._closed = False
        self._write_fail = write_fail
    def write(self, data):
        if self._write_fail:
            raise ConnectionResetError("peer pipe dead")
    async def drain(self):
        if self._write_fail:
            raise ConnectionResetError("peer pipe dead")
    def can_write_eof(self):
        return not self._closed
    def write_eof(self):
        pass
    def is_closing(self):
        return self._closed
    def close(self):
        self._closed = True
    async def wait_closed(self):
        return None


def test_pump_streams_client_upload_with_upstream_death_is_upstream_reset():
    """2026-11-19 review P2 根修回归: 客户端活跃上传时上游死亡 (t1 写半边
    失败 + t2 读半边失败) —— 旧分类判 both_error/client_error 不反馈,
    EOF 闭环半开; 新分类按失败来源判 upstream_reset。"""
    r1 = _TaxReader(chunks=[b"POST data"], hang=True)   # 客户端持续上传
    w2 = _TaxWriter(write_fail=True)                    # 写上游失败 = 上游死了
    r2 = _TaxReader(read_fail=True)                     # 读上游失败 = 上游死了
    w1 = _TaxWriter()
    out = asyncio.run(gateway_mod.pump_streams(r1, w1, r2, w2))
    assert out == "upstream_reset"


def test_pump_streams_upstream_write_reset_is_upstream_reset(monkeypatch):
    monkeypatch.setattr(gateway_mod, "HALF_CLOSE_GRACE_SECONDS", 0.01)
    r1 = _TaxReader(chunks=[b"upload"])
    w2 = _TaxWriter(write_fail=True)
    r2 = _TaxReader(hang=True)
    w1 = _TaxWriter()

    out = asyncio.run(gateway_mod.pump_streams(r1, w1, r2, w2))

    assert out == "upstream_reset"


def test_pump_streams_client_write_reset_is_client_error(monkeypatch):
    monkeypatch.setattr(gateway_mod, "HALF_CLOSE_GRACE_SECONDS", 0.01)
    r1 = _TaxReader(hang=True)
    w2 = _TaxWriter()
    r2 = _TaxReader(chunks=[b"response"])
    w1 = _TaxWriter(write_fail=True)

    out = asyncio.run(gateway_mod.pump_streams(r1, w1, r2, w2))

    assert out == "client_error"


def test_pump_streams_client_rst_is_client_error():
    """客户端 RST (t1 读失败) 而上游健康 → client_error, 不反馈。"""
    r1 = _TaxReader(read_fail=True)
    w2 = _TaxWriter()
    r2 = _TaxReader(chunks=[b"resp"])
    w1 = _TaxWriter()
    out = asyncio.run(gateway_mod.pump_streams(r1, w1, r2, w2))
    assert out == "client_error"


def test_pump_streams_client_clean_close_first():
    """客户端 clean FIN 先到 → client_first (宽限期上游传播不计)。"""
    r1 = _TaxReader()            # 立即 EOF
    w2 = _TaxWriter()
    r2 = _TaxReader(read_fail=True)   # 上游随后出错 (传播)
    w1 = _TaxWriter()
    out = asyncio.run(gateway_mod.pump_streams(r1, w1, r2, w2))
    assert out == "client_first"


# ---------- 2026-12-05: db lock narrow retry ----------

def test_is_db_lock_error_matches_locked_and_busy():
    # 类型闸门: 只认 sqlite3.OperationalError (sqlite3 锁类错误的真实类型),
    # 文案含 locked/busy 才重试。其它类型即使文本碰巧含 "locked" 也不重试
    # —— 那是掩盖真 bug 的假阳性 (如 ValueError("locked up"))。
    assert gateway_mod._is_db_lock_error(
        gateway_mod.sqlite3.OperationalError("database is locked"))
    assert gateway_mod._is_db_lock_error(
        gateway_mod.sqlite3.OperationalError("database table is locked: nodes"))
    assert gateway_mod._is_db_lock_error(
        gateway_mod.sqlite3.OperationalError("database is busy"))
    assert not gateway_mod._is_db_lock_error(
        gateway_mod.sqlite3.OperationalError("no such table: nodes"))
    assert not gateway_mod._is_db_lock_error(
        gateway_mod.sqlite3.OperationalError("constraint failed"))
    # 非 sqlite 类型: 一律不重试, 无论文案。
    assert not gateway_mod._is_db_lock_error(RuntimeError("database is locked"))
    assert not gateway_mod._is_db_lock_error(ValueError("locked up"))


def test_to_thread_lock_safe_retries_then_succeeds(monkeypatch, caplog):
    """locked 抖动: 第一次抛 locked, 第二次成功 -> 返回结果且发出 warning。"""
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] == 1:
            raise gateway_mod.sqlite3.OperationalError("database is locked")
        return "ok"

    monkeypatch.setattr(gateway_mod, "_DB_LOCK_RETRY_BASE_DELAY", 0.0)
    with caplog.at_level("WARNING", logger="tetherpool.gateway"):
        out = asyncio.run(gateway_mod._to_thread_lock_safe(flaky))
    assert out == "ok"
    assert calls["n"] == 2
    assert any("db lock contention" in r.message for r in caplog.records)


def test_to_thread_lock_safe_exhausts_budget_then_raises(monkeypatch):
    """持续 locked: 重试 3 次后原样上抛, 总调用次数 = 3。"""
    calls = {"n": 0}

    def always_locked():
        calls["n"] += 1
        raise gateway_mod.sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(gateway_mod, "_DB_LOCK_RETRY_BASE_DELAY", 0.0)
    with pytest.raises(gateway_mod.sqlite3.OperationalError, match="database is locked"):
        asyncio.run(gateway_mod._to_thread_lock_safe(always_locked))
    assert calls["n"] == gateway_mod._DB_LOCK_RETRY_ATTEMPTS


def test_to_thread_lock_safe_non_lock_error_raises_immediately(monkeypatch):
    """非 locked/busy 异常不重试, 立即上抛。"""
    calls = {"n": 0}

    def broken():
        calls["n"] += 1
        raise ValueError("constraint violated")

    monkeypatch.setattr(gateway_mod, "_DB_LOCK_RETRY_BASE_DELAY", 0.0)
    with pytest.raises(ValueError, match="constraint violated"):
        asyncio.run(gateway_mod._to_thread_lock_safe(broken))
    assert calls["n"] == 1


def test_update_probe_result_no_half_write_under_repeated_calls():
    """重试语义前提: update_probe_result 单事务 BEGIN IMMEDIATE 全有或全无。
    同一失败结果连续两次完整事务 (模拟重试撞上已提交场景) —— 关键断言是
    无半写状态、节点行完整可读; 熔断计数按设计逐事务递增 (degraded→dead),
    这正是「重试只在事务未提交时发生」契约下的安全语义: 已提交的重试不会
    发生 (锁错误 = 未提交 = 回滚), 这里只验证重复调用不产生损坏状态。"""
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        st = Storage(os.path.join(td, "t.db"))
        from core.models import ProxyNode, ProbeResult
        node = ProxyNode(name="lock-test-1", host="10.0.0.1", port=1,
                         protocol="socks5", region="us-west",
                         egress_type=EgressType.CLASH_PROXY.value)
        st.upsert_node(node)
        res = ProbeResult(node_name="lock-test-1", success=False, error="x")
        st.update_probe_result(res)
        first = st.get_node("lock-test-1")
        st.update_probe_result(res)  # 模拟重试后的再次完整调用
        second = st.get_node("lock-test-1")
        # 无半写: 节点行完整、状态单调退化 (degraded -> dead 是熔断器设计行为,
        # 不是写损坏 —— 损坏会表现为状态丢失/字段缺失/异常)
        assert first is not None and second is not None
        assert second.status in (first.status, "dead")
        assert second.name == "lock-test-1"


# ---------- 2026-12-05: auth reject diagnostics ----------

def test_sanitize_log_field_filters_and_truncates():
    f = gateway_mod.ForwardProxyGateway._sanitize_log_field
    assert f("curl/8.4.0") == "curl/8.4.0"
    assert f("bad\nua\rx") == "bad?ua?x"          # CRLF 不可伪造日志行
    assert f("\x00\x01\x02") == "???"
    assert f("a" * 100) == "a" * 40               # 截断 40
    assert f("") == "<none>"
    assert f("x", cap=80) == "x"


def test_safe_log_target_now_printable_filtered():
    """_safe_log_target 注释声称 printable 但实现没有 (2026-12-05 修复) —— 控制字符须被过滤。"""
    t = gateway_mod.ForwardProxyGateway._safe_log_target
    assert t("example.com:443") == "example.com:443"
    assert "example.com" in t("http://user:pass@example.com:443/path?q=1")
    out = t("exa\nmple.com")            # 裸 \n 不可出现在日志里
    assert "\n" not in out
    assert "?" in out or "example.com" in out


def test_record_auth_reject_first_detail_then_aggregate(temp_gateway, caplog):
    gateway, storage, router = temp_gateway
    with caplog.at_level("WARNING", logger="tetherpool.gateway"):
        gateway._record_auth_reject("127.0.0.1", 54321, "GET", "/", "", "")
        gateway._record_auth_reject("127.0.0.1", 54322, "GET", "/", "", "")
        gateway._record_auth_reject("127.0.0.1", 54323, "GET", "/", "", "")
    # 首见一条全字段详单 (含 port/method), 重复只计数不再逐条刷
    detail = [r for r in caplog.records if "gateway auth rejected" in r.message]
    assert len(detail) == 1
    msg = detail[0].message
    assert "port=54321" in msg and "method=GET" in msg and "ua=" in msg
    summary = gateway.auth_reject_summary()
    assert summary["rejected"] == 3
    assert summary["top"][0][0] == "127.0.0.1|/|GET"
    # 清窗后再汇总归零
    assert gateway.auth_reject_summary()["rejected"] == 0


def test_record_auth_reject_bounded_map_overflow(temp_gateway):
    gateway, storage, router = temp_gateway
    gateway.AUTH_REJECT_MAP_CAP = 3
    for i in range(10):
        gateway._record_auth_reject("10.0.0.1", 1000 + i, "GET", f"/t{i}", "", "")
    summary = gateway.auth_reject_summary()
    # 有界: 溢出条目并入 <overflow>, map 不超 cap
    assert summary["rejected"] == 10
    keys = [k for k, _ in summary["top"]]
    assert "<overflow>" in keys or len(keys) <= 3


def test_auth_reject_summary_window_reports_elapsed(temp_gateway):
    gateway, storage, router = temp_gateway
    gateway._record_auth_reject("127.0.0.1", 9999, "CONNECT", "a.com:443", "", "ua/1")
    s = gateway.auth_reject_summary()
    assert s["window_seconds"] >= 0 and s["rejected"] == 1
