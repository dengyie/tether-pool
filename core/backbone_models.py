"""Standalone, credential-free backbone ingress registry models."""

import base64
import binascii
import ipaddress
import re
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class RegistryModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


def validate_host(value: str) -> str:
    """Accept an IP literal or DNS host, never a URL, authority, or port."""
    if not value or value != value.strip() or any(c in value for c in "/@?#%[]"):
        raise ValueError("must be a bare IP or DNS host without URL, credentials or port")
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        pass
    labels = value.split(".")
    if len(value) > 253 or any(
        not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label)
        for label in labels
    ):
        raise ValueError("must be a bare IP or DNS host without URL, credentials or port")
    # Do not treat a malformed numeric IP as a DNS name.
    if all(label.isdigit() for label in labels):
        raise ValueError("invalid IP address")
    return value.lower()


class EntryConfig(RegistryModel):
    region: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9][a-z0-9_-]*$")
    mesh_ip: str
    protocol: Literal["vless_reality", "hysteria2"]
    server: str
    port: int = Field(strict=True, ge=1, le=65535)
    sni: str
    public_key: str | None = None
    short_id: str | None = None
    enabled: bool = Field(default=False, strict=True)

    @field_validator("mesh_ip")
    @classmethod
    def private_mesh_address(cls, value: str) -> str:
        address = ipaddress.ip_address(value)
        private_networks = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")
        if not any(address in ipaddress.ip_network(net) for net in private_networks):
            raise ValueError("mesh_ip must be RFC1918 or IPv6 ULA")
        return str(address)

    @field_validator("server")
    @classmethod
    def bare_server(cls, value: str) -> str:
        return validate_host(value)

    @field_validator("sni")
    @classmethod
    def tls_sni(cls, value: str) -> str:
        host = validate_host(value)
        try:
            ipaddress.ip_address(host)
        except ValueError:
            return host
        raise ValueError("TLS SNI must be a DNS name")

    @field_validator("public_key")
    @classmethod
    def reality_public_key(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not re.fullmatch(r"[A-Za-z0-9_-]{43}=?", value):
            raise ValueError("REALITY public_key must be 32 bytes encoded as base64url")
        try:
            raw = base64.b64decode(value.rstrip("=") + "=", altchars=b"-_", validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError("invalid base64url public_key") from exc
        canonical = base64.urlsafe_b64encode(raw).decode().rstrip("=")
        if len(raw) != 32 or canonical != value.rstrip("="):
            raise ValueError("REALITY public_key must be canonical 32-byte base64url")
        return canonical

    @field_validator("short_id")
    @classmethod
    def reality_short_id(cls, value: str | None) -> str | None:
        if value is not None and (len(value) % 2 or not re.fullmatch(r"[0-9a-fA-F]{0,16}", value)):
            raise ValueError("short_id must be an even-length hex string of at most 16 characters")
        return value.lower() if value is not None else None

    @model_validator(mode="after")
    def protocol_parameters(self):
        if self.protocol == "vless_reality" and self.public_key is None:
            raise ValueError("vless_reality requires public_key")
        if self.protocol == "hysteria2" and (self.public_key is not None or self.short_id is not None):
            raise ValueError("hysteria2 does not use REALITY public_key/short_id")
        return self


class EntryCreate(EntryConfig):
    entry_id: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9][a-z0-9_-]*$")


class BackboneEntry(EntryCreate):
    health: Literal["unprobed", "healthy", "degraded", "dead"] = "unprobed"
    health_checked_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class EntryHealthReport(RegistryModel):
    health: Literal["healthy", "degraded", "dead"]


class PublicBackboneEntry(RegistryModel):
    entry_id: str
    region: str
    protocol: Literal["vless_reality", "hysteria2"]
    server: str
    port: int
    sni: str
    public_key: str | None = None
    short_id: str | None = None
