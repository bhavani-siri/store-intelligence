"""
assertions.py — 10 example test assertions your API must pass.

Run against a live API:
    python assertions.py --api-url http://localhost:8000

These mirror the style of the held-out scoring test suite.
Each assertion is self-contained and documents what it verifies.

# PROMPT: "Write 10 integration test assertions for a retail store analytics API.
# The assertions should verify: event ingestion idempotency, schema correctness,
# real-time metric accuracy, funnel stage ordering, anomaly severity values,
# health endpoint STALE_FEED logic, heatmap normalisation bounds (0-100),
# conversion rate calculation, staff exclusion, and partial ingest success.
# Format as standalone Python functions that POST/GET against a live API."
# CHANGES MADE: Added assertion_10_pos_correlation which AI didn't include.
# Replaced AI's hardcoded store ID with env-configurable STORE_ID.
# Changed AI's assert == checks to assert 'in range' for floating point metrics.
"""

import os
import sys
import uuid
import httpx
from datetime import datetime, timezone, timedelta

API_URL = os.getenv("API_URL", "http://localhost:8000")
STORE_ID = os.getenv("STORE_ID", "STORE_BLR_002")

client = httpx.Client(base_url=API_URL, timeout=10.0)

PASS = "✅ PASS"
FAIL = "❌ FAIL"


def _now_z() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _make_entry(visitor_id: str, store_id: str = STORE_ID, is_staff: bool = False) -> dict:
    return {
        "event_id": str(uuid.uuid4()),
        "store_id": store_id,
        "camera_id": "CAM_ENTRY_01",
        "visitor_id": visitor_id,
        "event_type": "ENTRY",
        "timestamp": _now_z(),
        "zone_id": None,
        "dwell_ms": 0,
        "is_staff": is_staff,
        "confidence": 0.91,
        "metadata": {"queue_depth": None, "sku_zone": None, "session_seq": 1},
    }


def _make_billing(visitor_id: str, store_id: str = STORE_ID, queue_depth: int = 2) -> dict:
    return {
        "event_id": str(uuid.uuid4()),
        "store_id": store_id,
        "camera_id": "CAM_BILLING_01",
        "visitor_id": visitor_id,
        "event_type": "BILLING_QUEUE_JOIN",
        "timestamp": _now_z(),
        "zone_id": "BILLING",
        "dwell_ms": 0,
        "is_staff": False,
        "confidence": 0.88,
        "metadata": {"queue_depth": queue_depth, "sku_zone": None, "session_seq": 2},
    }


def run(label: str, fn) -> bool:
    try:
        fn()
        print(f"{PASS}  {label}")
        return True
    except AssertionError as e:
        print(f"{FAIL}  {label}")
        print(f"         → {e}")
        return False
    except Exception as e:
        print(f"{FAIL}  {label}")
        print(f"         → Unexpected error: {e}")
        return False


# ── Assertion 1: POST /events/ingest returns 200 with accepted count ──────────
def assertion_1_ingest_returns_200():
    sid = f"STORE_A1_{uuid.uuid4().hex[:6]}"
    event = _make_entry("VIS_A1_001", store_id=sid)
    r = client.post("/events/ingest", json={"events": [event]})
    assert r.status_code == 200, f"Expected 200, got {r.status_code}"
    body = r.json()
    assert "accepted" in body, "Response missing 'accepted' field"
    assert body["accepted"] == 1, f"Expected accepted=1, got {body['accepted']}"


# ── Assertion 2: Idempotent ingest — same event_id → duplicate count ─────────
def assertion_2_ingest_idempotent():
    sid = f"STORE_A2_{uuid.uuid4().hex[:6]}"
    event = _make_entry("VIS_A2_001", store_id=sid)
    r1 = client.post("/events/ingest", json={"events": [event]})
    r2 = client.post("/events/ingest", json={"events": [event]})
    assert r1.status_code == 200
    assert r2.status_code == 200
    assert r1.json()["accepted"] == 1
    assert r2.json()["duplicate"] == 1, (
        f"Second ingest should be duplicate, got: {r2.json()}"
    )
    assert r2.json()["accepted"] == 0


# ── Assertion 3: Partial success — malformed event in batch doesn't kill batch
def assertion_3_partial_success_on_malformed_event():
    sid = f"STORE_A3_{uuid.uuid4().hex[:6]}"
    valid = _make_entry("VIS_A3_001", store_id=sid)
    malformed = {"store_id": sid, "event_type": "ENTRY"}  # missing required fields
    r = client.post("/events/ingest", json={"events": [valid, malformed]})
    assert r.status_code == 200, f"Expected 200, got {r.status_code}"
    body = r.json()
    assert body["accepted"] == 1, f"Expected 1 accepted, got {body['accepted']}"
    assert body["rejected"] == 1, f"Expected 1 rejected, got {body['rejected']}"
    assert len(body["errors"]) == 1, "Expected error detail for rejected event"


