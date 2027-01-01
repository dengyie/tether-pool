"""tests/test_sub_pool_refresh.py - 多源订阅刷新纯函数单测 (离线, 不触网)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import sub_pool_refresh as spr  # noqa: E402


# ---------------------------------------------------------------- 区域识别
@pytest.mark.parametrize("name,region", [
    ("s1-HK_11【商宽】", "hk"),                 # 老 s1 命名
    ("s1-US_03【商宽】", "us-west"),            # us 统一收敛 us-west
    ("US MCI BGPSA Mieru IPv4", "us-west"),     # 新源: 国家码 + 空格
    ("VN Hanoi VNPT", "vn"),
    ("JP A Mieru-TCP", "jp"),
    ("🇸🇬 新加坡 | 01", "sg"),                  # 国旗 emoji 优先
    ("🇭🇰 香港 | 04", "hk"),
    ("🇺🇸 美国 | 1000M", "us-west"),
    ("东京 IEPL 专线", "misc"),                  # 无法识别时不猜
    ("📅时间| 2026-12-23 23:59", "misc"),
    # 英文城市名 (机场 "[vless]Tokyo1 - B Group" 风格)
    ("[vless]Tokyo1 - B Group", "jp"),
    ("[vless]Frankfurt2 - B Group", "de"),
    ("[vless]Singapore3 - B Group", "sg"),
    ("[vless]HongKong1 - B Group", "hk"),
    ("[vless]California1 - B Group", "us-west"),
    # 词边界: 子串误报不得命中 (india 在 Indianapolis 内)
    ("Indianapolis 01", "misc"),
    ("India Gate 01", "in"),
    # SUB9 家宽源真实命名 (2026-11-22): 中文国名全量; 印度尼西亚不得命中 印度->in
    ("s9-墨西哥-墨西哥城-11【家宽】", "mx"),
    ("s9-泰国-曼谷-12【家宽】", "th"),
    ("s9-印度尼西亚-雅加达-05【家宽】", "id"),
    ("s9-印度-孟买-01【家宽】", "in"),
    ("s9-意大利-米兰-21【家宽】", "it"),
    ("s9-法国-里昂-43【家宽】", "fr"),
    ("s9-韩国-06【家宽】", "kr"),
    ("s9-爱沙尼亚-04【家宽】", "ee"),
    ("s9-喀麦隆-02【家宽】", "cm"),
    ("s9-中国-01【家宽】", "cn"),
])
def test_region_of(name, region):
    assert spr.region_of(name) == region


def test_flag_cc_only_matches_flag_pairs():
    assert spr._flag_cc("🇸🇬 新加坡") == "sg"
    assert spr._flag_cc("SG Singapore") is None


# --------------------------------------- 源级地理纠偏 (实测确认的源才重标)
@pytest.mark.parametrize("name,region", [
    # SUB35 实证: 名字写香港/韩国/新加坡, 实测出口统一 JP (cc 12/12 + CF loc 双源一致)
    ("s35-香港-01", "jp"),
    ("s35-韩国-02", "jp"),
    ("s35-日本-01", "jp"),
    ("s35-新加坡-03", "jp"),
    # 未登记重标的源保持名字派生 (s28 是 brd pin 的 US 静态节点, 明文 HTTP
    # 探活观测到轮换池 KR, 但 CONNECT 实拨仍是 US —— 不得据 cc 重标)
    ("s28-US-静态20🇺🇸「紐約」", "us-west"),
    ("s1-HK_11【商宽】", "hk"),
    ("s9-中国-01【家宽】", "cn"),
    ("东京 IEPL 专线", "misc"),
])
def test_deploy_region_source_override_then_name(name, region):
    assert spr.deploy_region(name) == region


def test_source_region_override_is_explicit_allowlist():
    """只允许人工实测确认的源进入重标表: 全局「cc 优先」已被证伪
    (brd pin 的明文 HTTP/CONNECT 出口不一致 + geo 库互斥), 不得回退成 cc 优先。"""
    assert spr.SOURCE_REGION_OVERRIDE == {"s35": "jp"}
    src = (Path(__file__).resolve().parent.parent / "scripts" / "sub_pool_refresh.py").read_text()
    assert "_region_from_cc" not in src
    assert "deploy_region(p[\"name\"], cc)" not in src


# --------------------------------------- 重标表与实测的一致性兜底 (槽位复用告警)
@pytest.mark.parametrize("ccs,disagrees", [
    (["JP", "jp", "JP"], False),          # 全吻合
    (["JP", None, "jp"], False),          # None 不计入
    ([None, None], False),                # 无实测 -> 不下结论
    (["US", "US", "US", "JP"], True),     # 3/4 冲突 -> 疑似槽位复用/上游迁移
    (["US", "JP"], True),                 # 1/2 < 0.6
    (["JP", "JP", "US"], False),          # 2/3 = 0.667 >= 0.6
])
def test_override_cc_disagrees_detects_slot_reuse(ccs, disagrees):
    assert spr.override_cc_disagrees("s35", ccs) is disagrees


def test_override_cc_disagrees_ignores_unlisted_source():
    """未登记重标的源不参与校验 (否则每个源都会被误报)。"""
    assert spr.override_cc_disagrees("s1", ["US", "US"]) is False
    assert spr.override_cc_disagrees("s28", ["KR"]) is False


def test_track_override_samples_cc_even_without_relabel():
    """槽位复用盲区 (2026-12-10 二轮复盘): 新机场若也把节点标成 日本-*, 与
    override 同值就不会触发重标; 旧实现据此不收 cc -> SUSPECT 护栏静默跳过。
    采样必须覆盖该源全部节点。"""
    geo_fixed, cc_by_src = [], {}
    reg = spr.track_override("s35-日本-01", "US", "socks5", geo_fixed, cc_by_src)
    assert reg == "jp"
    assert geo_fixed == []                      # 名字已同值, 不构成重标
    assert cc_by_src == {"s35": ["US"]}         # 但实测 cc 仍入采样 -> 可告警
    assert spr.override_cc_disagrees("s35", cc_by_src["s35"]) is True


def test_track_override_excludes_http_pin_proxy_cc():
    """http 型 pin 代理的明文探活 cc 走轮换池不可信 (s28 实证), 不入采样。"""
    geo_fixed, cc_by_src = [], {}
    spr.track_override("s35-香港-01", "KR", "http", geo_fixed, cc_by_src)
    assert geo_fixed == [("s35-香港-01", "jp")]
    assert cc_by_src == {}


def test_track_override_ignores_unlisted_source_cc():
    geo_fixed, cc_by_src = [], {}
    spr.track_override("s28-美国-01", "KR", "socks5", geo_fixed, cc_by_src)
    assert cc_by_src == {}


# ------------------------------------------------ 错误串脱敏 (URL 即凭据铁律)
@pytest.mark.parametrize("raw,want_in,secret", [
    ("HTTP 403 https://120.79.227.62:8881/api/v1/client/subscribe?token=abc123", "120.79.227.62", "abc123"),
    ("urllib: https://sub.example.com/link/9f8e7d6c5b?clash=1", "sub.example.com", "9f8e7d6c5b"),
    ("rejected: token=deadbeef&uid=42", "token=***", "deadbeef"),
])
def test_redact_secrets_masks_url_path_and_credentials(raw, want_in, secret):
    out = spr.redact_secrets(raw)
    assert want_in in out
    assert secret not in out


def test_redact_secrets_keeps_plain_text():
    assert spr.redact_secrets("connection reset by peer") == "connection reset by peer"
    assert spr.redact_secrets("") == ""


# ---------------------------------------------------------------- 源内规范
def test_normalize_prefixes_and_filters_junk():
    src = [
        {"name": "HK_11【商宽】", "server": "1.2.3.4", "port": 8080, "type": "http"},
        {"name": "s1-JP_01", "server": "5.6.7.8", "port": "9090", "type": "socks5"},
        # 订阅常见的到期提示伪节点
        {"name": "📅时间| 2026-12-23", "server": "127.0.0.1", "port": 1, "type": "socks5"},
        {"name": "bad-port", "server": "9.9.9.9", "port": 0, "type": "http"},
        {"name": "", "server": "9.9.9.9", "port": 80, "type": "http"},
    ]
    out = spr.normalize_source_proxies(src, 2)
    assert [p["name"] for p in out] == ["s2-HK_11【商宽】", "s2-JP_01"]
    # 端口统一成 int, 供 mihomo/探活消费
    assert [p["port"] for p in out] == [8080, 9090]


def test_normalize_is_idempotent_across_sources():
    src = [{"name": "s3-HK_01", "server": "1.1.1.1", "port": 80, "type": "http"}]
    assert spr.normalize_source_proxies(src, 3)[0]["name"] == "s3-HK_01"


# ---------------------------------------------------------------- 上游去重
def test_upstream_key_ignores_source_prefix_but_not_credentials():
    a = {"name": "s1-HK", "type": "http", "server": "1.1.1.1", "port": 80,
         "username": "u", "password": "p"}
    b = dict(a, name="s2-HK")
    c = dict(a, name="s3-HK", password="other")
    assert spr.upstream_key(a) == spr.upstream_key(b)
    assert spr.upstream_key(a) != spr.upstream_key(c)


def test_upstream_key_distinguishes_sni_and_public_key():
    """同 server/port/uuid 只差 reality SNI/pk 是独立线路 (SUB10 22 条多 SNI
    分身实证, 旧六元组键误吞 21 条; SUB8 107 组 sni 全相同不受影响)。"""
    base = {"name": "s10-x", "type": "vless", "server": "a.e.yuetong.online",
            "port": 443, "uuid": "u1", "servername": "www.a.com",
            "reality-opts": {"public-key": "pk1", "short-id": "s1"}}
    assert spr.upstream_key(base) == spr.upstream_key(dict(base, name="s9-x"))
    assert spr.upstream_key(base) != spr.upstream_key(dict(base, servername="www.b.com"))
    assert spr.upstream_key(base) != spr.upstream_key(
        {**base, "reality-opts": {"public-key": "pk2", "short-id": "s1"}})
    # servername 缺省 (http/ss 等) 与空串同键: 不影响非 vless 协议去重行为
    http_a = {"type": "http", "server": "1.1.1.1", "port": 80}
    http_b = {"type": "http", "server": "1.1.1.1", "port": 80, "servername": ""}
    assert spr.upstream_key(http_a) == spr.upstream_key(http_b)


# ---------------------------------------------------------------- 多源发现
def test_sub_sources_sorted_by_index(monkeypatch):
    monkeypatch.setenv("SUB2_URL", "https://example.com/2")
    monkeypatch.setenv("SUB10_URL", "https://example.com/10")
    monkeypatch.setenv("SUB1_URL", "https://example.com/1")
    monkeypatch.setenv("SUB_NOT_URL", "x")
    assert spr._sub_sources() == [(1, "https://example.com/1"),
                                  (2, "https://example.com/2"),
                                  (10, "https://example.com/10")]


def test_sub_sources_exits_without_env(monkeypatch):
    for k in list(__import__("os").environ):
        if k.startswith("SUB") and k.endswith("_URL"):
            monkeypatch.delenv(k, raising=False)
    with pytest.raises(SystemExit):
        spr._sub_sources()


# ---------------------------------------------------------------- 拉取
def test_fetch_sends_browser_ua(monkeypatch):
    """机场订阅常拒默认 python-urllib UA (403), 必须带 clash-verge 身份。"""
    class Resp:
        def read(self):
            return b"proxies: []\n"

    seen = {}

    def fake_urlopen(req, timeout):
        seen["ua"] = req.get_header("User-agent")
        seen["accept"] = req.get_header("Accept")
        return Resp()

    monkeypatch.setattr(spr.urllib.request, "urlopen", fake_urlopen)
    assert spr.fetch_and_parse("https://example.com/sub") == []
    assert seen["ua"] == "clash-verge/1.6.6"
    assert seen["accept"] == "*/*"


def test_fetch_rejects_http_200_token_error(monkeypatch):
    """A provider error payload must not be treated as an empty subscription."""
    class Resp:
        def read(self):
            return b'{\n  "status": "fail",\n  "message": "token is error",\n  "data": null\n}'

    calls = []

    def fake_urlopen(req, timeout):
        calls.append(1)
        return Resp()

    monkeypatch.setattr(spr.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(spr.PermanentSubError, match="token is error"):
        spr.fetch_and_parse("https://example.com/sub")
    assert len(calls) == 1


def test_fetch_accepts_normal_yaml_after_response_validation(monkeypatch):
    class Resp:
        def read(self):
            return b"proxies:\n  - {name: 'HK-01', type: vless, server: 1.2.3.4, port: 443}\n"

    monkeypatch.setattr(spr.urllib.request, "urlopen", lambda req, timeout: Resp())
    assert spr.fetch_and_parse("https://example.com/sub")[0]["name"] == "HK-01"


def test_fetch_filters_yaml_info_entries(monkeypatch):
    """2026-12-09 SUB35: YAML 订阅的信息行 (剩余流量/套餐到期/重置剩余/每次连接
    先刷新…) 常伪装成真实 server:port 节点, 必须在 YAML 路径按名字剔除 ——
    此前只有 base64 URI 路径过滤, 漏网会入池成 sN-剩余流量：… 垃圾节点。"""
    payload = (
        "proxies:\n"
        "  - {name: '香港-01', type: vless, server: 43.165.173.107, port: 10001}\n"
        "  - {name: '剩余流量：117.97 GB', type: vless, server: 43.165.173.107, port: 10000}\n"
        "  - {name: '距离下次重置剩余：10 天', type: vless, server: 43.165.173.107, port: 10000}\n"
        "  - {name: '套餐到期：2027-10-19', type: vless, server: 43.165.173.107, port: 10000}\n"
        "  - {name: '每次连接先刷新！！', type: vless, server: 43.165.173.107, port: 10000}\n"
    ).encode()

    class Resp:
        def read(self):
            return payload

    monkeypatch.setattr(spr.urllib.request, "urlopen", lambda req, timeout: Resp())
    out = spr.fetch_and_parse("https://example.com/sub")
    assert [p["name"] for p in out] == ["香港-01"]


def test_fetch_yaml_filter_keeps_legit_names(monkeypatch):
    """过滤器误杀回归 (2026-12-10): 信息行词表含「订阅/重置/刷新」等宽词, 但
    真实机房节点名是 地区+编号/带宽/机房标签, 不该被吞。这是「加词」的代价
    上限 —— 一旦真实线路名命中词表, 会静默少节点、无任何日志。"""
    payload = (
        "proxies:\n"
        "  - {name: '🇯🇵日本-东京-01【IEPL】', type: vless, server: 1.1.1.1, port: 443}\n"
        "  - {name: 'US-LA_02 机房 10Gbps', type: vless, server: 1.1.1.2, port: 443}\n"
        "  - {name: 'HK-03 商宽 订阅专线', type: vless, server: 1.1.1.3, port: 443}\n"
        "  - {name: 'SG_04 原生IP 重置版', type: vless, server: 1.1.1.4, port: 443}\n"
        "  - {name: '剩余流量：1.2 TB', type: vless, server: 1.1.1.1, port: 1}\n"
    ).encode()

    class Resp:
        def read(self):
            return payload

    monkeypatch.setattr(spr.urllib.request, "urlopen", lambda req, timeout: Resp())
    out = spr.fetch_and_parse("https://example.com/sub")
    names = [p["name"] for p in out]
    # 信息行仍被剔除
    assert "剩余流量：1.2 TB" not in names
    # 真实线路名即便含「订阅/重置」也不该被吞 (2026-12-10 词表收紧回归)
    assert names == ["🇯🇵日本-东京-01【IEPL】", "US-LA_02 机房 10Gbps",
                     "HK-03 商宽 订阅专线", "SG_04 原生IP 重置版"]


def _http_error(code, body=b""):
    import io
    import urllib.error
    return urllib.error.HTTPError("https://example.com/sub", code, "err", {}, io.BytesIO(body))


def test_fetch_does_not_retry_on_frozen_410(monkeypatch):
    """410 = 机场冻结链接, 重试会被计为异常拉取, 只会更难解封。"""
    import urllib.error
    calls = []

    def fake_urlopen(req, timeout):
        calls.append(1)
        raise _http_error(410, "这条链接因异常拉取已被冻结".encode())

    monkeypatch.setattr(spr.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(spr.time, "sleep", lambda s: None)
    with pytest.raises(spr.PermanentSubError) as ei:
        spr.fetch_and_parse("https://example.com/sub")
    assert len(calls) == 1
    assert "410" in str(ei.value) and "冻结" in str(ei.value)


@pytest.mark.parametrize("code", [401, 403, 404, 410])
def test_fetch_treats_other_4xx_as_permanent(monkeypatch, code):
    calls = []

    def fake_urlopen(req, timeout):
        calls.append(1)
        raise _http_error(code)

    monkeypatch.setattr(spr.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(spr.time, "sleep", lambda s: None)
    with pytest.raises(spr.PermanentSubError):
        spr.fetch_and_parse("https://example.com/sub")
    assert len(calls) == 1


def test_fetch_429_with_retry_after_waits_once(monkeypatch):
    """429 + Retry-After ≤60s: 退避等一次, 不再重试 (限速下连打有害)。"""
    import io
    import urllib.error
    calls = []

    def fake_urlopen(req, timeout):
        calls.append(1)
        raise urllib.error.HTTPError("u", 429, "Too Many Requests",
                                     {"Retry-After": "30"}, io.BytesIO(b""))

    monkeypatch.setattr(spr.urllib.request, "urlopen", fake_urlopen)
    slept = []
    monkeypatch.setattr(spr.time, "sleep", lambda s: slept.append(s))
    with pytest.raises(spr.RateLimitedSubError):
        spr.fetch_and_parse("https://example.com/sub")
    assert len(calls) == 1 and slept == [30]


def test_fetch_429_without_header_retries_once(monkeypatch):
    """429 无 Retry-After: 只重试 1 次 (瞬时错误是 3 次), 之后交回主流程。"""
    calls = []

    def fake_urlopen(req, timeout):
        calls.append(1)
        raise _http_error(429)

    monkeypatch.setattr(spr.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(spr.time, "sleep", lambda s: None)
    with pytest.raises(Exception) as ei:
        spr.fetch_and_parse("https://example.com/sub")
    assert not isinstance(ei.value, spr.PermanentSubError)
    assert len(calls) == 2  # 首次 + 1 重试


def test_fetch_429_long_retry_after_skips_waiting(monkeypatch):
    """Retry-After > 60s: 不傻等, 走 1 次重试预算。"""
    import io
    import urllib.error
    calls = []

    def fake_urlopen(req, timeout):
        calls.append(1)
        raise urllib.error.HTTPError("u", 429, "T",
                                     {"Retry-After": "3600"}, io.BytesIO(b""))

    monkeypatch.setattr(spr.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(spr.time, "sleep", lambda s: None)
    with pytest.raises(spr.RateLimitedSubError):
        spr.fetch_and_parse("https://example.com/sub")
    assert len(calls) == 2


def test_fetch_still_retries_transient_errors(monkeypatch):
    calls = []

    def fake_urlopen(req, timeout):
        calls.append(1)
        raise _http_error(502)

    monkeypatch.setattr(spr.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(spr.time, "sleep", lambda s: None)
    with pytest.raises(Exception) as ei:
        spr.fetch_and_parse("https://example.com/sub")
    assert not isinstance(ei.value, spr.PermanentSubError)
    assert len(calls) == 3


# ---------------------------------------------------------------- 源级中转
def test_probe_forwards_extra_relays(monkeypatch):
    import types

    calls = {}
    fake = types.ModuleType("bridge_probe")

    def fake_probe(proxies, **kw):
        calls["proxies"] = proxies
        calls["extra"] = kw.get("extra_proxies")
        return []

    fake.probe_via_listeners = fake_probe
    monkeypatch.setitem(sys.modules, "bridge_probe", fake)
    spr.probe_via_listeners([{"name": "s3-x"}], extra_proxies=[{"name": "SKYWARD-01"}])
    assert calls["proxies"] == [{"name": "s3-x"}]
    assert calls["extra"] == [{"name": "SKYWARD-01"}]


# ---------------------------------------------------------------- 死链接淘汰 (2026-11-19 review 根修)

def test_apply_source_failure_counts_to_death():
    """PermanentSubError 连续 3 轮 → 判源死亡 (got=空, SUB_SOURCE_DEAD 标记)."""
    fails = {}
    carried = [{"name": "s1-a"}]
    err = spr.PermanentSubError("HTTP 410 Gone")
    got, msg = spr.apply_source_failure(fails, 1, err, carried, 3)
    assert got == carried and fails["1"] == 1 and "FROZEN" in msg
    got, msg = spr.apply_source_failure(fails, 1, err, carried, 3)
    assert got == carried and fails["1"] == 2
    got, msg = spr.apply_source_failure(fails, 1, err, carried, 3)
    assert got == [] and fails["1"] == 3 and "SUB_SOURCE_DEAD" in msg


def test_apply_source_failure_rate_limited_never_counts():
    """429 限速是瞬时的, 不计入死亡判定 (重试语义归 RateLimitedSubError)。"""
    fails = {}
    err = spr.RateLimitedSubError("HTTP 429", retry_after=10)
    for _ in range(5):
        got, msg = spr.apply_source_failure(fails, 2, err, [{"name": "x"}], 3)
        assert got == [{"name": "x"}]
    assert fails == {}
    assert "THROTTLED" in msg


def test_apply_source_failure_revive_resets_counter():
    """成功路径 pop 计数后, 再次失效从 0 重新累计 (链接复活又死是新一轮)。"""
    fails = {"1": 2}
    fails.pop("1")  # main 内成功分支的清零语义
    err = spr.PermanentSubError("HTTP 404")
    spr.apply_source_failure(fails, 1, err, [], 3)
    assert fails["1"] == 1


def test_alive_dedup_before_deploy():
    """2026-11-23 SUB13 接入实证: 主探活 + 分批 retry 可对同一节点重复回报
    (21 组 s11- 同名同 server:port:cred), mihomo -t duplicate name 拒载整份
    配置 → 整轮刷新失败。部署前必须按 proxy 名字去重保首个。"""
    a = (0, {"name": "s11-香港01", "type": "hysteria2", "server": "1.2.3.4", "port": 443}, "1.2.3.4", "HK")
    b = (1, {"name": "s11-香港01", "type": "hysteria2", "server": "1.2.3.4", "port": 443}, "1.2.3.4", "HK")
    c = (2, {"name": "s12-东京01", "type": "trojan", "server": "5.6.7.8", "port": 443}, "5.6.7.8", "JP")
    # 主代码必须在部署段前按 name 去重 (setdefault 保首个): 直接锁源码, 防主逻辑被改漏
    src = (Path(__file__).resolve().parent.parent / "scripts" / "sub_pool_refresh.py").read_text()
    assert "_alive_by_name = {}" in src and "setdefault(item[1][\"name\"], item)" in src
    assert "alive = list(_alive_by_name.values())" in src
    # 去重后语义: 保首个, 丢重复
    alive = [a, b, c]
    by_name = {}
    for item in alive:
        by_name.setdefault(item[1]["name"], item)
    deduped = list(by_name.values())
    assert len(deduped) == 2 and deduped[0] is a
    assert {x[1]["name"] for x in deduped} == {"s11-香港01", "s12-东京01"}


# ------------------------------------------------- 粘性槽位 (2026-12-10 F9)
def _slots(names, prev=None, nxt=0, base=1000, top=1005):
    return spr.assign_slots(names, prev or {}, nxt, base_port=base, max_port=top)


def test_assign_slots_stable_under_reordering():
    """同一批上游换顺序 (存活序变化) 必须得到同样的端口 —— 这正是旧实现
    会静默改绑的地方: 名字嵌 alive 序号, 顺序一动全员换上游。"""
    first = ["a", "b", "c"]
    assign, nxt, stats = _slots(first, nxt=3)
    assert {k: v["port"] for k, v in assign.items()} == {"a": 1000, "b": 1001, "c": 1002}
    # 第二轮: 顺序变成 c,b,a, 台账沿用
    second = ["c", "a", "b"]
    assign2, nxt2, stats2 = _slots(second, assign, nxt)
    assert {k: v["port"] for k, v in assign2.items()} == {"a": 1000, "b": 1001, "c": 1002}
    assert stats2["reused"] == 3 and stats2["new"] == 0 and stats2["released"] == 0
    assert nxt2 == nxt


def test_assign_slots_death_keeps_survivors_and_frees_port():
    assign, nxt, _ = _slots(["a", "b", "c"], nxt=0)   # 序号从 0 起
    # b 掉线: a/c 端口不变, 新上游 d 拿 b 释放出的最低空闲口
    assign2, nxt2, stats2 = _slots(["a", "c", "d"], assign, nxt)
    assert assign2["a"]["port"] == 1000 and assign2["c"]["port"] == 1002
    assert assign2["d"]["port"] == 1001
    assert stats2["released"] == 1 and stats2["new"] == 1
    # 关键: 端口可回收, 但序号单调 —— d 的名字与曾经的 b 不同名, 因此老绑定
    # 变悬空走既有退役路径 (epoch+审计), 不会被"同名换上游"静默迁移。
    assert assign2["d"]["seq"] == 3 and assign2["d"]["seq"] != assign["b"]["seq"]


def test_assign_slots_next_seq_outruns_every_known_seq():
    prev = {"a": {"port": 1000, "seq": 7}, "gone": {"port": 1001, "seq": 41}}
    assign, nxt, _ = _slots(["a", "new"], prev, nxt=0)
    assert assign["new"]["seq"] == 42 and nxt == 43


def test_assign_slots_ignores_out_of_range_and_colliding_ledger_entries():
    """台账越界/自撞不得把刷新带进非法端口段, 视为无记录重新分配。"""
    prev = {"a": {"port": 999999, "seq": 1}, "b": {"port": 1000, "seq": 2},
            "c": {"port": 1000, "seq": 3}}
    assign, _, _ = _slots(["a", "b", "c"], prev)
    ports = {k: v["port"] for k, v in assign.items()}
    assert len(set(ports.values())) == 3
    assert all(1000 <= p <= 1005 for p in ports.values())
    assert ports["b"] == 1000          # 先入优先保留
    assert ports["a"] != 999999


def test_assign_slots_reports_dropped_when_no_free_port():
    assign, _, stats = _slots(["a", "b", "c", "d"], nxt=4)   # 只有 6 口, 4 个上游够用
    assert stats["dropped"] == 0
    full, _, stats_full = spr.assign_slots(
        ["x%d" % i for i in range(4)], {}, 0, base_port=1000, max_port=1002)
    assert stats_full["dropped"] == 1 and len(full) == 3


def test_seed_slots_from_nodes_preserves_current_names():
    """bootstrap 继承现有 nodes.yaml 映射 —— 首次启用粘性槽位不得全池改名
    (改名会把 158 个存量绑定一次性打散)。"""
    nodes = [
        {"name": "clash-25951-sub-004", "host": "127.0.0.1", "port": 25951,
         "vendor_name": "s1-香港01"},
        {"name": "clash-25960-sub-013", "host": "127.0.0.1", "port": 25960,
         "vendor_name": "s35-日本-01"},
        {"name": "aws-tokyo-native-v4", "host": "10.144.144.3", "port": 10801},
        {"name": "clash-25950-sub-003", "host": "127.0.0.1", "port": 25950},  # 无 vendor_name
    ]
    seeded = spr.seed_slots_from_nodes(nodes)
    assert seeded == {
        "s1-香港01": {"port": 25951, "seq": 4},
        "s35-日本-01": {"port": 25960, "seq": 13},
    }
    # 同样上游集合重新分配 => 名字与端口逐字不变
    assign, _, _ = spr.assign_slots(list(seeded), seeded, 14)
    assert {(k, v["port"], v["seq"]) for k, v in assign.items()} == {
        ("s1-香港01", 25951, 4), ("s35-日本-01", 25960, 13)}


def test_slot_state_roundtrip_is_0600_and_secret_free(tmp_path):
    path = tmp_path / "sub_slots.json"
    spilled = {"version": 1, "next_seq": 5, "slots": {"s35-日本-01": {"port": 25960, "seq": 13}}}
    spr.save_slot_state(spilled, path=path)
    assert oct(path.stat().st_mode & 0o777) == "0o600"
    loaded = spr.load_slot_state(path=path)
    assert loaded["slots"] == spilled["slots"] and loaded["next_seq"] == 5
    text = path.read_text()
    for junk in ("http://", "https://", "token=", "uuid", "password"):
        assert junk not in text


def test_load_slot_state_tolerates_corruption(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text("{not json")
    assert spr.load_slot_state(path=path) == {"version": 1, "next_seq": 0, "slots": {}}
    path.write_text('{"version": 1, "next_seq": 2, "slots": {"a": {"port": "x", "seq": 1}}}')
    state = spr.load_slot_state(path=path)
    assert state["slots"] == {} and state["next_seq"] == 2


def test_slot_ledger_saved_only_after_verified_deploy():
    """台账先落盘会让失败回滚轮把端口/序号写歪 —— 必须排在 listeners 验证之后。"""
    src = (Path(__file__).resolve().parent.parent / "scripts" / "sub_pool_refresh.py").read_text(encoding="utf-8")
    assert src.index("wait_for_listeners(_ports") < src.index("save_slot_state({\"version\": 1")


def test_sub_slot_capacity_expanded_to_3053_and_leaves_buffer():
    assert spr.BASE_PORT == 25947
    assert spr.MAX_PORT == 28999
    assert spr.MAX_PORT - spr.BASE_PORT + 1 == 3053


@pytest.mark.parametrize("name,expected", [
    ("s1-HK_11【商宽】", "residential"),
    ("s52-台湾-03【家宽】", "residential"),
    ("s1-US_01【机房】", "datacenter"),
    ("s52-🇮🇹 025", ""),
    ("", ""),
])
def test_classify_node_kind(name, expected):
    assert spr.classify_node_kind(name) == expected


@pytest.mark.parametrize("name,server,expected", [
    ("s16-US-静态01🇺🇸「紐約」 158.46.209.79", "brd.superproxy.io", "residential"),
    ("s16-US-静态02", "z123.brd.superproxy.io", "residential"),
    ("s16-动态-静态101🌐「Oxylabs动态出口」 disp.oxylabs.io", "disp.oxylabs.io", "residential"),
    ("s16-动态-静态102🌐「Oxylabs动态出口」 isp.oxylabs.io", "ISP.OXYLABS.IO", "residential"),
    ("s16-US-机房01【机房】", "brd.superproxy.io", "datacenter"),
    ("s16-🆓无敌前置-前置-17", "144.225.47.8", ""),
    ("s16-🆓公益-FR_speednode_0021", "node.fr.oshuawei.com", ""),
    ("s16-plain", "", ""),
])
def test_classify_node_kind_with_server_gateway(name, server, expected):
    assert spr.classify_node_kind(name, server) == expected


def test_sub_pool_refresh_uses_per_slot_fault_domain():
    src = (Path(__file__).resolve().parent.parent / "scripts" / "sub_pool_refresh.py").read_text(encoding="utf-8")
    assert '"fault_domain": f"sub-{src_tag}"' in src
    assert '"fault_domain": "huawei-sub-bridge"' not in src
