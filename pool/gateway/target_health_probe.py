"""
gateway/target_health_probe.py - 目标类健康探活循环编排 (自 gateway/server.py 纯搬移拆出)

只搬 gateway 侧的循环编排与轮次状态机:
  * 调度 (scope/interval/concurrency/timeout 仍读 gateway 实例配置)
  * 慢性坏退避 + 每轮 gather + TTL 自适应 + 判决落盘去重
  * 心跳/告警护栏与告警去重状态 (_target_last_beat/_target_last_sig/_target_sig_ts)
  * 首轮不落盘标记 (_target_first_probe) 与坏集快照 (_target_last_bad)

数据结构 TargetHealthTracker 与热路径坏集缓存仍在 core/target_health.py,
gateway 持有 tracker (self.target_health) 不变; steer 计量 (target_steers)、
steer 配置与 `_steer_node_universe` 留在 gateway (热路径 `_open_upstream` 直读)。
本模块不 import gateway.server —— gateway 实例由构造函数注入, 避免循环 import。
"""

import asyncio
import collections
import logging
import os
import time
from typing import Dict

from core.models import HealthStatus, ProxyNode
from core.prober import Prober, _is_mesh_node
from core.target_health import TARGET_CLASS_CANARIES

logger = logging.getLogger("tetherpool.gateway")

SYSTEMATIC_TIMEOUT_FAIL_RATIO = 0.15


def _is_timeout_signature(sig: str) -> bool:
    return "timeout" in (sig or "").lower()



