"""
POST /events/ingest — accepts batches of up to 500 events.
Idempotent by event_id. Partial success on malformed events.
"""
from __future__ import annotations

from typing import Any

import structlog
from fastapi import APIRouter, Depends, Request
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

from app.database import get_db, EventRecord
from app.models import IngestResponse, StoreEvent

logger = structlog.get_logger()
router = APIRouter()


@router.post("/ingest", response_model=IngestResponse)
async def ingest_events(request: Request, db: AsyncSession = Depends(get_db)):
    """
    Ingest a batch of structured events.
    Uses raw Request body so we can do per-event validation with partial success.
    Idempotent by event_id. Returns partial success on malformed events.
    """
    try:
        body = await request.json()
    except Exception:
        return IngestResponse(accepted=0, rejected=1, duplicate=0,
                              errors=[{"event_id": "unknown", "error": "invalid JSON body"}])

    raw_events = body.get("events", [])
    if not isinstance(raw_events, list):
        return IngestResponse(accepted=0, rejected=1, duplicate=0,
                              errors=[{"event_id": "unknown", "error": "events must be a list"}])

    accepted = 0
    rejected = 0
    duplicate = 0
    errors = []

    for raw_event in raw_events:
        if not isinstance(raw_event, dict):
            rejected += 1
            errors.append({"event_id": "unknown", "error": "event must be an object"})
            continue

        try:
            event: StoreEvent = StoreEvent.model_validate(raw_event)

            # Check duplicate
            existing = await db.execute(
                select(EventRecord.id).where(EventRecord.event_id == event.event_id)
            )
            if existing.scalar_one_or_none() is not None:
                duplicate += 1
                continue

            record = EventRecord(
                event_id=event.event_id,
                store_id=event.store_id,
                camera_id=event.camera_id,
                visitor_id=event.visitor_id,
                event_type=event.event_type.value,
                timestamp=event.timestamp.replace(tzinfo=None),
                zone_id=event.zone_id,
                dwell_ms=event.dwell_ms,
                is_staff=event.is_staff,
                confidence=event.confidence,
                queue_depth=event.metadata.queue_depth,
                sku_zone=event.metadata.sku_zone,
                session_seq=event.metadata.session_seq,
                group_id=event.metadata.group_id,
                group_size=event.metadata.group_size,
                gender_pred=event.metadata.gender_pred,
                age_bucket=event.metadata.age_bucket,
            )
            db.add(record)
            accepted += 1

        except ValidationError as e:
            rejected += 1
            errors.append({
                "event_id": raw_event.get("event_id", "unknown"),
                "error": str(e),
            })
        except Exception as e:
            rejected += 1
            errors.append({
                "event_id": raw_event.get("event_id", "unknown"),
                "error": f"unexpected: {str(e)}",
            })

    await db.commit()

    logger.info(
        "ingest_complete",
        accepted=accepted,
        rejected=rejected,
        duplicate=duplicate,
        event_count=len(raw_events),
    )

    return IngestResponse(
        accepted=accepted,
        rejected=rejected,
        duplicate=duplicate,
        errors=errors,
    )
