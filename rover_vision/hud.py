"""HUD overlay rendering for human detection and low-light comparison."""

import cv2
import numpy as np

from rover_vision.config import EnhanceMode
from rover_vision.detector import Detection


def draw_hud(
    frame: np.ndarray,
    detections: list[Detection],
    fps: float,
    mode: EnhanceMode,
    backend: str,
    source_name: str,
) -> np.ndarray:
    """Render bounding boxes, rover status bar, and human alert badge."""
    out = frame.copy()
    h, w = out.shape[:2]

    for idx, det in enumerate(detections, start=1):
        color = (0, 220, 90)
        cv2.rectangle(out, (det.x1, det.y1), (det.x2, det.y2), color, 2)
        label = f"HUMAN #{idx} {det.confidence:.0%}"
        (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.55, 2)
        label_y = max(det.y1 - 8, th + 6)
        cv2.rectangle(out, (det.x1, label_y - th - 6), (det.x1 + tw + 8, label_y + 2), color, -1)
        cv2.putText(
            out,
            label,
            (det.x1 + 4, label_y - 2),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.55,
            (15, 15, 15),
            2,
            cv2.LINE_AA,
        )

    # Top status bar
    cv2.rectangle(out, (0, 0), (w, 34), (20, 20, 20), -1)
    status = (
        f"SRC: {source_name} | {backend} | FPS: {fps:.1f} | "
        f"ENHANCE: {mode.value.upper()} | HUMANS: {len(detections)}"
    )
    cv2.putText(
        out,
        status,
        (10, 23),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.52,
        (235, 235, 235),
        1,
        cv2.LINE_AA,
    )

    if detections:
        alert = f"ALERT: {len(detections)} HUMAN DETECTED"
        (aw, ah), _ = cv2.getTextSize(alert, cv2.FONT_HERSHEY_SIMPLEX, 0.65, 2)
        x_start = max(10, w - aw - 22)
        cv2.rectangle(out, (x_start - 8, h - ah - 18), (w - 8, h - 6), (0, 0, 210), -1)
        cv2.putText(
            out,
            alert,
            (x_start, h - 12),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.65,
            (255, 255, 255),
            2,
            cv2.LINE_AA,
        )

    return out


def make_comparison_frame(raw: np.ndarray, annotated: np.ndarray) -> np.ndarray:
    """Stack raw and enhanced+annotated frames side-by-side for demo viewing."""
    left = raw.copy()
    cv2.putText(
        left,
        "RAW",
        (12, 28),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.7,
        (0, 220, 255),
        2,
        cv2.LINE_AA,
    )
    return np.hstack((left, annotated))
