# Store Intelligence API

End-to-end retail store analytics: CCTV → detection pipeline → real-time intelligence API → live dashboard.

**GitHub:** https://github.com/bhavani-siri/store-intelligence

---

## Quick Start (5 commands)

```bash
git clone https://github.com/bhavani-siri/store-intelligence.git
cd store-intelligence
cp -r /path/to/your/clips ./clips          # place video clips here (not in repo)
docker compose up --build -d
./pipeline/run.sh ./clips http://localhost:8000
```

The API is now live at **http://localhost:8000/docs**  
The dashboard is live at **http://localhost:3000** (terminal via Rich)

---

## What's Running

| Service | Port | Description |
|---|---|---|
| API | 8000 | FastAPI intelligence API |
| Dashboard | 3000 | Live terminal metrics dashboard |
| Redis | 6379 | Session cache (internal) |

---

## API Endpoints

```
POST /events/ingest               — ingest up to 500 events per batch
GET  /stores/{store_id}/metrics   — unique visitors, conversion rate, dwell, queue
GET  /stores/{store_id}/funnel    — Entry → Zone → Billing → Purchase funnel
GET  /stores/{store_id}/heatmap   — zone visit frequency, normalised 0–100
GET  /stores/{store_id}/anomalies — active operational anomalies
GET  /health                      — service health + per-store feed lag
```

**Try it:**
```bash
# Check health
curl http://localhost:8000/health

# Get metrics for a store
curl http://localhost:8000/stores/ST1008/metrics

# Ingest a test event
curl -X POST http://localhost:8000/events/ingest \
  -H "Content-Type: application/json" \
  -d '{
    "events": [{
      "event_id": "550e8400-e29b-41d4-a716-446655440000",
      "store_id": "ST1008",
      "camera_id": "CAM_ENTRY_01",
      "visitor_id": "VIS_ABC123",
      "event_type": "ENTRY",
      "timestamp": "2026-04-10T12:15:00Z",
      "zone_id": null,
      "dwell_ms": 0,
      "is_staff": false,
      "confidence": 0.91,
      "metadata": {"queue_depth": null, "sku_zone": null, "session_seq": 1}
    }]
  }'
```

---

## Running the Detection Pipeline

### Prerequisites

```bash
pip install -r requirements-pipeline.txt
# YOLOv8 will auto-download yolov8n.pt on first run (~6MB)
```

### Process a single clip

```bash
python3 pipeline/detect.py \
  --video clips/store_1/entry_cam.mp4 \
  --store-id ST1008 \
  --camera-id CAM_ENTRY_01 \
  --camera-type ENTRY \
  --clip-start 2026-04-10T10:00:00 \
  --layout pipeline/store_layout.json \
  --output pipeline/output/events_ST1008.jsonl
```

### Process all stores (one command)

```bash
./pipeline/run.sh ./clips http://localhost:8000
```

This script:
1. Finds all store directories under `./clips/`
2. Runs detection on entry, floor, and billing camera clips
3. Ingests emitted events into the running API

### Output location

Events are written to `pipeline/output/events_{store_id}.jsonl` as line-delimited JSON.

---

## Clip Directory Structure

```
clips/
├── store_1076/
│   ├── store_layout.json
│   ├── cam1.mp4
│   ├── cam2.mp4
│   └── billing.mp4
│
└── ST1008/
    ├── store_layout.json
    ├── entry_cam.mp4
    ├── floor_cam.mp4
    └── billing_cam.mp4

Camera files are matched by name pattern:

- Entry camera: files containing `entry` or `cam1`
- Floor camera: files containing `floor`, `zone`, or `cam2`
- Billing camera: files containing `billing` or `billing_area`

---

## Running Tests

```bash
pip install -r requirements.txt
pytest tests/ -v --cov=app --cov-report=term-missing
```

Target coverage: >70% statement coverage.

---

## Architecture

See [`docs/DESIGN.md`](docs/DESIGN.md) for full architecture overview and AI-assisted design decisions.  
See [`docs/CHOICES.md`](docs/CHOICES.md) for model selection, schema design, and API architecture rationale.

---

## Repository Structure

```
store-intelligence/
├── pipeline/
│   ├── detect.py           # YOLOv8 + ByteTrack detection
│   ├── tracker.py          # ByteTracker implementation
│   ├── emit.py             # Event schema + JSONL writer
│   ├── ingest_events.py    # API ingest client
│   ├── store_layout.json   # Sample store zone definitions
│   └── run.sh              # One-command pipeline runner
├── app/
│   ├── main.py             # FastAPI app + middleware
│   ├── models.py           # Pydantic event schema
│   ├── database.py         # SQLAlchemy async DB layer
│   └── routers/
│       ├── events.py       # POST /events/ingest
│       ├── metrics.py      # GET /stores/{id}/metrics
│       ├── funnel.py       # GET /stores/{id}/funnel
│       ├── heatmap.py      # GET /stores/{id}/heatmap
│       ├── anomalies.py    # GET /stores/{id}/anomalies
│       └── health.py       # GET /health
├── tests/
│   ├── conftest.py         # Shared fixtures
│   ├── test_pipeline.py    # Ingest + schema tests
│   ├── test_metrics.py     # Metrics accuracy tests
│   └── test_anomalies.py   # Anomaly detection tests
├── dashboard/
│   └── live_dashboard.py   # Rich TUI live dashboard
├── docs/
│   ├── DESIGN.md
│   └── CHOICES.md
├── docker-compose.yml
├── Dockerfile
├── Dockerfile.dashboard
├── requirements.txt
└── requirements-pipeline.txt
```

---

## Notes

- Video clips and dataset files are **not included** in this repository per challenge rules.
- Place clips under `./clips/` before running the pipeline.
- The POS transactions CSV (`POS_-_sample_transactions.csv`) should be placed in `./clips/` for POS correlation features.
- SQLite database is persisted in a Docker volume (`db_data`). To reset: `docker compose down -v && docker compose up`.
