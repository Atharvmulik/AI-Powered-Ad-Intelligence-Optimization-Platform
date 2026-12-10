"""Typed wire contracts for Redis-backed Dashboard real-time updates."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class RealtimeEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: str
    timestamp: str | int | None = None
    event_type: str
    user_id: str | None = None
    ad_id: str | None = None
    campaign_id: int | str | None = None
    ip_address: str | None = None
    profile_name: str | None = None
    clicked: bool = False
    click_probability: float | None = Field(default=None, ge=0, le=1)
    fraud_probability: float = Field(default=0, ge=0, le=1)
    recommendation_score: float | None = None
    inference_latency_ms: float | None = None
    fraud_detected: bool = False
    fraud_category: str | None = None
    fraud_status: str | None = None
    fraud_severity: str | None = None


class RealtimeFraudAlert(BaseModel):
    ip_address: str
    fraud_score: float = Field(ge=0, le=1)
    fraud_category: str
    status: str
    severity: str
    timestamp: str | int


class RealtimeMetrics(BaseModel):
    total_events: int = Field(ge=0)
    clicks: int = Field(ge=0)
    fraud_detected: int = Field(ge=0)
    predictions: int = Field(ge=0)
    average_predicted_ctr: float = Field(ge=0, le=1)
    events_per_second: float = Field(ge=0)


class RealtimeEventUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["ad_event_update"] = "ad_event_update"
    event: RealtimeEvent
    fraud_alert: RealtimeFraudAlert | None = None
    metrics: RealtimeMetrics
    timestamp: str | int
    deduplicated: bool = False
