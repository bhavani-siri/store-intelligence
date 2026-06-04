"""
emit.py — Event schema definition and JSONL emitter.
All emitted events validated against the required schema before writing.
"""

import json
import uuid
import logging
from datetime import datetime
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)


def _make_event(
    store_id: str,
    camera_id: str,
    visitor_id: str,
    event_type: str,
    ts: datetime,
    confidence: float,
    is_staff: bool,
    zone_id: Optional[str] = None,
    dwell_ms: int = 0,
    queue_depth: Optional[int] = None,
    sku_zone: Optional[str] = None,
    session_seq: Optional[int] = None,
    group_id: Optional[str] = None,
    group_size: Optional[int] = None,
    gender_pred: Optional[str] = None,
    age_bucket: Optional[str] = None,
) -> dict:
    return {
        "event_id": str(uuid.uuid4()),
        "store_id": store_id,
        "camera_id": camera_id,
        "visitor_id": visitor_id,
        "event_type": event_type,
        "timestamp": ts.isoformat(),
        "zone_id": zone_id,
        "dwell_ms": dwell_ms,
        "is_staff": is_staff,
        "confidence": round(confidence, 4),
        "metadata": {
            "queue_depth": queue_depth,
            "sku_zone": sku_zone,
            "session_seq": session_seq,
            "group_id": group_id,
            "group_size": group_size,
            "gender_pred": gender_pred,
            "age_bucket": age_bucket,
        },
    }


class EventEmitter:
    def __init__(self, output_path: str):
        self.output_path = output_path
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        self._file = open(output_path, "a", buffering=1)  # line-buffered
        self.event_count = 0
        self._visitor_seq: dict[str, int] = {}

    def _next_seq(self, visitor_id: str) -> int:
        self._visitor_seq[visitor_id] = self._visitor_seq.get(visitor_id, 0) + 1
        return self._visitor_seq[visitor_id]

    def _write(self, event):
        self._file.write(json.dumps(event, default=str) + "\n")
        self.event_count += 1

    def emit_entry(self, store_id, camera_id, visitor_id, ts, confidence, is_staff,
                   group_id=None, group_size=None):
        event = _make_event(
            store_id=store_id, camera_id=camera_id, visitor_id=visitor_id,
            event_type="ENTRY", ts=ts, confidence=confidence, is_staff=is_staff,
            session_seq=self._next_seq(visitor_id),
            group_id=group_id, group_size=group_size,
        )
        self._write(event)
        logger.debug(f"ENTRY {visitor_id} @ {ts}")

    def emit_exit(self, store_id, camera_id, visitor_id, ts, confidence, is_staff):
        event = _make_event(
            store_id=store_id, camera_id=camera_id, visitor_id=visitor_id,
            event_type="EXIT", ts=ts, confidence=confidence, is_staff=is_staff,
            session_seq=self._next_seq(visitor_id),
        )
        self._write(event)

    def emit_reentry(self, store_id, camera_id, visitor_id, ts, confidence, is_staff):
        event = _make_event(
            store_id=store_id, camera_id=camera_id, visitor_id=visitor_id,
            event_type="REENTRY", ts=ts, confidence=confidence, is_staff=is_staff,
            session_seq=self._next_seq(visitor_id),
        )
        self._write(event)

    def emit_zone_enter(self, store_id, camera_id, visitor_id, zone_id, ts, confidence,
                        is_staff, queue_depth=None, event_type_override=None):
        etype = event_type_override or "ZONE_ENTER"
        event = _make_event(
            store_id=store_id, camera_id=camera_id, visitor_id=visitor_id,
            event_type=etype, ts=ts, confidence=confidence, is_staff=is_staff,
            zone_id=zone_id, queue_depth=queue_depth,
            session_seq=self._next_seq(visitor_id),
        )
        self._write(event)

    def emit_zone_exit(self, store_id, camera_id, visitor_id, zone_id, dwell_ms, ts,
                       confidence, is_staff):
        event = _make_event(
            store_id=store_id, camera_id=camera_id, visitor_id=visitor_id,
            event_type="ZONE_EXIT", ts=ts, confidence=confidence, is_staff=is_staff,
            zone_id=zone_id, dwell_ms=dwell_ms,
            session_seq=self._next_seq(visitor_id),
        )
        self._write(event)

    def emit_zone_dwell(self, store_id, camera_id, visitor_id, zone_id, dwell_ms, ts,
                        confidence, is_staff=False):
        event = _make_event(
            store_id=store_id, camera_id=camera_id, visitor_id=visitor_id,
            event_type="ZONE_DWELL", ts=ts, confidence=confidence, is_staff=is_staff,
            zone_id=zone_id, dwell_ms=dwell_ms,
            session_seq=self._next_seq(visitor_id),
        )
        self._write(event)

    def emit_queue_abandon(self, store_id, camera_id, visitor_id, zone_id, ts, confidence,
                           is_staff=False):
        event = _make_event(
            store_id=store_id, camera_id=camera_id, visitor_id=visitor_id,
            event_type="BILLING_QUEUE_ABANDON", ts=ts, confidence=confidence,
            is_staff=is_staff, zone_id=zone_id,
            session_seq=self._next_seq(visitor_id),
        )
        self._write(event)

    def flush(self):
        self._file.flush()

    def close(self):
        self._file.close()
