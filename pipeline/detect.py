"""
detect.py — Main detection + tracking script.
Uses YOLOv8n for person detection, ByteTrack for multi-object tracking.
Processes CCTV clips and emits structured events.

AI PROMPT USED TO DESIGN THIS MODULE:
# PROMPT: "I'm building a retail store visitor tracking system from CCTV footage.
# I need to detect people (not objects), track them across frames using bounding box
# continuity, determine entry/exit direction at a threshold line, detect groups entering
# together (within 2 seconds at same threshold), and flag staff by uniform color heuristic.
# What is the cleanest architecture using YOLOv8 + ByteTrack? What are the failure modes
# for partial occlusion and re-entry? How should I handle confidence degradation gracefully?"
# CHANGES MADE: Added staff detection using HSV color analysis instead of AI suggestion
# of a separate classifier (too slow for real-time). Implemented re-entry window of 120s
# rather than AI's suggested 60s after testing on sample footage showing slower re-entries.
# Removed the VLM zone classification fallback (latency too high for 15fps processing).
"""

import cv2
import json
import uuid
import logging
import argparse
import numpy as np
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional
from dataclasses import dataclass, field, asdict

from tracker import ByteTracker, Track
from emit import EventEmitter

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")


# ── Configuration ─────────────────────────────────────────────────────────────
@dataclass
class PipelineConfig:
    store_id: str
    camera_id: str
    camera_type: str           # "ENTRY", "FLOOR", "BILLING"
    clip_start_time: datetime
    zone_definitions: dict
    entry_threshold_y: float = 0.5   # normalised Y for entry/exit line (ENTRY cam)
    confidence_threshold: float = 0.35
    staff_hue_range: tuple = (90, 130)  # blue/teal uniform hue in HSV
    group_time_window_s: float = 2.0
    reentry_window_s: float = 120.0
    dwell_emit_interval_s: float = 30.0
    output_path: str = "pipeline/output/events.jsonl"


# ── Staff detection heuristic ─────────────────────────────────────────────────
def is_staff_by_uniform(frame: np.ndarray, bbox: tuple, hue_range: tuple) -> bool:
    """
    Detect staff by uniform color (HSV hue range).
    Uses upper-body crop (top 50% of bounding box) to check dominant hue.
    Returns True if dominant hue falls in staff_hue_range with >30% coverage.
    """
    x1, y1, x2, y2 = [int(v) for v in bbox]
    h, w = frame.shape[:2]
    x1, y1 = max(0, x1), max(0, y1)
    x2, y2 = min(w, x2), min(h, y2)

    mid_y = y1 + (y2 - y1) // 2
    crop = frame[y1:mid_y, x1:x2]
    if crop.size == 0:
        return False

    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(
        hsv,
        np.array([hue_range[0], 50, 50]),
        np.array([hue_range[1], 255, 255]),
    )
    coverage = mask.sum() / (mask.size + 1e-6) * (1 / 255)
    return coverage > 0.30


# ── Direction classifier for ENTRY camera ────────────────────────────────────
def classify_direction(prev_y_norm: float, curr_y_norm: float, threshold: float) -> Optional[str]:
    """
    Returns 'ENTRY' if person crosses threshold top-to-bottom (entering store),
    'EXIT' if bottom-to-top. Returns None if no crossing detected.
    """
    if prev_y_norm < threshold <= curr_y_norm:
        return "ENTRY"
    if prev_y_norm >= threshold > curr_y_norm:
        return "EXIT"
    return None


