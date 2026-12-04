"""
core/prober.py - Asynchronous dual-stack health prober with Circuit Breaker Integration
"""

import asyncio
import collections
import datetime
import ssl
import time
import httpx
import threading
from typing import List, Optional, Any
from core.models import ProxyNode, ProbeResult, EgressType, HealthStatus
from core.storage import Storage
from core.circuit import CircuitBreaker
from core.target_health import validate_probe_target

DEFAULT_TIMEOUT = 12.0
PROBE_URL_V4 = "https://api.ipify.org"
PROBE_URL_CF_TRACE = "https://cloudflare.com/cdn-cgi/trace"

# 被驱逐 client 的 aclose task 引用集 (create_task 裸返回会被 GC 中途回收)。
# 模块级: 测试可直接 gather 排空; done callback 自动清位。
_EVICT_CLOSE_TASKS: "set[asyncio.Task]" = set()

# 共享 SSL context (2026-12-04 OOM 根修): httpx 每 AsyncClient 默认
# create_default_context() 一个私有 context, 实测 RSS ~1272KB/个 (OpenSSL 加载
# CA bundle 的 C 内存, tracemalloc 不可见)。池上限 512 × 1.27MB ≈ 636MB, api 与
# gateway 双进程各吃一份 —— 23:20 起每 4-5 分钟 OOM 击杀一轮的内存主力。
# verify=<SSLContext 实例> 时 httpx 直接复用不重建 (create_ssl_context else 分支),
# 实测共享后 ~5KB/client (512 池 ≈ 3MB)。context 本身线程安全 (OpenSSL SSL_CTX
# 引用计数), 我们不定制 verify/cert, 全进程唯一。
_SHARED_SSL_CONTEXT: Optional[ssl.SSLContext] = None
_SSL_CTX_GUARD = threading.Lock()


def _shared_ssl_context() -> ssl.SSLContext:
    global _SHARED_SSL_CONTEXT
    if _SHARED_SSL_CONTEXT is None:
        with _SSL_CTX_GUARD:
            if _SHARED_SSL_CONTEXT is None:
                _SHARED_SSL_CONTEXT = ssl.create_default_context()
    return _SHARED_SSL_CONTEXT


async def _aclose_quietly(client: httpx.AsyncClient) -> None:
    try:
        await client.aclose()
    except Exception:
        pass


def parse_cf_trace(text: str) -> dict:
    data = {}
    for line in text.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            data[k.strip()] = v.strip()
    return data


def select_probe_target(node: ProxyNode) -> tuple[str, bool]:
    """Probe target ladder for a node. Returns (target_url, is_cf_trace).

    节点级 `probe_url` 覆盖优先 (2026-11-18 mesh 宿主机收编): CN 家宽/CN 机房
    native 出口下 GFW 会拦 Cloudflare 段 (api.ipify.org / cdn-cgi/trace 的
    TLS)，节点需自带可直达目标 (如 https://ipinfo.io/ip 纯 IP 文本)。
    格式按 URL 特征识别而非 egress_type —— CF trace 走 k=v 解析并附带 loc=
    geo 信号，其余按纯文本 IP 处理。空 probe_url 回落默认阶梯。
    """
    if node.probe_url:
        return node.probe_url, "cdn-cgi/trace" in node.probe_url
    if node.egress_type == EgressType.NATIVE_IPV4.value:
        return PROBE_URL_V4, False
    return PROBE_URL_CF_TRACE, True


def enforce_exit_contract(node: ProxyNode, exit_ip: str):
    """出口契约校验 (与探活目标格式正交): warp_ipv6 节点必须探得 IPv6。

    review 根修: 原 v6 校验只在 CF-trace 分支内, 节点级 probe_url 指向
    纯文本目标时会静默绕过, v4 出口的 warp 节点被误判 healthy。"""
    if node.egress_type == EgressType.WARP_IPV6.value and ":" not in (exit_ip or ""):
        raise ValueError(f"Expected IPv6 egress for warp node, got: {exit_ip}")


