# CHOICES.md — Three Key Architectural Decisions

## Decision 1: Detection Model — YOLOv8n

### Options Considered

| Model | Pros | Cons |
|---|---|---|
| YOLOv8n | Fast on CPU, easy to use, COCO pre-trained (person=class 0), active community | Slightly lower mAP than larger variants |
| YOLOv8m/l | Higher accuracy | 3–8x slower, needs GPU for real-time |
| RT-DETR | State-of-the-art accuracy | Significantly slower on CPU, less mature tooling |
| MediaPipe | Very fast | Designed for single-person; poor multi-person tracking in crowds |
| GPT-4V / Claude Vision | Excellent reasoning about scene context | ~500ms/frame latency — unusable at 15fps; cost at scale |

### What AI Suggested

When I asked Claude to compare options, it highlighted RT-DETR's better handling of occluded persons and suggested using a VLM (GPT-4V) for zone classification as a fallback when rule-based centroid matching is ambiguous. For the primary detection model, it suggested YOLOv8m as a middle ground between speed and accuracy.

### What I Chose and Why

**YOLOv8n** for detection + rule-based zone classification.

The `n` variant runs at ~30fps on a 4-core CPU without a GPU, which matters for the development environment and keeps the Docker container lightweight. For the zone classification decision: the store_layout.json file provides explicit zone boundaries in normalised coordinates — there is no ambiguity to resolve with a VLM. Spending 500ms/frame on a VLM call when a polygon lookup takes 0.01ms is an engineering anti-pattern here.

On the partial occlusion cases: YOLOv8n degrades gracefully (lowers confidence rather than failing silently) and ByteTracker's second association pass recovers most occluded tracks. A production upgrade path would be YOLOv8m + a lightweight Re-ID network (OSNet) once GPU infrastructure is available.

**I disagreed with AI on the VLM suggestion for zone classification**: the cost/latency trade-off makes no sense when the zone definitions are already structured data in a JSON file. The VLM suggestion would be valid only if the footage had no zone layout definition and you needed to infer zones from visual cues.

---

## Decision 2: Event Schema Design

### Options Considered

**Option A — Flat schema**: All fields at top level. Simple to query, verbose for optional fields.

**Option B — Nested metadata** (chosen): Core identity fields flat, optional/event-type-specific fields in a `metadata` object.

**Option C — Event-type-specific schemas**: Separate Pydantic model per event type. Maximum type safety, but complex routing logic and harder to batch-ingest generically.

### What AI Suggested

Claude recommended Option C (event-type-specific schemas) for maximum type safety, arguing that a ZONE_DWELL event and an ENTRY event have almost no fields in common and mixing them in one schema leads to many nullable fields. It also suggested using a discriminated union in Pydantic v2.

### What I Chose and Why

**Option B — nested metadata** matching the specification schema exactly.

The discriminated union approach (Option C) is elegant but adds significant complexity to the ingestion endpoint — you'd need to route incoming events to the correct parser before storing. For a challenge where the schema is pre-defined in the problem statement, the nested metadata approach is the correct choice: it matches the spec exactly, keeps the ingest endpoint simple (one Pydantic model, one validation path), and still enforces type-specific rules via Pydantic `@model_validator` (e.g., zone_id is required for ZONE_ENTER; queue_depth is required for BILLING_QUEUE_JOIN).

The trade-off is nullable fields. This is acceptable: nullable fields are stored as NULL in SQLite and excluded from aggregations automatically.

**Key schema choice**: `is_staff` is stored per-event and filtered at query time, not at ingest time. This preserves the full data for audit and retrospective analysis, and means we can adjust staff identification logic without reprocessing events.

---

## Decision 3: API Architecture — Query-Time vs Pre-Aggregated Metrics

### Options Considered

**Option A — Query-time computation** (chosen): `GET /metrics` runs SQL aggregations (COUNT DISTINCT, AVG, etc.) against the raw events table on every request.

**Option B — Pre-aggregated on ingest**: On `POST /events/ingest`, update Redis counters (HSET store:metrics:visitors, INCR, etc.) so GET reads are O(1).

**Option C — Materialized views**: A background worker refreshes per-store metric snapshots every 60 seconds. GET reads from the snapshot table.

### What AI Suggested

Claude recommended Option B (pre-aggregated Redis counters) for production scale, pointing out that at 40 stores with continuous event streams, query-time `COUNT DISTINCT` on a growing events table would become slow within days. It sketched a Redis schema using sorted sets (ZADD store:visitors:STORE_BLR_002 timestamp visitor_id) to support both real-time counts and deduplication.

### What I Chose and Why

**Option A — Query-time computation** for the challenge.

I agreed with Claude's scale analysis — at 40 live stores sending events at ~1 event/second each, the events table grows to ~3.5M rows/day and unindexed COUNT DISTINCT becomes expensive. However, for the challenge scope, query-time computation is correct because:

1. The event volume is finite (batch processing of clips, not continuous streams).
2. It keeps the system to two containers (API + Redis) instead of three (API + Redis + aggregation worker).
3. Correctness is higher — pre-aggregation has eventual-consistency edge cases around deduplication at the exact moment of ingestion.
4. Composite indexes on `(store_id, timestamp)` and `(store_id, event_type, timestamp)` keep query time under 50ms at the challenge's event volume.

**Scale-out path I would take in production**: Add a Redis pre-aggregation layer. On ingest, increment per-store HyperLogLog counters (for approximate unique visitor counts) and exact ZADD sets for conversion events. Metrics endpoint reads from Redis first, falls back to SQL if Redis is unavailable. Background reconciliation job refreshes Redis from SQL every 5 minutes. This gives sub-millisecond reads at scale while maintaining correctness.

**I agreed with AI's concern** and called it out explicitly: if this system went to production unchanged, the first thing to break at 40 stores would be the `COUNT DISTINCT visitor_id` query — it cannot use an index efficiently and would require a full table scan. That's the answer to follow-up question 3 ("at 40 live stores, what is the first thing that breaks?").
