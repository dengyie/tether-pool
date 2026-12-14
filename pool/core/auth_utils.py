"""core/auth_utils.py — 鉴权共享原语 (2026-11-28 review P2)。

api 中间件 `_tok_eq` 与 gateway `_password_ok` 此前各自维护一份时序安全比较
(注释互指「同源」却无单一出处)。收敛为 `secret_eq` 单一实现。
"""
import hashlib
import hmac
import os
from typing import Optional

EXPORT_TOKEN_PREFIX = "exp_"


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


def gateway_export_secret() -> str:
    """Export-scoped HMAC secret used to derive per-node pinned credentials."""
    return os.environ.get("GATEWAY_EXPORT_SECRET", "").strip()


def derive_export_password(secret: str, node_name: str) -> str:
    """Derive a per-node bounded gateway password for Clash exports (`exp_<hmac24>`)."""
    clean_secret = (secret or "").strip()
    clean_node = (node_name or "").strip()
    if not clean_secret or not clean_node:
        return ""
    digest = hmac.new(
        clean_secret.encode("utf-8"),
        f"clash-export:v1:{clean_node}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()[:24]
    return f"{EXPORT_TOKEN_PREFIX}{digest}"


def verify_export_password(secret: str, node_name: str, presented: str) -> bool:
    """Verify a presented `exp_*` password against the expected per-node HMAC."""
    if not presented or not presented.startswith(EXPORT_TOKEN_PREFIX):
        return False
    expected = derive_export_password(secret, node_name)
    return secret_eq(presented, expected)
