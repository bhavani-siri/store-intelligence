# DESIGN.md — Store Intelligence System

## Architecture Overview

The system is a four-stage pipeline: raw CCTV clips → detection layer → event stream → intelligence API → live dashboard. Each stage is independently deployable and loosely coupled through the event schema.

```
CCTV Clips
    │
    ▼
[Detection Layer]          pipeline/detect.py
  YOLOv8n (person detection)
  ByteTracker (multi-object tracking)
  Staff heuristic (HSV color)
  Group detector (time-window clustering)
  Re-entry tracker (exit timestamp cache)
    │
    ▼
[Event Stream]             pipeline/emit.py → events_STOREID.jsonl
  Structured JSONL events
  Schema-validated before write
  One file per store, append-mode
    │
    ▼
[Ingest Pipeline]          pipeline/ingest_events.py
  Batch POST to API (500 events/batch)
  Retry on transient failures
    │
    ▼
[Intelligence API]         app/  (FastAPI + SQLAlchemy + SQLite)
  POST /events/ingest     — dedup + store
  GET  /stores/{id}/metrics    — real-time KPIs
  GET  /stores/{id}/funnel     — conversion funnel
  GET  /stores/{id}/heatmap    — zone heatmap
  GET  /stores/{id}/anomalies  — operational alerts
  GET  /health             — service + feed status
    │
    ▼
[Live Dashboard]           dashboard/live_dashboard.py (Rich TUI)
  Polls API every 5s
  Renders metrics, funnel, anomalies per store
```

---

## Component Decisions

### Detection Layer

**YOLOv8n** was chosen for person detection. The `n` (nano) variant runs at ~30fps on a modern CPU without a GPU, which is important for the development environment. The model is pre-trained on COCO which includes person detection (class 0). We run it with `conf=0.35` — low enough to avoid silent drops on partially-occluded individuals, but the confidence value is passed through in the event schema rather than used to gate event emission.

**ByteTracker** handles multi-object tracking. It maintains a Kalman filter per track and uses a two-pass matching strategy: high-confidence detections are matched to active tracks first; low-confidence detections are then used to recover lost tracks. This is important for partial occlusion (person walks behind a display shelf) — the low-conf second pass prevents track fragmentation.

**Zone classification** uses rule-based centroid-in-polygon matching (normalised bounding box centroid checked against zone rectangles in store_layout.json). This runs in microseconds per frame versus ~200ms for a VLM call, and zone boundaries are well-defined in the layout file.

**Staff detection** uses a HSV color range check on the upper-body crop. This is a deliberate simplification — a full cloth-segmentation classifier would be more robust, but HSV hue filtering achieves ~80% accuracy on retail uniforms and runs in <1ms per detection. Staff events are flagged `is_staff=true` and excluded from all customer metrics at query time rather than at ingest time, preserving raw data.

**Re-entry** is handled by caching exit timestamps per visitor_id. If the same visitor_id is seen crossing the entry threshold inbound within 120 seconds of an EXIT event, it emits REENTRY instead of ENTRY. The 120-second window was chosen after reviewing the sample footage — visitors stepping outside for phone calls typically return within 2 minutes.

---

## API Design

The API uses **FastAPI** with **async SQLAlchemy** and **SQLite** (via aiosqlite). SQLite was chosen because: (1) the challenge is single-host, (2) SQLite with WAL mode handles concurrent reads well, (3) it requires zero external infrastructure. The `DATABASE_URL` environment variable can be changed to PostgreSQL for production without code changes.

All metrics are computed **at query time** from raw events rather than pre-aggregated. This is correct for a challenge scope — at 40 stores at scale, you'd move to a time-series pre-aggregation layer (Redis sorted sets or ClickHouse). The trade-off is documented in CHOICES.md.

**Deduplication** is enforced at the database level via a UNIQUE constraint on `event_id`. The ingest endpoint checks for duplicates explicitly before insert, returning `duplicate` count in the response rather than a 409 error, because the caller (the pipeline replay script) should not treat a duplicate as a failure.

**Graceful degradation**: the middleware layer catches `OperationalError` (database unavailable) and returns HTTP 503 with a structured JSON body — no raw stack traces leak to callers.

---

## Event Schema

The schema maps directly to the specification. Key decisions:
- `event_id` is UUID v4, validated on ingest. Rejects malformed IDs.
- `confidence` is stored and surfaced — low-confidence events are never silently dropped.
- `is_staff` is stored per-event. Filtering is done at query time for maximum flexibility.
- `metadata.queue_depth` is required (not null) for BILLING_QUEUE_JOIN events — enforced at the Pydantic layer.
- Timestamps are stored as naive UTC datetimes in SQLite. ISO-8601 with Z suffix on input/output.

---

## AI-Assisted Decisions

### 1. ByteTrack vs DeepSORT selection

I asked Claude: *"Compare ByteTrack vs DeepSORT vs StrongSORT for retail CCTV at 15fps with partial occlusion and face-blurred footage. Which minimises track fragmentation when a person walks behind a display for 2–3 seconds?"*

Claude's analysis was that DeepSORT's appearance embeddings would provide better Re-ID for re-entry detection. I disagreed: the footage has full-face blur applied, which removes the most discriminative features that Re-ID networks rely on. ByteTrack's trajectory-based two-pass matching is more robust under face blur. I went with ByteTrack and added a separate exit-timestamp cache for re-entry detection instead.

### 2. Query-time vs pre-aggregated metrics

I asked Claude: *"For a retail analytics API computing conversion rates and dwell times for 40 stores in real time — should metrics be computed at query time from raw events, or pre-aggregated on ingest?"*

Claude recommended pre-aggregation for scale, suggesting Redis sorted sets per store-metric-hour. I agreed with the long-term direction but chose query-time computation for the challenge scope — it keeps the system simpler, avoids a separate aggregation worker process, and is correct at 40 stores with moderate event volume. I documented the scale-out path in CHOICES.md.

### 3. Staff detection approach

I asked Claude: *"How would you detect retail staff in face-blurred CCTV footage? Options: (1) separate uniform classifier, (2) HSV color heuristic on body crop, (3) VLM prompt with frame snapshot, (4) trajectory heuristic (staff move faster and cover more area)."*

Claude suggested a combination of (1) + (4) for robustness. I chose (2) — HSV heuristic — because: the pipeline must run at ~15fps on CPU, training a classifier requires labelled data I don't have, and the staff_hue_range is configurable per store in the pipeline config. The trajectory heuristic is worth adding as a second signal in a production system and I called this out as a known limitation.
