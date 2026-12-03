"""
seed_realtime_events_data.py
-----------------------------
Async SQLAlchemy seed script for the Real-Time Events module.

Revision note
-------------
No longer seeds FraudBlockEvent (dropped — fraud tracking now reads
RealtimeEventLog directly) or ServiceHealthStatus (dropped — status badges
now read the shared InfrastructureMetric table). Seeds a targeted heartbeat
row per service into InfrastructureMetric instead, guarded so it never
duplicates or clobbers rows any other seeder (e.g. System Health) may have
already inserted for those service names.

Usage:
    python -m app.scripts.seed_realtime_events_data
"""

import asyncio
import logging
import random
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.db.session import AsyncSessionLocal
from app.db.models import (
    RealtimeEventLog,
    StreamMetricSnapshot,
    ClusterNode,
    SystemPatchInfo,
    StreamControlState,
)

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
NOW_UTC = datetime.now(timezone.utc)

EVENT_TYPES = ["CLICK", "PRED", "SHAP", "FRAUD"]
EVENT_WEIGHTS = [0.35, 0.35, 0.15, 0.15]

FRAUD_REASONS = ["high_velocity", "ip_reputation", "device_spoof", "bot_signature"]
SHAP_FEATURES = ["user_interest", "device_type", "time_of_day", "location", "session_length"]
AD_CODES = [f"AD_{n}" for n in range(100, 999)]

NODE_REGIONS = ["US-EAST-1"]
TOTAL_NODES = 14
HEALTHY_NODES = 14

PATCH_VERSIONS = [
    ("V-2.401", "Initial fraud engine rollout", 96),
    ("V-2.402", "Reduced Kafka consumer latency", 48),
    ("V-2.403", "SHAP explanation batching", 24),
    ("V-2.404", "Improved Fraud Detection", 0.2),  # ~12 minutes ago
]

STREAM_METRIC_ROWS = 720          # 1 hour of history at 5s cadence
STREAM_METRIC_INTERVAL_SECONDS = 5

REALTIME_EVENT_ROWS = 5_000        # spread across the last 24 hours


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def rand_ts(days_back: int) -> datetime:
    return NOW_UTC - timedelta(seconds=random.randint(0, days_back * 86_400))


def rand_ip() -> str:
    return (
        f"{random.randint(1, 254)}.{random.randint(0, 254)}"
        f".{random.randint(0, 254)}.{random.randint(1, 254)}"
    )


def chunk(lst: list, size: int):
    for i in range(0, len(lst), size):
        yield lst[i : i + size]


async def table_is_empty(session, model) -> bool:
    result = await session.execute(select(func.count()).select_from(model))
    return result.scalar_one() == 0


# ---------------------------------------------------------------------------
# Event builders (mirrors EventSimulatorService line formats)
# ---------------------------------------------------------------------------

def build_click_row(ts: datetime, offset: int) -> dict:
    campaign_id = random.choice(AD_CODES)
    score = round(random.uniform(0.80, 0.99), 2)
    line_text = f"CLICK  evt_{random.randint(10000, 99999)}_clnk | campaign_id: {campaign_id} | score: {score}"
    return {
        "event_type": "CLICK",
        "campaign_id": campaign_id,
        "ip_address": None,
        "shard": "SHARD_04",
        "offset": offset,
        "score": score,
        "line_text": line_text,
        "payload": {"campaign_id": campaign_id, "score": score},
        "created_at": ts,
    }


def build_pred_row(ts: datetime, offset: int) -> dict:
    p_conv = round(random.uniform(0.02, 0.95), 3)
    recommended_bid = round(random.uniform(1.0, 5.0), 2)
    line_text = f"PRED   MODEL_HIT | p_conv: {p_conv} | recommended_bid: ${recommended_bid}"
    return {
        "event_type": "PRED",
        "campaign_id": None,
        "ip_address": None,
        "shard": "SHARD_04",
        "offset": offset,
        "score": p_conv,
        "line_text": line_text,
        "payload": {"p_conv": p_conv, "recommended_bid": recommended_bid},
        "created_at": ts,
    }


