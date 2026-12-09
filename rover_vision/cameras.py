"""Camera sources for laptop webcam/video, Raspberry Pi Camera (NoIR), and ESP32-CAM USB."""

from abc import ABC, abstractmethod
from pathlib import Path
import struct
import threading
import time

import cv2
import numpy as np


IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}
ESPCAM_FRAME_HEADER = b"\xff\xaa\xbb\xcc"


class FrameSource(ABC):
    """Unified interface for cameras, videos, and future thermal sensors."""

    @property
    @abstractmethod
    def name(self) -> str:
        """Human-readable source label for HUD and logs."""

    @abstractmethod
    def read(self) -> tuple[bool, np.ndarray | None]:
        """Return (ok, bgr_frame)."""

    @abstractmethod
    def close(self) -> None:
        """Release underlying device or file resources."""

    def __enter__(self) -> "FrameSource":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


class OpenCVCamera(FrameSource):
    """Reads frames from a laptop webcam index, video file, stream URL, or image."""

    def __init__(self, source: str, width: int = 640, height: int = 480) -> None:
        self._source_raw = source
        self._image_frame: np.ndarray | None = None
        self._cap: cv2.VideoCapture | None = None

        path = Path(source)
        if path.is_file() and path.suffix.lower() in IMAGE_EXTENSIONS:
            img = cv2.imread(str(path))
            if img is None:
                raise RuntimeError(f"Failed to read image file: {source}")
            self._image_frame = img
            return

        cap_target: int | str = int(source) if source.isdigit() else source
        self._cap = cv2.VideoCapture(cap_target)
        if not self._cap.isOpened():
            raise RuntimeError(
                f"Could not open video source '{source}'. "
                "Check webcam permissions or pass --source path/to/video.mp4."
            )
        if isinstance(cap_target, int):
            self._cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
            self._cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
            # Reduce buffer lag for live camera feeds
            self._cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)

    @property
    def name(self) -> str:
        return f"cam:{self._source_raw}" if self._source_raw.isdigit() else Path(self._source_raw).name

    def read(self) -> tuple[bool, np.ndarray | None]:
        if self._image_frame is not None:
            time.sleep(0.03)
            return True, self._image_frame.copy()
        assert self._cap is not None
        ok, frame = self._cap.read()
        return ok, frame if ok else None

    def close(self) -> None:
        if self._cap is not None:
            self._cap.release()
            self._cap = None


class PiCameraSource(FrameSource):
    """Reads frames from Raspberry Pi Camera / NoIR via picamera2."""

    def __init__(self, width: int = 640, height: int = 480) -> None:
        try:
            from picamera2 import Picamera2  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError(
                "picamera2 is not installed. On Raspberry Pi OS run:\n"
                "  sudo apt update && sudo apt install -y python3-picamera2"
            ) from exc

        self._picam2 = Picamera2()
        # Picamera2's "RGB888" outputs BGR byte order expected directly by OpenCV
        config = self._picam2.create_preview_configuration(
            main={"format": "RGB888", "size": (width, height)}
        )
        self._picam2.configure(config)
        self._picam2.start()
        # Allow auto-exposure / AWB to settle briefly
        time.sleep(0.5)

    @property
    def name(self) -> str:
        return "picam-noir"

    def read(self) -> tuple[bool, np.ndarray | None]:
        frame = self._picam2.capture_array()
        if frame is None:
            return False, None
        return True, frame

    def close(self) -> None:
        self._picam2.stop()
        self._picam2.close()