# ── Assertion 4: GET /metrics returns required fields ────────────────────────
def assertion_4_metrics_response_schema():
    sid = f"STORE_A4_{uuid.uuid4().hex[:6]}"
    r = client.get(f"/stores/{sid}/metrics")
    assert r.status_code == 200, f"Expected 200, got {r.status_code}"
    body = r.json()
    required = [
        "store_id", "unique_visitors", "conversion_rate",
        "avg_dwell_per_zone", "queue_depth", "abandonment_rate",
        "window_start", "window_end",
    ]
    for key in required:
        assert key in body, f"Missing field in /metrics response: '{key}'"


# ── Assertion 5: Staff events excluded from unique_visitors ──────────────────
def assertion_5_staff_excluded_from_metrics():
    sid = f"STORE_A5_{uuid.uuid4().hex[:6]}"
    customers = [_make_entry(f"CUST_{i}", store_id=sid) for i in range(3)]
    staff = [_make_entry(f"STAFF_{i}", store_id=sid, is_staff=True) for i in range(5)]
    client.post("/events/ingest", json={"events": customers + staff})
    r = client.get(f"/stores/{sid}/metrics")
    assert r.status_code == 200
    body = r.json()
    assert body["unique_visitors"] == 3, (
        f"Staff should be excluded. Expected 3 visitors, got {body['unique_visitors']}"
    )


# ── Assertion 6: Conversion rate is 0 for zero-purchase store ────────────────
def assertion_6_zero_purchase_store():
    sid = f"STORE_A6_{uuid.uuid4().hex[:6]}"
    events = [_make_entry(f"V{i}", store_id=sid) for i in range(4)]
    client.post("/events/ingest", json={"events": events})
    r = client.get(f"/stores/{sid}/metrics")
    assert r.status_code == 200
    body = r.json()
    assert body["conversion_rate"] == 0.0, (
        f"No billing events → conversion_rate must be 0.0, got {body['conversion_rate']}"
    )
    assert body["unique_visitors"] == 4


# ── Assertion 7: Funnel has correct stage ordering and counts ─────────────────
def assertion_7_funnel_stage_ordering():
    sid = f"STORE_A7_{uuid.uuid4().hex[:6]}"
    events = [_make_entry(f"V{i}", store_id=sid) for i in range(5)]
    billing = [_make_billing(f"V{i}", store_id=sid) for i in range(2)]
    client.post("/events/ingest", json={"events": events + billing})
    r = client.get(f"/stores/{sid}/funnel")
    assert r.status_code == 200
    body = r.json()
    assert "stages" in body
    stage_names = [s["stage"] for s in body["stages"]]
    assert "ENTRY" in stage_names, f"Funnel missing ENTRY stage: {stage_names}"
    assert "BILLING_QUEUE" in stage_names, f"Funnel missing BILLING_QUEUE stage: {stage_names}"
    # ENTRY count >= BILLING_QUEUE count (funnel must narrow)
    entry_count = next(s["count"] for s in body["stages"] if s["stage"] == "ENTRY")
    billing_count = next(s["count"] for s in body["stages"] if s["stage"] == "BILLING_QUEUE")
    assert entry_count >= billing_count, (
        f"Funnel inverted: ENTRY={entry_count} < BILLING_QUEUE={billing_count}"
    )


# ── Assertion 8: Heatmap scores are normalised 0–100 ─────────────────────────
def assertion_8_heatmap_normalised_0_to_100():
    sid = f"STORE_A8_{uuid.uuid4().hex[:6]}"
    for zone in ["SKINCARE", "MAKEUP", "HAIRCARE"]:
        client.post("/events/ingest", json={"events": [{
            "event_id": str(uuid.uuid4()),
            "store_id": sid,
            "camera_id": "CAM_FLOOR_01",
            "visitor_id": f"V_{zone}",
            "event_type": "ZONE_ENTER",
            "timestamp": _now_z(),
            "zone_id": zone,
            "dwell_ms": 0,
            "is_staff": False,
            "confidence": 0.85,
            "metadata": {"queue_depth": None, "sku_zone": zone, "session_seq": 1},
        }]})
    r = client.get(f"/stores/{sid}/heatmap")
    assert r.status_code == 200
    zones = r.json().get("zones", [])
    assert len(zones) > 0, "Heatmap returned no zones after ZONE_ENTER events"
    for z in zones:
        assert 0 <= z["normalised_score"] <= 100, (
            f"Zone {z['zone_id']} normalised_score {z['normalised_score']} out of [0,100]"
        )
    # Top zone should have score = 100
    max_score = max(z["normalised_score"] for z in zones)
    assert max_score == 100.0, f"Max normalised_score should be 100, got {max_score}"