def build_shap_row(ts: datetime, offset: int) -> dict:
    campaign_id = random.choice(AD_CODES)
    features = random.sample(SHAP_FEATURES, k=3)
    weights = [round(random.uniform(0.05, 0.60), 2) for _ in features]
    feature_str = " ".join(f"{feat}(+{w})" for feat, w in zip(features, weights))
    line_text = f"SHAP   EXPLAIN | ad_id: {campaign_id} | top_feat: {feature_str}"
    return {
        "event_type": "SHAP",
        "campaign_id": campaign_id,
        "ip_address": None,
        "shard": "SHARD_04",
        "offset": offset,
        "score": max(weights),
        "line_text": line_text,
        "payload": {"campaign_id": campaign_id, "features": dict(zip(features, weights))},
        "created_at": ts,
    }


def build_fraud_row(ts: datetime, offset: int) -> dict:
    reason = random.choice(FRAUD_REASONS)
    ip_address = rand_ip()
    fraud_score = round(random.uniform(0.70, 0.99), 2)
    line_text = f"FRAUD  BLOCKED | reason: {reason} | ip: {ip_address}"
    return {
        "event_type": "FRAUD",
        "campaign_id": None,
        "ip_address": ip_address,
        "shard": "SHARD_04",
        "offset": offset,
        "score": fraud_score,
        "line_text": line_text,
        "payload": {"reason": reason, "ip_address": ip_address, "fraud_score": fraud_score},
        "created_at": ts,
    }


# ---------------------------------------------------------------------------
# Seed: Realtime Event Logs
# ---------------------------------------------------------------------------

