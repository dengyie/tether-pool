"""core/tier_ladder.py — tier 策略解码与三级降阶梯共享语义 (2026-11-28 review P2)。

Router (_get_candidates_for_tier_policy) 与 Allocator (_find_eligible_nodes) 各自
维护一份 tiers_order/allow_cross_tier 解码与 healthy→degraded→availability 兜底
阶梯, 靠注释「对齐 Router 语义」人工同步 —— 2026-11-19 已出过一次两侧漂移
(router :626-629 记录的事故)。本模块把**会漂移的判定性部分**收敛为单一来源:

* ``decode_policy``   : TierPolicy → (tiers_order, allow_cross_tier)
* ``tier_rungs``      : 一轮 (tier, status) 搜索档位序列
* ``residential_ok``  : residential 计费家宽 opt-in 语义 (显式点名 egress 才放行)
* ``alive_filter``    : 兜底档 DEAD/DISABLED 硬排除

两引擎各自的调用形态不同 (Router 按 rung 内 region/egress 逐级短路返回候选列表;
Allocator 收集全量候选再 CRC32 选点), 因此**返回结构的组织**留在各自文件 ——
凡属「语义」的判定一律引用这里, 防再次漂移。
"""
from typing import List, Optional, Tuple

from core.models import HealthStatus, Tier, TierPolicy


def decode_policy(policy: str) -> Tuple[List[str], bool]:
    """TierPolicy 字符串 → (tiers_order, allow_cross_tier)。

    PREMIUM_ONLY/STANDARD_ONLY 不允许跨档; PREMIUM_FIRST/STANDARD_FIRST 允许
    (default=STANDARD_FIRST)。两引擎此前逐字重复此映射。"""
    if policy == TierPolicy.PREMIUM_ONLY.value:
        return [Tier.PREMIUM.value], False
    if policy == TierPolicy.STANDARD_ONLY.value:
        return [Tier.STANDARD.value], False
    if policy == TierPolicy.PREMIUM_FIRST.value:
        return [Tier.PREMIUM.value, Tier.STANDARD.value], True
    return [Tier.STANDARD.value, Tier.PREMIUM.value], True  # STANDARD_FIRST (default)


def residential_ok(egress_type: Optional[str]) -> bool:
    """未显式点名 egress_type 的请求不得默认落在计量家宽上 (2026-11-12 实测
    匿名流量 45.2% 落家宽)。显式点名或最终 availability 兜底时放行。"""
    return egress_type is not None


def alive_filter_statuses() -> Tuple[str, str]:
    """兜底档必须排除的状态 (尊重断路器与 admin 禁用)。"""
    return (HealthStatus.DEAD.value, HealthStatus.DISABLED.value)
