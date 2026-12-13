"""
core/target_health.py - Destination-class health tracking for gateway steering

背景 (2026-11-14 宝可梦机场故障): 探活只测 ipify/CF-trace, 机场出口对 Google/OpenAI
网段选择性故障时, 池仍报 healthy, 业务打这些目标 ~0% 可达。拨号阶段又必然成功
(mihomo 桥就在本机), 网关现有的 R1 排除重试永远不触发。

兜底: 按目标类 (google/openai/claude) 周期探活全池健康节点; 网关选路时把
"该类已知坏"的节点软排除 (临时 lease, 不迁移绑定), 候选被排除空时降级回绑定
节点 —— 业务宁可慢/差, 不可 503。上游修复后探活转绿, 排除自动消失, 零人工。
"""

import ipaddress
import random
import time
import urllib.parse
from typing import Dict, Optional, Set, Tuple

# 目标类 → canary URL。语义对齐 probe_target_service: 401/404 容忍, CF challenge
# 与 >=400 判失败。canary 必须是"稳定长期可达"的端点 —— 一个会对健康节点间歇
# 403 的 canary 会造成假阳性排除, 因此只收录实测稳定的三类 (grok 未收录)。
TARGET_CLASS_CANARIES: Dict[str, str] = {
    "google": "https://www.google.com/generate_204",
    "openai": "https://api.openai.com/v1/models",
    "claude": "https://www.anthropic.com",
}

# 域名后缀 → 目标类。只匹配注册域及其子域; IP 直连与未知域名无类 (不引导)。
TARGET_DOMAIN_SUFFIXES: Dict[str, str] = {
    "googleapis.com": "google",
    "google.com": "google",
    "gstatic.com": "google",
    "googleusercontent.com": "google",
    "openai.com": "openai",
    "chatgpt.com": "openai",
    "anthropic.com": "claude",
    "claude.ai": "claude",
}


def validate_probe_target(target_url: str) -> str:
    """Validate a target probe URL against the supported public target classes."""
    parsed = urllib.parse.urlsplit(target_url)
    if parsed.scheme.lower() != "https":
        raise ValueError("target probe requires https")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("target probe URL must not contain userinfo")
    if parsed.query or parsed.fragment:
        raise ValueError("target probe URL must not contain query or fragment")
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host or classify_target(host) is None:
        raise ValueError("target probe host is not allowlisted")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None and (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved):
        raise ValueError("target probe host must be public")
    if parsed.port not in (None, 443):
        raise ValueError("target probe only permits HTTPS port 443")
    return host


def classify_target(target_host: str) -> Optional[str]:
    """Map a relay destination host to its target class (None = no steering).

    裸 IP (v4/v6) 与未知域名返回 None —— 后缀表只可能命中注册域及其子域,
    IPv6 字符串不可能以字母后缀结尾, 无需特判。
    """
    if not target_host:
        return None
    host = target_host.lower().rstrip(".")
    for suffix, cls in TARGET_DOMAIN_SUFFIXES.items():
        if host == suffix or host.endswith("." + suffix):
            return cls
    return None


