"""core/auth_utils.py — 鉴权共享原语 (2026-11-28 review P2)。

api 中间件 `_tok_eq` 与 gateway `_password_ok` 此前各自维护一份时序安全比较
(注释互指「同源」却无单一出处)。收敛为 `secret_eq` 单一实现。
"""
import hmac
import os
from typing import Optional


def secret_eq(a: Optional[str], b: Optional[str]) -> bool:
    """时序安全 + bytes 比较两个凭据串。

    bytes 比较: compare_digest 对含非 ASCII (U+FFFD 替换符) 的 str 抛
    TypeError —— 会让畸形 auth 头绕过 407/401 路径静默断连, 因此先编码
    (errors="replace") 再比较。任一侧为空/None 直接不等。"""
    if not a or not b:
        return False
    return hmac.compare_digest(
        a.encode("utf-8", "replace"), b.encode("utf-8", "replace"))


def gateway_password() -> str:
    """网关密码统一从 GATEWAY_PASSWORD 读取 (核心/适配器共用, 避免反向依赖)。"""
    return os.environ.get("GATEWAY_PASSWORD") or ""