class TargetHealthProbeLoop:
    """目标类健康探活循环 (行为与原 ForwardProxyGateway._target_probe_loop 逐字一致)。"""

    def __init__(self, gateway):
        self._gw = gateway
        # 轮次状态机 (原 ForwardProxyGateway.__init__ 里的属性, 随循环整体搬移):
        # 2026-12-05 ③: 启动后首轮判决一律不落盘 —— 实测每次重启首轮都是
        # 竞争期 ~280 条 Timeout (连接池/CPU 争用, 非真实节点故障), 若落盘
        # 下次重启就继承假坏集。稳态轮 (第 2 轮起) 才写。
        self._target_first_probe = True
        self._target_last_bad: Dict[str, int] = {}
        # 心跳/静默失效护栏 (2026-12-05 review): target 探活历来只在坏集变化时
        # 打日志 —— is_permanent_redirect 事故期间全程零输出, 子系统死了数月
        # 无人知。改为每小时至少一条轮次摘要 + 失败占比异常立即 ERROR。
        self._target_last_beat = 0.0
        # 告警去重 (2026-12-05 实测反馈): 池里 `Timeout (>8s)` 长期占失败 90%,
        # 每轮都打同一条 systematic WARN 会变成 240 行/天 的噪声, 反而淹掉
        # "签名变了"这个真信号。同一签名只在首次或距上次告警 1h 时再报。
        self._target_last_sig = ""
        self._target_sig_ts = 0.0

    async def run(self) -> None:
        """目标类健康探活循环 (兜底): 每轮对每个目标类的 canary URL 探测全池健康节点。

        判坏需连续 bad_streak 次失败 (tracker 内建), 一次成功立即清除。只在坏计数
        变化时打日志 —— 稳态零输出, 故障时一条摘要, 恢复时一条摘要。
        """
        gw = self._gw
        prober = Prober(gw.storage, timeout=gw.target_probe_timeout)
        sem = asyncio.Semaphore(gw.target_probe_concurrency)
        mesh_sem = asyncio.Semaphore(int(os.environ.get("IP_POOL_MESH_PROBE_CONCURRENCY", "6")))
        while True:
            await asyncio.sleep(gw.target_probe_interval)
            round_start = time.monotonic()
            try:
                # 2026-11-19 review P1: 全表读移出事件环 (与 prober 争锁可达秒级)
                nodes = await asyncio.to_thread(gw.storage.list_nodes)
                # 内存卫生 (2026-12-06 顺手收口, 零行为变化): 顺带回收已移除节点的
                # midstream 窗口残条目 (等价性论证见
                # ForwardProxyGateway._prune_midstream_eof)。
                gw._prune_midstream_eof({n.name for n in nodes})
                healthy_all = [n for n in nodes
                               if n.status == HealthStatus.HEALTHY.value]
                # 内存卫生: 已删/退役节点的 (node, class) 条目永远不会再被
                # record/TTL 触达, 每轮裁剪一次 (数据流 review 2026-11-14)。
                # 用全量 healthy 集裁剪 (而非探测子集): 未绑定的历史条目按 TTL
                # 自然过期, 不因 scope 收窄被误删后再探测。
                gw.target_health.prune({n.name for n in healthy_all})
                if gw.target_probe_scope == "bound":
                    # 2026-12-05 负载治理: steer 只对承载账号的节点有意义。
                    bound = await asyncio.to_thread(gw.storage.list_bound_node_names)
                    healthy = [n for n in healthy_all if n.name in bound]
                else:
                    healthy = healthy_all
                if not healthy:
                    logger.debug("target probe: no eligible nodes (scope=%s), skip round",
                                 gw.target_probe_scope)
                    await asyncio.sleep(0)
                    continue
                round_ok: Dict[str, int] = {}
                round_fail: Dict[str, int] = {}
                round_skip: Dict[str, int] = {}
                round_errs: "collections.Counter[str]" = collections.Counter()

                async def _probe_node(node: ProxyNode):
                    due = []
                    for cls, url in TARGET_CLASS_CANARIES.items():
                        # 慢性坏退避 (2026-12-05): 已判坏且未到重检时刻的
                        # (node,class) 沿用上轮判决, 不再每轮白烧 8s 超时 ——
                        # 91 个绑定节点对 google/openai 单向阻断, 每轮 25-30s
                        # 探测全是噪声; 判决在 hold_until 前保持, steering 不放行。
                        if not gw.target_health.should_probe(node.name, cls):
                            round_skip[cls] = round_skip.get(cls, 0) + 1
                        else:
                            due.append((cls, url))
                    if not due:
                        return

                    async def _probe_due_classes():
                        for cls, url in due:
                            try:
                                res = await prober.probe_target_service(node, url)
                            except asyncio.CancelledError:
                                raise
                            except Exception:
                                continue
                            gw.target_health.record(node.name, cls, res.success, res.error or "")
                            if res.success:
                                round_ok[cls] = round_ok.get(cls, 0) + 1
                            else:
                                round_fail[cls] = round_fail.get(cls, 0) + 1
                                # 聚合同类错误签名: 系统性故障 (依赖/代码/网络) 会
                                # 表现为成千上万条同字符串失败, 这是"静默全灭"的探针。
                                round_errs[(res.error or "unknown")[:80]] += 1

                    async with sem:
                        if _is_mesh_node(node):
                            async with mesh_sem:
                                await _probe_due_classes()
                        else:
                            await _probe_due_classes()

                # return_exceptions: 单个探测异常不得吞掉本轮其余结果 (un-awaited 孤儿任务教训)
                await asyncio.gather(*[_probe_node(n) for n in healthy], return_exceptions=True)
                counts = gw.target_health.bad_counts()
                # 轮末释放探活 client 池 (2026-12-05 内存治理): 每节点 1 个
                # AsyncClient 常驻连接池, 412 个约 100MB, 而两轮之间的空闲期
                # 占一半时间。close_clients 只关本循环专属 Prober 的池, 下一轮
                # 重建 (共享 SSL ctx, 单价极低)。实测: 轮末 fd 496→~105;
                # RSS 峰值 169MB→次轮 162MB 复用 (HWM 173MB 不涨) —— glibc
                # 不整页归还, 但堆内复用, 不再跨轮累积。
                await prober.close_clients()
                # TTL 自适应 (二轮 review): 轮长 > TTL 时 bad 记录在下一轮判定前就
                # 过期, steering 恒空。按实测轮长放宽 TTL, 并重算热路径坏集缓存。
                gw.target_health.note_round_duration(time.monotonic() - round_start)
                # 2026-12-05 ③: 整轮 verdict 可疑 (启动竞争/瞬时网络黑洞: 失败占比
                # >=50%, 或单一签名占失败 >=80% 且 >=20 例) 时不写盘 —— 持久化的
                # 唯一价值是跨重启延续真实退避, 污染轮次写盘只会让下次重启继承更差
                # 的判决 (实测启动竞争轮 bad 81->101)。运行期缓存照旧, 磁盘保持
                # 上一轮健康快照; 与下方告警护栏同一判据。
                _tp = sum(round_ok.values()) + sum(round_fail.values())
                _tf = sum(round_fail.values())
                # 不落盘的两种情形: ① 启动后首轮 (竞争期假失败, 实测 ~280 Timeout)
                # ② 失败占比 >=50% (疑系统性故障, 整轮 verdict 不可信)。
                # 注意不能用"单一签名占 80%"判据: 本池慢性坏节点本来就全是
                # Timeout 签名 (约 240/957), 该判据会让每轮都不可信 -> 持久化失效。
                is_first_round = self._target_first_probe
                _round_untrusted = is_first_round or (_tp >= 20 and _tf / _tp >= 0.5)
                gw.target_health.refresh_bad_cache(persist=not _round_untrusted)
                self._target_first_probe = False
                # 2026-12-05 ②: 每轮打印已验集规模 (steering 收紧的可用候选);
                # 1 行/5min, 让"是否在只换已验证节点"可审计, 不靠读代码。
                if gw._steer_verified_only:
                    logger.info(
                        "target-health verified sets: google=%d openai=%d claude=%d "
                        "(scope=%s, min_verified=%d)",
                        len(gw.target_health.cached_good_nodes("google")),
                        len(gw.target_health.cached_good_nodes("openai")),
                        len(gw.target_health.cached_good_nodes("claude")),
                        gw.target_probe_scope, gw._steer_min_verified)
                round_elapsed = time.monotonic() - round_start
                total_probes = sum(round_ok.values()) + sum(round_fail.values())
                total_fails = sum(round_fail.values())
                if counts != self._target_last_bad:
                    logger.info(
                        "target-health transition: bad=%s (was=%s) "
                        "[classes: google/openai/claude, scope=%s nodes=%d, skipped=%d, "
                        "interval=%ss, round=%.0fs]",
                        counts, self._target_last_bad, gw.target_probe_scope,
                        len(healthy), sum(round_skip.values()),
                        int(gw.target_probe_interval),
                        round_elapsed,
                    )
                    self._target_last_bad = counts
                # 2026-12-05 review 静默失效护栏: is_permanent_redirect 事故期间
                # 每次探测都 AttributeError, 但只有坏集从 {} 变满时才打一条
                # transition, 之后数月零输出。现在每轮聚合:
                #   - 失败占比 >=50% -> ERROR (含最高频错误签名), 5 分钟内可见;
                #   - 单一签名占失败 >=80% -> WARNING (系统性故障特征: 依赖删属性/
                #     证书失效/路由黑洞, 与真实个别节点故障区分);
                #   - 其余每小时一条 INFO 心跳, 证明循环活着、steering 数据新鲜。
                top_err, top_n = (round_errs.most_common(1) or [("", 0)])[0]
                # top3 一起打: 单一签名告警时还需要看次高频是什么 (e.g. 大部分
                # Timeout + 少量 403 与"全是同一异常"是两种不同事故)。
                top3 = ", ".join(f"{e!r}x{n}" for e, n in round_errs.most_common(3)) or "-"
                if total_probes >= 20 and total_fails / total_probes >= 0.5:
                    logger.error(
                        "target probe ANOMALY: %d/%d failed (%.0f%%) round=%.0fs "
                        "top=[%s] — steering 不可信, 疑系统性故障",
                        total_fails, total_probes,
                        100.0 * total_fails / total_probes, round_elapsed, top3,
                    )
                    self._target_last_beat = time.time()
                elif (
                    total_fails >= 20
                    and top_n >= 0.8 * total_fails
                    and (
                        not _is_timeout_signature(top_err)
                        or (total_probes > 0 and total_fails / total_probes >= SYSTEMATIC_TIMEOUT_FAIL_RATIO)
                    )
                    and not (is_first_round and _is_timeout_signature(top_err))
                ):
                    # 同一签名 1h 内只报一次 (见 __init__ 的 _target_last_sig);
                    # 签名变化说明故障模式换了, 立即再报。
                    if top_err != self._target_last_sig or \
                            time.time() - self._target_sig_ts >= 3600:
                        logger.warning(
                            "target probe systematic failure suspected: %d/%d failed, "
                            "%d hits on %r (round=%.0fs) top=[%s]",
                            total_fails, total_probes, top_n, top_err, round_elapsed, top3,
                        )
                        self._target_last_sig = top_err
                        self._target_sig_ts = time.time()
                    self._target_last_beat = time.time()
                elif time.time() - self._target_last_beat >= 3600:
                    per_class = ", ".join(
                        f"{c}={round_ok.get(c, 0)}/{round_ok.get(c, 0) + round_fail.get(c, 0)}"
                        for c in TARGET_CLASS_CANARIES)
                    logger.info(
                        "target probe round: ok %s (nodes=%d, round=%.0fs, bad=%s)",
                        per_class, len(healthy), round_elapsed, counts)
                    self._target_last_beat = time.time()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("target probe sweep error: %s", exc)
