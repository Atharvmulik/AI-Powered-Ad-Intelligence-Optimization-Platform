"""Redis-backed, low-latency projection of durable Kafka prediction events.

Kafka remains the durable source. Redis counters and recent events are an
expiring/evictable dashboard projection; Pub/Sub is notification-only.
"""
from __future__ import annotations

import json
import logging
import time
from typing import Any

from app.db.session import redis_client
from app.event_bus import REALTIME_UPDATES_CHANNEL, aiinsight_event_bus
from app.schemas.realtime_updates import RealtimeEventUpdate

logger = logging.getLogger(__name__)

COUNTERS_KEY = "adai:realtime:v1:counters"
RECENT_KEY = "adai:realtime:v1:recent"
RATE_KEY = "adai:realtime:v1:rate"
RECENT_LIMIT = 100
RATE_WINDOW_MS = 10_000
DEDUPE_TTL_SECONDS = 7 * 24 * 60 * 60
FRAUD_THRESHOLD = 0.50

# The dedupe check and all projection updates are atomic. If Pub/Sub fails
# after this script succeeds, Kafka redelivery will not double-count, but the
# event can still be published on the next attempt.
_RECORD_EVENT_LUA = r"""
local first = redis.call('SET', KEYS[4], '1', 'NX', 'EX', ARGV[1])
if first then
  redis.call('HINCRBY', KEYS[1], 'total_events', 1)
  redis.call('HINCRBY', KEYS[1], 'predictions', 1)
  if ARGV[4] == '1' then redis.call('HINCRBY', KEYS[1], 'clicks', 1) end
  if ARGV[5] == '1' then redis.call('HINCRBY', KEYS[1], 'fraud_detected', 1) end
  if ARGV[6] ~= '' then
    redis.call('HINCRBYFLOAT', KEYS[1], 'click_probability_sum', ARGV[6])
    redis.call('HINCRBY', KEYS[1], 'click_probability_count', 1)
  end
  redis.call('LPUSH', KEYS[2], ARGV[2])
  redis.call('LTRIM', KEYS[2], 0, tonumber(ARGV[7]) - 1)
  redis.call('ZADD', KEYS[3], ARGV[3], ARGV[8])
end
redis.call('ZREMRANGEBYSCORE', KEYS[3], '-inf', ARGV[3] - tonumber(ARGV[9]))
local total = redis.call('HGET', KEYS[1], 'total_events') or '0'
local clicks = redis.call('HGET', KEYS[1], 'clicks') or '0'
local fraud = redis.call('HGET', KEYS[1], 'fraud_detected') or '0'
local predictions = redis.call('HGET', KEYS[1], 'predictions') or '0'
local sum = tonumber(redis.call('HGET', KEYS[1], 'click_probability_sum') or '0')
local count = tonumber(redis.call('HGET', KEYS[1], 'click_probability_count') or '0')
local avg = 0
if count > 0 then avg = sum / count end
local eps = redis.call('ZCARD', KEYS[3]) / (tonumber(ARGV[9]) / 1000)
return {first and 1 or 0, total, clicks, fraud, predictions, tostring(avg), tostring(eps)}
"""