class Prober:
    # 每 (host, port) 复用一个 httpx.AsyncClient (2026-12-03 性能根修):
    # 原状 sweep 每次探测 async with 新建 client -> ~3400 次/轮完整 SOCKS
    # TCP+TLS 握手, TIME_WAIT 堆积 + fd/CPU churn, 是 sweep 14 分钟的主因之一。
    # 同节点探测间隔 5min >> keepalive expiry, 复用省的是 client 对象与池构建,
    # 旧连接已被动关闭时 client 内部零成本重连; 键用 proxy_url(=endpoint)，
    # 同宿主多端口天然分开。上限 LRU 防节点集漂移后条目无限累积。
    _CLIENT_POOL_MAX = 512

    def __init__(self, storage: Storage, router: Optional[Any] = None, timeout: float = DEFAULT_TIMEOUT):
        self.storage = storage
        self.router = router
        self.timeout = timeout
        self._node_locks: dict[str, asyncio.Lock] = {}
        self._node_locks_guard = threading.Lock()
        self._clients: "collections.OrderedDict[tuple, httpx.AsyncClient]" = collections.OrderedDict()
        self._clients_guard = threading.Lock()

    def _get_client(self, proxy_url: str, **kwargs) -> httpx.AsyncClient:
        """按 (proxy_url, kwargs) 取缓存的 AsyncClient; miss 时新建并 LRU 驱逐。

        httpx.AsyncClient 官方支持跨 task 共享 (内部连接池自带锁);
        close 由 close_clients()/LRU 驱逐负责, 不再 async with 每次关闭。"""
        key = (proxy_url, tuple(sorted(kwargs.items())))
        guard = getattr(self, "_clients_guard", None)
        if guard is None:  # Keep lightweight __new__-constructed test probers valid.
            guard = threading.Lock()
            self._clients_guard = guard
            self._clients = collections.OrderedDict()
        with guard:
            client = self._clients.get(key)
            if client is not None and not client.is_closed:
                self._clients.move_to_end(key)
                return client
            if client is not None:
                self._clients.pop(key, None)  # 已关闭 -> 重建
            # 显式 verify 由调用方负责 (走独立池键槽位); 未指定才上共享单例。
            # 🔵 不可 **kwargs 里再带 verify -> TypeError duplicate kwarg。
            kwargs.setdefault("verify", _shared_ssl_context())
            client = httpx.AsyncClient(proxy=proxy_url, **kwargs)
            self._clients[key] = client
            while len(self._clients) > self._CLIENT_POOL_MAX:
                _, stale = self._clients.popitem(last=False)
                self._evict_client(stale)
            return client

    def _evict_client(self, stale: httpx.AsyncClient) -> None:
        """真正关闭被驱逐的 client。

        httpx 0.28 的 AsyncClient 没有 sync close() (只有 aclose())——旧实现
        stale.close() 恒 AttributeError 被 except 吞掉, 驱逐等于裸丢弃: 每个
        驱逐 client 携带未关 transport/SSL 上下文等 GC 收尸 (生产 1711 唯一
        proxy_url > 池上限 512, 每 sweep ~1200 次驱逐 → RSS 抬升主力)。
        事件环内 create_task 异步 aclose; 无环上下文 (同步测试) 放弃关闭,
        由进程退出 / close_clients 兜底。"""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = loop.create_task(_aclose_quietly(stale))
        _EVICT_CLOSE_TASKS.add(task)
        task.add_done_callback(_EVICT_CLOSE_TASKS.discard)

    async def close_clients(self):
        """关停全部缓存 client (server shutdown / 测试 teardown 调用)。"""
        guard = getattr(self, "_clients_guard", None)
        if guard is None:
            return
        with guard:
            clients = list(self._clients.values())
            self._clients.clear()
        for c in clients:
            try:
                await c.aclose()
            except Exception:
                pass

    def _node_lock(self, node_name: str) -> asyncio.Lock:
        # asyncio.Lock is loop-bound; probe_all and direct API calls share this
        # prober within one server loop. Guard dict creation for worker threads.
        guard = getattr(self, "_node_locks_guard", None)
        if guard is None:  # Keep lightweight __new__-constructed test probers valid.
            guard = threading.Lock()
            self._node_locks_guard = guard
            self._node_locks = {}
        with guard:
            return self._node_locks.setdefault(node_name, asyncio.Lock())

    def forget_node_lock(self, node_name: str) -> None:
        """节点被驱逐时清理其 probe 锁条目 (2026-11-28 review P2: 否则按节点名
        无限累积 —— 被逐节点残留条目是缓慢泄漏)。"""
        guard = getattr(self, "_node_locks_guard", None)
        if guard is None:
            return
        with guard:
            self._node_locks.pop(node_name, None)

    async def probe_node(self, node: ProxyNode, retries: int = 1, force: bool = False) -> ProbeResult:
        async with self._node_lock(node.name):
            return await self._probe_node_locked(node, retries=retries, force=force)

    async def _probe_node_locked(self, node: ProxyNode, retries: int = 1, force: bool = False) -> ProbeResult:
        # Disabled nodes require an explicit enable operation; force only bypasses
        # circuit cooldown and permits a frozen-node recovery probe.
        if node.status == HealthStatus.DISABLED.value:

            return ProbeResult(
                node_name=node.name,
                success=False,
                latency_ms=0.0,
                error="admin_disabled_probe_skipped"
            )
        # Check circuit breaker cooldown if node is DEAD
        is_canary = (not force) and node.status == HealthStatus.HALF_OPEN.value
        if not force and node.status == HealthStatus.DEAD.value:
            if not CircuitBreaker.is_cooldown_expired(node):
                # Cooldown still active, skip probing to respect isolation
                return ProbeResult(
                    node_name=node.name,
                    success=False,
                    latency_ms=0.0,
                    error="circuit_open_in_cooldown"
                )
            else:
                # Cooldown expired, mark as HALF_OPEN for trial canary probe.
                # A canary is a single-trial probe by definition (the circuit
                # reopens on failure); burning a full retry (~timeout+0.5s
                # more per canary per sweep) adds no information.
                is_canary = True
                node.status = HealthStatus.HALF_OPEN.value
                # sqlite 写移出事件环 (四轮 review P1): 与 :167/:188 的
                # update_probe_result 同类 —— sweep 并发下每次同步写库都是一次
                # 全事件环停顿。combine_status 顺带解决 P2: update_node_status
                # 的无条件 UPDATE 会在快照过期窗口覆盖管理员 disable。
                await asyncio.to_thread(
                    self.storage.combine_status_and_record_event,
                    node.name, HealthStatus.HALF_OPEN.value,
                    from_state=HealthStatus.DEAD.value,
                    reason="cooldown_expired_canary_probe",
                )
        elif not force and node.status == HealthStatus.DEGRADED.value \
                and node.next_probe_allowed_at:
            # mass-guard 拦截产物 (2026-11-17): DEGRADED + 未到期退避锚点 =
            # "本轮别再探" (guard 说这次别踢 DEAD, 但退避照走)。观察期 DEGRADED
            # 的 next_probe_allowed_at 为空, 不受影响, rise=2 语义不变。
            try:
                if datetime.datetime.now() < datetime.datetime.fromisoformat(node.next_probe_allowed_at):
                    return ProbeResult(
                        node_name=node.name,
                        success=False,
                        latency_ms=0.0,
                        error="degraded_backoff_in_cooldown"
                    )
            except ValueError:
                pass  # 锚点解析失败按无锚点处理, 照常探测

        proxy_url = f"socks5h://{node.host}:{node.port}"

        # Choose primary probe URL (node-level override -> egress-type ladder)
        target_url, is_cf_trace = select_probe_target(node)

        for attempt in range(retries + 1):
            start_t = time.perf_counter()
            try:
                async def _req():
                    # follow_redirects 显式对齐 probe_target_service (默认 True):
                    # kwargs 参与池键, 不写显式值会让同节点占两个池槽 (2026-12-03
                    # review P3 根修)。
                    client = self._get_client(proxy_url, timeout=self.timeout, follow_redirects=True)
                    return await client.get(target_url)

                resp = await asyncio.wait_for(_req(), timeout=self.timeout + 1.0)
                latency = round((time.perf_counter() - start_t) * 1000, 1)

                if resp.status_code == 200:
                    text = resp.text.strip()
                    if is_cf_trace:
                        parsed = parse_cf_trace(text)
                        exit_ip = parsed.get("ip", "")
                        if not exit_ip:
                            raise ValueError(f"Expected valid IP in trace, got: {exit_ip}")
                    else:
                        exit_ip = text
                    # warp 出口契约与探活目标格式正交 (review 根修)
                    enforce_exit_contract(node, exit_ip)

                    res = ProbeResult(
                        node_name=node.name,
                        success=True,
                        exit_ip=exit_ip,
                        latency_ms=latency,
                        # CF trace 自带 loc= 出口国家码 (区域漂移纠偏的免费 geo 信号)
                        country_code=(parsed.get("loc") or None) if is_cf_trace else None
                    )
                    # sqlite 写移出事件环 (二轮 review #2): sweep 并发下每次同步
                    # 写库都是一次全事件环停顿。
                    _, event = await asyncio.to_thread(self.storage.update_probe_result, res, force)
                    return res
                else:
                    raise RuntimeError(f"HTTP status {resp.status_code}")

            except Exception as e:
                latency = round((time.perf_counter() - start_t) * 1000, 1)
                err_msg = str(e).strip()
                if not err_msg or isinstance(e, asyncio.TimeoutError):
                    err_msg = f"Timeout (>{self.timeout}s)"

                if attempt < retries and not is_canary:
                    await asyncio.sleep(0.5)
                    continue

                res = ProbeResult(
                    node_name=node.name,
                    success=False,
                    latency_ms=latency,
                    error=err_msg[:120]
                )
                _, event = await asyncio.to_thread(self.storage.update_probe_result, res, force)

                # Automatic Self-Healing: If circuit tripped OPEN (DEAD), rehome attached leases
                if event and event.to_state == HealthStatus.DEAD.value and self.router:
                    try:
                        # rehome 含 BINDING_WRITE_LOCK 多表事务, 同样移出事件环
                        rehome_res = await asyncio.to_thread(
                            self.router.rehome_leases_for_node, node.name
                        )
                        if rehome_res.get("rehomed_count", 0) > 0:
                            print(f"[Self-Healing] Node {node.name} tripped OPEN. Rehomed {rehome_res['rehomed_count']} leases.")
                    except Exception as rehome_err:
                        print(f"[-] Error rehoming leases for {node.name}: {rehome_err}")

                return res

    async def probe_all(self, concurrency: int = 25, force: bool = False,
                        nodes: Optional[List[ProxyNode]] = None) -> List[ProbeResult]:
        if nodes is None:
            # 全表读 (3600 行) 移出事件环 (2026-11-15 review #5: sqlite 连接的
            # lock 等待可达 10s, 不能阻塞调用方事件环)
            nodes = await asyncio.to_thread(self.storage.list_nodes)
            if not force:
                # admin-disabled 节点不进探活 (force 除外): 管理员意图优先,
                # 探活不碰 DISABLED, 不涨 fail_count, 不产生 circuit_event。
                nodes = [n for n in nodes if n.status != HealthStatus.DISABLED.value]
                # janitor 冻结层 (2026-11-15): 连续 DEAD >= 24h 已打 frozen tag,
                # 探活降频 —— 全量轮不再碰它们, 只由 janitor 周期性复核; 节点若
                # 真的恢复, 需人工 POST /v1/probe?force 或 revive, 防止 dead_since
                # 锚点被偶然探活抖动清掉、驱逐倒计时被打断。
                nodes = [n for n in nodes if "frozen" not in n.tags]
        sem = asyncio.Semaphore(concurrency)

        async def _worker(node: ProxyNode) -> ProbeResult:
            async with sem:
                try:
                    return await self.probe_node(node, retries=1, force=force)
                except Exception as exc:
                    return ProbeResult(
                        node_name=node.name,
                        success=False,
                        error=f"worker_exception: {exc}"[:120]
                    )

        tasks = [_worker(node) for node in nodes]
        results = await asyncio.gather(*tasks)
        return results

    async def probe_target_service(self, node: ProxyNode, target_url: str) -> ProbeResult:
        """
        Target-specific business probe (e.g. testing Cloudflare Turnstile, X signup, or OpenAI Auth).
        Differentiates between general network reachability and domain-level anti-bot blockages.
        """
        try:
            validate_probe_target(target_url)
        except ValueError as exc:
            return ProbeResult(node_name=node.name, success=False, error=str(exc))
        proxy_url = f"socks5h://{node.host}:{node.port}"
        start_t = time.perf_counter()
        try:
            client = self._get_client(proxy_url, timeout=self.timeout, follow_redirects=False)
            resp = await client.get(
                target_url,
                headers={
                    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
                }
            )
            latency = round((time.perf_counter() - start_t) * 1000, 1)

            if resp.is_redirect or resp.is_permanent_redirect:
                return ProbeResult(
                    node_name=node.name,
                    success=False,
                    latency_ms=latency,
                    error="Target returned redirect (redirects are not followed)",
                )

            # Check for Cloudflare / Anti-bot blockages
            if resp.status_code in (403, 503) and ("challenge-running" in resp.text or "Just a moment" in resp.text or "cf-mitigated" in resp.headers):
                return ProbeResult(
                    node_name=node.name,
                    success=False,
                    latency_ms=latency,
                    error=f"Blocked by Cloudflare/WAF (HTTP {resp.status_code})"
                )
            if resp.status_code >= 400 and resp.status_code not in (404, 401):
                return ProbeResult(
                    node_name=node.name,
                    success=False,
                    latency_ms=latency,
                    error=f"Target returned HTTP {resp.status_code}"
                )
            return ProbeResult(
                node_name=node.name,
                success=True,
                exit_ip=node.exit_ip,
                latency_ms=latency
            )
        except Exception as e:
            latency = round((time.perf_counter() - start_t) * 1000, 1)
            return ProbeResult(
                node_name=node.name,
                success=False,
                latency_ms=latency,
                error=str(e)[:120]
            )

