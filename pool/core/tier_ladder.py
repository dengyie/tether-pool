"""core/tier_ladder.py — tier 策略解码共享语义 (2026-11-28 review P2)。

Router (_get_candidates_for_tier_policy) 与 Allocator (_get_eligible_nodes) 各自
维护一份 tiers_order/allow_cross_tier 解码, 靠注释「对齐 Router 语义」人工同步
—— 2026-11-19 已出过一次两侧漂移 (router :626-629 记录的事故)。本模块把**会
漂移的判定性部分**收敛为单一来源。以当前实现为准 (2026-12-06 docstring 对齐):

* ``decode_policy``   : TierPolicy → (tiers_order, allow_cross_tier), 两引擎
  (router.py / allocator.py) 均已引用 —— 本模块现役唯一的收敛点。

附带导出 (定义在此供后续接线, 引擎调用点尚未改造, 判定仍各自内联):
* ``residential_ok``          : residential 计费家宽 opt-in 语义
  (router find_pool / allocator _no_residential 内联同款判定)
* ``alive_filter_statuses``   : 兜底档必须硬排除的状态 (DEAD/DISABLED),
  尊重断路器与 admin 禁用 (两引擎兜底 rung 内联同款元组)

注: healthy→degraded→availability 三级降级阶梯的**结构** (rung 组织、region/
egress 逐级放宽) 从未抽到这里 —— 两引擎调用形态不同 (Router 按 rung 内
region/egress 逐级短路返回候选列表; Allocator 收集全量候选再 region 交错),
早期草案的 ``tier_rungs`` 档位序列已弃置。凡属「语义」的判定新增时一律
落在本模块再由两侧引用, 防再次漂移。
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