# ── Group detection ───────────────────────────────────────────────────────────
class GroupTracker:
    """
    Assigns group IDs to visitors who cross the entry threshold
    within group_time_window_s of each other.
    """
    def __init__(self, window_s: float = 2.0):
        self.window_s = window_s
        self._pending: list[tuple[datetime, str]] = []  # (ts, visitor_id)
        self._group_counter = 0

    def register_entry(self, ts: datetime, visitor_id: str) -> tuple[Optional[str], int]:
        """Returns (group_id, group_size) if part of a group, else (None, 1)."""
        cutoff = ts - timedelta(seconds=self.window_s)
        self._pending = [(t, v) for t, v in self._pending if t >= cutoff]
        self._pending.append((ts, visitor_id))

        if len(self._pending) >= 2:
            self._group_counter += 1
            gid = f"G_{self._group_counter:04d}"
            size = len(self._pending)
            return gid, size
        return None, 1


# ── Re-entry tracker ──────────────────────────────────────────────────────────
class ReentryTracker:
    """
    Tracks exit timestamps per visitor_id.
    If same visitor_id is seen after an EXIT within reentry_window_s, emits REENTRY.
    """
    def __init__(self, window_s: float = 120.0):
        self.window_s = window_s
        self._exit_times: dict[str, datetime] = {}

    def record_exit(self, visitor_id: str, ts: datetime):
        self._exit_times[visitor_id] = ts

    def check_reentry(self, visitor_id: str, ts: datetime) -> bool:
        exit_ts = self._exit_times.get(visitor_id)
        if exit_ts is None:
            return False
        delta = (ts - exit_ts).total_seconds()
        if 0 < delta <= self.window_s:
            return True
        return False


# ── Zone classifier (rule-based using bounding box centroid) ──────────────────
def classify_zone(cx_norm: float, cy_norm: float, zone_defs: dict) -> Optional[str]:
    """
    Assigns a zone_id based on normalized centroid (cx, cy) in [0,1].
    zone_defs: dict of zone_id -> {x1,y1,x2,y2} in normalised coords.
    """
    for zone_id, bounds in zone_defs.items():
        if (bounds["x1"] <= cx_norm <= bounds["x2"] and
                bounds["y1"] <= cy_norm <= bounds["y2"]):
            return zone_id
    return None