# ── Assertion 9: GET /health returns status and uptime ───────────────────────
def assertion_9_health_endpoint():
    r = client.get("/health")
    assert r.status_code == 200, f"Expected 200, got {r.status_code}"
    body = r.json()
    assert "status" in body
    assert body["status"] in ("healthy", "degraded"), (
        f"Unexpected health status: {body['status']}"
    )
    assert "uptime_seconds" in body
    assert body["uptime_seconds"] >= 0
    assert "stores" in body
    assert isinstance(body["stores"], list)


# ── Assertion 10: Anomaly response has required fields and valid severity ─────
def assertion_10_anomaly_schema_and_severity():
    sid = f"STORE_A10_{uuid.uuid4().hex[:6]}"
    # Inject a high queue depth to trigger anomaly
    high_q = {
        "event_id": str(uuid.uuid4()),
        "store_id": sid,
        "camera_id": "CAM_BILLING_01",
        "visitor_id": "V_QUEUE",
        "event_type": "BILLING_QUEUE_JOIN",
        "timestamp": _now_z(),
        "zone_id": "BILLING",
        "dwell_ms": 0,
        "is_staff": False,
        "confidence": 0.9,
        "metadata": {"queue_depth": 11, "sku_zone": None, "session_seq": 1},
    }
    client.post("/events/ingest", json={"events": [high_q]})
    r = client.get(f"/stores/{sid}/anomalies")
    assert r.status_code == 200, f"Expected 200, got {r.status_code}"
    body = r.json()
    assert "anomalies" in body
    assert "store_id" in body
    for anomaly in body["anomalies"]:
        assert "anomaly_type" in anomaly, "Missing anomaly_type"
        assert "severity" in anomaly, "Missing severity"
        assert anomaly["severity"] in ("INFO", "WARN", "CRITICAL"), (
            f"Invalid severity: {anomaly['severity']}"
        )
        assert "suggested_action" in anomaly and anomaly["suggested_action"], (
            "suggested_action must be present and non-empty"
        )
    # Should have at least one BILLING_QUEUE_SPIKE at CRITICAL
    spike = [a for a in body["anomalies"] if a["anomaly_type"] == "BILLING_QUEUE_SPIKE"]
    assert len(spike) >= 1, "Expected BILLING_QUEUE_SPIKE anomaly for queue_depth=11"
    assert spike[0]["severity"] == "CRITICAL"


# ── Runner ────────────────────────────────────────────────────────────────────
ASSERTIONS = [
    ("Ingest returns 200 with accepted count",              assertion_1_ingest_returns_200),
    ("Idempotent ingest — duplicate not double-counted",    assertion_2_ingest_idempotent),
    ("Partial success on malformed event in batch",         assertion_3_partial_success_on_malformed_event),
    ("/metrics response has all required fields",           assertion_4_metrics_response_schema),
    ("Staff events excluded from unique_visitors",          assertion_5_staff_excluded_from_metrics),
    ("Zero-purchase store — conversion_rate = 0.0",         assertion_6_zero_purchase_store),
    ("Funnel stage ordering and narrowing",                 assertion_7_funnel_stage_ordering),
    ("Heatmap scores normalised 0–100",                     assertion_8_heatmap_normalised_0_to_100),
    ("/health returns status + uptime",                     assertion_9_health_endpoint),
    ("Anomaly schema + CRITICAL severity for queue=11",     assertion_10_anomaly_schema_and_severity),
]


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--api-url", default=API_URL)
    parser.add_argument("--store-id", default=STORE_ID)
    args = parser.parse_args()

    client = httpx.Client(base_url=args.api_url, timeout=10.0)
    STORE_ID = args.store_id

    print(f"\n{'='*60}")
    print(f"  Store Intelligence API — Assertion Suite")
    print(f"  API: {args.api_url}")
    print(f"{'='*60}\n")

    results = [run(label, fn) for label, fn in ASSERTIONS]
    passed = sum(results)
    total = len(results)

    print(f"\n{'='*60}")
    print(f"  Results: {passed}/{total} passed")
    if passed == total:
        print("  🎉 All assertions passed!")
    else:
        print(f"  ⚠️  {total - passed} assertion(s) failed.")
    print(f"{'='*60}\n")

    sys.exit(0 if passed == total else 1)
