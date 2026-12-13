"""
gateway/auth_tracker.py - 网关 auth 拒绝溯源聚合 (自 gateway/server.py 纯搬移拆出)

2026-12-05 auth 拒绝溯源聚合: pre-auth 请求是可控输入, 逐条 logger.warning
在 120s 周期探测 / 恶意扫描下无界刷日志。首见 (peer,target) 落全字段详单,
窗口内重复只累加计数, 由 periodic reporter 汇总一条。双 map 均有界
(与 RELAY_LABEL_CAP 同款防御), 溢出条目并入 "<overflow>"。不落库。
汇报节奏复用 relay_count reporter 的 relay_report_interval (60s 默认),
不设独立常量 —— 曾有 AUTH_REJECT_REPORT_INTERVAL=600 但从未接线, 已删。

gateway 实例由构造函数注入, 供本模块取用:
  * `_safe_log_target` / `_sanitize_log_field` —— pre-auth 可控输入的日志
    安全过滤 (ForwardProxyGateway 静态方法, 保持单一定义);
  * `AUTH_REJECT_MAP_CAP` —— 容量上限保留为 gateway 实例属性
    (测试会直接在 gateway 实例上降额验证有界溢出, 读值须动态取)。
"""

import logging
import time
from typing import Any, Dict

logger = logging.getLogger("tetherpool.gateway")


class AuthRejectTracker:
    """auth 拒绝观测的有界窗口聚合 (行为与原 ForwardProxyGateway 内联版逐字一致)。"""

    def __init__(self, gateway):
        self._gw = gateway
        self._seen: set = set()
        self._counts: Dict[str, int] = {}
        self._window_start = time.monotonic()

    def record_reject(self, client_ip: str, client_port, method: str,
                      target: str, presented_user: str, ua: str) -> None:
        """auth 拒绝观测: 首见 (peer,target,method) 落全字段 warning, 重复只计数。

        目的 = 溯源 (source port 可与 netstat/lsof 关联找进程), 不是放宽鉴权。
        有界: set/dict 溢出并入 "<overflow>" 计数, 不无界增长; 不做 DB 写。"""
        cap = self._gw.AUTH_REJECT_MAP_CAP
        key = (f"{client_ip}|{self._gw._safe_log_target(target)}|"
               f"{self._gw._sanitize_log_field(method.upper(), cap=16)}")
        if key not in self._seen:
            if len(self._seen) >= cap:
                self._counts["<overflow>"] = \
                    self._counts.get("<overflow>", 0) + 1
                return
            self._seen.add(key)
            logger.warning(
                "gateway auth rejected: peer=%s port=%s method=%s target=%s user=%s ua=%s",
                client_ip,
                client_port if isinstance(client_port, int) else "<unix>",
                self._gw._sanitize_log_field(method.upper(), cap=16),
                self._gw._safe_log_target(target),
                self._gw._sanitize_log_field(presented_user),
                self._gw._sanitize_log_field(ua),
            )
        bucket = key if len(self._counts) < cap else "<overflow>"
        self._counts[bucket] = self._counts.get(bucket, 0) + 1

    def summary(self) -> Dict[str, Any]:
        """periodic reporter 调用: 窗口内有界聚合快照并清窗。
        返回 {window_seconds, rejected, top}: top 是按计数排序的前 10 键。"""
        now = time.monotonic()
        window = now - self._window_start
        self._window_start = now
        counts, self._counts = self._counts, {}
        self._seen.clear()
        total = sum(counts.values())
        top = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:10]
        return {"window_seconds": round(window, 1), "rejected": total, "top": top}
