"""
pos_correlation.py — Links POS transactions to visitor sessions.

Key rule (from problem statement):
  A visitor who was in the billing zone in the 5-minute window BEFORE
  a transaction timestamp counts as a converted visitor for that session.

This module:
  1. Loads pos_transactions.csv
  2. For each transaction, finds visitor_ids in billing zone within [-5min, 0]
  3. Writes BILLING_QUEUE_ABANDON events for billing visitors without a matched transaction
  4. Returns a conversion map: {visitor_id: [transaction_ids]}

Used by the detection pipeline (emit.py) and by the /metrics endpoint.
"""
from __future__ import annotations

import csv
import json
import logging
import os
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

POS_WINDOW_MINUTES = 5   # visitor in billing zone within 5 min before txn = converted


class POSCorrelator:
    """
    Correlates POS transactions with billing zone visitor events.

    Usage:
        correlator = POSCorrelator("pos_transactions.csv")
        correlator.load()

        # After processing a clip, call:
        conversions = correlator.get_conversions("ST1008", billing_events)
        abandonments = correlator.get_abandonments("ST1008", billing_events)
    """

    def __init__(self, pos_csv_path: str):
        self.pos_csv_path = pos_csv_path
        # store_id -> list of (datetime, transaction_id, basket_value)
        self._transactions: dict[str, list[tuple]] = defaultdict(list)
        self._loaded = False

    def load(self):
        """Parse POS CSV into memory. Handles both date formats."""
        if not Path(self.pos_csv_path).exists():
            logger.warning(f"POS file not found: {self.pos_csv_path}. Conversion tracking disabled.")
            self._loaded = True
            return

        with open(self.pos_csv_path, newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                store_id = row.get("store_id", "").strip()
                txn_id = row.get("transaction_id") or row.get("order_id", "")
                basket = float(row.get("basket_value_inr") or row.get("total_amount", 0))

                # Handle both date formats: DD-MM-YYYY and ISO
                raw_date = row.get("timestamp") or (
                    row.get("order_date", "") + "T" + row.get("order_time", "00:00:00")
                )
                try:
                    # Try ISO first
                    ts = datetime.fromisoformat(raw_date.replace("Z", ""))
                except ValueError:
                    try:
                        # Try DD-MM-YYYY HH:MM:SS
                        ts = datetime.strptime(raw_date, "%d-%m-%YT%H:%M:%S")
                    except ValueError:
                        logger.warning(f"Cannot parse timestamp: {raw_date}")
                        continue

                self._transactions[store_id].append((ts, str(txn_id), basket))

        for store_id in self._transactions:
            self._transactions[store_id].sort(key=lambda x: x[0])

        total = sum(len(v) for v in self._transactions.values())
        logger.info(f"Loaded {total} POS transactions for {len(self._transactions)} stores")
        self._loaded = True

    def get_transactions_in_window(
        self, store_id: str, start: datetime, end: datetime
    ) -> list[tuple]:
        """Return all transactions for a store between start and end datetimes."""
        return [
            t for t in self._transactions.get(store_id, [])
            if start <= t[0] <= end
        ]

    def get_conversions(
        self,
        store_id: str,
        billing_events: list[dict],
    ) -> dict[str, list[str]]:
        """
        Given a list of billing zone enter events (BILLING_QUEUE_JOIN),
        return {visitor_id: [matched_transaction_ids]} for converted visitors.

        Matching rule: visitor was in billing zone within 5 minutes before txn.
        """
        if not self._loaded:
            self.load()

        conversions: dict[str, list[str]] = defaultdict(list)

        for event in billing_events:
            if event.get("event_type") not in ("BILLING_QUEUE_JOIN", "ZONE_ENTER"):
                continue
            if event.get("is_staff", False):
                continue

            visitor_id = event["visitor_id"]
            try:
                event_ts = datetime.fromisoformat(
                    event["timestamp"].replace("Z", "")
                )
            except Exception:
                continue

            # Look for a POS transaction in [event_ts, event_ts + 5min]
            window_end = event_ts + timedelta(minutes=POS_WINDOW_MINUTES)
            matched_txns = self.get_transactions_in_window(store_id, event_ts, window_end)

            for txn_ts, txn_id, basket in matched_txns:
                conversions[visitor_id].append(txn_id)

        return dict(conversions)

    def get_abandonments(
        self,
        store_id: str,
        billing_events: list[dict],
        converted_visitor_ids: set[str],
    ) -> list[str]:
        """
        Returns visitor_ids who entered billing zone but did NOT convert.
        These should emit BILLING_QUEUE_ABANDON events.
        """
        billing_visitors = set(
            e["visitor_id"]
            for e in billing_events
            if e.get("event_type") in ("BILLING_QUEUE_JOIN", "ZONE_ENTER")
            and not e.get("is_staff", False)
        )
        return list(billing_visitors - converted_visitor_ids)

    def get_conversion_rate(self, store_id: str, billing_events: list[dict]) -> float:
        """Compute conversion rate: converted / total billing visitors."""
        conversions = self.get_conversions(store_id, billing_events)
        total_billing = len(set(
            e["visitor_id"]
            for e in billing_events
            if e.get("event_type") in ("BILLING_QUEUE_JOIN", "ZONE_ENTER")
            and not e.get("is_staff", False)
        ))
        if total_billing == 0:
            return 0.0
        return round(len(conversions) / total_billing, 4)

    def get_daily_revenue(self, store_id: str, date: datetime) -> float:
        """Total revenue for a store on a given date."""
        day_start = date.replace(hour=0, minute=0, second=0, microsecond=0)
        day_end = day_start + timedelta(days=1)
        txns = self.get_transactions_in_window(store_id, day_start, day_end)
        return round(sum(t[2] for t in txns), 2)

    def get_transaction_count(self, store_id: str, start: datetime, end: datetime) -> int:
        """Count transactions in a time window (unique checkout moments)."""
        # Group by timestamp proximity (same-second = one basket)
        txns = self.get_transactions_in_window(store_id, start, end)
        if not txns:
            return 0
        unique_baskets = set()
        for ts, txn_id, _ in txns:
            # Round to nearest second to group items in same basket
            unique_baskets.add(ts.replace(microsecond=0))
        return len(unique_baskets)


# ── Standalone POS analysis script ───────────────────────────────────────────
if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Analyse POS transactions")
    parser.add_argument("--pos-csv", required=True, help="Path to POS CSV file")
    parser.add_argument("--store-id", default=None)
    args = parser.parse_args()

    correlator = POSCorrelator(args.pos_csv)
    correlator.load()

    stores = [args.store_id] if args.store_id else list(correlator._transactions.keys())
    for store in stores:
        txns = correlator._transactions.get(store, [])
        if not txns:
            continue
        total_rev = sum(t[2] for t in txns)
        unique_times = len(set(t[0].replace(microsecond=0) for t in txns))
        print(f"\nStore: {store}")
        print(f"  Total transactions (line items): {len(txns)}")
        print(f"  Unique checkout moments:         {unique_times}")
        print(f"  Total revenue:                   ₹{total_rev:,.2f}")
        print(f"  Avg basket value:                ₹{total_rev/unique_times:,.2f}" if unique_times else "")

        print("\n  Transactions by hour:")
        by_hour: dict[int, float] = defaultdict(float)
        for ts, _, val in txns:
            by_hour[ts.hour] += val
        for hour in sorted(by_hour):
            print(f"    {hour:02d}:00 — ₹{by_hour[hour]:,.2f}")
