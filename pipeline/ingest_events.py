"""
ingest_events.py — Posts emitted JSONL events to the API in batches of 500.
Used by run.sh after detection pipeline completes.
"""
import argparse
import json
import time
import logging
from pathlib import Path
import httpx

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

BATCH_SIZE = 500
RETRY_ATTEMPTS = 3


def load_events(jsonl_path: str) -> list[dict]:
    events = []
    with open(jsonl_path) as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    events.append(json.loads(line))
                except json.JSONDecodeError as e:
                    logger.warning(f"Skipping malformed line: {e}")
    return events


def post_batch(client: httpx.Client, api_url: str, batch: list[dict]) -> dict:
    for attempt in range(RETRY_ATTEMPTS):
        try:
            resp = client.post(
                f"{api_url}/events/ingest",
                json={"events": batch},
                timeout=30.0,
            )
            resp.raise_for_status()
            return resp.json()
        except httpx.HTTPStatusError as e:
            logger.warning(f"HTTP {e.response.status_code} on attempt {attempt+1}: {e}")
            time.sleep(2 ** attempt)
        except Exception as e:
            logger.warning(f"Request error attempt {attempt+1}: {e}")
            time.sleep(2 ** attempt)
    logger.error("All retry attempts failed for batch")
    return {"accepted": 0, "rejected": len(batch), "duplicate": 0}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--events-dir", required=True)
    parser.add_argument("--api-url", default="http://localhost:8000")
    args = parser.parse_args()

    events_dir = Path(args.events_dir)
    jsonl_files = list(events_dir.glob("events_*.jsonl"))

    if not jsonl_files:
        logger.warning(f"No event files found in {events_dir}")
        return

    total_accepted = total_rejected = total_dup = 0

    with httpx.Client() as client:
        for jsonl_file in jsonl_files:
            events = load_events(str(jsonl_file))
            logger.info(f"Ingesting {len(events)} events from {jsonl_file.name}")

            for i in range(0, len(events), BATCH_SIZE):
                batch = events[i : i + BATCH_SIZE]
                result = post_batch(client, args.api_url, batch)
                total_accepted += result.get("accepted", 0)
                total_rejected += result.get("rejected", 0)
                total_dup += result.get("duplicate", 0)

    logger.info(
        f"Ingest complete — accepted={total_accepted} rejected={total_rejected} "
        f"duplicates={total_dup}"
    )


if __name__ == "__main__":
    main()
