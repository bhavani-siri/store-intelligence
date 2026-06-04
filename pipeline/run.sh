#!/usr/bin/env bash
# run.sh — Process all CCTV clips → emit events → ingest into API
# Usage: ./pipeline/run.sh [--clips-dir ./clips] [--api-url http://localhost:8000]
set -euo pipefail

CLIPS_DIR="${1:-./clips}"
API_URL="${2:-http://localhost:8000}"
OUTPUT_DIR="./pipeline/output"
LAYOUT_FILE="${CLIPS_DIR}/store_layout.json"

mkdir -p "$OUTPUT_DIR"

echo "=========================================="
echo " Store Intelligence — Detection Pipeline"
echo "=========================================="
echo "Clips dir : $CLIPS_DIR"
echo "API URL   : $API_URL"
echo "Output    : $OUTPUT_DIR"
echo ""

# ── Install pipeline dependencies ────────────────────────────────────────────
if ! python3 -c "import ultralytics" 2>/dev/null; then
  echo "[setup] Installing pipeline requirements..."
  pip install -q -r requirements-pipeline.txt
fi

# ── Process each store ────────────────────────────────────────────────────────
process_store() {
  local store_id="$1"
  local store_dir="$CLIPS_DIR/$store_id"
  local layout="$store_dir/store_layout.json"
  [ -f "$layout" ] || layout="$LAYOUT_FILE"

  echo "[pipeline] Processing store: $store_id"

  # Entry camera
  for f in "$store_dir"/*entry* "$store_dir"/*Entry* "$store_dir"/*cam1* 2>/dev/null; do
    [ -f "$f" ] || continue
    echo "  → Entry cam: $f"
    python3 pipeline/detect.py \
      --video "$f" \
      --store-id "$store_id" \
      --camera-id "${store_id}_CAM_ENTRY_01" \
      --camera-type ENTRY \
      --clip-start "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
      --layout "$layout" \
      --output "$OUTPUT_DIR/events_${store_id}.jsonl"
  done

  # Floor camera
  for f in "$store_dir"/*floor* "$store_dir"/*Floor* "$store_dir"/*cam2* 2>/dev/null; do
    [ -f "$f" ] || continue
    echo "  → Floor cam: $f"
    python3 pipeline/detect.py \
      --video "$f" \
      --store-id "$store_id" \
      --camera-id "${store_id}_CAM_FLOOR_01" \
      --camera-type FLOOR \
      --clip-start "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
      --layout "$layout" \
      --output "$OUTPUT_DIR/events_${store_id}.jsonl"
  done

  # Billing camera
  for f in "$store_dir"/*billing* "$store_dir"/*Billing* "$store_dir"/*cam3* 2>/dev/null; do
    [ -f "$f" ] || continue
    echo "  → Billing cam: $f"
    python3 pipeline/detect.py \
      --video "$f" \
      --store-id "$store_id" \
      --camera-id "${store_id}_CAM_BILLING_01" \
      --camera-type BILLING \
      --clip-start "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
      --layout "$layout" \
      --output "$OUTPUT_DIR/events_${store_id}.jsonl"
  done
}

# Auto-discover store directories
for store_dir in "$CLIPS_DIR"/*/; do
  store_id=$(basename "$store_dir")
  process_store "$store_id"
done

# ── Ingest all events into the API ───────────────────────────────────────────
echo ""
echo "[ingest] Waiting for API to be ready..."
for i in $(seq 1 30); do
  if curl -sf "$API_URL/health" > /dev/null 2>&1; then
    echo "[ingest] API ready."
    break
  fi
  sleep 2
done

echo "[ingest] Ingesting events into API..."
python3 pipeline/ingest_events.py \
  --events-dir "$OUTPUT_DIR" \
  --api-url "$API_URL"

echo ""
echo "✓ Pipeline complete."
echo "  API metrics: $API_URL/stores/{store_id}/metrics"
echo "  Dashboard:   http://localhost:3000"
