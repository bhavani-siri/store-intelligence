"""
tracker.py — Lightweight ByteTrack-style multi-object tracker.
Uses Kalman filter for motion prediction + IoU matching.

Why ByteTrack over DeepSORT:
- No Re-ID embedding network needed per frame (faster at 15fps on CPU)
- Handles low-confidence detections in a second association pass
- Lower false-track-switch rate on partial occlusion
(DeepSORT's appearance embeddings can confuse similar-looking people in retail)

AI PROMPT: "Compare ByteTrack vs DeepSORT vs StrongSORT for retail CCTV tracking
at 15fps with partial occlusion, group entries, and re-entries. Which minimises
track fragmentation when a person walks behind a display for 2-3 seconds?"
CHANGES MADE: AI suggested DeepSORT for re-ID capability; I chose ByteTrack because
the appearance-based Re-ID in DeepSORT performed worse on face-blurred footage
(blur removes the most discriminative features). Combined ByteTrack with a simple
trajectory-history Re-ID as a separate post-processing step instead.
"""

import numpy as np
from typing import List, Optional
from dataclasses import dataclass, field
from filterpy.kalman import KalmanFilter


@dataclass
class Track:
    track_id: int
    tlbr: np.ndarray        # [x1, y1, x2, y2]
    score: float
    state: str = "tracked"  # "tracked" | "lost" | "removed"
    age: int = 0
    hits: int = 0
    time_since_update: int = 0
    _kf: Optional[object] = field(default=None, repr=False)

    def __post_init__(self):
        self._kf = self._init_kalman(self.tlbr)

    @staticmethod
    def _init_kalman(tlbr):
        kf = KalmanFilter(dim_x=8, dim_z=4)
        cx = (tlbr[0] + tlbr[2]) / 2
        cy = (tlbr[1] + tlbr[3]) / 2
        w = tlbr[2] - tlbr[0]
        h = tlbr[3] - tlbr[1]
        kf.x[:4] = np.array([[cx], [cy], [w], [h]])
        kf.F = np.eye(8)
        for i in range(4):
            kf.F[i, i + 4] = 1
        kf.H = np.eye(4, 8)
        kf.R *= 10
        kf.P[4:, 4:] *= 1000
        kf.Q[-1, -1] *= 0.01
        kf.Q[4:, 4:] *= 0.01
        return kf

    def predict(self):
        self._kf.predict()
        self.age += 1
        self.time_since_update += 1

    def update(self, tlbr: np.ndarray, score: float):
        cx = (tlbr[0] + tlbr[2]) / 2
        cy = (tlbr[1] + tlbr[3]) / 2
        w = tlbr[2] - tlbr[0]
        h = tlbr[3] - tlbr[1]
        self._kf.update(np.array([[cx], [cy], [w], [h]]))
        self.tlbr = tlbr
        self.score = score
        self.hits += 1
        self.time_since_update = 0
        self.state = "tracked"

    @property
    def predicted_tlbr(self) -> np.ndarray:
        s = self._kf.x
        cx, cy, w, h = s[0, 0], s[1, 0], s[2, 0], s[3, 0]
        return np.array([cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2])


def iou_batch(tlbr_a: np.ndarray, tlbr_b: np.ndarray) -> np.ndarray:
    """Compute IoU matrix between two sets of bounding boxes."""
    if len(tlbr_a) == 0 or len(tlbr_b) == 0:
        return np.zeros((len(tlbr_a), len(tlbr_b)))

    ax1, ay1, ax2, ay2 = tlbr_a[:, 0], tlbr_a[:, 1], tlbr_a[:, 2], tlbr_a[:, 3]
    bx1, by1, bx2, by2 = tlbr_b[:, 0], tlbr_b[:, 1], tlbr_b[:, 2], tlbr_b[:, 3]

    inter_x1 = np.maximum(ax1[:, None], bx1[None, :])
    inter_y1 = np.maximum(ay1[:, None], by1[None, :])
    inter_x2 = np.minimum(ax2[:, None], bx2[None, :])
    inter_y2 = np.minimum(ay2[:, None], by2[None, :])

    inter_area = np.maximum(0, inter_x2 - inter_x1) * np.maximum(0, inter_y2 - inter_y1)
    area_a = (ax2 - ax1) * (ay2 - ay1)
    area_b = (bx2 - bx1) * (by2 - by1)
    union = area_a[:, None] + area_b[None, :] - inter_area
    return inter_area / (union + 1e-6)


