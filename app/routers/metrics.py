"""
GET /stores/{store_id}/metrics
Real-time: unique visitors, conversion rate, avg dwell per zone,
queue depth, abandonment rate.

Conversion rate: BILLING_QUEUE_JOIN minus BILLING_QUEUE_ABANDON (event-based).
For full POS correlation, use pipeline/pos_correlation.py.
Excludes is_staff=true. Handles zero-purchase stores (returns 0.0).
"""
from __future__ import annotations

from datetime import datetime, timedelta

import structlog
from fastapi import APIRouter, Depends
from sqlalchemy import func, select, and_
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db, EventRecord
from app.models import StoreMetrics, ZoneDwellStat

logger = structlog.get_logger()
router = APIRouter()


@router.get("/{store_id}/metrics", response_model=StoreMetrics)
async def get_store_metrics(
    store_id: str,
    window_hours: int = 24,
    db: AsyncSession = Depends(get_db),
):
    now = datetime.utcnow()
    window_start = now - timedelta(hours=window_hours)
    window_end = now + timedelta(hours=1)

    base_filter = and_(
        EventRecord.store_id == store_id,
        EventRecord.timestamp >= window_start,
        EventRecord.timestamp <= window_end,
        EventRecord.is_staff == False,
    )

    visitors_q = await db.execute(
        select(func.count(func.distinct(EventRecord.visitor_id))).where(
            and_(base_filter, EventRecord.event_type == "ENTRY")
        )
    )
    unique_visitors = visitors_q.scalar_one() or 0

    billing_join_q = await db.execute(
        select(func.count(func.distinct(EventRecord.visitor_id))).where(
            and_(base_filter, EventRecord.event_type == "BILLING_QUEUE_JOIN")
        )
    )
    billing_visitors = billing_join_q.scalar_one() or 0

    abandon_q = await db.execute(
        select(func.count(func.distinct(EventRecord.visitor_id))).where(
            and_(base_filter, EventRecord.event_type == "BILLING_QUEUE_ABANDON")
        )
    )
    abandoned_visitors = abandon_q.scalar_one() or 0

    converted = max(0, billing_visitors - abandoned_visitors)
    conversion_rate = round(converted / unique_visitors, 4) if unique_visitors > 0 else 0.0
    abandonment_rate = (
        round(abandoned_visitors / billing_visitors, 4) if billing_visitors > 0 else 0.0
    )

    dwell_q = await db.execute(
        select(
            EventRecord.zone_id,
            func.avg(EventRecord.dwell_ms).label("avg_dwell"),
            func.count(EventRecord.id).label("visit_count"),
        )
        .where(
            and_(
                base_filter,
                EventRecord.event_type == "ZONE_DWELL",
                EventRecord.zone_id.isnot(None),
            )
        )
        .group_by(EventRecord.zone_id)
    )
    zone_rows = dwell_q.all()
    avg_dwell_per_zone = [
        ZoneDwellStat(
            zone_id=row.zone_id,
            avg_dwell_ms=round(row.avg_dwell or 0, 1),
            visit_count=row.visit_count,
        )
        for row in zone_rows
    ]

    queue_q = await db.execute(
        select(EventRecord.queue_depth)
        .where(
            and_(
                EventRecord.store_id == store_id,
                EventRecord.event_type == "BILLING_QUEUE_JOIN",
                EventRecord.queue_depth.isnot(None),
                EventRecord.timestamp >= window_start,
                EventRecord.timestamp <= window_end,
            )
        )
        .order_by(EventRecord.timestamp.desc())
        .limit(1)
    )
    queue_depth = queue_q.scalar_one_or_none() or 0

    logger.info(
        "metrics_computed",
        store_id=store_id,
        unique_visitors=unique_visitors,
        conversion_rate=conversion_rate,
        queue_depth=queue_depth,
    )

    return StoreMetrics(
        store_id=store_id,
        unique_visitors=unique_visitors,
        conversion_rate=conversion_rate,
        avg_dwell_per_zone=avg_dwell_per_zone,
        queue_depth=queue_depth,
        abandonment_rate=abandonment_rate,
        window_start=window_start,
        window_end=now,
    )
