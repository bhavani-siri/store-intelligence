"""
test_pipeline.py — Tests for event schema validation and ingestion.

# PROMPT: "Write pytest tests for a FastAPI event ingestion endpoint that:
# 1. Accepts batches of up to 500 events validated against a Pydantic schema
# 2. Is idempotent — same event_id ingested twice should count as duplicate not error
# 3. Returns partial success when some events in a batch are malformed
# 4. Rejects events missing required fields like zone_id for ZONE_ENTER
# 5. Handles empty store (zero events) without crashing metrics endpoints
# Cover edge cases: all-staff batch, zero-purchase store, re-entry in same batch"
# CHANGES MADE: Added test_reentry_in_same_batch which AI didn't generate.
# Added explicit check that is_staff=true events are excluded from visitor counts.
# AI generated assert response.status_code == 200 for malformed batch — changed to
# check for partial success structure (accepted < total) since partial failure is expected.
"""

import pytest
import uuid
import pytest_asyncio

from tests.conftest import make_entry_event, make_zone_event, make_billing_event


@pytest.mark.asyncio
async def test_ingest_single_valid_event(client):
    """Basic smoke test: single valid ENTRY event is accepted."""
    event = make_entry_event()
    resp = await client.post("/events/ingest", json={"events": [event]})
    assert resp.status_code == 200
    body = resp.json()
    assert body["accepted"] == 1
    assert body["rejected"] == 0
    assert body["duplicate"] == 0


@pytest.mark.asyncio
async def test_ingest_idempotent(client):
    """Same event_id submitted twice → first accepted, second counted as duplicate."""
    event = make_entry_event()
    resp1 = await client.post("/events/ingest", json={"events": [event]})
    resp2 = await client.post("/events/ingest", json={"events": [event]})
    assert resp1.json()["accepted"] == 1
    assert resp2.json()["duplicate"] == 1
    assert resp2.json()["accepted"] == 0


@pytest.mark.asyncio
async def test_ingest_batch_of_500(client):
    """Boundary test: exactly 500 events in one batch."""
    events = [make_entry_event(visitor_id=f"VIS_{i:04d}") for i in range(500)]
    resp = await client.post("/events/ingest", json={"events": events})
    assert resp.status_code == 200
    assert resp.json()["accepted"] == 500


@pytest.mark.asyncio
async def test_ingest_partial_success_malformed_event(client):
    """Batch with one valid + one malformed event → partial success, not 422."""
    valid = make_entry_event(visitor_id="VIS_GOOD")
    malformed = {
        "event_id": str(uuid.uuid4()),
        "store_id": "STORE_BLR_002",
        # missing camera_id, visitor_id, event_type, timestamp, confidence
    }
    resp = await client.post("/events/ingest", json={"events": [valid, malformed]})
    assert resp.status_code == 200
    body = resp.json()
    assert body["accepted"] == 1
    assert body["rejected"] == 1
    assert len(body["errors"]) == 1


@pytest.mark.asyncio
async def test_ingest_zone_enter_requires_zone_id(client):
    """ZONE_ENTER event without zone_id must be rejected."""
    event = {
        "event_id": str(uuid.uuid4()),
        "store_id": "STORE_BLR_002",
        "camera_id": "CAM_FLOOR_01",
        "visitor_id": "VIS_TEST",
        "event_type": "ZONE_ENTER",
        "timestamp": "2026-03-03T14:22:10Z",
        "zone_id": None,   # ← missing — should fail validation
        "dwell_ms": 0,
        "is_staff": False,
        "confidence": 0.9,
        "metadata": {"queue_depth": None, "sku_zone": None, "session_seq": 1},
    }
    resp = await client.post("/events/ingest", json={"events": [event]})
    assert resp.status_code == 200
    assert resp.json()["rejected"] == 1


@pytest.mark.asyncio
async def test_ingest_billing_queue_join_requires_queue_depth(client):
    """BILLING_QUEUE_JOIN without queue_depth in metadata must be rejected."""
    event = make_billing_event()
    event["metadata"]["queue_depth"] = None  # violates schema rule
    resp = await client.post("/events/ingest", json={"events": [event]})
    assert resp.status_code == 200
    assert resp.json()["rejected"] == 1


@pytest.mark.asyncio
async def test_ingest_all_staff_excluded_from_metrics(client):
    """All-staff batch: metrics endpoint returns 0 unique visitors."""
    events = [
        make_entry_event(visitor_id=f"STAFF_{i}", is_staff=True) for i in range(5)
    ]
    await client.post("/events/ingest", json={"events": events})

    resp = await client.get("/stores/STORE_BLR_002/metrics")
    assert resp.status_code == 200
    assert resp.json()["unique_visitors"] == 0


@pytest.mark.asyncio
async def test_metrics_empty_store_does_not_crash(client):
    """GET /metrics on a store with zero events returns valid zero-state response."""
    resp = await client.get("/stores/STORE_EMPTY_999/metrics")
    assert resp.status_code == 200
    body = resp.json()
    assert body["unique_visitors"] == 0
    assert body["conversion_rate"] == 0.0
    assert body["queue_depth"] == 0


@pytest.mark.asyncio
async def test_reentry_in_same_batch(client):
    """REENTRY event in same batch as ENTRY is accepted and stored."""
    entry = make_entry_event(visitor_id="VIS_REENTRY")
    reentry = {
        **entry,
        "event_id": str(uuid.uuid4()),
        "event_type": "REENTRY",
        "timestamp": "2026-03-03T14:35:00Z",
        "metadata": {"queue_depth": None, "sku_zone": None, "session_seq": 5},
    }
    resp = await client.post("/events/ingest", json={"events": [entry, reentry]})
    assert resp.status_code == 200
    assert resp.json()["accepted"] == 2


@pytest.mark.asyncio
async def test_ingest_invalid_uuid_rejected(client):
    """event_id that is not a valid UUID must be rejected."""
    event = make_entry_event()
    event["event_id"] = "not-a-uuid"
    resp = await client.post("/events/ingest", json={"events": [event]})
    assert resp.status_code == 200
    assert resp.json()["rejected"] == 1


@pytest.mark.asyncio
async def test_ingest_confidence_out_of_range_rejected(client):
    """confidence > 1.0 must be rejected by schema validation."""
    event = make_entry_event(confidence=1.5)
    resp = await client.post("/events/ingest", json={"events": [event]})
    assert resp.status_code == 200
    assert resp.json()["rejected"] == 1