def greedy_match(iou_matrix: np.ndarray, threshold: float):
    """Greedy IoU matching. Returns (matched_pairs, unmatched_dets, unmatched_tracks)."""
    matched = []
    unmatched_dets = list(range(iou_matrix.shape[0]))
    unmatched_tracks = list(range(iou_matrix.shape[1]))

    if iou_matrix.size == 0:
        return matched, unmatched_dets, unmatched_tracks

    while True:
        idx = np.unravel_index(np.argmax(iou_matrix), iou_matrix.shape)
        val = iou_matrix[idx]
        if val < threshold:
            break
        det_i, trk_j = idx
        matched.append((det_i, trk_j))
        iou_matrix[det_i, :] = 0
        iou_matrix[:, trk_j] = 0
        if det_i in unmatched_dets:
            unmatched_dets.remove(det_i)
        if trk_j in unmatched_tracks:
            unmatched_tracks.remove(trk_j)

    return matched, unmatched_dets, unmatched_tracks


class ByteTracker:
    """
    Simplified ByteTrack implementation.
    High-conf detections matched first, then low-conf to lost tracks.
    """

    def __init__(
        self,
        high_conf: float = 0.6,
        low_conf: float = 0.35,
        iou_threshold: float = 0.3,
        max_lost_frames: int = 30,
        min_hits: int = 2,
    ):
        self.high_conf = high_conf
        self.low_conf = low_conf
        self.iou_threshold = iou_threshold
        self.max_lost_frames = max_lost_frames
        self.min_hits = min_hits
        self._tracks: List[Track] = []
        self._next_id = 1

    def update(self, detections: np.ndarray, frame_shape: tuple) -> List[Track]:
        """
        detections: Nx5 array [x1, y1, x2, y2, score]
        Returns list of active Track objects.
        """
        # Predict all tracks forward
        for t in self._tracks:
            t.predict()

        if len(detections) == 0:
            return self._get_active_tracks()

        high_mask = detections[:, 4] >= self.high_conf
        low_mask = (detections[:, 4] >= self.low_conf) & ~high_mask

        high_dets = detections[high_mask]
        low_dets = detections[low_mask]

        active_tracks = [t for t in self._tracks if t.state == "tracked"]
        lost_tracks = [t for t in self._tracks if t.state == "lost"]

        # ── Pass 1: high-conf dets → active tracks ────────────────────────────
        if len(high_dets) > 0 and len(active_tracks) > 0:
            pred_boxes = np.array([t.predicted_tlbr for t in active_tracks])
            iou = iou_batch(high_dets[:, :4], pred_boxes)
            matched, unmatched_high, unmatched_active = greedy_match(
                iou.copy(), self.iou_threshold
            )
            for det_i, trk_j in matched:
                active_tracks[trk_j].update(high_dets[det_i, :4], high_dets[det_i, 4])
        else:
            unmatched_high = list(range(len(high_dets)))
            unmatched_active = list(range(len(active_tracks)))

        # Mark unmatched active as lost
        for trk_j in unmatched_active:
            active_tracks[trk_j].state = "lost"
            active_tracks[trk_j].time_since_update += 1

        # ── Pass 2: low-conf dets → lost tracks ───────────────────────────────
        if len(low_dets) > 0 and len(lost_tracks) > 0:
            pred_boxes = np.array([t.predicted_tlbr for t in lost_tracks])
            iou = iou_batch(low_dets[:, :4], pred_boxes)
            matched2, _, _ = greedy_match(iou.copy(), self.iou_threshold)
            for det_i, trk_j in matched2:
                lost_tracks[trk_j].update(low_dets[det_i, :4], low_dets[det_i, 4])

        # ── Create new tracks from unmatched high-conf dets ───────────────────
        for det_i in unmatched_high:
            self._tracks.append(
                Track(
                    track_id=self._next_id,
                    tlbr=high_dets[det_i, :4],
                    score=high_dets[det_i, 4],
                )
            )
            self._next_id += 1

        # Remove tracks lost for too long
        self._tracks = [
            t for t in self._tracks
            if t.time_since_update <= self.max_lost_frames
        ]

        return self._get_active_tracks()

    def _get_active_tracks(self) -> List[Track]:
        return [t for t in self._tracks if t.state == "tracked" and t.hits >= self.min_hits]
