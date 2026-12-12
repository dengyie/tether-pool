"""Pydantic models for Backbone P2 (latency matrix, policy engine, usage & reconcile)."""

from datetime import datetime
import math
import re
from typing import List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator


_DATE_UTC_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class BackboneP2Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _strip_required(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("must be a string")
    stripped = value.strip()
    if not stripped:
        raise ValueError("must be a non-empty string")
    return stripped


def _strip_optional(value: object) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("must be a string")
    stripped = value.strip()
    return stripped or None


def validate_date_utc(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("date_utc must be YYYY-MM-DD")
    stripped = value.strip()
    if not _DATE_UTC_RE.fullmatch(stripped):
        raise ValueError("date_utc must match YYYY-MM-DD")
    datetime.strptime(stripped, "%Y-%m-%d")
    return stripped


class LatencySampleInput(BackboneP2Model):
    entry_id: str = Field(min_length=1, max_length=64)
    exit_node: str = Field(min_length=1, max_length=128)
    rtt_ms: float = Field(gt=0.0)
    success_rate: float = Field(ge=0.0, le=1.0)

    @field_validator("entry_id", "exit_node", mode="before")
    @classmethod
    def _clean_ids(cls, value: object) -> str:
        return _strip_required(value)

    @field_validator("rtt_ms", "success_rate")
    @classmethod
    def _finite_float(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("must be a finite number")
        return float(value)


class LatencyReportRequest(BackboneP2Model):
    samples: List[LatencySampleInput] = Field(min_length=1, max_length=500)


class LatencyMatrixCell(BackboneP2Model):
    entry_id: str
    exit_node: str
    rtt_ms: float
    success_rate: float
    measured_at: datetime


class PolicyEvaluateRequest(BackboneP2Model):
    entry_id: str = Field(min_length=1, max_length=64)
    user_tier: Literal["premium", "standard"] = "standard"
    target_region: Optional[str] = None
    target_service: Optional[str] = None
    egress_type: Optional[str] = None
    limit: int = Field(default=10, ge=1, le=100)
    max_latency_age_seconds: int = Field(default=600, ge=30, le=86400)

    @field_validator("entry_id", mode="before")
    @classmethod
    def _clean_entry_id(cls, value: object) -> str:
        return _strip_required(value)

    @field_validator("target_region", "target_service", "egress_type", mode="before")
    @classmethod
    def _clean_optional_filters(cls, value: object) -> Optional[str]:
        return _strip_optional(value)


class PolicyCandidate(BackboneP2Model):
    node_name: str
    host: str
    port: int
    region: str
    egress_type: str
    tier: str
    route_via: Literal["direct", "mesh"]
    dialer_hint: str
    effective_rtt_ms: Optional[float] = None
    quality_score: float
    score: float
    reasons: List[str] = Field(default_factory=list)


class PolicyDecisionResponse(BackboneP2Model):
    entry_id: str
    entry_region: str
    user_tier: Literal["premium", "standard"]
    target_region: Optional[str] = None
    target_service: Optional[str] = None
    generated_at: datetime
    candidates: List[PolicyCandidate]


class UsageRecordInput(BackboneP2Model):
    exit_node: str = Field(min_length=1, max_length=128)
    bytes_in: int = Field(ge=0)
    bytes_out: int = Field(ge=0)
    connections: int = Field(ge=0)
    entry_id: str = Field(min_length=1, max_length=64)

    @field_validator("exit_node", "entry_id", mode="before")
    @classmethod
    def _clean_names(cls, value: object) -> str:
        return _strip_required(value)


class UsageIngestRequest(BackboneP2Model):
    batch_id: str = Field(min_length=1, max_length=128)
    date_utc: Optional[str] = None
    records: List[UsageRecordInput] = Field(min_length=1, max_length=500)

    @field_validator("batch_id", mode="before")
    @classmethod
    def _clean_batch_id(cls, value: object) -> str:
        return _strip_required(value)

    @field_validator("date_utc", mode="before")
    @classmethod
    def _check_date_utc(cls, value: object) -> Optional[str]:
        if value is None:
            return None
        return validate_date_utc(value if isinstance(value, str) else str(value))


class UsageIngestResponse(BackboneP2Model):
    batch_id: str
    accepted: int
    duplicate: bool


class ExitUsageRow(BackboneP2Model):
    date_utc: str
    exit_node: str
    entry_id: str
    bytes_in: int
    bytes_out: int
    connections: int
    updated_at: datetime


class UsageSummaryResponse(BackboneP2Model):
    date_utc: str
    total_bytes_in: int
    total_bytes_out: int
    total_connections: int
    rows: List[ExitUsageRow]


class ReconcileEntrySummary(BackboneP2Model):
    entry_id: str
    bytes_in: int
    bytes_out: int
    total_bytes: int
    connections: int


class ReconcileExitSummary(BackboneP2Model):
    exit_node: str
    ingress_bytes_in: int
    ingress_bytes_out: int
    ingress_total_bytes: int
    exit_bytes_in: int
    exit_bytes_out: int
    exit_total_bytes: int
    drift_bytes: int
    drift_ratio: float


class ReconcileResponse(BackboneP2Model):
    date_utc: str
    reconcile_scope: str = "backbone"
    ingress_bytes_in: int
    ingress_bytes_out: int
    ingress_total_bytes: int
    exit_bytes_in: int
    exit_bytes_out: int
    exit_total_bytes: int
    non_backbone_gateway_bytes: int = 0
    direct_exit_ingress_bytes: int = 0
    drift_bytes: int
    drift_ratio: float
    drift_threshold: float
    alert: bool
    by_entry: List[ReconcileEntrySummary]
    by_exit: List[ReconcileExitSummary]
