"""
conftest.py — Shared fixtures for all test modules.
Uses in-memory SQLite to avoid state bleed between tests.
"""
import os
os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///:memory:"

import pytest
import pytest_asyncio
from httpx import AsyncClient, ASGITransport
from app.main import app
from app.database import init_db, engine, Base


@pytest_asyncio.fixture(scope="function")
async def db_setup():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)


@pytest_asyncio.fixture(scope="function")
async def client(db_setup):
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as ac:
        yield ac


# ── Sample valid event payload ────────────────────────────────────────────────
def make_entry_event(
    store_id="STORE_BLR_002",
    visitor_id="VIS_TEST01",
    event_id=None,
    is_staff=False,
    confidence=0.91,
):
    import uuid
    from datetime import datetime, timezone
    return {
        "event_id": event_id or str(uuid.uuid4()),
        "store_id": store_id,
        "camera_id": "CAM_ENTRY_01",
        "visitor_id": visitor_id,
        "event_type": "ENTRY",
        "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "zone_id": None,
        "dwell_ms": 0,
        "is_staff": is_staff,
        "confidence": confidence,
        "metadata": {
            "queue_depth": None,
            "sku_zone": None,
            "session_seq": 1,
        },
    }


def make_zone_event(
    store_id="STORE_BLR_002",
    visitor_id="VIS_TEST01",
    zone_id="SKINCARE",
    event_type="ZONE_ENTER",
    dwell_ms=0,
):
    import uuid
    from datetime import datetime, timezone
    return {
        "event_id": str(uuid.uuid4()),
        "store_id": store_id,
        "camera_id": "CAM_FLOOR_01",
        "visitor_id": visitor_id,
        "event_type": event_type,
        "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "zone_id": zone_id,
        "dwell_ms": dwell_ms,
        "is_staff": False,
        "confidence": 0.85,
        "metadata": {"queue_depth": None, "sku_zone": "MOISTURISER", "session_seq": 2},
    }


def make_billing_event(
    store_id="STORE_BLR_002",
    visitor_id="VIS_TEST01",
    event_type="BILLING_QUEUE_JOIN",
    queue_depth=2,
):
    import uuid
    from datetime import datetime, timezone
    return {
        "event_id": str(uuid.uuid4()),
        "store_id": store_id,
        "camera_id": "CAM_BILLING_01",
        "visitor_id": visitor_id,
        "event_type": event_type,
        "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "zone_id": "BILLING",
        "dwell_ms": 0,
        "is_staff": False,
        "confidence": 0.88,
        "metadata": {"queue_depth": queue_depth, "sku_zone": None, "session_seq": 3},
    }