class TargetHealthTracker:
    """
    In-memory per-(node, target-class) health with hysteresis (滑窗 + 连败双路):

    - 连败路: 最近 ``bad_streak`` 次全失败 -> 立即判坏 (稳态故障快速保护)
    - 滑窗路: 满窗 (4 次) 内失败 >=3 (75%) 且最新一次失败 -> 判坏 —— 治理
      f/o/f/f 这类振颤偏坏节点 (纯 f/o/f/o 50% 振颤仍不判坏, 防假阳性)
    - 最新一次成功 -> 立即不坏 (快速恢复, 恢复永远优先于惩罚)
    - bad 记录带 TTL: 探活循环若崩溃, 排除不至于永久化
    """

    WINDOW = 4
    RATE_BAD_FAILS = 3
    # 慢性坏退避重检 (2026-12-05): 连败达标后按 15min -> 30min 指数退避, 期间
    # 不再探测但判决保持 (hold_until) —— steering 不因暂停探活而放行坏节点。
    # 起因: google/openai 单向阻断的出口每轮白烧 8s 超时 (91 个绑定节点 x 3
    # 类 ~= 25-30s/轮), 而判决本身在连败后已高度稳定。
    RECHECK_BASE_SECONDS = 900.0
    RECHECK_MAX_SECONDS = 1800.0
    RECHECK_JITTER_RATIO = 0.20

    def __init__(self, bad_streak: int = 2, bad_ttl_seconds: float = 300.0,
                 state_path: Optional[str] = None, recheck_jitter: Optional[float] = None):
        self.bad_streak = max(1, bad_streak)
        jitter = self.RECHECK_JITTER_RATIO if recheck_jitter is None else float(recheck_jitter)
        self.recheck_jitter = max(0.0, min(0.5, jitter))
        # TTL 自适应基线 (2026-11-18): 棘轮只放宽会把一次偶发慢轮 (456 节点 ×
        # 3 类, 轮长 500s+) 的 TTL 永久钉在 ~750s, 节点恢复后坏记录多滞留一轮
        # 才过期 -> 恢复慢。允许回落到初始基线之下限: 至少覆盖配置值。
        self._ttl_floor = bad_ttl_seconds
        self.bad_ttl_seconds = bad_ttl_seconds
        # (node, class) -> {"window": deque(maxlen=4), "ts": float, "err": str}
        self._state: Dict[Tuple[str, str], Dict] = {}
        self._bad_cache: Dict[str, Set[str]] = {}
        # 2026-12-05 ②: 该目标类实测可达集缓存 (与坏集同步刷新)
        self._good_cache: Dict[str, Set[str]] = {}
        # 2026-12-05 ③: 退避/判决跨重启持久化 —— 原纯内存, gateway 每次重启
        # 退避归零, 首轮对全部绑定重打并诱发启动竞争期的假坏集 (实测 bad 81->101)。
        # 落 JSON (原子写, ~600B/类), 启动读回, >6h 的旧判决失效。
        self._state_path = state_path
        self._last_save = 0.0
        self._load()

    def note_round_duration(self, seconds: float) -> None:
        """TTL 自适应: TTL 必须盖住一整轮探活 + 间隙, 否则轮尾记录在下一轮判定时
        已过 TTL -> bad 集恒空, steering 静默失效 (二轮 review: 3000 节点 × 3 类 ×
        并发 10, 轮长可达 750s+, 远超默认 TTL 300s)。

        双向自适应 (2026-11-18, 同日 review 修订): 不变量是 TTL ≥ 轮长 + 间隙余量
        —— 慢轮突发放宽到 ×1.5; 轮长回落后返回下限 max(配置基线, 轮长×1.25)。
        下限必须 ≥ 轮长本身 (旧版 round/1.5 在轮长 400↔500 抖动时 TTL 最差比轮
        还短 157s, 重新引入「bad 集恒空」), ×1.25 ≈ 盖住 120s 探测间隙。"""
        floor = max(self._ttl_floor, seconds * 1.25)
        if seconds * 1.25 > self.bad_ttl_seconds:
            self.bad_ttl_seconds = seconds * 1.5  # 慢轮突发: 留 50% 余量
        elif self.bad_ttl_seconds > floor:
            self.bad_ttl_seconds = floor  # 快轮: 回落但仍 ≥ 1.25×轮长

    def refresh_bad_cache(self, persist: bool = True) -> None:
        """每轮探活结束重算一次坏集/好集缓存; 热路径 (_open_upstream) 读缓存,
        避免每请求遍历全部 (node, class) 条目的 O(N) 扫描。"""
        now = time.time()
        self._bad_cache = {}
        self._good_cache = {}
        for (node, cls) in list(self._state):
            if self.is_bad(node, cls):
                self._bad_cache.setdefault(cls, set()).add(node)
            # 好集: 最新一次成功且记录新鲜 (退避期判决沿用, ts 不刷新但 TTL 内
            # 仍算有效证据)。好集只在有足够量时由 gateway 收紧候选, 不参与坏排除。
            entry = self._state.get((node, cls))
            if entry:
                win = entry.get("window")
                if win and win[-1] and (
                    now - entry.get("ts", now) <= self.bad_ttl_seconds
                    or entry.get("hold_until", 0.0) > now
                ):
                    self._good_cache.setdefault(cls, set()).add(node)
        if persist:
            self.save()

    def cached_bad_nodes(self, cls: str) -> Set[str]:
        """热路径专用: 读最近一轮的预计算坏集 (无锁, 轮内新鲜度足够)。"""
        return self._bad_cache.get(cls) or set()

    def cached_good_nodes(self, cls: str) -> Set[str]:
        """2026-12-05: 该目标类「实测可达」节点集 (最近一轮最新一次成功)。

        steering 换人过去之前, 只允许换到该集合里的节点 —— 原 scope=bound 下
        坏绑定节点的替补是未探活的 unbound 节点 (未验证), 这正是用户报障的
        间歇性失败的根因之一。与坏集同缓存同步刷新, 无锁读。"""
        return self._good_cache.get(cls) or set()

    def record(self, node_name: str, cls: str, ok: bool, error: str = "", now: Optional[float] = None) -> None:
        now = time.time() if now is None else now
        entry = self._state.get((node_name, cls))
        if entry is None:
            from collections import deque
            entry = {"window": deque(maxlen=self.WINDOW), "ts": now, "err": "",
                     "bad_streak": 0, "next_probe_at": 0.0, "hold_until": 0.0}
            self._state[(node_name, cls)] = entry
        entry["window"].append(bool(ok))
        entry["ts"] = now
        entry["err"] = "" if ok else (error or "probe failed")
        if ok:
            # 恢复永远优先: 一次成功立即清空连败与退避
            entry["bad_streak"] = 0
            entry["next_probe_at"] = 0.0
            entry["hold_until"] = 0.0
        else:
            streak = min(int(entry.get("bad_streak", 0)) + 1, self.bad_streak + 8)
            entry["bad_streak"] = streak
            if streak >= self.bad_streak:
                backoff = min(
                    self.RECHECK_BASE_SECONDS * (2 ** (streak - self.bad_streak)),
                    self.RECHECK_MAX_SECONDS,
                )
                if self.recheck_jitter > 0.0:
                    backoff = max(
                        60.0,
                        backoff * random.uniform(1.0 - self.recheck_jitter, 1.0 + self.recheck_jitter),
                    )
                entry["next_probe_at"] = now + backoff
                # 判决 hold 到重检时刻: 不探测也继续排除, 防"暂停探活 = 放行坏节点"
                entry["hold_until"] = entry["next_probe_at"]

    def _entry_bad(self, entry: Dict, now: float) -> bool:
        # hold_until: 退避重检期间判决仍有效。ts 不刷新 = 没有新证据, 但旧证据
        # 不能因为"没探"就作废, 否则每轮退避都会把坏节点放回路由。
        fresh = now - entry["ts"] <= self.bad_ttl_seconds
        held = entry.get("hold_until", 0.0) > now
        if not fresh and not held:
            return False
        window = list(entry["window"])
        if not window or window[-1]:
            return False  # 最新一次成功 -> 立即恢复
        if len(window) >= self.bad_streak and all(not r for r in window[-self.bad_streak:]):
            return True  # 连败路
        if (
            len(window) == self.WINDOW
            and sum(1 for r in window if not r) >= self.RATE_BAD_FAILS
        ):
            return True  # 滑窗路 (振颤偏坏)
        return False

    def is_bad(self, node_name: str, cls: str, now: Optional[float] = None) -> bool:
        entry = self._state.get((node_name, cls))
        if not entry:
            return False
        now = time.time() if now is None else now
        return self._entry_bad(entry, now)

    def should_probe(self, node_name: str, cls: str, now: Optional[float] = None) -> bool:
        '''退避重检门: 慢性坏的 (node,class) 在 next_probe_at 之前不再探测。
        未见记录的条目 (新节点/刚恢复) 一律返回 True, 探活照常。'''
        entry = self._state.get((node_name, cls))
        if not entry:
            return True
        now = time.time() if now is None else now
        return now >= entry.get("next_probe_at", 0.0)

    def bad_nodes(self, cls: str, now: Optional[float] = None) -> Set[str]:
        if not cls:
            return set()
        return {
            node for (node, c) in self._state
            if c == cls and self.is_bad(node, cls, now=now)
        }

    def bad_counts(self, now: Optional[float] = None) -> Dict[str, int]:
        counts: Dict[str, int] = {}
        for (node, cls) in list(self._state):
            if self.is_bad(node, cls, now=now):
                counts[cls] = counts.get(cls, 0) + 1
        return counts

    def error_of(self, node_name: str, cls: str) -> str:
        entry = self._state.get((node_name, cls))
        return entry["err"] if entry else ""

    def prune(self, active_node_names: Set[str]) -> int:
        """内存卫生: 节点被删除/退役后, 其 (node, class) 条目不再有探活来源,
        永远不会被 record 覆盖或 TTL 刷新 —— 每轮 sweep 用当前节点集裁剪一次。"""
        stale = [key for key in self._state if key[0] not in active_node_names]
        for key in stale:
            del self._state[key]
        return len(stale)

    # ------------------------------------------------------------ 持久化
    def _load(self) -> None:
        if not self._state_path:
            return
        from collections import deque
        import json
        import logging
        from pathlib import Path
        try:
            raw = json.loads(Path(self._state_path).read_text(encoding="utf-8"))
        except Exception:
            return  # 缺失/损坏 -> 冷启动
        now = time.time()
        max_age = 6 * 3600.0
        for key, e in (raw.get("entries") or {}).items():
            node, sep, cls = key.rpartition("|")
            if not sep or cls not in TARGET_CLASS_CANARIES:
                continue
            try:
                ts = float(e.get("ts", 0))
            except (TypeError, ValueError):
                continue
            if now - ts > max_age:
                continue
            win = deque(maxlen=self.WINDOW)
            for v in e.get("window", []):
                win.append(bool(v))
            self._state[(node, cls)] = {
                "window": win,
                "ts": ts,
                "err": str(e.get("err", ""))[:200],
                "bad_streak": int(e.get("bad_streak", 0)),
                "next_probe_at": float(e.get("next_probe_at", 0) or 0),
                "hold_until": float(e.get("hold_until", 0) or 0),
            }
        loaded = len(self._state)
        if loaded:
            logging.getLogger("tetherpool.gateway").info(
                "target_health state restored: %d (node,class) entries", loaded)

    def save(self) -> None:
        if not self._state_path:
            return
        import json
        import logging
        import os
        import tempfile
        from pathlib import Path
        try:
            p = Path(self._state_path)
            p.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "version": 1,
                "saved_at": time.time(),
                "entries": {
                    "%s|%s" % (node, cls): {
                        "window": list(e["window"]),
                        "ts": round(e["ts"], 3),
                        "err": e.get("err", ""),
                        "bad_streak": e.get("bad_streak", 0),
                        "next_probe_at": round(e.get("next_probe_at", 0.0), 3),
                        "hold_until": round(e.get("hold_until", 0.0), 3),
                    }
                    for (node, cls), e in self._state.items()
                },
            }
            fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix="." + p.name + ".", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump(payload, f, ensure_ascii=False)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp, str(p))
            except BaseException:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
        except Exception as exc:
            # best-effort: 持久化失败不拖垮探活循环
            logging.getLogger("tetherpool.gateway").warning(
                "target_health state save failed: %s", exc)