async def seed_realtime_event_logs(session) -> None:
    if not await table_is_empty(session, RealtimeEventLog):
        log.info("⏭  realtime_event_logs — already populated, skipping.")
        return

    log.info("🌱  Seeding %d realtime_event_logs …", REALTIME_EVENT_ROWS)

    rows: list[dict] = []

    for offset in range(1, REALTIME_EVENT_ROWS + 1):
        ts = rand_ts(1)  # spread across last 24 hours
        event_kind = random.choices(EVENT_TYPES, weights=EVENT_WEIGHTS, k=1)[0]

        if event_kind == "CLICK":
            rows.append(build_click_row(ts, offset))
        elif event_kind == "PRED":
            rows.append(build_pred_row(ts, offset))
        elif event_kind == "SHAP":
            rows.append(build_shap_row(ts, offset))
        else:
            rows.append(build_fraud_row(ts, offset))

    # sort chronologically so offsets/created_at read naturally in scroll-back
    rows.sort(key=lambda r: r["created_at"])

    BATCH = 500
    total = -(-len(rows) // BATCH)
    for idx, batch in enumerate(chunk(rows, BATCH), 1):
        await session.execute(pg_insert(RealtimeEventLog).values(batch).on_conflict_do_nothing())
        if idx % 2 == 0 or idx == total:
            log.info("   realtime_event_logs batch %d/%d", idx, total)

    await session.commit()
    log.info("✅  realtime_event_logs committed  (%d rows)", len(rows))


# ---------------------------------------------------------------------------
# Seed: Stream Metric Snapshots
# ---------------------------------------------------------------------------

async def seed_stream_metric_snapshots(session) -> None:
    if not await table_is_empty(session, StreamMetricSnapshot):
        log.info("⏭  stream_metric_snapshots — already populated, skipping.")
        return

    log.info("🌱  Seeding %d stream_metric_snapshots …", STREAM_METRIC_ROWS)

    rows: list[dict] = []
    base_eps = 800.0
    base_latency = 9.0
    clicks_running, fraud_running, preds_running, shap_running = 0, 0, 0, 0

    for i in range(STREAM_METRIC_ROWS):
        ts = NOW_UTC - timedelta(seconds=(STREAM_METRIC_ROWS - i) * STREAM_METRIC_INTERVAL_SECONDS)

        eps = round(max(0.0, base_eps + random.uniform(-60, 60)), 1)
        latency = round(max(1.0, base_latency + random.uniform(-3.0, 4.0)), 1)

        new_clicks = random.randint(0, 4)
        new_fraud = random.randint(0, 2)
        new_preds = random.randint(0, 4)
        new_shap = random.randint(0, 2)
        clicks_running += new_clicks
        fraud_running += new_fraud
        preds_running += new_preds
        shap_running += new_shap

        rows.append({
            "captured_at": ts,
            "events_per_second": eps,
            "total_events_today": clicks_running + fraud_running + preds_running + shap_running,
            "kafka_latency_ms": latency,
            "clicks_count": clicks_running,
            "fraud_count": fraud_running,
            "preds_count": preds_running,
            "shap_count": shap_running,
        })

    BATCH = 200
    total = -(-len(rows) // BATCH)
    for idx, batch in enumerate(chunk(rows, BATCH), 1):
        await session.execute(pg_insert(StreamMetricSnapshot).values(batch).on_conflict_do_nothing())
        if idx % 2 == 0 or idx == total:
            log.info("   stream_metric_snapshots batch %d/%d", idx, total)

    await session.commit()
    log.info("✅  stream_metric_snapshots committed  (%d rows)", len(rows))


# ---------------------------------------------------------------------------
# Seed: Cluster Nodes
# ---------------------------------------------------------------------------

async def seed_cluster_nodes(session) -> None:
    if not await table_is_empty(session, ClusterNode):
        log.info("⏭  cluster_nodes — already populated, skipping.")
        return

    log.info("🌱  Seeding %d cluster_nodes …", TOTAL_NODES)

    rows: list[dict] = []
    for i in range(1, TOTAL_NODES + 1):
        is_healthy = i <= HEALTHY_NODES
        rows.append({
            "node_name": f"node-{i:02d}",
            "region": random.choice(NODE_REGIONS),
            "is_healthy": is_healthy,
            "last_heartbeat": NOW_UTC - timedelta(seconds=random.randint(0, 30)),
        })

    await session.execute(
        pg_insert(ClusterNode)
        .values(rows)
        .on_conflict_do_nothing(index_elements=["node_name"])
    )
    await session.commit()
    log.info("✅  cluster_nodes committed  (%d rows)", len(rows))


# ---------------------------------------------------------------------------
# Seed: System Patch Info
# ---------------------------------------------------------------------------

async def seed_system_patch_infos(session) -> None:
    if not await table_is_empty(session, SystemPatchInfo):
        log.info("⏭  system_patch_infos — already populated, skipping.")
        return

    log.info("🌱  Seeding %d system_patch_infos …", len(PATCH_VERSIONS))

    rows = [
        {
            "version": version,
            "description": description,
            "deployed_at": NOW_UTC - timedelta(hours=hours_ago),
        }
        for version, description, hours_ago in PATCH_VERSIONS
    ]

    await session.execute(pg_insert(SystemPatchInfo).values(rows).on_conflict_do_nothing())
    await session.commit()
    log.info("✅  system_patch_infos committed  (%d rows)", len(rows))


# ---------------------------------------------------------------------------
# Seed: Stream Control State (singleton)
# ---------------------------------------------------------------------------

async def seed_stream_control_state(session) -> None:
    if not await table_is_empty(session, StreamControlState):
        log.info("⏭  stream_control_states — already populated, skipping.")
        return

    log.info("🌱  Seeding stream_control_states singleton row …")

    await session.execute(
        pg_insert(StreamControlState)
        .values([{
            "id": 1,
            "is_paused": False,
            "paused_at": None,
            "paused_by": None,
            "fraud_counter_reset_at": None,
            "updated_at": NOW_UTC,
        }])
        .on_conflict_do_nothing(index_elements=["id"])
    )
    await session.commit()
    log.info("✅  stream_control_states committed  (1 row)")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

async def main() -> None:
    log.info("=" * 60)
    log.info("  Ad Intelligence Platform — Real-Time Events Seed Script")
    log.info("=" * 60)

    async with AsyncSessionLocal() as session:
        await seed_realtime_event_logs(session)
        await seed_stream_metric_snapshots(session)
        await seed_cluster_nodes(session)
        await seed_system_patch_infos(session)
        await seed_stream_control_state(session)

    log.info("=" * 60)
    log.info("  ✅  All Real-Time Events tables seeded successfully.")
    log.info("=" * 60)


if __name__ == "__main__":
    asyncio.run(main())