"""
adapters/tetherpool_client.py - Official TetherPool Integration Client SDK
Zero-dependency, production-ready Python client for external projects (grok2api, cpa-manager-plus, gemini2api).
Supports batch account allocation, zero-config parametric gateway URLs, and battery health reporting.
"""

import json
import os
import time
import urllib.request
import urllib.error
from urllib.parse import urlparse, urlencode, quote
from typing import List, Dict, Optional, Any


from core.auth_utils import gateway_password  # noqa: F401


class TetherPoolClient:
    """
    Standard TetherPool Integration Client.
    Usage Example:
        client = TetherPoolClient()
        # 1. Batch allocate 2,100 accounts evenly across IPv6 pool
        res = client.batch_allocate(account_ids, service="grok2api", egress_preference="warp_ipv6")

        # 2. On-demand proxy for an individual account
        proxy = client.get_proxy_for_account("user@corp.com", service="grok2api")

        # 3. Transparent Gateway URL (zero API calls)
        gw_url = client.get_gateway_proxy_url("user@corp.com", egress_type="warp_ipv6", region="tokyo")

        # 4. Report 429 rate limit to trigger auto battery hot-swap
        client.report_battery_error("user@corp.com", error_type="rate_limited_429", service="grok2api")
    """

    def __init__(
        self,
        api_base: str = "http://127.0.0.1:9100",
        gateway_base: str = "http://127.0.0.1:9101",
        timeout: float = 8.0,
        api_token: Optional[str] = None,
        service_tokens: Optional[Dict[str, str]] = None,
    ):
        self.api_base = api_base.rstrip("/")
        self.gateway_base = gateway_base.rstrip("/")
        self.timeout = timeout
        self.api_token = api_token if api_token is not None else os.environ.get("IP_POOL_API_TOKEN", "")
        self.service_tokens = dict(service_tokens or {})
        if service_tokens is None:
            for pair in os.environ.get("IP_POOL_SERVICE_TOKENS", "").split(","):
                if "=" in pair:
                    service, token = pair.split("=", 1)
                    if service.strip() and token.strip():
                        self.service_tokens[service.strip()] = token.strip()

    # 2026-12-06 重试加固: 仅幂等请求 (全部 GET 与 acquire 类 POST) 对网络错误
    # (URLError/socket 超时) 与 HTTP 5xx 做 3 次指数退避重试 (0.5s/1s/2s);
    # report 等写操作声明 idempotent=False 绝不重试 (防重复上报), 4xx 是
    # 确定性失败 (鉴权/参数) 也不重试。默认 timeout 15s -> 8s (构造参数可覆盖)。
    RETRY_ATTEMPTS = 3
    RETRY_BACKOFF = (0.5, 1.0, 2.0)

    def _http_request(
        self,
        method: str,
        path: str,
        params: Optional[Dict[str, Any]] = None,
        data: Optional[Dict[str, Any]] = None,
        idempotent: bool = False
    ) -> Dict[str, Any]:
        url = f"{self.api_base}{path}"
        if params:
            url += f"?{urlencode(params)}"

        headers = {"Accept": "application/json"}
        service = None
        if params:
            service = params.get("target_service") or params.get("service")
        if data:
            service = data.get("target_service") or data.get("service") or service
        token = self.service_tokens.get(service, "") if service else ""
        token = token or self.api_token
        if token:
            headers["Authorization"] = f"Bearer {token}"
        req_body = None
        if data is not None:
            headers["Content-Type"] = "application/json"
            req_body = json.dumps(data).encode("utf-8")

        last_error: Optional[BaseException] = None
        for attempt in range(self.RETRY_ATTEMPTS):
            if attempt:
                time.sleep(self.RETRY_BACKOFF[min(attempt - 1, len(self.RETRY_BACKOFF) - 1)])
            req = urllib.request.Request(url, data=req_body, headers=headers, method=method)
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    resp_data = resp.read().decode("utf-8")
                    return json.loads(resp_data) if resp_data else {}
            except urllib.error.HTTPError as e:
                if idempotent and e.code >= 500 and attempt < self.RETRY_ATTEMPTS - 1:
                    last_error = e
                    continue
                err_body = e.read().decode("utf-8")
                try:
                    detail = json.loads(err_body).get("detail", err_body)
                except Exception:
                    detail = err_body
                raise RuntimeError(f"TetherPool API Error [{e.code}]: {detail}") from e
            except Exception as e:
                if idempotent and attempt < self.RETRY_ATTEMPTS - 1:
                    last_error = e
                    continue
                raise RuntimeError(f"Failed to connect to TetherPool API at {url}: {e}") from e
        # 不可达: 最后一轮要么 return 要么 raise; 兜底保类型完备
        raise RuntimeError(f"Failed to connect to TetherPool API at {url}: {last_error}")

    # --- Allocation & Egress Management ---

    def batch_allocate(
        self,
        accounts: List[str],
        service: str = "default",
        egress_preference: str = "warp_ipv6",
        region: Optional[str] = None,
        tier: Optional[str] = None,
        tier_policy: Optional[str] = None,
        max_accounts_per_ip: int = 50,
        force_rebalance: bool = False,
        strategy: str = "balanced_round_robin"
    ) -> Dict[str, Any]:
        """
        Batch-allocates accounts across available IP exits with minimal variance.
        """
        payload = {
            "service": service,
            "accounts": accounts,
            "strategy": strategy,
            "egress_preference": egress_preference,
            "region": region,
            "tier": tier,
            "tier_policy": tier_policy,
            "max_accounts_per_ip": max_accounts_per_ip,
            "force_rebalance": force_rebalance
        }
        return self._http_request("POST", "/v1/allocation/batch", data=payload)

    def get_proxy_for_account(
        self,
        account_id: str,
        service: str = "default",
        egress_preference: str = "warp_ipv6",
        region: Optional[str] = None,
        tier: Optional[str] = None,
        tier_policy: Optional[str] = None,
        force_rebalance: bool = False
    ) -> Dict[str, Any]:
        """
        Retrieves or allocates a dedicated sticky proxy for a single account.
        """
        params = {
            "service": service,
            "account_id": account_id,
            "egress_preference": egress_preference,
            "force_rebalance": force_rebalance
        }
        if region:
            params["region"] = region
        if tier:
            params["tier"] = tier
        if tier_policy:
            params["tier_policy"] = tier_policy
        # acquire 类 POST 幂等: 重复提交只重定位同一 account 的绑定, 可安全重试
        return self._http_request("POST", "/v1/allocation/acquire", params=params,
                                  idempotent=True)

    def release_account(self, account_id: str, service: str = "default") -> bool:
        """
        Releases an account's IP allocation.
        """
        res = self._http_request("POST", "/v1/allocation/release",
                                 params={"service": service, "account_id": account_id})
        return res.get("success", False)

    def get_status(self) -> Dict[str, Any]:
        """
        Retrieves cluster-wide allocation metrics and load per node.
        """
        return self._http_request("GET", "/v1/allocation/status", idempotent=True)

    def list_service_accounts(self, service: str) -> List[Dict[str, Any]]:
        """
        Lists all assigned accounts for a given service.
        """
        return self._http_request("GET", "/v1/allocation/accounts",
                                  params={"service": service}, idempotent=True)

    # --- Registration (anti-sybil) lease ---

    def acquire_for_registration(
        self,
        account_id: str,
        target_service: str = "grok_reg",
        cooldown: int = 1800,
        region: Optional[str] = None,
        egress_type: Optional[str] = None,
        tier: Optional[str] = "premium",
        region_strict: bool = False,
    ) -> Dict[str, Any]:
        """
        Dedicated anti-sybil egress lease for batch registration bots (POST /v1/acquire_for_registration).
        """
        params: Dict[str, Any] = {
            "account_id": account_id,
            "target_service": target_service,
            "service": target_service,
            "cooldown": cooldown,
        }
        if region:
            params["region"] = region
        if egress_type:
            params["egress_type"] = egress_type
        if tier is not None:
            params["tier"] = tier
        if region_strict:
            params["region_strict"] = True
        return self._http_request(
            "POST", "/v1/acquire_for_registration", params=params, idempotent=False
        )

    # --- Zero-Config Gateway URL Generation ---

    def get_gateway_proxy_url(
        self,
        account_id: str,
        egress_type: Optional[str] = "warp_ipv6",
        region: Optional[str] = None,
        service: Optional[str] = None,
        tier: Optional[str] = None,
        tier_policy: Optional[str] = None
    ) -> str:
        """
        Generates a transparent gateway proxy URL with parametric authentication.
        Downstream services can use this single URL in requests/httpx/Playwright without API pre-registration!
        Example: http://user_001__type_warp_ipv6__region_tokyo__tier_premium__service_grok2api:<GATEWAY_PASSWORD>@127.0.0.1:9101
        """
        parsed = urlparse(self.gateway_base)
        netloc = parsed.netloc or f"{parsed.hostname or '127.0.0.1'}:{parsed.port or 9101}"
        scheme = parsed.scheme or "http"

        parts = [quote(account_id, safe="")]
        if egress_type:
            parts.append(f"type_{egress_type}")
        if region:
            parts.append(f"region_{region}")
        if tier:
            parts.append(f"tier_{tier}")
        if tier_policy:
            parts.append(f"policy_{tier_policy}")
        if service and service != "default":
            parts.append(f"service_{service}")
        auth_user = "__".join(parts)

        return f"{scheme}://{auth_user}:{gateway_password()}@{netloc}"

    # --- Battery Lifecycle & Self-Healing ---

    def report_battery_error(
        self,
        account_id: str,
        error_type: str = "rate_limited_429",
        service: Optional[str] = None,
        node_name: Optional[str] = None,
        force_rebind: bool = True
    ) -> Dict[str, Any]:
        """
        Reports upstream rate-limiting (429) or ban (401) to trigger automatic hot-swapping
        to a fresh healthy node in the same region.
        """
        payload = {
            "account_id": account_id,
            "node_name": node_name,
            "event_type": error_type,
            "target_service": service,
            "service": service,
            "force_rebind": force_rebind
        }
        # report 类写操作绝不重试 (idempotent 默认 False): 重复上报会触发多次
        # hot-swap/battery 事件
        return self._http_request("POST", "/v1/battery/event", data=payload)
