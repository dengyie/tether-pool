"""tests/test_base64_uri_subscription.py - Base64 URI 订阅解析回归。

2026-11-23 SUB11/12 接入: 机场按 clash-verge UA 仍返回 Base64 编码的 URI 列表
(trojan/hysteria2/vless), 旧 fetch_and_parse 只吃 Clash yaml → 解析得 str 整包
静默变空池。本测试锁死嗅探、三协议字段映射与信息条目过滤。
"""
import base64
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import sub_pool_refresh as sub  # noqa: E402


def _b64(payload: str) -> str:
    return base64.b64encode(payload.encode()).decode()


def test_sniffer_detects_uri_list_and_rejects_yaml():
    uri_payload = "\n".join([
        "trojan://pass123@example.com:443?sni=www.bing.com#HK01",
        "vless://uuid-x@example.com:443?security=tls&sni=a.com&type=tcp#SG01",
    ])
    assert sub._looks_like_base64_uri_list(_b64(uri_payload))
    # padding 变体 (raw 无 =)
    assert sub._looks_like_base64_uri_list(_b64(uri_payload).rstrip("="))
    # Clash yaml 不是 URI 列表 (即使恰好全是合法 b64 字符)
    yaml_payload = "proxies:\n  - name: a\n    type: trojan\n"
    assert not sub._looks_like_base64_uri_list(yaml_payload)
    # 非 base64 字符
    assert not sub._looks_like_base64_uri_list("not !! base64 $$")
    # 空串
    assert not sub._looks_like_base64_uri_list("")


def _SUB11_SAMPLE():
    """生产订阅同构样本 (SUB11/12 实测 31 行: 信息条目 + 3 协议节点)。"""
    return "\n".join([
        # 信息条目 (伪装成 trojan, 必须被过滤)
        "trojan://e45c8289-54d3@57.181.38.31:443?allowInsecure=1&peer=www.bing.com&sni=www.bing.com&pcs=&type=tcp#%E5%89%A9%E4%BD%99%E6%B5%81%E9%87%8F%EF%BC%9A56.17%20GB",
        "trojan://e45c8289-54d3@57.181.38.31:443?allowInsecure=1&peer=www.bing.com&sni=www.bing.com&type=tcp#%E5%A5%97%E9%A4%90%E5%88%B0%E6%9C%9F%EF%BC%9A2026-12-23",
        "trojan://e45c8289-54d3@57.181.38.31:443?allowInsecure=1&peer=www.bing.com&sni=www.bing.com&type=tcp#%E6%94%BE%E4%B8%A2%E5%A4%B1%E5%AE%98%E7%BD%91%3Ahttps%3A%2F%2Flove3.p6m6.com",
        # trojan 真节点 (v6 域名)
        "trojan://pw-trojan-1@pokemonv6-01.pikaholo.com:54357?allowInsecure=1&peer=www.bing.com&sni=www.bing.com&pcs=&type=tcp#%F0%9F%87%AD%F0%9F%87%B0%E3%80%90%E4%BA%9A%E6%B4%B2%E3%80%91%E9%A6%99%E6%B8%AF01%E4%B8%A8V6%E3%80%901x%E3%80%91",
        # hysteria2 (mport 端口段)
        "hysteria2://pw-hy2-1@209.9.200.254:20000?insecure=1&sni=www.shopify.com&mport=20000-50000#%F0%9F%87%AD%F0%9F%87%B0%E3%80%90%E4%BA%9A%E6%B4%B2%E3%80%91%E9%A6%99%E6%B8%AF01%E4%B8%A8%E7%9B%B4%E8%BF%9E",
        # vless (tls + vision flow)
        "vless://pw-vless-1@13.215.183.144:443?type=tcp&encryption=none&headerType=none&quicSecurity=none&security=tls&flow=xtls-rprx-vision&fp=chrome&insecure=1&sni=www.shopify.com#%F0%9F%87%B8%F0%9F%87%AC%20%E6%96%B0%E5%8A%A0%E5%9D%A101%E4%B8%A8Vless",
    ])


def test_decode_full_payload_filters_info_entries_and_maps_fields():
    out = sub._decode_base64_uri_subscription(_b64(_SUB11_SAMPLE()))
    names = [p["name"] for p in out]
    # 3 信息条目全滤, 剩 3 真节点
    assert len(out) == 3, f"expect 3 real nodes, got {names}"
    assert not any(sub._INFO_ENTRY_RE.search(n) for n in names)

    tro = next(p for p in out if p["type"] == "trojan")
    assert tro["server"] == "pokemonv6-01.pikaholo.com" and tro["port"] == 54357
    assert tro["password"] == "pw-trojan-1"
    assert tro["sni"] == "www.bing.com" and tro["skip-cert-verify"] is True

    hy2 = next(p for p in out if p["type"] == "hysteria2")
    assert hy2["server"] == "209.9.200.254" and hy2["port"] == 20000
    assert hy2["password"] == "pw-hy2-1"
    assert hy2["ports"] == "20000-50000"
    assert hy2["sni"] == "www.shopify.com"

    vl = next(p for p in out if p["type"] == "vless")
    assert vl["uuid"] == "pw-vless-1"
    assert vl["tls"] is True and vl["servername"] == "www.shopify.com"
    assert vl["flow"] == "xtls-rprx-vision"
    assert vl["client-fingerprint"] == "chrome"
    assert vl["skip-cert-verify"] is True


