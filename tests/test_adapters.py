"""
tests/test_adapters.py - Unit tests for Gemini and Playwright adapters
"""

import io
import os
import tempfile
import urllib.error

import pytest
import yaml
from core.models import ProxyNode, EgressType, HealthStatus
from core.storage import Storage
from core.router import Router
from adapters.gemini_adapter import GeminiAdapter
from adapters.playwright_pool import PlaywrightProxyManager
from adapters.tetherpool_client import TetherPoolClient


@pytest.fixture
def temp_adapter_env():
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        db_path = f.name
    storage = Storage(db_path=db_path)
    router = Router(storage)

    # Insert sample nodes
    storage.upsert_node(ProxyNode(
        name="adapter-tokyo-01",
        host="10.144.144.3",
        port=10881,
        region="tokyo",
        egress_type=EgressType.WARP_IPV6.value,
        status=HealthStatus.HEALTHY.value
    ))
    storage.upsert_node(ProxyNode(
        name="adapter-sg-01",
        host="10.144.144.13",
        port=10881,
        region="singapore",
        egress_type=EgressType.WARP_IPV6.value,
        status=HealthStatus.HEALTHY.value
    ))

    yield storage, router

    from tests.conftest import cleanup_sqlite_artifacts
    cleanup_sqlite_artifacts(db_path)


def test_gemini_adapter(temp_adapter_env):
    storage, router = temp_adapter_env
    adapter = GeminiAdapter(storage=storage, router=router)

    res = adapter.acquire_proxy_for_account("gemini_user_1", preferred_region="tokyo")
    assert res["account_id"] == "gemini_user_1"
    assert res["region"] == "tokyo"
    assert "socks5h://" in res["proxy_url"]

    gw = adapter.get_unified_gateway_config("gemini_user_1", preferred_region="tokyo")
    assert gw["gateway_url"] == "http://127.0.0.1:9101"
    # Routing tags must be proxy credentials (headers are absent on HTTPS CONNECT)
    assert gw["proxy"]["username"] == "gemini_user_1__type_warp_ipv6__region_tokyo"
    assert gw["proxy"]["password"] == ""  # 2026-11-15: SDK 无默认密码 (公开仓库)


def test_playwright_adapter(temp_adapter_env):
    storage, router = temp_adapter_env
    manager = PlaywrightProxyManager(storage=storage, router=router)

    pw_proxy = manager.get_playwright_proxy("crawler_01", region="singapore")
    assert "socks5://" in pw_proxy["server"]
    assert "10.144.144.13" in pw_proxy["server"]

    gw_cfg = manager.get_unified_gateway_proxy("crawler_02", region="tokyo")
    assert gw_cfg["proxy"]["server"] == "http://127.0.0.1:9101"
    assert gw_cfg["proxy"]["username"] == "crawler_02__region_tokyo"
    assert gw_cfg["proxy"]["password"] == ""  # 2026-11-15: SDK 无默认密码 (公开仓库)


# ---------------------------------------------------------------- 2026-12-06
# TetherPool SDK 重试加固 (adapters/tetherpool_client.py _http_request):
# 仅幂等请求 (GET / acquire 类 POST) 对 HTTP 5xx 与网络错误做 3 次指数退避
# (0.5s/1s/2s); report 类 POST (防重复上报) 与 4xx (确定性失败) 绝不重试;
# 默认 timeout 15s -> 8s, 构造参数可覆盖。urlopen 契约不变:
# 按位置收到 (request, timeout=client.timeout) —— test_auth_token_contract.py 依赖。


def _http_error(code, body=b"upstream boom"):
    return urllib.error.HTTPError("http://127.0.0.1:9100/x", code, "err", None, io.BytesIO(body))


class _JsonResp:
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self):
        return b'{"ok": 1}'


def test_sdk_retries_idempotent_get_on_5xx(monkeypatch):
    from adapters import tetherpool_client as tp

    calls, sleeps = [], []

    def fake_urlopen(req, timeout):
        calls.append(timeout)
        if len(calls) < 3:
            raise _http_error(503)
        return _JsonResp()

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    monkeypatch.setattr(tp.time, "sleep", sleeps.append)
    client = TetherPoolClient(api_token="t")
    assert client.get_status() == {"ok": 1}
    assert len(calls) == 3
    assert sleeps == [0.5, 1.0]
    # 契约兼容: urlopen 收到 timeout == client.timeout (默认 8s)
    assert calls[0] == client.timeout == 8.0


def test_sdk_retries_acquire_post_on_5xx(monkeypatch):
    from adapters import tetherpool_client as tp

    calls, sleeps = [], []

    def fake_urlopen(req, timeout):
        calls.append(req.full_url)
        if len(calls) < 3:
            raise _http_error(502)
        return _JsonResp()

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    monkeypatch.setattr(tp.time, "sleep", sleeps.append)
    client = TetherPoolClient(api_token="t")
    assert client.get_proxy_for_account("acct-1", service="svc") == {"ok": 1}
    assert len(calls) == 3 and "/v1/allocation/acquire?" in calls[0]
    assert sleeps == [0.5, 1.0]


def test_sdk_report_post_never_retries(monkeypatch):
    from adapters import tetherpool_client as tp

    calls = []

    def fake_urlopen(req, timeout):
        calls.append(req.full_url)
        raise _http_error(500)

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    monkeypatch.setattr(tp.time, "sleep", calls.append)  # 若误重试会暴露在 sleeps 里
    client = TetherPoolClient(api_token="t")
    with pytest.raises(RuntimeError, match=r"\[500\]"):
        client.report_battery_error("acct-1", error_type="rate_limited_429", service="svc")
    assert len(calls) == 1


def test_sdk_get_4xx_never_retries(monkeypatch):
    from adapters import tetherpool_client as tp

    calls = []

    def fake_urlopen(req, timeout):
        calls.append(req.full_url)
        raise _http_error(404, body=b'{"detail": "nope"}')

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    monkeypatch.setattr(tp.time, "sleep", lambda *_: None)
    client = TetherPoolClient(api_token="t")
    with pytest.raises(RuntimeError, match=r"\[404\]"):
        client.get_status()
    assert len(calls) == 1


def test_sdk_retries_get_on_network_error(monkeypatch):
    from adapters import tetherpool_client as tp

    calls, sleeps = [], []

    def fake_urlopen(req, timeout):
        calls.append(1)
        if len(calls) == 1:
            raise urllib.error.URLError("connection refused")
        return _JsonResp()

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    monkeypatch.setattr(tp.time, "sleep", sleeps.append)
    client = TetherPoolClient(api_token="t")
    assert client.get_status() == {"ok": 1}
    assert len(calls) == 2
    assert sleeps == [0.5]


def test_sdk_default_timeout_8s_and_overridable():
    assert TetherPoolClient().timeout == 8.0
    assert TetherPoolClient(timeout=3.5).timeout == 3.5
