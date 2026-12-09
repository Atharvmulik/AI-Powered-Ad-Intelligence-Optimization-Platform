"""Canonical v1 schema for AdAI raw events."""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class AdRawEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: str = "1.0"

    event_id: str = Field(min_length=1, max_length=64)
    event_type: str = Field(min_length=1, max_length=64)
    timestamp: datetime

    source: str = "synthetic_generator"

    user_id: str
    session_id: str
    ad_id: str
    campaign_id: int

    clicked: bool = False

    age: int | None = None
    interests: str | None = None
    device: str | None = None
    os: str | None = None
    app: str | None = None
    ip: str | None = None
    channel: str | None = None
    location: str | None = None
    profile_name: str | None = None

    additional_context: dict[str, Any] = Field(default_factory=dict)

    # Optional fields from your existing inference pipeline
    ctr_result: dict[str, Any] | None = None
    fraud_result: dict[str, Any] | None = None
    recommendation_result: dict[str, Any] | None = None

    recommendation_explanation: str | None = None

    click_probability: float | None = None
    fraud_probability: float | None = None
    recommendation_score: float | None = None
    inference_latency_ms: float | None = None

    @classmethod
    def from_synthetic_event(cls, event: Any) -> "AdRawEvent":
        return cls.model_validate(event.as_dict())