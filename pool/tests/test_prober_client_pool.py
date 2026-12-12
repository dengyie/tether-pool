"""
tests/test_prober_client_pool.py - AsyncClient 池驱逐关闭回归 (2026-12-03)

生产取证 (tebi): httpx 0.28.1 的 AsyncClient 只有 aclose(), 没有 sync close()。
旧驱逐路径 stale.close() 恒 AttributeError 被 except: pass 吞掉 —— 驱逐等于
裸丢弃, 每个 client 携带未关 transport/SSL 上下文等 GC 收尸。1711 个唯一
proxy_url > 池上限 512, 每轮 sweep ~1200 次驱逐 → RSS 抬升主力。
"""

import asyncio

import pytest

from core.prober import Prober, _EVICT_CLOSE_TASKS


@pytest.fixture
def prober():
    # _get_client/_evict_client 对 __new__ 构造的轻量 prober 友好 (无需 storage)
    return Prober.__new__(Prober)


@pytest.mark.asyncio
async def test_evicted_client_is_actually_closed(prober):
    """驱逐出池的 client 必须被真正 aclose, 而非裸丢弃等 GC。"""
    prober._CLIENT_POOL_MAX = 2
    urls = [f"socks5h://10.0.0.{i}:1080" for i in range(4)]

    first = prober._get_client(urls[0], timeout=5)
    prober._get_client(urls[1], timeout=5)
    prober._get_client(urls[2], timeout=5)  # 驱逐 urls[0]
    prober._get_client(urls[3], timeout=5)  # 驱逐 urls[1]

    # 让驱逐 close task 真正跑完
    if _EVICT_CLOSE_TASKS:
        await asyncio.gather(*list(_EVICT_CLOSE_TASKS))

    assert len(prober._clients) == 2
    assert first.is_closed, (
        "被驱逐的 AsyncClient 未关闭 —— stale.close() 对 httpx AsyncClient "
        "不存在 (只有 aclose()), AttributeError 被吞导致裸丢弃"
    )


@pytest.mark.asyncio
async def test_pool_reuse_same_proxy(prober):
    """同 proxy_url 命中缓存返回同一实例 (池存在的意义)。"""
    url = "socks5h://10.0.1.1:1080"
    c1 = prober._get_client(url, timeout=5)
    c2 = prober._get_client(url, timeout=5)
    assert c1 is c2

    if _EVICT_CLOSE_TASKS:
        await asyncio.gather(*list(_EVICT_CLOSE_TASKS))
    await prober.close_clients()


@pytest.mark.asyncio
async def test_closed_client_is_rebuilt(prober):
    """is_closed 的缓存条目命中时重建, 不返回死 client。"""
    url = "socks5h://10.0.2.1:1080"
    c1 = prober._get_client(url, timeout=5)
    await c1.aclose()
    c2 = prober._get_client(url, timeout=5)
    assert c2 is not c1
    assert not c2.is_closed

    if _EVICT_CLOSE_TASKS:
        await asyncio.gather(*list(_EVICT_CLOSE_TASKS))
    await prober.close_clients()