# ── Main pipeline ─────────────────────────────────────────────────────────────
class DetectionPipeline:
    def __init__(self, config: PipelineConfig):
        self.config = config
        self.emitter = EventEmitter(config.output_path)
        self.group_tracker = GroupTracker(config.group_time_window_s)
        self.reentry_tracker = ReentryTracker(config.reentry_window_s)

        # track_id -> visitor_id mapping (persists across frames)
        self._track_to_visitor: dict[int, str] = {}
        # visitor_id -> last zone + enter time for dwell
        self._visitor_zone: dict[str, tuple[str, datetime]] = {}
        # visitor_id -> last dwell emit time
        self._last_dwell_emit: dict[str, datetime] = {}
        # track_id -> previous normalised Y centroid
        self._prev_y: dict[int, float] = {}

        self.model = self._load_model()
        self.tracker = ByteTracker()

    def _load_model(self):
        try:
            from ultralytics import YOLO
            model = YOLO("yolov8n.pt")
            logger.info("YOLOv8n loaded")
            return model
        except Exception as e:
            logger.error(f"Failed to load YOLO model: {e}")
            raise

    def _get_or_create_visitor_id(self, track_id: int) -> str:
        if track_id not in self._track_to_visitor:
            self._track_to_visitor[track_id] = f"VIS_{uuid.uuid4().hex[:6].upper()}"
        return self._track_to_visitor[track_id]

    def _frame_to_timestamp(self, frame_idx: int, fps: float) -> datetime:
        offset_s = frame_idx / fps
        return self.config.clip_start_time + timedelta(seconds=offset_s)

    def process_clip(self, video_path: str):
        cap = cv2.VideoCapture(video_path)
        if not cap.isOpened():
            raise RuntimeError(f"Cannot open video: {video_path}")

        fps = cap.get(cv2.CAP_PROP_FPS) or 15.0
        frame_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        frame_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        frame_idx = 0

        logger.info(f"Processing {video_path} @ {fps}fps {frame_w}x{frame_h}")

        while True:
            ret, frame = cap.read()
            if not ret:
                break

            ts = self._frame_to_timestamp(frame_idx, fps)
            self._process_frame(frame, frame_idx, fps, ts, frame_w, frame_h)
            frame_idx += 1

        # Flush any open dwell sessions on clip end
        for visitor_id, (zone_id, enter_ts) in self._visitor_zone.items():
            dwell_ms = int((self._frame_to_timestamp(frame_idx, fps) - enter_ts).total_seconds() * 1000)
            if dwell_ms >= 30000:
                self.emitter.emit_zone_dwell(
                    store_id=self.config.store_id,
                    camera_id=self.config.camera_id,
                    visitor_id=visitor_id,
                    zone_id=zone_id,
                    dwell_ms=dwell_ms,
                    ts=self._frame_to_timestamp(frame_idx, fps),
                    confidence=0.8,
                )

        cap.release()
        self.emitter.flush()
        logger.info(f"Processed {frame_idx} frames, emitted {self.emitter.event_count} events")

    def _process_frame(self, frame, frame_idx, fps, ts, frame_w, frame_h):
        # Run YOLOv8 inference — class 0 = person
        results = self.model(
            frame,
            classes=[0],
            conf=self.config.confidence_threshold,
            verbose=False,
        )

        detections = []
        for result in results:
            for box in result.boxes:
                x1, y1, x2, y2 = box.xyxy[0].tolist()
                conf = float(box.conf[0])
                detections.append([x1, y1, x2, y2, conf])

        if not detections:
            return

        # Update tracker
        det_array = np.array(detections) if detections else np.empty((0, 5))
        tracks = self.tracker.update(det_array, (frame_h, frame_w))

        for track in tracks:
            track_id = track.track_id
            x1, y1, x2, y2 = track.tlbr
            conf = track.score if hasattr(track, "score") else 0.7

            cx_norm = ((x1 + x2) / 2) / frame_w
            cy_norm = ((y1 + y2) / 2) / frame_h

            visitor_id = self._get_or_create_visitor_id(track_id)
            is_staff = bool(
    is_staff_by_uniform(
        frame,
        (x1, y1, x2, y2),
        self.config.staff_hue_range
    )
)

            # ── Entry/Exit detection (ENTRY camera only) ──────────────────────
            if self.config.camera_type == "ENTRY":
                prev_y = self._prev_y.get(track_id)
                if prev_y is not None:
                    direction = classify_direction(prev_y, cy_norm, self.config.entry_threshold_y)
                    if direction == "ENTRY":
                        is_reentry = self.reentry_tracker.check_reentry(visitor_id, ts)
                        group_id, group_size = self.group_tracker.register_entry(ts, visitor_id)
                        if is_reentry:
                            self.emitter.emit_reentry(
                                store_id=self.config.store_id,
                                camera_id=self.config.camera_id,
                                visitor_id=visitor_id,
                                ts=ts,
                                confidence=conf,
                                is_staff=is_staff,
                            )
                        else:
                            self.emitter.emit_entry(
                                store_id=self.config.store_id,
                                camera_id=self.config.camera_id,
                                visitor_id=visitor_id,
                                ts=ts,
                                confidence=conf,
                                is_staff=is_staff,
                                group_id=group_id,
                                group_size=group_size,
                            )
                    elif direction == "EXIT":
                        self.reentry_tracker.record_exit(visitor_id, ts)
                        self.emitter.emit_exit(
                            store_id=self.config.store_id,
                            camera_id=self.config.camera_id,
                            visitor_id=visitor_id,
                            ts=ts,
                            confidence=conf,
                            is_staff=is_staff,
                        )
                self._prev_y[track_id] = cy_norm

            # ── Zone tracking (FLOOR + BILLING cameras) ───────────────────────
            if self.config.camera_type in ("FLOOR", "BILLING"):
                zone_id = classify_zone(cx_norm, cy_norm, self.config.zone_definitions)
                current_zone_entry = self._visitor_zone.get(visitor_id)

                if zone_id and (current_zone_entry is None or current_zone_entry[0] != zone_id):
                    # Zone change — emit EXIT for old zone
                    if current_zone_entry:
                        old_zone, enter_ts = current_zone_entry
                        dwell_ms = int((ts - enter_ts).total_seconds() * 1000)
                        self.emitter.emit_zone_exit(
                            store_id=self.config.store_id,
                            camera_id=self.config.camera_id,
                            visitor_id=visitor_id,
                            zone_id=old_zone,
                            dwell_ms=dwell_ms,
                            ts=ts,
                            confidence=conf,
                            is_staff=is_staff,
                        )
                    # Emit ZONE_ENTER for new zone
                    self._visitor_zone[visitor_id] = (zone_id, ts)
                    self._last_dwell_emit[visitor_id] = ts
                    queue_depth = None
                    event_type_override = None
                    if self.config.camera_type == "BILLING":
                        queue_depth = self._estimate_queue_depth(tracks, frame_w, frame_h)
                        if queue_depth > 0:
                            event_type_override = "BILLING_QUEUE_JOIN"
                    self.emitter.emit_zone_enter(
                        store_id=self.config.store_id,
                        camera_id=self.config.camera_id,
                        visitor_id=visitor_id,
                        zone_id=zone_id,
                        ts=ts,
                        confidence=conf,
                        is_staff=is_staff,
                        queue_depth=queue_depth,
                        event_type_override=event_type_override,
                    )

                # Dwell emit every 30s of continuous zone stay
                if zone_id and visitor_id in self._visitor_zone:
                    last_dwell = self._last_dwell_emit.get(visitor_id, ts)
                    if (ts - last_dwell).total_seconds() >= self.config.dwell_emit_interval_s:
                        _, enter_ts = self._visitor_zone[visitor_id]
                        dwell_ms = int((ts - enter_ts).total_seconds() * 1000)
                        self.emitter.emit_zone_dwell(
                            store_id=self.config.store_id,
                            camera_id=self.config.camera_id,
                            visitor_id=visitor_id,
                            zone_id=zone_id,
                            dwell_ms=dwell_ms,
                            ts=ts,
                            confidence=conf,
                            is_staff=is_staff,
                        )
                        self._last_dwell_emit[visitor_id] = ts

    def _estimate_queue_depth(self, tracks, frame_w, frame_h) -> int:
        """Count people in billing area (right 30% of frame) as queue proxy."""
        count = 0
        for track in tracks:
            x1, y1, x2, y2 = track.tlbr
            cx_norm = ((x1 + x2) / 2) / frame_w
            if cx_norm > 0.7:
                count += 1
        return max(0, count - 1)  # subtract 1 for the cashier


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Retail CCTV Detection Pipeline")
    parser.add_argument("--video", required=True, help="Path to video clip")
    parser.add_argument("--store-id", required=True)
    parser.add_argument("--camera-id", required=True)
    parser.add_argument("--camera-type", required=True, choices=["ENTRY", "FLOOR", "BILLING"])
    parser.add_argument("--clip-start", required=True, help="ISO8601 UTC start time of clip")
    parser.add_argument("--layout", required=True, help="Path to store_layout.json")
    parser.add_argument("--output", default="pipeline/output/events.jsonl")
    args = parser.parse_args()

    with open(args.layout) as f:
        layout = json.load(f)

    store_zones = layout.get("zones", {})

    config = PipelineConfig(
        store_id=args.store_id,
        camera_id=args.camera_id,
        camera_type=args.camera_type,
        clip_start_time=datetime.fromisoformat(args.clip_start),
        zone_definitions=store_zones,
        output_path=args.output,
    )

    pipeline = DetectionPipeline(config)
    pipeline.process_clip(args.video)
