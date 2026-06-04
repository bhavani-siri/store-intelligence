"""
Store Intelligence API — main entrypoint.
Structured logging, trace IDs, graceful DB degradation.
"""
import time
import uuid
import logging
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from app.database import init_db, check_db_health
from app.routers import events, metrics, funnel, heatmap, anomalies, health

# ── Structured logging setup ─────────────────────────────────────────────────
structlog.configure(
    processors=[
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
        structlog.processors.JSONRenderer(),
    ],
    wrapper_class=structlog.stdlib.BoundLogger,
    context_class=dict,
    logger_factory=structlog.stdlib.LoggerFactory(),
)
logger = structlog.get_logger()


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("api_starting")
    await init_db()
    logger.info("startup", action="db_ready")
    yield
    logger.info("shutdown", action="api_stopping")


app = FastAPI(
    title="Store Intelligence API",
    version="1.0.0",
    description="Real-time retail store analytics from CCTV event streams",
    lifespan=lifespan,
)


# ── Request logging middleware ────────────────────────────────────────────────
@app.middleware("http")
async def logging_middleware(request: Request, call_next):
    trace_id = request.headers.get("X-Trace-ID", str(uuid.uuid4()))
    store_id = request.path_params.get("store_id", None)
    start = time.perf_counter()

    try:
        response: Response = await call_next(request)
        latency_ms = round((time.perf_counter() - start) * 1000, 2)
        logger.info(
            "request",
            trace_id=trace_id,
            store_id=store_id,
            method=request.method,
            endpoint=str(request.url.path),
            status_code=response.status_code,
            latency_ms=latency_ms,
        )
        response.headers["X-Trace-ID"] = trace_id
        return response
    except Exception as exc:
        latency_ms = round((time.perf_counter() - start) * 1000, 2)
        logger.error(
            "request_error",
            trace_id=trace_id,
            endpoint=str(request.url.path),
            latency_ms=latency_ms,
            error=str(exc),
        )
        return JSONResponse(
            status_code=500,
            content={"error": "internal_server_error", "trace_id": trace_id},
        )


# ── DB unavailable handler ────────────────────────────────────────────────────
@app.exception_handler(Exception)
async def db_exception_handler(request: Request, exc: Exception):
    if "OperationalError" in type(exc).__name__ or "DatabaseError" in type(exc).__name__:
        return JSONResponse(
            status_code=503,
            content={
                "error": "service_unavailable",
                "detail": "Database unavailable. Try again shortly.",
            },
        )
    raise exc


# ── Routers ──────────────────────────────────────────────────────────────────
app.include_router(events.router, prefix="/events", tags=["Events"])
app.include_router(metrics.router, prefix="/stores", tags=["Metrics"])
app.include_router(funnel.router, prefix="/stores", tags=["Funnel"])
app.include_router(heatmap.router, prefix="/stores", tags=["Heatmap"])
app.include_router(anomalies.router, prefix="/stores", tags=["Anomalies"])
app.include_router(health.router, tags=["Health"])