def test_fetch_and_parse_routes_uri_payload():
    uri_payload = "\n".join([
        "trojan://pass123@example.com:443?sni=www.bing.com&allowInsecure=1#HK01",
    ])
    out = sub.fetch_and_parse.__wrapped__ if hasattr(sub.fetch_and_parse, "__wrapped__") else None
    # 直接走嗅探 + 解码 (fetch_and_parse 网络部分不测)
    assert sub._looks_like_base64_uri_list(_b64(uri_payload))
    out = sub._decode_base64_uri_subscription(_b64(uri_payload))
    assert len(out) == 1 and out[0]["name"] == "HK01"


def test_reality_vless_requires_pbk_and_grpc_service_maps():
    # reality 缺 pbk -> 拒绝 (宁缺勿错)
    bad = "vless://u@h:443?security=reality&sni=a.com#N1"
    assert sub._parse_uri_to_clash(bad) is None
    # reality 带 pbk/sid -> reality-opts
    ok = "vless://u@h:443?security=reality&pbk=PK1&sid=7f10&sni=a.com#N2"
    p = sub._parse_uri_to_clash(ok)
    assert p["reality-opts"] == {"public-key": "PK1", "short-id": "7f10"}
    # grpc network + serviceName -> grpc-opts
    g = "vless://u@h:443?type=grpc&serviceName=grpc-svc&security=tls#N3"
    p = sub._parse_uri_to_clash(g)
    assert p["network"] == "grpc"
    assert p["grpc-opts"] == {"grpc-service-name": "grpc-svc"}


def test_malformed_uris_return_none_not_raise():
    for bad in (
        "trojan://@:0#no-port",
        "vless://u@host:notaport#bad-port",
        "hysteria2://@host:20000#no-auth",
        "ftp://u@h:21#unsupported-scheme",
        "vless://u@h:443?encryption=not-none#enc-unsupported",
    ):
        assert sub._parse_uri_to_clash(bad) is None, bad


# --- ss:// SIP002 (2026-11-23 SUB13 接入: subcdn.rtx.al 返回单节点 ss URI) ---

def test_ss_sip002_base64_userinfo_and_plain():
    b64cred = base64.b64encode(b"aes-128-gcm:pw-ss-1").decode().rstrip("=")
    uri = f"ss://{b64cred}@47.74.128.123:52416#IEPL%20%7C%20%E6%96%B0%E5%8A%A0%E5%9D%A1"
    p = sub._parse_uri_to_clash(uri)
    assert p["type"] == "ss" and p["cipher"] == "aes-128-gcm"
    assert p["password"] == "pw-ss-1"
    assert p["server"] == "47.74.128.123" and p["port"] == 52416
    assert p["name"] == "IEPL | 新加坡" and p["udp"] is True
    # 明文 userinfo 变体
    p2 = sub._parse_uri_to_clash("ss://chacha20-ietf-poly1305:pw2@example.com:8388#JP02")
    assert p2["cipher"] == "chacha20-ietf-poly1305" and p2["password"] == "pw2"
    # base64url 变体 (-_)
    urlcred = base64.urlsafe_b64encode(b"aes-256-gcm:pw3").decode().rstrip("=")
    p3 = sub._parse_uri_to_clash(f"ss://{urlcred}@example.com:443#P3")
    assert p3["cipher"] == "aes-256-gcm" and p3["password"] == "pw3"


def test_ss_obfs_and_v2ray_plugin_and_rejects():
    b64cred = base64.b64encode(b"aes-128-gcm:pw").decode().rstrip("=")
    # obfs-local plugin
    p = sub._parse_uri_to_clash(
        f"ss://{b64cred}@h.example.com:443?plugin=obfs-local%3Bobfs%3Dhttp%3Bobfs-host%3Dcdn.example.com#N1")
    assert p["plugin"] == "obfs"
    assert p["plugin-opts"] == {"mode": "http", "host": "cdn.example.com"}
    # v2ray-plugin + tls
    p2 = sub._parse_uri_to_clash(
        f"ss://{b64cred}@h.example.com:443?plugin=v2ray-plugin%3Bmode%3Dwebsocket%3Btls#N2")
    assert p2["plugin"] == "v2ray-plugin"
    assert p2["plugin-opts"]["mode"] == "websocket" and p2["plugin-opts"]["tls"] is True
    # 未知 plugin 拒绝
    assert sub._parse_uri_to_clash(f"ss://{b64cred}@h:443?plugin=shadowsocks-2022#N3") is None
    # 缺 fragment 名字 / 非 b64 且无冒号的 userinfo / 无 @ -> 拒绝
    assert sub._parse_uri_to_clash(f"ss://{b64cred}@h:443") is None
    assert sub._parse_uri_to_clash("ss://!!!@h:443#N4") is None
    assert sub._parse_uri_to_clash("ss://h:443#N5") is None
    # IPv6 hostport
    p6 = sub._parse_uri_to_clash(f"ss://{b64cred}@[2001:db8::1]:9443#V6")
    assert p6["server"] == "2001:db8::1" and p6["port"] == 9443
