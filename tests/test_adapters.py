"""
tests/test_adapters.py - Unit tests for TetherPoolClient SDK retry/contract
"""

import io
import os
import urllib.error

import pytest
from adapters.tetherpool_client import TetherPoolClient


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
