"""
GET /stores/{store_id}/anomalies
Detects: queue spike, conversion drop vs 7-day avg, dead zone.
Severity: INFO / WARN / CRITICAL. Includes suggested_action per anomaly.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import List

import structlog
from fastapi import APIRouter, Depends
from sqlalchemy import func, select, and_
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db, EventRecord
from app.models import AnomalyResponse, Anomaly, AnomalySeverity

logger = structlog.get_logger()
router = APIRouter()

QUEUE_SPIKE_THRESHOLD = 5         # queue depth >= 5 → WARN
QUEUE_CRITICAL_THRESHOLD = 10     # queue depth >= 10 → CRITICAL
CONVERSION_DROP_WARN = 0.20       # 20% drop vs 7-day avg → WARN
CONVERSION_DROP_CRITICAL = 0.40   # 40% drop → CRITICAL
DEAD_ZONE_MINUTES = 30            # no visits in 30 min → INFO


@router.get("/{store_id}/anomalies", response_model=AnomalyResponse)
async def get_anomalies(
    store_id: str,
    db: AsyncSession = Depends(get_db),
):
    now = datetime.utcnow()
    anomalies: List[Anomaly] = []

    # ── 1. Queue spike ────────────────────────────────────────────────────────
    q = await db.execute(
        select(EventRecord.queue_depth)
        .where(
            and_(
                EventRecord.store_id == store_id,
                EventRecord.event_type == "BILLING_QUEUE_JOIN",
                EventRecord.queue_depth.isnot(None),
                EventRecord.timestamp >= now - timedelta(minutes=15),
            )
        )
        .order_by(EventRecord.timestamp.desc())
        .limit(1)
    )
    latest_depth = q.scalar_one_or_none()
    if latest_depth is not None:
        if latest_depth >= QUEUE_CRITICAL_THRESHOLD:
            anomalies.append(
                Anomaly(
                    anomaly_type="BILLING_QUEUE_SPIKE",
                    severity=AnomalySeverity.CRITICAL,
                    description=f"Billing queue depth is {latest_depth}. Critical congestion.",
                    suggested_action="Open additional billing counters immediately or call supervisor.",
                    detected_at=now,
                    store_id=store_id,
                    metadata={"queue_depth": latest_depth},
                )
            )
        elif latest_depth >= QUEUE_SPIKE_THRESHOLD:
            anomalies.append(
                Anomaly(
                    anomaly_type="BILLING_QUEUE_SPIKE",
                    severity=AnomalySeverity.WARN,
                    description=f"Billing queue depth is {latest_depth}. Above normal threshold.",
                    suggested_action="Consider opening a second billing counter or redirecting staff.",
                    detected_at=now,
                    store_id=store_id,
                    metadata={"queue_depth": latest_depth},
                )
            )

    # ── 2. Conversion drop vs 7-day average ───────────────────────────────────
    async def get_conversion(start: datetime, end: datetime) -> float:
        visitors_q = await db.execute(
            select(func.count(func.distinct(EventRecord.visitor_id))).where(
                and_(
                    EventRecord.store_id == store_id,
                    EventRecord.event_type == "ENTRY",
                    EventRecord.is_staff == False,
                    EventRecord.timestamp >= start,
                    EventRecord.timestamp < end,
                )
            )
        )
        visitors = visitors_q.scalar_one() or 0
        if visitors == 0:
            return 0.0
        billing_q = await db.execute(
            select(func.count(func.distinct(EventRecord.visitor_id))).where(
                and_(
                    EventRecord.store_id == store_id,
                    EventRecord.event_type == "BILLING_QUEUE_JOIN",
                    EventRecord.is_staff == False,
                    EventRecord.timestamp >= start,
                    EventRecord.timestamp < end,
                )
            )
        )
        abandon_q = await db.execute(
            select(func.count(func.distinct(EventRecord.visitor_id))).where(
                and_(
                    EventRecord.store_id == store_id,
                    EventRecord.event_type == "BILLING_QUEUE_ABANDON",
                    EventRecord.is_staff == False,
                    EventRecord.timestamp >= start,
                    EventRecord.timestamp < end,
                )
            )
        )
        billing = billing_q.scalar_one() or 0
        abandon = abandon_q.scalar_one() or 0
        converted = max(0, billing - abandon)
        return converted / visitors

    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    today_conversion = await get_conversion(today_start, now)
    week_start = now - timedelta(days=7)
    week_conversion = await get_conversion(week_start, today_start)

    if week_conversion > 0:
        drop = (week_conversion - today_conversion) / week_conversion
        if drop >= CONVERSION_DROP_CRITICAL:
            anomalies.append(
                Anomaly(
                    anomaly_type="CONVERSION_DROP",
                    severity=AnomalySeverity.CRITICAL,
                    description=(
                        f"Today's conversion rate ({today_conversion:.1%}) is "
                        f"{drop:.0%} below the 7-day average ({week_conversion:.1%})."
                    ),
                    suggested_action="Escalate to store manager. Review staff deployment and promotions.",
                    detected_at=now,
                    store_id=store_id,
                    metadata={
                        "today_conversion": today_conversion,
                        "week_avg_conversion": week_conversion,
                        "drop_pct": round(drop * 100, 1),
                    },
                )
            )
        elif drop >= CONVERSION_DROP_WARN:
            anomalies.append(
                Anomaly(
                    anomaly_type="CONVERSION_DROP",
                    severity=AnomalySeverity.WARN,
                    description=(
                        f"Today's conversion rate ({today_conversion:.1%}) is "
                        f"{drop:.0%} below the 7-day average ({week_conversion:.1%})."
                    ),
                    suggested_action="Review active promotions and floor staffing levels.",
                    detected_at=now,
                    store_id=store_id,
                    metadata={
                        "today_conversion": today_conversion,
                        "week_avg_conversion": week_conversion,
                        "drop_pct": round(drop * 100, 1),
                    },
                )
            )

    # ── 3. Dead zone detection ─────────────────────────────────────────────────
    dead_zone_cutoff = now - timedelta(minutes=DEAD_ZONE_MINUTES)
    # Get zones that have had traffic at all today but not in last 30 min
    all_zones_q = await db.execute(
        select(func.distinct(EventRecord.zone_id)).where(
            and_(
                EventRecord.store_id == store_id,
                EventRecord.zone_id.isnot(None),
                EventRecord.is_staff == False,
                EventRecord.timestamp >= today_start,
            )
        )
    )
    all_zones = [r[0] for r in all_zones_q.all()]

    for zone in all_zones:
        recent_q = await db.execute(
            select(func.count(EventRecord.id)).where(
                and_(
                    EventRecord.store_id == store_id,
                    EventRecord.zone_id == zone,
                    EventRecord.is_staff == False,
                    EventRecord.timestamp >= dead_zone_cutoff,
                )
            )
        )
        recent_count = recent_q.scalar_one() or 0
        if recent_count == 0:
            anomalies.append(
                Anomaly(
                    anomaly_type="DEAD_ZONE",
                    severity=AnomalySeverity.INFO,
                    description=f"Zone '{zone}' has had no visitor activity in the last {DEAD_ZONE_MINUTES} minutes.",
                    suggested_action=f"Check if zone '{zone}' is properly stocked and accessible.",
                    detected_at=now,
                    store_id=store_id,
                    metadata={"zone_id": zone, "idle_minutes": DEAD_ZONE_MINUTES},
                )
            )

    logger.info("anomalies_checked", store_id=store_id, anomaly_count=len(anomalies))
    return AnomalyResponse(store_id=store_id, anomalies=anomalies)
