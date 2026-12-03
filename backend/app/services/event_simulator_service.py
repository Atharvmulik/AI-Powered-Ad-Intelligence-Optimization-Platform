"""
app/services/event_simulator_service.py

EventSimulatorService — stands in for the Kafka consumer group described in
the PRD (Layer 3/4) until the real Apache Kafka streaming pipeline (Phase 4)
is wired up.

Revision note
-------------
FRAUD events now write a single RealtimeEventLog row only (reason,
ip_address, fraud_score carried in `payload`) — the separate
FraudBlockEvent table was dropped, so there is no longer a two-table
commit to keep atomic. The in-memory `_fraud_blocked_today` counter is
zeroed automatically whenever it detects StreamControlState's
fraud_counter_reset_at has advanced (checked on the same cached cadence
as the pause flag), so the WS metrics_tick stays consistent with the
non-destructive REST reset.

Kafka-ready
-----------
When the real Kafka consumer group is introduced, only _run_event_loop()'s
event-generation body needs to change to `async for msg in consumer: ...`
— persistence, counters, snapshotting, and broadcast all stay identical.
"""

from __future__ import annotations

import asyncio
import logging
import random
from collections import deque
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Deque, Optional

from sqlalchemy import select

from app.db.session import AsyncSessionLocal
from app.schemas.realtime_events import MetricsTickPayload, RealtimeEventPayload, RealtimeEventStreamMessage

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Module constants
# ---------------------------------------------------------------------------

_EVENT_TYPES = ["CLICK", "PRED", "SHAP", "FRAUD"]
_EVENT_WEIGHTS = [0.35, 0.35, 0.15, 0.15]

_MIN_EVENT_INTERVAL_SECONDS = 0.3
_MAX_EVENT_INTERVAL_SECONDS = 1.0

_SNAPSHOT_INTERVAL_SECONDS = 2.0
_CONTROL_CHECK_TTL_SECONDS = 1.0

_KAFKA_LATENCY_MIN_MS = 2.0
_KAFKA_LATENCY_MAX_MS = 15.0

_SHARD_NAME = "SHARD_04"
_STREAM_CONTROL_SINGLETON_ID = 1

_AD_CODES = [f"AD_{n}" for n in range(100, 999)]
_FRAUD_REASONS = ["high_velocity", "ip_reputation", "device_spoof", "bot_signature"]
_SHAP_FEATURES = ["user_interest", "device_type", "time_of_day", "location", "session_length"]


# ---------------------------------------------------------------------------
# Lazy model imports — SimpleNamespace (attribute access), never a
# positional tuple.
# ---------------------------------------------------------------------------

def _models() -> SimpleNamespace:
    """Return ORM model classes at call time to avoid circular imports."""
    from app.db.models import (  # noqa: PLC0415
        RealtimeEventLog,
        StreamControlState,
        StreamMetricSnapshot,
    )
    return SimpleNamespace(
        RealtimeEventLog=RealtimeEventLog,
        StreamControlState=StreamControlState,
        StreamMetricSnapshot=StreamMetricSnapshot,
    )


def _get_manager():
    """Return the ConnectionManager singleton at call time (avoids circular import)."""
    from app.websocket.realtime_events_ws import manager  # noqa: PLC0415
    return manager


# ---------------------------------------------------------------------------
# EventSimulatorService
# ---------------------------------------------------------------------------

