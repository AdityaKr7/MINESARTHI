"""Tests for ESP32-CAM serial parser and KAVACH live FastAPI backend."""

import os
import struct
from unittest.mock import patch

import cv2
from fastapi.testclient import TestClient
import numpy as np

os.environ["ROVER_DISABLE_CAMERA"] = "1"

from kavach.backend.server import app
from kavach.backend.vision_service import default_camera_source
from rover_vision.cameras import ESPCAM_FRAME_HEADER, EspCamSerialSource


class _FakeSerial:
    def __init__(self, payload: bytes) -> None:
        self._payload = payload
        self._offset = 0
        self.is_open = True
        self.port = "/dev/ttyUSB0"
        self.baudrate = 921600
        self.timeout = 0.5
        self.dsrdtr = False
        self.rtscts = False
        self.dtr = False
        self.rts = False

    def open(self) -> None:
        self.is_open = True

    def read(self, size: int) -> bytes:
        if self._offset >= len(self._payload):
            return b""
        chunk = self._payload[self._offset : self._offset + size]
        self._offset += len(chunk)
        return chunk

    def close(self) -> None:
        self.is_open = False


def test_espcam_serial_parses_framed_jpeg() -> None:
    img = np.full((60, 80, 3), 140, dtype=np.uint8)
    ok, encoded = cv2.imencode(".jpg", img)
    assert ok
    jpg_bytes = encoded.tobytes()
    framed = b"boot noise\r\n" + ESPCAM_FRAME_HEADER + struct.pack("<I", len(jpg_bytes)) + jpg_bytes

    fake_ser = _FakeSerial(framed)
    with patch("serial.Serial", return_value=fake_ser):
        src = EspCamSerialSource(port="/dev/ttyUSB0", baud=921600, wait_timeout_s=2.0)
        try:
            got_ok, frame = src.read()
            assert got_ok
            assert frame is not None
            assert frame.shape == (60, 80, 3)
        finally:
            src.close()


def test_default_camera_source_detects_picamera2() -> None:
    with patch("importlib.util.find_spec", return_value=object()):
        assert default_camera_source() == "picam"
    with patch("importlib.util.find_spec", return_value=None):
        assert default_camera_source() == "0"


def test_kavach_backend_live_telemetry_control_and_prediction() -> None:
    with TestClient(app) as client:
        health = client.get("/api/health")
        assert health.status_code == 200
        assert health.json()["status"] == "OK"

        # Simulate ESP32 rover pushing MQ-4, MQ-7, DHT22 over Wi-Fi
        telem_res = client.post(
            "/api/telemetry/esp32",
            json={
                "ch4_pct": 2.45,
                "mq4_raw": 1950,
                "co_ppm": 34.5,
                "mq7_raw": 1520,
                "temperature": 31.8,
                "humidity": 68.4,
                "rssi": -54,
            },
        )
        assert telem_res.status_code == 200
        assert telem_res.json()["sensors"]["ch4_pct"] == 2.45

        state_res = client.get("/api/live-state")
        assert state_res.status_code == 200
        state = state_res.json()
        assert state["rover"]["esp32_online"] is True
        assert state["sensors"]["co_ppm"] == 34.5
        assert state["sensors"]["temperature"] == 31.8
        assert len(state["history"]) >= 1

        # Verify snapshot endpoint returns valid JPEG even in standby
        snap_res = client.get("/video/snapshot/yolo.jpg")
        assert snap_res.status_code == 200
        assert snap_res.headers["content-type"] == "image/jpeg"

        # Verify vision config endpoint
        cfg_res = client.post("/api/vision/config", json={"enhance": "noir"})
        assert cfg_res.status_code == 200
        assert cfg_res.json()["vision"]["enhance"] == "noir"

        # Verify control endpoint
        ctrl_res = client.post(
            "/api/rover/control",
            json={"steering": 25, "throttle": 80, "action": "drive"},
        )
        assert ctrl_res.status_code == 200
        assert ctrl_res.json()["command"]["throttle"] == 80

        # Verify WebSocket stream delivers live-state JSON
        with client.websocket_connect("/ws/live") as ws:
            ws_msg = ws.receive_json()
            assert ws_msg["sensors"]["ch4_pct"] == 2.45

        # Verify LSTM + A* prediction endpoint
        pred_res = client.post(
            "/api/kavach/telemetry-prediction",
            json={
                "rover_node": "T-B",
                "exit_node": "SURFACE_PORTAL",
                "nodes": [
                    {"node_id": "T-A", "x": 120, "y": 100, "ch4": 1.0, "o3": 0.03, "h2s": 2.0, "temperature": 28.0, "humidity": 60.0, "airflow_speed": 1.2},
                    {"node_id": "T-B", "x": 260, "y": 280, "ch4": 2.45, "o3": 0.05, "h2s": 4.0, "temperature": 31.8, "humidity": 68.4, "airflow_speed": 0.5},
                    {"node_id": "SURFACE_PORTAL", "x": 500, "y": 50, "ch4": 0.1, "o3": 0.01, "h2s": 0.2, "temperature": 22.0, "humidity": 50.0, "airflow_speed": 2.0},
                ],
                "segments": [
                    {"source": "T-B", "target": "T-A", "distance_meters": 60.0},
                    {"source": "T-A", "target": "SURFACE_PORTAL", "distance_meters": 120.0},
                ],
            },
        )
        assert pred_res.status_code == 200
        pred = pred_res.json()
        assert pred["evacuation_routing"]["status"] == "OPTIMAL_EVACUATION_CLEAR"
        assert pred["evacuation_routing"]["path"] == ["T-B", "T-A", "SURFACE_PORTAL"]
