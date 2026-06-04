"""
GET /health — service status, last event timestamp per store,
STALE_FEED warning if >10 min lag.
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta

import structlog
from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db, EventRecord, check_db_health
from app.models import HealthResponse, StoreHealth

logger = structlog.get_logger()
router = APIRouter()

_START_TIME = time.time()
STALE_FEED_MINUTES = 10


@router.get("/health", response_model=HealthResponse)
async def get_health(db: AsyncSession = Depends(get_db)):
    db_ok = await check_db_health()
    uptime = round(time.time() - _START_TIME, 1)

    # Get last event timestamp per store
    q = await db.execute(
        select(
            EventRecord.store_id,
            func.max(EventRecord.timestamp).label("last_event"),
        ).group_by(EventRecord.store_id)
    )
    rows = q.all()

    now = datetime.utcnow()
    stores: list[StoreHealth] = []
    for row in rows:
        lag = None
        feed_status = "OK"
        if row.last_event:
            lag = round((now - row.last_event).total_seconds() / 60, 1)
            if lag > STALE_FEED_MINUTES:
                feed_status = "STALE_FEED"
        stores.append(
            StoreHealth(
                store_id=row.store_id,
                status="healthy" if db_ok else "degraded",
                last_event_timestamp=row.last_event,
                feed_status=feed_status,
                lag_minutes=lag,
            )
        )

    overall = "healthy" if db_ok else "degraded"
    return HealthResponse(status=overall, stores=stores, uptime_seconds=uptime)