class EventSimulatorService:
    """
    Background event generator + rolling-counter tracker for the
    Real-Time Events module.

    This class is safe to use as a module-level singleton — all mutable
    state is only ever touched from the event-loop thread.
    """

    def __init__(self) -> None:
        self._running: bool = False
        self._event_task: Optional[asyncio.Task] = None  # type: ignore[type-arg]
        self._snapshot_task: Optional[asyncio.Task] = None  # type: ignore[type-arg]

        self._offset: int = 0
        self._event_timestamps: Deque[float] = deque(maxlen=2000)

        self._day: datetime = datetime.now(timezone.utc).date()
        self._total_events_today: int = 0
        self._fraud_blocked_today: int = 0
        self._clicks_count: int = 0
        self._fraud_count: int = 0
        self._preds_count: int = 0
        self._shap_count: int = 0

        self._kafka_latency_ms: float = round(random.uniform(_KAFKA_LATENCY_MIN_MS, _KAFKA_LATENCY_MAX_MS), 1)

        # Cached control state, refreshed at most once per
        # _CONTROL_CHECK_TTL_SECONDS so we don't open a DB session on
        # every single event tick.
        self._paused_cache: bool = False
        self._fraud_reset_at_seen: Optional[datetime] = None
        self._control_cache_checked_at: float = 0.0

    # ------------------------------------------------------------------
    # Lifecycle — start / stop
    # ------------------------------------------------------------------

    def start(self) -> None:
        """
        Start the background event-generation and snapshot tasks.

        Idempotent — calling start() while already running is a no-op.
        Intended to be called once from the FastAPI lifespan startup hook.
        """
        if self._running:
            logger.info("EventSimulatorService already running; start() ignored.")
            return

        self._running = True
        self._event_task = asyncio.create_task(self._run_event_loop(), name="event-simulator-events")
        self._snapshot_task = asyncio.create_task(self._run_snapshot_loop(), name="event-simulator-snapshots")
        logger.info("EventSimulatorService started.")

    async def stop(self) -> None:
        """
        Stop the background tasks cleanly.

        Intended to be called once from the FastAPI lifespan shutdown hook,
        before the DB engine is disposed (both tasks still write to the DB).
        """
        self._running = False

        for task in (self._event_task, self._snapshot_task):
            if task and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

        self._event_task = None
        self._snapshot_task = None
        logger.info("EventSimulatorService stopped.")

    # ------------------------------------------------------------------
    # Control state awareness  (TTL-cached to limit DB session churn)
    # ------------------------------------------------------------------

    async def _refresh_control_cache(self) -> bool:
        """
        Refresh the cached pause flag and fraud-reset baseline from
        StreamControlState, at most once per _CONTROL_CHECK_TTL_SECONDS.

        If a newer fraud_counter_reset_at is observed than last seen, the
        in-memory _fraud_blocked_today counter is zeroed so the WS
        metrics_tick stays consistent with the non-destructive REST reset.

        Returns
        -------
        bool
            Whether the stream is currently paused.
        """
        loop = asyncio.get_running_loop()
        now_mono = loop.time()

        if (now_mono - self._control_cache_checked_at) < _CONTROL_CHECK_TTL_SECONDS:
            return self._paused_cache

        m = _models()
        async with AsyncSessionLocal() as session:
            result = await session.execute(
                select(m.StreamControlState).where(m.StreamControlState.id == _STREAM_CONTROL_SINGLETON_ID)
            )
            state = result.scalar_one_or_none()

            self._paused_cache = bool(state.is_paused) if state else False

            reset_at = state.fraud_counter_reset_at if state else None
            if reset_at is not None and reset_at != self._fraud_reset_at_seen:
                self._fraud_reset_at_seen = reset_at
                self._fraud_blocked_today = 0

            self._control_cache_checked_at = now_mono
            return self._paused_cache

    # ------------------------------------------------------------------
    # Daily counter rollover
    # ------------------------------------------------------------------

    def _maybe_roll_day(self) -> None:
        today = datetime.now(timezone.utc).date()
        if today != self._day:
            self._day = today
            self._total_events_today = 0
            self._fraud_blocked_today = 0
            self._clicks_count = 0
            self._fraud_count = 0
            self._preds_count = 0
            self._shap_count = 0

    # ------------------------------------------------------------------
    # Rolling events-per-second
    # ------------------------------------------------------------------

    def _record_event_timestamp(self) -> None:
        now = asyncio.get_running_loop().time()
        self._event_timestamps.append(now)
        one_second_ago = now - 1.0
        while self._event_timestamps and self._event_timestamps[0] < one_second_ago:
            self._event_timestamps.popleft()

    def _current_events_per_second(self) -> float:
        return float(len(self._event_timestamps))

    # ------------------------------------------------------------------
    # Event generation
    # ------------------------------------------------------------------

    def _build_click_event(self) -> tuple[str, Optional[str], float, str, dict]:
        campaign_id = random.choice(_AD_CODES)
        score = round(random.uniform(0.80, 0.99), 2)
        line_text = f"CLICK  evt_{random.randint(10000, 99999)}_clnk | campaign_id: {campaign_id} | score: {score}"
        payload = {"campaign_id": campaign_id, "score": score}
        return "CLICK", campaign_id, score, line_text, payload

    def _build_fraud_event(self) -> tuple[str, Optional[str], float, str, dict]:
        reason = random.choice(_FRAUD_REASONS)
        ip_address = (
            f"{random.randint(1, 254)}.{random.randint(0, 254)}"
            f".{random.randint(0, 254)}.{random.randint(1, 254)}"
        )
        fraud_score = round(random.uniform(0.70, 0.99), 2)
        line_text = f"FRAUD  BLOCKED | reason: {reason} | ip: {ip_address}"
        payload = {"reason": reason, "ip_address": ip_address, "fraud_score": fraud_score}
        return "FRAUD", None, fraud_score, line_text, payload

    def _build_pred_event(self) -> tuple[str, Optional[str], float, str, dict]:
        p_conv = round(random.uniform(0.02, 0.95), 3)
        recommended_bid = round(random.uniform(1.0, 5.0), 2)
        line_text = f"PRED   MODEL_HIT | p_conv: {p_conv} | recommended_bid: ${recommended_bid}"
        payload = {"p_conv": p_conv, "recommended_bid": recommended_bid}
        return "PRED", None, p_conv, line_text, payload

    def _build_shap_event(self) -> tuple[str, Optional[str], float, str, dict]:
        campaign_id = random.choice(_AD_CODES)
        features = random.sample(_SHAP_FEATURES, k=3)
        weights = [round(random.uniform(0.05, 0.60), 2) for _ in features]
        feature_str = " ".join(f"{feat}(+{w})" for feat, w in zip(features, weights))
        top_weight = max(weights)
        line_text = f"SHAP   EXPLAIN | ad_id: {campaign_id} | top_feat: {feature_str}"
        payload = {"campaign_id": campaign_id, "features": dict(zip(features, weights))}
        return "SHAP", campaign_id, top_weight, line_text, payload

    async def _generate_and_persist_event(self) -> None:
        """Generate one simulated event, persist it, update counters, and broadcast it."""
        event_kind = random.choices(_EVENT_TYPES, weights=_EVENT_WEIGHTS, k=1)[0]
        self._offset += 1
        now = datetime.now(timezone.utc)

        m = _models()

        if event_kind == "CLICK":
            event_type, campaign_id, score, line_text, payload = self._build_click_event()
            ip_address = None
            self._clicks_count += 1
        elif event_kind == "FRAUD":
            event_type, campaign_id, score, line_text, payload = self._build_fraud_event()
            ip_address = payload["ip_address"]
            self._fraud_count += 1
            self._fraud_blocked_today += 1
        elif event_kind == "PRED":
            event_type, campaign_id, score, line_text, payload = self._build_pred_event()
            ip_address = None
            self._preds_count += 1
        else:  # SHAP
            event_type, campaign_id, score, line_text, payload = self._build_shap_event()
            ip_address = None
            self._shap_count += 1

        self._total_events_today += 1
        self._record_event_timestamp()

        # occasionally drift the simulated Kafka latency
        if random.random() < 0.2:
            self._kafka_latency_ms = round(random.uniform(_KAFKA_LATENCY_MIN_MS, _KAFKA_LATENCY_MAX_MS), 1)

        async with AsyncSessionLocal() as session:
            event_log = m.RealtimeEventLog(
                event_type=event_type,
                campaign_id=campaign_id,
                ip_address=ip_address,
                shard=_SHARD_NAME,
                offset=self._offset,
                score=score,
                line_text=line_text,
                payload=payload,
                created_at=now,
            )
            session.add(event_log)
            await session.commit()

        # broadcast to all connected clients
        event_payload = RealtimeEventPayload(
            ts=now.strftime("%H:%M:%S"),
            kind=event_type,
            line=line_text,
            campaign_id=campaign_id,
        )
        message = RealtimeEventStreamMessage(data=event_payload)
        await _get_manager().broadcast(message.model_dump(mode="json"))

    # ------------------------------------------------------------------
    # Background loops
    # ------------------------------------------------------------------

    async def _run_event_loop(self) -> None:
        """
        Main event-generation loop. Skips generation entirely while the
        stream is paused (checked via the TTL-cached _refresh_control_cache()).
        """
        while self._running:
            try:
                self._maybe_roll_day()
                paused = await self._refresh_control_cache()
                if not paused:
                    await self._generate_and_persist_event()
            except asyncio.CancelledError:
                logger.debug("Event simulator loop cancelled.")
                break
            except Exception as exc:
                logger.exception("Event simulator loop error: %s", exc)

            await asyncio.sleep(random.uniform(_MIN_EVENT_INTERVAL_SECONDS, _MAX_EVENT_INTERVAL_SECONDS))

    async def _run_snapshot_loop(self) -> None:
        """
        Periodically persist a StreamMetricSnapshot row so REST reads have
        durable rolling-metric history to query (summary cards, latency
        chart, distribution panel).
        """
        m = _models()

        while self._running:
            try:
                async with AsyncSessionLocal() as session:
                    snapshot = m.StreamMetricSnapshot(
                        captured_at=datetime.now(timezone.utc),
                        events_per_second=self._current_events_per_second(),
                        total_events_today=self._total_events_today,
                        kafka_latency_ms=self._kafka_latency_ms,
                        clicks_count=self._clicks_count,
                        fraud_count=self._fraud_count,
                        preds_count=self._preds_count,
                        shap_count=self._shap_count,
                    )
                    session.add(snapshot)
                    await session.commit()
            except asyncio.CancelledError:
                logger.debug("Snapshot loop cancelled.")
                break
            except Exception as exc:
                logger.exception("Snapshot loop error: %s", exc)

            await asyncio.sleep(_SNAPSHOT_INTERVAL_SECONDS)

    # ------------------------------------------------------------------
    # In-memory read accessor  (used by ConnectionManager per-client push loop)
    # ------------------------------------------------------------------

    def get_metrics_tick_payload(self) -> MetricsTickPayload:
        """
        Return the current rolling counters as a MetricsTickPayload,
        read entirely from memory (no DB access) so it is cheap to call
        from every connected client's push loop every 2 seconds.
        """
        return MetricsTickPayload(
            events_per_second=self._current_events_per_second(),
            kafka_latency_ms=self._kafka_latency_ms,
            total_events_today=self._total_events_today,
            fraud_blocked_today=self._fraud_blocked_today,
        )


# Module-level singleton — import this in the FastAPI lifespan hook to
# call simulator.start() / await simulator.stop(), and from
# realtime_events_ws.py's push loop to read live counters.
simulator = EventSimulatorService()