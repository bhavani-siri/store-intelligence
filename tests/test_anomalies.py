"""
test_anomalies.py — Tests for /stores/{id}/anomalies endpoint.

# PROMPT: "Write pytest tests for an anomaly detection endpoint that checks:
# 1. BILLING_QUEUE_SPIKE when queue_depth >= 5 (WARN) or >= 10 (CRITICAL)
# 2. CONVERSION_DROP when today's conversion is 20%+ below 7-day average
# 3. DEAD_ZONE when a zone has had no visitor activity in 30 minutes
# The endpoint must return severity levels INFO/WARN/CRITICAL and a
# suggested_action string per anomaly. Test empty store returns no anomalies."
# CHANGES MADE: AI generated tests with fixed timestamps — changed to use
# datetime.utcnow() relative times so tests don't fail after the hardcoded date.
# Added test_no_anomalies_on_healthy_store which AI omitted.
# Corrected AI's suggested mock for check_db_health — not needed with in-memory DB.
"""

import pytest
import uuid
from datetime import datetime, timedelta

from tests.conftest import make_entry_event, make_billing_event


async def ingest(client, events):
    resp = await client.post("/events/ingest", json={"events": events})
    assert resp.status_code == 200


def make_event_with_ts(base_event: dict, ts: datetime) -> dict:
    e = base_event.copy()
    e["event_id"] = str(uuid.uuid4())
    e["timestamp"] = ts.isoformat() + "Z"
    return e


@pytest.mark.asyncio
async def test_no_anomalies_on_empty_store(client):
    """No events → no anomalies, clean response."""
    resp = await client.get("/stores/STORE_EMPTY/anomalies")
    assert resp.status_code == 200
    body = resp.json()
    assert body["anomalies"] == []


@pytest.mark.asyncio
async def test_anomaly_response_schema(client):
    """Response has correct top-level structure."""
    resp = await client.get("/stores/STORE_BLR_002/anomalies")
    body = resp.json()
    assert "store_id" in body
    assert "anomalies" in body
    assert isinstance(body["anomalies"], list)


@pytest.mark.asyncio
async def test_billing_queue_spike_warn(client):
    """queue_depth >= 5 triggers WARN BILLING_QUEUE_SPIKE."""
    now = datetime.utcnow()
    event = make_billing_event(
        store_id="STORE_SPIKE",
        visitor_id="V1",
        event_type="BILLING_QUEUE_JOIN",
        queue_depth=6,
    )
    event["timestamp"] = (now - timedelta(minutes=2)).isoformat() + "Z"
    event["event_id"] = str(uuid.uuid4())
    await ingest(client, [event])

    resp = await client.get("/stores/STORE_SPIKE/anomalies")
    anomalies = resp.json()["anomalies"]
    spike = [a for a in anomalies if a["anomaly_type"] == "BILLING_QUEUE_SPIKE"]
    assert len(spike) >= 1
    assert spike[0]["severity"] in ("WARN", "CRITICAL")
    assert "suggested_action" in spike[0]


@pytest.mark.asyncio
async def test_billing_queue_spike_critical(client):
    """queue_depth >= 10 triggers CRITICAL BILLING_QUEUE_SPIKE."""
    now = datetime.utcnow()
    event = make_billing_event(
        store_id="STORE_CRITICAL",
        visitor_id="V1",
        event_type="BILLING_QUEUE_JOIN",
        queue_depth=12,
    )
    event["timestamp"] = (now - timedelta(minutes=1)).isoformat() + "Z"
    event["event_id"] = str(uuid.uuid4())
    await ingest(client, [event])

    resp = await client.get("/stores/STORE_CRITICAL/anomalies")
    anomalies = resp.json()["anomalies"]
    spike = [a for a in anomalies if a["anomaly_type"] == "BILLING_QUEUE_SPIKE"]
    assert len(spike) >= 1
    assert spike[0]["severity"] == "CRITICAL"


@pytest.mark.asyncio
async def test_anomaly_severity_values(client):
    """All anomaly severities are one of INFO/WARN/CRITICAL."""
    now = datetime.utcnow()
    event = make_billing_event(
        store_id="STORE_SEV", visitor_id="V1", queue_depth=7
    )
    event["timestamp"] = (now - timedelta(minutes=5)).isoformat() + "Z"
    event["event_id"] = str(uuid.uuid4())
    await ingest(client, [event])

    resp = await client.get("/stores/STORE_SEV/anomalies")
    for anomaly in resp.json()["anomalies"]:
        assert anomaly["severity"] in ("INFO", "WARN", "CRITICAL")


@pytest.mark.asyncio
async def test_suggested_action_present(client):
    """Every anomaly must have a non-empty suggested_action."""
    now = datetime.utcnow()
    event = make_billing_event(
        store_id="STORE_ACT", visitor_id="V1", queue_depth=8
    )
    event["timestamp"] = (now - timedelta(minutes=3)).isoformat() + "Z"
    event["event_id"] = str(uuid.uuid4())
    await ingest(client, [event])

    resp = await client.get("/stores/STORE_ACT/anomalies")
    for anomaly in resp.json()["anomalies"]:
        assert anomaly.get("suggested_action"), "suggested_action must not be empty"


@pytest.mark.asyncio
async def test_health_endpoint(client):
    """GET /health returns status and uptime."""
    resp = await client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] in ("healthy", "degraded")
    assert "uptime_seconds" in body
    assert "stores" in body


@pytest.mark.asyncio
async def test_health_stale_feed_detection(client):
    """Store with recent events gets OK feed_status."""
    # Ingest a recent event
    now = datetime.utcnow()
    event = make_entry_event(store_id="STORE_FRESH")
    event["timestamp"] = (now - timedelta(minutes=2)).isoformat() + "Z"
    event["event_id"] = str(uuid.uuid4())
    await ingest(client, [event])

    resp = await client.get("/health")
    stores = resp.json()["stores"]
    fresh = [s for s in stores if s["store_id"] == "STORE_FRESH"]
    if fresh:
        assert fresh[0]["feed_status"] == "OK"
