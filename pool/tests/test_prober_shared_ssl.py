import asyncio
import ssl
from types import SimpleNamespace
from unittest.mock import MagicMock

import core.prober as prober_mod
from core.prober import Prober, _shared_ssl_context


def test_prober_reuses_shared_ssl_context(monkeypatch):
    captured = []

    def fake_async_client(**kwargs):
        captured.append(kwargs)
        c = MagicMock()
        c.is_closed = False
        async def _aclose():
            pass
        c.aclose = _aclose
        return c

    monkeypatch.setattr(prober_mod.httpx, "AsyncClient", fake_async_client)
    prober = Prober(storage=SimpleNamespace())

    prober._get_client("socks5h://127.0.0.1:11001", timeout=12.0, follow_redirects=True)
    prober._get_client("socks5h://127.0.0.1:11002", timeout=12.0, follow_redirects=True)

    assert len(captured) == 2
    shared = _shared_ssl_context()
    assert isinstance(shared, ssl.SSLContext)
    assert captured[0]["verify"] is shared
    assert captured[1]["verify"] is shared

    asyncio.run(prober.close_clients())


def test_prober_respects_explicit_verify_override(monkeypatch):
    captured = []

    def fake_async_client(**kwargs):
        captured.append(kwargs)
        c = MagicMock()
        c.is_closed = False
        async def _aclose():
            pass
        c.aclose = _aclose
        return c

    monkeypatch.setattr(prober_mod.httpx, "AsyncClient", fake_async_client)
    prober = Prober(storage=SimpleNamespace())

    prober._get_client("socks5h://127.0.0.1:11003", timeout=12.0, verify=False)
    assert captured[0]["verify"] is False

    asyncio.run(prober.close_clients())