class RealtimeUpdatesService:
    def __init__(self, redis=None, event_bus=None) -> None:
        self.redis = redis or redis_client
        self.event_bus = event_bus or aiinsight_event_bus

    @staticmethod
    def _normalize_prediction(payload: dict[str, Any]) -> dict[str, Any]:
        event = payload.get("event") or {}
        if not isinstance(event, dict):
            event = {}
        event_id = str(payload.get("event_id") or event.get("event_id") or "").strip()
        if not event_id:
            raise ValueError("prediction event is missing event_id")
        click_probability = payload.get("click_probability")
        fraud_probability = payload.get("fraud_probability")
        try:
            click_probability = float(click_probability) if click_probability is not None else None
            fraud_probability = float(fraud_probability) if fraud_probability is not None else 0.0
        except (TypeError, ValueError) as exc:
            raise ValueError("prediction probabilities must be numeric") from exc
        if click_probability is not None and not 0 <= click_probability <= 1:
            raise ValueError("click_probability must be between 0 and 1")
        if not 0 <= fraud_probability <= 1:
            raise ValueError("fraud_probability must be between 0 and 1")
        return {
            "event_id": event_id,
            "timestamp": payload.get("timestamp") or event.get("timestamp"),
            "event_type": event.get("event_type") or "prediction",
            "user_id": event.get("user_id"),
            "ad_id": event.get("ad_id"),
            "campaign_id": event.get("campaign_id"),
            "ip_address": event.get("ip"),
            "profile_name": event.get("profile_name"),
            "clicked": bool(event.get("clicked", False)),
            "click_probability": click_probability,
            "fraud_probability": fraud_probability,
            "recommendation_score": payload.get("recommendation_score"),
            "inference_latency_ms": payload.get("inference_latency_ms"),
            "fraud_detected": fraud_probability >= FRAUD_THRESHOLD,
            "fraud_category": (
                "Bot Farm" if event.get("profile_name") == "suspicious_high_frequency" else "Fake Traffic"
            ),
            "fraud_status": "Blocked" if fraud_probability >= 0.80 else "Pending",
            "fraud_severity": (
                "CRITICAL" if fraud_probability >= 0.90 else "HIGH" if fraud_probability >= 0.70 else "LOW"
            ),
        }

    async def process_prediction(self, payload: dict[str, Any]) -> dict[str, Any]:
        event = self._normalize_prediction(payload)
        now_ms = int(time.time() * 1000)
        event_json = json.dumps(event, separators=(",", ":"), default=str)
        click_value = "" if event["click_probability"] is None else str(event["click_probability"])
        result = await self.redis.eval(
            _RECORD_EVENT_LUA,
            4,
            COUNTERS_KEY,
            RECENT_KEY,
            RATE_KEY,
            f"{COUNTERS_KEY}:event:{event['event_id']}",
            DEDUPE_TTL_SECONDS,
            event_json,
            now_ms,
            1 if event["clicked"] else 0,
            1 if event["fraud_detected"] else 0,
            click_value,
            RECENT_LIMIT,
            event["event_id"],
            RATE_WINDOW_MS,
        )
        metrics = {
            "total_events": int(result[1]),
            "clicks": int(result[2]),
            "fraud_detected": int(result[3]),
            "predictions": int(result[4]),
            "average_predicted_ctr": float(result[5]),
            "events_per_second": float(result[6]),
        }
        fraud_alert = None
        if event["fraud_detected"]:
            fraud_alert = {
                "ip_address": event.get("ip_address") or "unknown",
                "fraud_score": event["fraud_probability"],
                "fraud_category": event["fraud_category"],
                "status": event["fraud_status"],
                "severity": event["fraud_severity"],
                "timestamp": event["timestamp"] or now_ms,
            }
        update = {
            "type": "ad_event_update",
            "event": event,
            "fraud_alert": fraud_alert,
            "metrics": metrics,
            "timestamp": event["timestamp"] or now_ms,
            "deduplicated": not bool(int(result[0])),
        }
        # Require Redis for this cross-process channel. Local in-process
        # fallback is intentionally not accepted as successful delivery.
        validated_update = RealtimeEventUpdate.model_validate(update).model_dump(mode="json")
        await self.event_bus.publish(
            validated_update,
            channel=REALTIME_UPDATES_CHANNEL,
            require_redis=True,
        )
        return validated_update

    async def get_snapshot(self) -> dict[str, Any]:
        counters = await self.redis.hgetall(COUNTERS_KEY)
        recent_raw = await self.redis.lrange(RECENT_KEY, 0, RECENT_LIMIT - 1)
        now_ms = int(time.time() * 1000)
        await self.redis.zremrangebyscore(RATE_KEY, "-inf", now_ms - RATE_WINDOW_MS)
        rate_count = await self.redis.zcard(RATE_KEY)
        probability_sum = float(counters.get("click_probability_sum", 0) or 0)
        probability_count = int(counters.get("click_probability_count", 0) or 0)
        recent = []
        for item in recent_raw:
            try:
                recent.append(json.loads(item))
            except (TypeError, ValueError):
                logger.warning("Ignoring malformed recent-event cache entry")
        return {
            "total_events": int(counters.get("total_events", 0) or 0),
            "clicks": int(counters.get("clicks", 0) or 0),
            "fraud_detected": int(counters.get("fraud_detected", 0) or 0),
            "predictions": int(counters.get("predictions", 0) or 0),
            "average_predicted_ctr": probability_sum / probability_count if probability_count else 0.0,
            "events_per_second": rate_count / (RATE_WINDOW_MS / 1000),
            "recent_events": recent,
            "source": "redis_ephemeral_projection",
        }


realtime_updates_service = RealtimeUpdatesService()
