"""
Ad Intelligence Platform — FastAPI application entry point.

Registers:
  - Dashboard REST router  (/api/v1/dashboard/*)
  - Dashboard WebSocket    (/ws/dashboard/live)
  - CORS middleware
  - Global exception handler
  - DB lifespan (engine connect / dispose)
  - Redis / Kafka startup health check + GET /health/infra

Run with:
    uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from typing import AsyncGenerator

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.core.config import settings
from app.core.infra_health import check_all, infra_health_endpoint
from app.core.metrics import install_metrics
from app.db.session import engine, redis_client
from app.api.v1.dashboard import router as dashboard_router
from app.api.v1.aiinsight import router as aiinsight_router
from app.api.v1 import ad_management
from app.api.v1 import audience
from app.websocket.audience_ws import audience_live_ws
from app.api.v1.system_health import router as system_health_router
from app.websocket.dashboard_ws import dashboard_live_ws
from app.websocket.aiinsight_ws import aiinsight_live_ws
from app.websocket.ad_management_ws import ad_management_live_ws
from app.websocket.system_health_ws import system_health_live_ws
from app.api.v1.campaigns import router as campaigns_router
from app.websocket.campaigns_ws import router as campaigns_ws_router
from app.websocket.analytics_ws import router as analytics_ws_router
from app.api.v1.analytics import router as analytics_router
from app.api.v1.auth import router as auth_router
from app.kafka_producer import kafka_event_producer

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO)


# ---------------------------------------------------------------------------
# Lifespan — startup / shutdown hooks
# ---------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """
    Application lifespan context.

    Startup  : verify DB connectivity, warm Redis if configured.
    Shutdown : dispose DB engine, close Kafka producer.
    """
    logger.info("Starting Ad Intelligence Platform …")

    # Verify DB connection on startup
    try:
        async with engine.begin() as conn:
            await conn.run_sync(lambda _: None)
        logger.info("PostgreSQL connection verified.")
    except Exception as exc:
        logger.critical("Cannot connect to PostgreSQL: %s", exc)
        raise

    # ── Redis / Kafka connectivity check (informational, never fatal) ───
    # The API keeps starting even if either service is down; results are
    # logged here and available at GET /health/infra.
    if settings.redis_enabled or settings.kafka_enabled:
        infra = await check_all()
        for name, result in infra.items():
            if result["status"] == "up":
                logger.info("%s connection verified: %s", name.capitalize(), result)
            elif result["status"] == "down":
                logger.warning("%s is enabled but unreachable: %s", name.capitalize(), result.get("error"))
    # ────────────────────────────────────────────────────────────────────
    # Kafka startup — additive, does not block API startup
    async def refresh_infrastructure_metrics() -> None:
        while True:
            try:
                await check_all()
            except Exception:
                logger.debug("Periodic infrastructure metric refresh failed", exc_info=True)
            await asyncio.sleep(30)

    infra_metrics_task = asyncio.create_task(
        refresh_infrastructure_metrics(),
        name="adai-infrastructure-metrics",
    )

    if settings.kafka_enabled:
        try:
            await kafka_event_producer.start()
        except Exception:
            logger.exception(
                "Kafka producer startup failed. API remains available."
            )
    # ── Kafka producer startup stub (activated in a later phase) ────────
    # from app.db.session import kafka_producer
    # await kafka_producer.start()
    # logger.info("Kafka producer started.")
    # ────────────────────────────────────────────────────────────────────
    yield  # application is running

    # Shutdown
    infra_metrics_task.cancel()
    try:
        await infra_metrics_task
    except asyncio.CancelledError:
        pass

    # Kafka shutdown
    try:
        await kafka_event_producer.stop()
    except Exception:
                logger.exception("Kafka producer shutdown failed.")

    logger.info("Shutting down …")
    await engine.dispose()
    
    try:
        await redis_client.aclose()   # release Redis connections (safe if never used)
    except Exception:  # noqa: BLE001
        logger.debug("Redis client close failed", exc_info=True)

    # ── Kafka producer shutdown stub ────────────────────────────────────
    # await kafka_producer.stop()
    # ────────────────────────────────────────────────────────────────────


# ---------------------------------------------------------------------------
# Application factory
# ---------------------------------------------------------------------------

def create_app() -> FastAPI:
    application = FastAPI(
        title="Ad Intelligence Platform API",
        description=(
            "Production API for the AI-Powered Ad Intelligence and CTR "
            "Optimization Platform.  Exposes analytics, fraud signals, "
            "campaign metrics, and a real-time WebSocket feed."
        ),
        version="1.0.0",
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_url="/openapi.json",
        lifespan=lifespan,
    )

    # ── CORS ────────────────────────────────────────────────────────────
    application.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],          # Tighten for production
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # ── Prometheus metrics (GET /metrics) ───────────────────────────────
    install_metrics(application)

    # ── Infrastructure health (Redis / Kafka) ───────────────────────────
    application.add_api_route(
        "/health/infra", infra_health_endpoint, methods=["GET"], tags=["infra"]
    )

    # ── REST routers ────────────────────────────────────────────────────
    application.include_router(dashboard_router, prefix="/api/v1")
    application.include_router(aiinsight_router, prefix="/api/v1")
    application.include_router(ad_management.router, prefix="/api/v1")
    application.include_router(audience.router, prefix="/api/v1")
    application.include_router(system_health_router, prefix="/api/v1")

    # ── WebSocket routes ────────────────────────────────────────────────
    application.add_api_websocket_route("/ws/dashboard/live", dashboard_live_ws)
    application.add_api_websocket_route("/ws/aiinsight/live", aiinsight_live_ws)
    application.add_api_websocket_route("/ws/ad-management/analysis-log", ad_management_live_ws)  
    application.add_api_websocket_route("/ws/audience/live", audience_live_ws)
    application.add_api_websocket_route("/ws/system-health/live", system_health_live_ws)
    application.include_router(campaigns_router, prefix="/api/v1")
    application.include_router(campaigns_ws_router)
    application.include_router(analytics_ws_router)
    application.include_router(analytics_router, prefix="/api/v1")
    application.include_router(auth_router, prefix="/api/v1")


    # ── Global exception handler ─────────────────────────────────────────
    @application.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled exception on %s %s", request.method, request.url)
        return JSONResponse(
            status_code=500,
            content={"detail": "An internal server error occurred."},
        )

    return application


app: FastAPI = create_app()