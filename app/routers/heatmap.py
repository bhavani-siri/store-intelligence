"""
GET /stores/{store_id}/heatmap
Zone visit frequency + avg dwell, normalised 0–100.
Includes data_confidence flag if fewer than 20 sessions in window.
"""
from __future__ import annotations

from datetime import datetime, timedelta

import structlog
from fastapi import APIRouter, Depends
from sqlalchemy import func, select, and_
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db, EventRecord
from app.models import HeatmapResponse, HeatmapZone

logger = structlog.get_logger()
router = APIRouter()

MIN_SESSIONS_FOR_CONFIDENCE = 20


@router.get("/{store_id}/heatmap", response_model=HeatmapResponse)
async def get_heatmap(
    store_id: str,
    window_hours: int = 24,
    db: AsyncSession = Depends(get_db),
):
    now = datetime.utcnow()
    window_start = now - timedelta(hours=window_hours)

    # Total unique sessions for confidence check
    session_q = await db.execute(
        select(func.count(func.distinct(EventRecord.visitor_id))).where(
            and_(
                EventRecord.store_id == store_id,
                EventRecord.timestamp >= window_start,
                EventRecord.is_staff == False,
                EventRecord.event_type == "ENTRY",
            )
        )
    )
    total_sessions = session_q.scalar_one() or 0
    high_confidence = total_sessions >= MIN_SESSIONS_FOR_CONFIDENCE

    # Zone stats
    zone_q = await db.execute(
        select(
            EventRecord.zone_id,
            func.count(func.distinct(EventRecord.visitor_id)).label("visit_count"),
            func.avg(EventRecord.dwell_ms).label("avg_dwell"),
        )
        .where(
            and_(
                EventRecord.store_id == store_id,
                EventRecord.timestamp >= window_start,
                EventRecord.is_staff == False,
                EventRecord.zone_id.isnot(None),
                EventRecord.event_type.in_(["ZONE_ENTER", "ZONE_DWELL"]),
            )
        )
        .group_by(EventRecord.zone_id)
    )
    rows = zone_q.all()

    if not rows:
        return HeatmapResponse(store_id=store_id, zones=[])

    max_visits = max(r.visit_count for r in rows) or 1

    zones = [
        HeatmapZone(
            zone_id=row.zone_id,
            visit_frequency=row.visit_count,
            avg_dwell_ms=round(row.avg_dwell or 0, 1),
            normalised_score=round((row.visit_count / max_visits) * 100, 1),
            data_confidence=high_confidence,
        )
        for row in rows
    ]

    zones.sort(key=lambda z: z.normalised_score, reverse=True)

    return HeatmapResponse(store_id=store_id, zones=zones)
