"""
GET /stores/{store_id}/funnel
Conversion funnel: Entry → Zone Visit → Billing Queue → Purchase
Session is the unit. Re-entries must not double-count a visitor.
"""
from __future__ import annotations

from datetime import datetime, timedelta

import structlog
from fastapi import APIRouter, Depends
from sqlalchemy import func, select, and_, distinct
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db, EventRecord
from app.models import FunnelResponse, FunnelStage

logger = structlog.get_logger()
router = APIRouter()


@router.get("/{store_id}/funnel", response_model=FunnelResponse)
async def get_funnel(
    store_id: str,
    window_hours: int = 24,
    db: AsyncSession = Depends(get_db),
):
    """
    Compute conversion funnel. Uses visitor_id as the session unit.
    REENTRY events do NOT create a new visitor_id, so re-entries
    are naturally deduplicated here.
    """
    now = datetime.utcnow()
    window_start = now - timedelta(hours=window_hours)

    base = and_(
        EventRecord.store_id == store_id,
        EventRecord.timestamp >= window_start,
        EventRecord.is_staff == False,
    )

    async def distinct_visitors(event_type: str) -> int:
        q = await db.execute(
            select(func.count(func.distinct(EventRecord.visitor_id))).where(
                and_(base, EventRecord.event_type == event_type)
            )
        )
        return q.scalar_one() or 0

    # Stage counts
    entries = await distinct_visitors("ENTRY")
    zone_visitors_q = await db.execute(
        select(func.count(func.distinct(EventRecord.visitor_id))).where(
            and_(
                base,
                EventRecord.event_type.in_(["ZONE_ENTER", "ZONE_DWELL"]),
            )
        )
    )
    zone_visitors = zone_visitors_q.scalar_one() or 0

    billing_q = await db.execute(
        select(func.count(func.distinct(EventRecord.visitor_id))).where(
            and_(
                base,
                EventRecord.event_type.in_(
                    ["BILLING_QUEUE_JOIN", "BILLING_QUEUE_ABANDON"]
                ),
            )
        )
    )
    billing_visitors = billing_q.scalar_one() or 0

    # "Purchased" = entered billing and did NOT abandon
    purchase_q = await db.execute(
        select(func.count(func.distinct(EventRecord.visitor_id))).where(
            and_(base, EventRecord.event_type == "BILLING_QUEUE_JOIN")
        )
    )
    billing_joined = purchase_q.scalar_one() or 0

    abandon_q = await db.execute(
        select(func.count(func.distinct(EventRecord.visitor_id))).where(
            and_(base, EventRecord.event_type == "BILLING_QUEUE_ABANDON")
        )
    )
    abandoned = abandon_q.scalar_one() or 0
    purchased = max(0, billing_joined - abandoned)

    def drop_off(current: int, previous: int) -> float:
        if previous == 0:
            return 0.0
        return round((1 - current / previous) * 100, 2)

    stages = [
        FunnelStage(stage="ENTRY", count=entries, drop_off_pct=0.0),
        FunnelStage(
            stage="ZONE_VISIT",
            count=zone_visitors,
            drop_off_pct=drop_off(zone_visitors, entries),
        ),
        FunnelStage(
            stage="BILLING_QUEUE",
            count=billing_visitors,
            drop_off_pct=drop_off(billing_visitors, zone_visitors),
        ),
        FunnelStage(
            stage="PURCHASE",
            count=purchased,
            drop_off_pct=drop_off(purchased, billing_visitors),
        ),
    ]

    logger.info("funnel_computed", store_id=store_id, entries=entries, purchased=purchased)

    return FunnelResponse(store_id=store_id, stages=stages, total_sessions=entries)
