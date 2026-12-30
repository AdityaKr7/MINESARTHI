"""Background YOLOv8 + Camera + Thermal-colormap streaming service for KAVACH."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import importlib.util
from pathlib import Path
import sys
import threading
import time
from typing import AsyncGenerator

import cv2
import numpy as np

# Ensure repository root is importable when running from kavach/backend or repo root
REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from rover_vision.cameras import FrameSource, open_source
from rover_vision.config import EnhanceMode, RoverConfig
from rover_vision.detector import Detection, HumanDetector
from rover_vision.enhance import FrameEnhancer
from rover_vision.hud import draw_hud


def default_camera_source() -> str:
    """Choose 'picam' when picamera2 is available (Raspberry Pi), else laptop webcam '0'."""
    if importlib.util.find_spec("picamera2") is not None:
        return "picam"
    return "0"


def _default_model_path() -> str:
    for candidate in ("yolov8n_ncnn_model", "yolov8n.onnx", "yolov8n.pt"):
        full = REPO_ROOT / candidate
        if full.exists():
            return str(full)
    return str(REPO_ROOT / "yolov8n.pt")


def _make_standby_frame(title: str, subtitle: str) -> np.ndarray:
    """Create a dark cyber status frame when no camera is attached yet."""
    img = np.zeros((480, 640, 3), dtype=np.uint8)
    img[:] = (18, 12, 8)
    cv2.rectangle(img, (20, 20), (620, 460), (255, 210, 0), 1)
    cv2.putText(
        img,
        title,
        (55, 220),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.75,
        (255, 229, 0),
        2,
        cv2.LINE_AA,
    )
    cv2.putText(
        img,
        subtitle,
        (55, 260),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.5,
        (190, 210, 225),
        1,
        cv2.LINE_AA,
    )
    return img


class LiveVisionService:
    """Runs camera capture + low-light enhancement + YOLOv8 person detection in a background thread."""

    def __init__(
        self,
        source: str | None = None,
        serial_port: str = "/dev/ttyUSB0",
        serial_baud: int = 921600,
        model_path: str | None = None,
        imgsz: int = 320,
        conf: float = 0.45,
        enhance: EnhanceMode = EnhanceMode.CLAHE,
        flip_180: bool = False,
        enabled: bool = True,
    ) -> None:
        resolved_source = source or default_camera_source()
        self.source = resolved_source
        self.serial_port = serial_port
        self.serial_baud = serial_baud
        self.model_path = model_path or _default_model_path()
        self.imgsz = imgsz
        self.conf = conf
        self.enhance = enhance
        self.flip_180 = flip_180
        self.enabled = enabled

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._restart_cam_event = threading.Event()
        self._thread: threading.Thread | None = None

        self._enhancer = FrameEnhancer()
        self._detector: HumanDetector | None = None

        self._jpegs: dict[str, bytes] = {}
        self._frame_seq: int = 0
        self._stats: dict[str, object] = {
            "enabled": enabled,
            "camera_connected": False,
            "source": resolved_source,
            "serial_port": serial_port,
            "backend": "PyTorch",
            "enhance": enhance.value,
            "fps": 0.0,
            "person_count": 0,
            "max_confidence": 0.0,
            "detections": [],
            "last_error": None,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        self._publish_standby("KAVACH VISION INITIALIZING", f"Waiting for source: {resolved_source}")

    def start(self) -> None:
        """Start background inference thread if enabled and not already running."""
        if not self.enabled or (self._thread is not None and self._thread.is_alive()):
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Stop background inference thread."""
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2.0)

    def update_config(
        self,
        enhance: str | None = None,
        source: str | None = None,
        serial_port: str | None = None,
        conf: float | None = None,
    ) -> dict[str, object]:
        """Update enhancement mode, confidence threshold, or camera source at runtime."""
        need_cam_restart = False
        with self._lock:
            if enhance is not None:
                self.enhance = EnhanceMode(enhance)
                self._stats["enhance"] = self.enhance.value
            if conf is not None:
                self.conf = max(0.1, min(0.95, float(conf)))
                if self._detector is not None:
                    self._detector.conf = self.conf
            if source is not None and source != self.source:
                self.source = source
                self._stats["source"] = source
                need_cam_restart = True
            if serial_port is not None and serial_port != self.serial_port:
                self.serial_port = serial_port
                self._stats["serial_port"] = serial_port
                need_cam_restart = True

        if need_cam_restart:
            self._restart_cam_event.set()
        return self.get_stats()

    def get_stats(self) -> dict[str, object]:
        """Return latest detection and camera telemetry snapshot."""
        with self._lock:
            return dict(self._stats)

    def get_jpeg(self, kind: str = "yolo") -> bytes | None:
        """Return latest JPEG bytes for 'yolo', 'optical', or 'thermal'."""
        with self._lock:
            return self._jpegs.get(kind) or self._jpegs.get("yolo")

    async def mjpeg_stream(self, kind: str = "yolo") -> AsyncGenerator[bytes, None]:
        """Async multipart MJPEG generator for FastAPI StreamingResponse."""
        last_seq = -1
        while True:
            with self._lock:
                seq = self._frame_seq
                frame_bytes = self._jpegs.get(kind) or self._jpegs.get("yolo")
            if frame_bytes is not None and seq != last_seq:
                last_seq = seq
                yield (
                    b"--frame\r\n"
                    b"Content-Type: image/jpeg\r\n"
                    + f"Content-Length: {len(frame_bytes)}\r\n\r\n".encode()
                    + frame_bytes
                    + b"\r\n"
                )
            await asyncio.sleep(0.025)

    def _publish_standby(self, title: str, subtitle: str) -> None:
        standby = _make_standby_frame(title, subtitle)
        thermal = cv2.applyColorMap(
            cv2.cvtColor(standby, cv2.COLOR_BGR2GRAY), cv2.COLORMAP_INFERNO
        )
        self._encode_all(yolo=standby, optical=standby, thermal=thermal)

    def _encode_all(self, yolo: np.ndarray, optical: np.ndarray, thermal: np.ndarray) -> None:
        encoded: dict[str, bytes] = {}
        for key, img in (("yolo", yolo), ("optical", optical), ("thermal", thermal)):
            ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 78])
            if ok:
                encoded[key] = buf.tobytes()
        with self._lock:
            self._jpegs.update(encoded)
            self._frame_seq += 1

    def _ensure_detector(self) -> HumanDetector:
        if self._detector is None:
            resolved = self.model_path
            if not Path(resolved).exists():
                resolved = RoverConfig.resolve_pi_model()
            self._detector = HumanDetector(
                model_path=resolved,
                imgsz=self.imgsz,
                conf=self.conf,
            )
            with self._lock:
                self._stats["backend"] = self._detector.backend_label
        return self._detector

    def _run_loop(self) -> None:
        detector = self._ensure_detector()
        smoothed_fps = 0.0

        while not self._stop_event.is_set():
            self._restart_cam_event.clear()
            with self._lock:
                source = self.source
                serial_port = self.serial_port
                serial_baud = self.serial_baud

            if source.lower() in {"none", "off", "disabled"}:
                with self._lock:
                    self._stats["camera_connected"] = False
                    self._stats["last_error"] = None
                self._publish_standby("CAMERA STANDBY", "Select esp32cam, 0 (webcam), or picam in Settings")
                time.sleep(0.5)
                continue

            cam: FrameSource | None = None
            try:
                cam = open_source(
                    source=source,
                    width=640,
                    height=480,
                    serial_port=serial_port,
                    baud=serial_baud,
                )
                with self._lock:
                    self._stats["last_error"] = None

                while not self._stop_event.is_set() and not self._restart_cam_event.is_set():
                    t0 = time.perf_counter()
                    ok, raw = cam.read()
                    if not ok or raw is None:
                        with self._lock:
                            self._stats["camera_connected"] = False
                        self._publish_standby(
                            "WAITING FOR CAMERA FRAMES",
                            f"Source '{source}' ({serial_port}) connected, waiting for stream...",
                        )
                        time.sleep(0.25)
                        continue

                    with self._lock:
                        mode = self.enhance
                        flip = self.flip_180

                    if flip:
                        raw = cv2.rotate(raw, cv2.ROTATE_180)
                    processed = self._enhancer.apply(raw, mode)
                    detections: list[Detection] = detector.detect(processed)

                    elapsed = max(time.perf_counter() - t0, 1e-6)
                    inst_fps = 1.0 / elapsed
                    smoothed_fps = inst_fps if smoothed_fps == 0.0 else (0.85 * smoothed_fps + 0.15 * inst_fps)

                    annotated = draw_hud(
                        processed,
                        detections=detections,
                        fps=smoothed_fps,
                        mode=mode,
                        backend=detector.backend_label,
                        source_name=cam.name,
                    )
                    thermal = cv2.applyColorMap(
                        cv2.cvtColor(processed, cv2.COLOR_BGR2GRAY), cv2.COLORMAP_INFERNO
                    )
                    self._encode_all(yolo=annotated, optical=processed, thermal=thermal)

                    max_conf = max((d.confidence for d in detections), default=0.0)
                    with self._lock:
                        self._stats.update(
                            {
                                "camera_connected": True,
                                "source": source,
                                "backend": detector.backend_label,
                                "enhance": mode.value,
                                "fps": round(smoothed_fps, 1),
                                "person_count": len(detections),
                                "max_confidence": round(max_conf, 3),
                                "detections": [
                                    {
                                        "x1": d.x1,
                                        "y1": d.y1,
                                        "x2": d.x2,
                                        "y2": d.y2,
                                        "confidence": round(d.confidence, 3),
                                    }
                                    for d in detections
                                ],
                                "last_error": None,
                                "updated_at": datetime.now(timezone.utc).isoformat(),
                            }
                        )
            except Exception as exc:
                with self._lock:
                    self._stats["camera_connected"] = False
                    self._stats["last_error"] = str(exc)
                self._publish_standby("CAMERA RECONNECTING", str(exc)[:64])
                time.sleep(1.5)
            finally:
                if cam is not None:
                    cam.close()
