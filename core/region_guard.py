"""service 级出口区域红线 (2026-11-23 muse2api P1).

背景: muse2api 号一旦用国内 IP 登录/生成即被风控封号, 要求出口 100% 海外。
ip-pool 的 acquire/rehome 候选阶梯无 exclude_region 参数, 全池兜底
(tier ladder 末端 return alive) 会纳入 region='cn' 节点 —— 当前生产池有
3 个 CN 节点 (home-win/laptop-win-native-v4 家宽 + clash-26583-sub-636)。

本模块在候选层做 service 级硬过滤 (与 SERVICE_EXCLUSIVE_SERVICES / core.ban
同型): 只对登记服务生效, 其它服务零影响; 候选剔空即 503/rehome-blocked,
绝不放松把账号落在 CN。

注意: WARP 出口物理上不在中国大陆 (CF 无大陆 POP), muse2api acquire 默认
egress_preference=warp_ipv6 天然排除 CN 的 native/clash 节点; 本过滤覆盖
两个残余缺口: 阶梯 relax 到全池兜底、无约束账号 rehome (egress 承诺为空)。
"""
from typing import Iterable, List

from core.models import ProxyNode

# 国内出口 region 标签全集 (生产实证 region='cn'; 知识库记 s9 有 cn 2、
# newfree 有 cn-direct)。保守起见 cn-/cn_ 前缀一并拦截, 防 'cn-north'
# 之类变体漏网。'global'/'misc' 是失真兜底标签, 不从这里判 (不误伤)。
CN_REGIONS = frozenset({"cn", "china", "cn-direct", "cn_north", "cn_south"})
CN_PREFIXES = ("cn-", "cn_")

# 出口 100% 海外的风控敏感服务。新增服务在此登记即可, 无需改引擎逻辑。
SERVICE_CN_EXCLUDED_SERVICES = frozenset({"muse2api"})


def is_cn_region(region) -> bool:
    """region 标签是否国内。空/未知返回 False (不误伤 global/misc)。"""
    if not region:
        return False
    r = str(region).strip().lower()
    return r in CN_REGIONS or r.startswith(CN_PREFIXES)


def filter_cn_for_service(service, nodes: Iterable[ProxyNode]) -> List[ProxyNode]:
    """登记服务剔除 CN 候选; 其它服务原样返回 (零影响)。"""
    if service not in SERVICE_CN_EXCLUDED_SERVICES:
        return list(nodes)
    return [n for n in nodes if not is_cn_region(getattr(n, "region", None))]
