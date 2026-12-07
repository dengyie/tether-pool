"""
gateway/headers.py - Gateway routing header & Proxy-Authorization credential extraction.

Pure move from gateway/server.py (zero gateway.server import).
"""

import logging
import uuid
from typing import Dict

from gateway.auth import RoutingContext, parse_proxy_credentials
from gateway.errors import _decode_basic_userpass

logger = logging.getLogger("tetherpool.gateway")


def extract_routing_headers(headers_dict: Dict[str, str], client_ip: str) -> RoutingContext:
    """
    Extracts account_id, region, egress_type, service, tier, and tier_policy from headers or Proxy-Authorization.
    Supports:
    - X-Account-Id
    - Proxy-Authorization: Basic <base64(parametric_user:password)>
    - X-Region
    - X-Egress-Type
    - X-Tier: premium / standard
    - X-Tier-Policy: standard_first / premium_first / premium_only / standard_only
    - X-Service / X-Target-Service
    """
    account_id = headers_dict.get("x-account-id")
    auth_region = None
    auth_egress = None
    auth_service = None
    auth_tier = None
    auth_policy = None
    auth_force_rebind = False
    auth_region_strict = False
    auth_bind_persist = False
    auth_pinned_node = None

    if "proxy-authorization" in headers_dict:
        auth_val = headers_dict["proxy-authorization"].strip()
        if auth_val.lower().startswith("basic "):
            try:
                # 解码容错与 _password_ok 同规 (errors="replace"): 密码门用
                # replace 解码可放行非 UTF-8 用户名, 这里若用严格解码会把
                # 已过 407 的请求静默打成 anon (不落库/丢粘性/无日志)。
                # (解码实现收敛至模块级 _decode_basic_userpass, 三处共用)
                decoded = _decode_basic_userpass(auth_val)
                user_part = decoded.split(":", 1)[0] if ":" in decoded else decoded
                parsed = parse_proxy_credentials(user_part)
                if not account_id:
                    # 其余路由元数据维持 X-Account-Id 头优先 (既有消费方
                    # 双头并用, 解析用户名会改写绑定语义, 不动)。
                    account_id = parsed.account_id
                    auth_region = parsed.region
                    auth_egress = parsed.egress_type
                    auth_service = parsed.service
                    auth_tier = parsed.tier
                    auth_policy = parsed.tier_policy
                    auth_force_rebind = parsed.force_rebind
                    auth_region_strict = parsed.region_strict
                    auth_bind_persist = parsed.bind_persist
                # pinned (2026-12-04) 不参与头优先级: 双头并存时若被
                # X-Account-Id 抢占解析而静默丢弃 = 静默降级普通路由,
                # 违反 pinned 逐节点独立出口语义。
                auth_pinned_node = parsed.pinned_node
            except Exception as parse_err:
                # 唯一剩余来源: b64 非法 (密码门已用同一 b64decode 放行,
                # 理论不可达, 防御性兜底)。必须可观察, 不再静默吞。
                logger.warning(
                    "credential parse failed (routing as anonymous): peer=%s err=%s",
                    client_ip, parse_err,
                )

    if not account_id:
        # Ephemeral ID for anonymous requests so pool naturally distributes without pinning all localhost requests
        account_id = f"anon_{uuid.uuid4().hex[:8]}"

    region = headers_dict.get("x-region") or auth_region
    egress_type = headers_dict.get("x-egress-type") or auth_egress
    service = headers_dict.get("x-service") or headers_dict.get("x-target-service") or auth_service
    tier = headers_dict.get("x-tier") or auth_tier
    if tier:
        tier = tier.strip().lower()
    tier_policy = headers_dict.get("x-tier-policy") or auth_policy
    if tier_policy:
        tier_policy = tier_policy.strip().lower()

    rebind_hdr = headers_dict.get("x-rebind") or headers_dict.get("x-force-rebind")
    force_rebind = auth_force_rebind
    if rebind_hdr:
        force_rebind = rebind_hdr.strip().lower() in ("true", "1", "yes")

    strict_hdr = headers_dict.get("x-region-strict")
    region_strict = auth_region_strict
    if strict_hdr:
        region_strict = strict_hdr.strip().lower() in ("true", "1", "yes")

    persist_hdr = headers_dict.get("x-bind-persist")
    bind_persist = auth_bind_persist
    if persist_hdr:
        bind_persist = persist_hdr.strip().lower() in ("true", "1", "yes")

    return RoutingContext(
        account_id=account_id,
        region=region,
        egress_type=egress_type,
        service=service,
        tier=tier,
        tier_policy=tier_policy,
        force_rebind=force_rebind,
        region_strict=region_strict,
        bind_persist=bind_persist,
        pinned_node=auth_pinned_node
    )