class EspCamSerialSource(FrameSource):
    """Reads JPEG frames over USB Serial from an ESP32-CAM-MB running espcam.cpp."""

    def __init__(
        self,
        port: str = "/dev/ttyUSB0",
        baud: int = 921600,
        wait_timeout_s: float = 15.0,
    ) -> None:
        try:
            import serial  # type: ignore[import-untyped]
        except ImportError as exc:
            raise RuntimeError("pyserial is required for ESP32-CAM USB streaming (pip install pyserial).") from exc

        self._serial_mod = serial
        self._port = port
        self._baud = baud
        self._ser = None
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._latest_frame: np.ndarray | None = None
        self._frame_seq = 0
        self._last_read_seq = -1

        self._open_serial()
        self._thread = threading.Thread(target=self._reader_loop, daemon=True)
        self._thread.start()

        # Wait briefly for first valid frame so callers know stream is alive
        deadline = time.monotonic() + wait_timeout_s
        while not self._stop_event.is_set() and time.monotonic() < deadline:
            with self._lock:
                if self._latest_frame is not None:
                    break
            time.sleep(0.05)

    def _open_serial(self) -> None:
        ser = self._serial_mod.Serial()
        ser.port = self._port
        ser.baudrate = self._baud
        ser.timeout = 0.5
        # Keep DTR/RTS low so opening serial does not reset the ESP32-CAM-MB
        ser.dsrdtr = False
        ser.rtscts = False
        ser.open()
        ser.dtr = False
        ser.rts = False
        self._ser = ser

    def _reader_loop(self) -> None:
        buf = bytearray()
        while not self._stop_event.is_set():
            try:
                if self._ser is None or not self._ser.is_open:
                    self._open_serial()
                chunk = self._ser.read(4096)
            except Exception:
                buf.clear()
                if self._ser is not None:
                    try:
                        self._ser.close()
                    except Exception:
                        pass
                    self._ser = None
                time.sleep(0.5)
                continue

            if not chunk:
                continue

            buf.extend(chunk)
            while True:
                idx = buf.find(ESPCAM_FRAME_HEADER)
                if idx == -1:
                    if len(buf) > 3:
                        del buf[:-3]
                    break
                if idx > 0:
                    del buf[:idx]
                if len(buf) < 8:
                    break

                frame_len = struct.unpack("<I", buf[4:8])[0]
                if frame_len == 0 or frame_len > 200_000:
                    del buf[:4]
                    continue
                if len(buf) < 8 + frame_len:
                    break

                jpg_bytes = bytes(buf[8 : 8 + frame_len])
                del buf[: 8 + frame_len]

                arr = np.frombuffer(jpg_bytes, dtype=np.uint8)
                decoded = cv2.imdecode(arr, cv2.IMREAD_COLOR)
                if decoded is not None:
                    with self._lock:
                        self._latest_frame = decoded
                        self._frame_seq += 1

    @property
    def name(self) -> str:
        return f"esp32cam:{Path(self._port).name}"

    def read(self) -> tuple[bool, np.ndarray | None]:
        # Wait up to ~200ms for a fresh frame to avoid busy-spinning
        deadline = time.monotonic() + 0.2
        while not self._stop_event.is_set():
            with self._lock:
                if self._latest_frame is not None and self._frame_seq != self._last_read_seq:
                    self._last_read_seq = self._frame_seq
                    return True, self._latest_frame.copy()
                cached = self._latest_frame.copy() if self._latest_frame is not None else None
            if time.monotonic() >= deadline:
                return (cached is not None), cached
            time.sleep(0.01)
        return False, None

    def close(self) -> None:
        self._stop_event.set()
        if self._thread.is_alive():
            self._thread.join(timeout=1.0)
        if self._ser is not None:
            try:
                self._ser.close()
            except Exception:
                pass
            self._ser = None


def open_source(
    source: str,
    width: int = 640,
    height: int = 480,
    serial_port: str = "/dev/ttyUSB0",
    baud: int = 921600,
) -> FrameSource:
    """Create the appropriate FrameSource for ESP32-CAM USB, Pi Camera, webcam, or file/URL."""
    lower = source.lower()
    if lower in {"picam", "picam2", "noir", "rpi"}:
        return PiCameraSource(width=width, height=height)
    if lower in {"esp32cam", "espcam", "esp32-cam", "usbcam"}:
        return EspCamSerialSource(port=serial_port, baud=baud)
    if source.startswith("/dev/tty") or source.upper().startswith("COM"):
        return EspCamSerialSource(port=source, baud=baud)
    return OpenCVCamera(source=source, width=width, height=height)
