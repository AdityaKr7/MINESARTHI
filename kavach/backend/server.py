"""
KAVACH - Autonomous Subterranean Mine Rescue Rover Backend
==========================================================
Unified Raspberry Pi 5 / Laptop Server:
- Live ESP32-CAM USB (or Webcam / Pi Cam) + YOLOv8 Human Detection MJPEG streams
- Live ESP32 Rover Wi-Fi Telemetry (MQ-4 CH4, MQ-7 CO, DHT22 Temp/Humidity)
- Live WebSocket & REST state feed for the KAVACH Dashboard
- Spatio-Temporal Gas Diffusion, LSTM Multi-Horizon Forecasting, Dynamic A* & LLM Directive
"""

from __future__ import annotations

import argparse
import asyncio
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import heapq
import json
import math
import os
from pathlib import Path
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Tuple
import urllib.request

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
import numpy as np
from openai import OpenAI
from pydantic import BaseModel, Field
import torch
import torch.nn as nn

# Ensure both repo root and backend dir are importable
BACKEND_DIR = Path(__file__).resolve().parent
KAVACH_DIR = BACKEND_DIR.parent
REPO_ROOT = KAVACH_DIR.parent
for p in (str(BACKEND_DIR), str(REPO_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from esp32_serial import Esp32SerialBridge
from vision_service import LiveVisionService, default_camera_source

load_dotenv(KAVACH_DIR / ".env")
load_dotenv(BACKEND_DIR / ".env")

# -----------------------------------------------------------------------------
# 1. CONFIGURATION & TOXICITY THRESHOLDS (OSHA / DGMS Standard)
# -----------------------------------------------------------------------------
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")

THRESHOLDS = {
    "CH4_LEL_PCT": 5.0,
    "O3_LETHAL_PPM": 0.20,
    "H2S_LETHAL_PPM": 20.0,
    "CO_CEILING_PPM": 25.0,
}

# -----------------------------------------------------------------------------
# 2. DATA MODELS
# -----------------------------------------------------------------------------
class NodeTelemetry(BaseModel):
    node_id: str
    x: float
    y: float
    ch4: float
    o3: float
    h2s: float
    temperature: float
    humidity: float
    airflow_speed: float
    timestamp: Optional[str] = None


class TunnelSegment(BaseModel):
    source: str
    target: str
    distance_meters: float


class TelemetryPayload(BaseModel):
    timestamp: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    rover_node: str = "T-B"
    exit_node: str = "SURFACE_PORTAL"
    nodes: List[NodeTelemetry]
    segments: List[TunnelSegment]


class Esp32TelemetryIn(BaseModel):
    ch4_pct: float = Field(default=0.0, ge=0.0, le=100.0)
    mq4_raw: Optional[int] = None
    co_ppm: float = Field(default=0.0, ge=0.0, le=5000.0)
    mq7_raw: Optional[int] = None
    temperature: float = Field(default=28.0, ge=-40.0, le=120.0)
    humidity: float = Field(default=55.0, ge=0.0, le=100.0)
    o2_pct: Optional[float] = None
    h2s_ppm: Optional[float] = None
    co2_pct: Optional[float] = None
    no2_ppm: Optional[float] = None
    battery_pct: Optional[float] = None
    rssi: Optional[int] = None
    rover_ip: Optional[str] = None
    emergency_stop: bool = False
    uptime_ms: Optional[int] = None


class RoverControlCommand(BaseModel):
    steering: int = Field(default=0, ge=-127, le=127)
    throttle: int = Field(default=0, ge=-127, le=127)
    action: str = "drive"  # drive | stop | auto_return | drop_sos


class VisionConfigUpdate(BaseModel):
    enhance: Optional[str] = None
    source: Optional[str] = None
    serial_port: Optional[str] = None
    conf: Optional[float] = None


# -----------------------------------------------------------------------------
# 3. LSTM MULTI-HORIZON TIME-SERIES FORECASTING MODEL
# -----------------------------------------------------------------------------
class SpatioTemporalGasLSTM(nn.Module):
    def __init__(self, input_dim=6, hidden_dim=64, num_layers=2, horizons=3, num_gases=3):
        super().__init__()
        self.horizons = horizons
        self.num_gases = num_gases
        self.lstm = nn.LSTM(
            input_size=input_dim,
            hidden_size=hidden_dim,
            num_layers=num_layers,
            batch_first=True,
            bidirectional=False,
            dropout=0.1,
        )
        self.fc = nn.Sequential(
            nn.Linear(hidden_dim, 32),
            nn.ReLU(),
            nn.Linear(32, horizons * num_gases),
        )

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        lstm_out, _ = self.lstm(x)
        last_step = lstm_out[:, -1, :]
        prediction = self.fc(last_step)
        return prediction.view(-1, self.horizons, self.num_gases)


lstm_model = SpatioTemporalGasLSTM()
lstm_model.eval()


def forecast_node_gases(history_sequence: np.ndarray) -> Dict[str, Dict[str, float]]:
    with torch.no_grad():
        x_tensor = torch.tensor(history_sequence, dtype=torch.float32).unsqueeze(0)
        preds = lstm_model(x_tensor).squeeze(0).numpy()

    return {
        "T+10": {
            "CH4": float(max(0.0, preds[0, 0])),
            "O3": float(max(0.0, preds[0, 1])),
            "H2S": float(max(0.0, preds[0, 2])),
        },
        "T+20": {
            "CH4": float(max(0.0, preds[1, 0])),
            "O3": float(max(0.0, preds[1, 1])),
            "H2S": float(max(0.0, preds[1, 2])),
        },
        "T+30": {
            "CH4": float(max(0.0, preds[2, 0])),
            "O3": float(max(0.0, preds[2, 1])),
            "H2S": float(max(0.0, preds[2, 2])),
        },
    }


# -----------------------------------------------------------------------------
# 4. SPATIAL ADVECTION-DIFFUSION & TIME-TO-TOXICITY CALCULATOR
# -----------------------------------------------------------------------------
def calculate_diffusion_velocity(
    c1: float,
    c2: float,
    dist: float,
    airflow_v: float,
    molecular_diff_coeff: float = 0.22,
) -> float:
    grad_c = abs(c1 - c2) / max(dist, 1.0)
    avg_c = (c1 + c2) / 2.0 + 1e-4
    fickian_rate = molecular_diff_coeff * (grad_c / avg_c)
    return round(float(airflow_v + fickian_rate), 3)


def compute_time_to_toxicity(
    current_val: float, future_10: float, future_20: float, threshold: float
) -> Optional[float]:
    if current_val >= threshold:
        return 0.0
    delta_rate = (future_10 - current_val) / 10.0
    if delta_rate <= 0.001:
        delta_rate_20 = (future_20 - current_val) / 20.0
        if delta_rate_20 <= 0.001:
            return None
        delta_rate = delta_rate_20
    remaining = threshold - current_val
    minutes = remaining / delta_rate
    return round(float(minutes), 1) if minutes > 0 else 0.0


# -----------------------------------------------------------------------------
# 5. DYNAMIC RISK-WEIGHTED A* PATHFINDING
# -----------------------------------------------------------------------------
class TunnelGraph:
    def __init__(self) -> None:
        self.adj: Dict[str, List[Tuple[str, float]]] = {}
        self.coords: Dict[str, Tuple[float, float]] = {}
        self.node_data: Dict[str, Dict[str, Any]] = {}

    def add_node(self, node_id: str, x: float, y: float, data: Dict[str, Any]) -> None:
        self.coords[node_id] = (x, y)
        self.node_data[node_id] = data
        if node_id not in self.adj:
            self.adj[node_id] = []

    def add_edge(self, u: str, v: str, dist: float) -> None:
        self.adj.setdefault(u, []).append((v, dist))
        self.adj.setdefault(v, []).append((u, dist))


def dynamic_a_star(graph: TunnelGraph, start_node: str, goal_node: str) -> Dict[str, Any]:
    if start_node not in graph.coords or goal_node not in graph.coords:
        return {"error": f"Invalid start ({start_node}) or goal ({goal_node})"}

    def heuristic(a: str, b: str) -> float:
        xa, ya = graph.coords[a]
        xb, yb = graph.coords[b]
        return math.hypot(xa - xb, ya - yb)

    frontier: List[Tuple[float, str]] = []
    heapq.heappush(frontier, (0.0, start_node))
    came_from: Dict[str, Optional[str]] = {start_node: None}
    cost_so_far: Dict[str, float] = {start_node: 0.0}

    while frontier:
        _, current = heapq.heappop(frontier)
        if current == goal_node:
            break

        curr_data = graph.node_data.get(current, {})
        for neighbor, distance in graph.adj.get(current, []):
            nbr_data = graph.node_data.get(neighbor, {})
            ch4_curr = nbr_data.get("ch4", 0.0)
            h2s_curr = nbr_data.get("h2s", 0.0)
            o3_curr = nbr_data.get("o3", 0.0)

            if (
                ch4_curr >= THRESHOLDS["CH4_LEL_PCT"]
                or h2s_curr >= THRESHOLDS["H2S_LETHAL_PPM"]
                or o3_curr >= THRESHOLDS["O3_LETHAL_PPM"]
            ):
                continue

            risk_penalty = (
                1.0
                + 12.0 * (ch4_curr / THRESHOLDS["CH4_LEL_PCT"]) ** 2
                + 15.0 * (h2s_curr / THRESHOLDS["H2S_LETHAL_PPM"]) ** 2
                + 8.0 * (o3_curr / THRESHOLDS["O3_LETHAL_PPM"]) ** 2
            )
            diff_velocity = calculate_diffusion_velocity(
                curr_data.get("ch4", 0.0),
                ch4_curr,
                distance,
                curr_data.get("airflow_speed", 0.5),
            )
            step_cost = distance * risk_penalty * (1.0 + diff_velocity * 1.5)
            new_cost = cost_so_far[current] + step_cost

            if neighbor not in cost_so_far or new_cost < cost_so_far[neighbor]:
                cost_so_far[neighbor] = new_cost
                heapq.heappush(frontier, (new_cost + heuristic(neighbor, goal_node), neighbor))
                came_from[neighbor] = current

    if goal_node not in came_from:
        return {
            "status": "BLOCKED",
            "message": "All paths to surface exit are cut off by lethal toxic gas diffusion!",
            "path": [],
            "total_risk_cost": float("inf"),
            "distance_meters": 0.0,
        }

    path: List[str] = []
    curr: Optional[str] = goal_node
    while curr is not None:
        path.append(curr)
        curr = came_from[curr]
    path.reverse()

    total_physical_dist = 0.0
    for i in range(len(path) - 1):
        u, v = path[i], path[i + 1]
        for nbr, d in graph.adj[u]:
            if nbr == v:
                total_physical_dist += d
                break

    return {
        "status": "OPTIMAL_EVACUATION_CLEAR",
        "path": path,
        "total_risk_cost": round(cost_so_far[goal_node], 2),
        "distance_meters": round(total_physical_dist, 1),
        "waypoints": [{"node_id": n, "x": graph.coords[n][0], "y": graph.coords[n][1]} for n in path],
    }


# -----------------------------------------------------------------------------
# 6. OPENAI LLM EMERGENCY DIRECTIVE GENERATOR
# -----------------------------------------------------------------------------
openai_client = (
    OpenAI(api_key=OPENAI_API_KEY)
    if (OPENAI_API_KEY and OPENAI_API_KEY.startswith("sk-"))
    else None
)

SYSTEM_PROMPT = (
    "You are the KAVACH Emergency Command AI. You receive real-time JSON arrays containing "
    "current and forecasted gas levels (Methane, Ozone, Sulfur), diffusion rates, and tunnel topology. "
    "Your job is to output a maximum 3-sentence, high-urgency rescue directive. "
    "State the highest gas threat, the estimated time until lethal limits are reached, "
    "and explicitly state the safest exit route by naming the clear tunnels. "
    "Never output conversational filler."
)


def generate_emergency_directive(
    evacuation_result: Dict[str, Any], gas_summary: Dict[str, Any]
) -> str:
    prompt_payload = {
        "evacuation_path": evacuation_result.get("path"),
        "path_status": evacuation_result.get("status"),
        "highest_threat": gas_summary.get("critical_gas"),
        "min_time_to_lethal": gas_summary.get("min_time_to_toxicity_min"),
        "critical_tunnel": gas_summary.get("critical_zone"),
        "diffusion_speed_m_s": gas_summary.get("max_diffusion_velocity"),
    }

    if openai_client:
        try:
            response = openai_client.chat.completions.create(
                model="gpt-4o-mini",
                messages=[
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": f"Sensor & Routing Telemetry: {prompt_payload}"},
                ],
                temperature=0.2,
                max_tokens=150,
            )
            if response.choices and response.choices[0].message.content:
                return response.choices[0].message.content.strip()
        except Exception:
            pass

    path_str = " -> ".join(evacuation_result.get("path", [])) or "Hold position / await ventilation"
    ttt = gas_summary.get("min_time_to_toxicity_min")
    ttt_str = f"{ttt} minutes" if ttt is not None else ">30 minutes (sub-lethal)"
    return (
        f"ALERT: {gas_summary.get('critical_gas')} in {gas_summary.get('critical_zone')} "
        f"(estimated threshold window: {ttt_str}). "
        f"Safest evacuation vector: {path_str}. "
        f"Maintain ventilation airflow against {gas_summary.get('max_diffusion_velocity')} m/s plume dispersion."
    )


# -----------------------------------------------------------------------------
# 7. LIVE ROVER STATE STORE + WEBSOCKET HUB
# -----------------------------------------------------------------------------
class LiveStateStore:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.last_esp32_monotonic: float = 0.0
        self.rover_ip: Optional[str] = None
        self.sensors: Dict[str, Any] = {
            "ch4_pct": 0.45,
            "mq4_raw": 0,
            "co_ppm": 8.0,
            "mq7_raw": 0,
            "temperature": 27.5,
            "humidity": 58.0,
            "o2_pct": 20.6,
            "h2s_ppm": 1.2,
            "co2_pct": 0.4,
            "no2_ppm": 0.5,
            "battery_pct": 85.0,
            "rssi": None,
            "emergency_stop": False,
            "updated_at": None,
        }
        self.history: deque[Dict[str, Any]] = deque(maxlen=60)
        self.incidents: deque[Dict[str, str]] = deque(maxlen=40)
        self.last_control: Dict[str, Any] = {
            "steering": 0,
            "throttle": 0,
            "action": "stop",
            "updated_at": None,
        }
        self._last_alert_logged_at: float = 0.0
        self._add_incident("info", "KAVACH Live Backend initialized. Waiting for ESP32 & ESP32-CAM link.")

    def _add_incident(self, level: str, desc: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        self.incidents.appendleft({"time": stamp, "level": level, "desc": desc})

    def update_from_esp32(self, data: Esp32TelemetryIn, client_ip: Optional[str]) -> Dict[str, Any]:
        now_mono = time.monotonic()
        now_iso = datetime.now(timezone.utc).isoformat()
        o2_est = data.o2_pct if data.o2_pct is not None else round(max(16.0, 20.9 - data.ch4_pct * 0.45), 1)
        h2s_est = data.h2s_ppm if data.h2s_ppm is not None else round(1.2 + data.co_ppm * 0.04, 1)
        co2_est = data.co2_pct if data.co2_pct is not None else round(0.4 + data.ch4_pct * 0.25, 2)
        no2_est = data.no2_ppm if data.no2_ppm is not None else round(0.5 + data.co_ppm * 0.02, 1)

        with self.lock:
            was_offline = (now_mono - self.last_esp32_monotonic) > 5.0
            self.last_esp32_monotonic = now_mono
            if data.rover_ip:
                self.rover_ip = data.rover_ip
            elif client_ip:
                self.rover_ip = client_ip

            self.sensors.update(
                {
                    "ch4_pct": round(data.ch4_pct, 2),
                    "mq4_raw": data.mq4_raw,
                    "co_ppm": round(data.co_ppm, 1),
                    "mq7_raw": data.mq7_raw,
                    "temperature": round(data.temperature, 1),
                    "humidity": round(data.humidity, 1),
                    "o2_pct": o2_est,
                    "h2s_ppm": h2s_est,
                    "co2_pct": co2_est,
                    "no2_ppm": no2_est,
                    "battery_pct": data.battery_pct if data.battery_pct is not None else self.sensors["battery_pct"],
                    "rssi": data.rssi,
                    "emergency_stop": data.emergency_stop,
                    "updated_at": now_iso,
                }
            )
            self.history.append(
                {
                    "time": datetime.now().strftime("%H:%M:%S"),
                    "ch4_pct": self.sensors["ch4_pct"],
                    "co_ppm": self.sensors["co_ppm"],
                    "o2_pct": o2_est,
                    "temperature": self.sensors["temperature"],
                    "humidity": self.sensors["humidity"],
                }
            )
            if was_offline:
                via = f"USB ({self.rover_ip})" if (self.rover_ip or "").startswith("usb:") else f"Wi-Fi ({self.rover_ip})"
                self._add_incident("info", f"ESP32 Rover telemetry connected via {via}.")
            if (data.ch4_pct >= 2.0 or data.co_ppm >= 25.0) and (now_mono - self._last_alert_logged_at) > 10.0:
                self._last_alert_logged_at = now_mono
                self._add_incident(
                    "crit" if data.ch4_pct >= 3.5 else "warn",
                    f"Sensor Hazard: MQ-4 CH4={data.ch4_pct:.2f}% | MQ-7 CO={data.co_ppm:.1f} ppm | Temp={data.temperature:.1f}°C",
                )
            return dict(self.sensors)

    def record_control(self, cmd: RoverControlCommand) -> Tuple[Optional[str], Dict[str, Any]]:
        with self.lock:
            self.last_control = {
                "steering": cmd.steering,
                "throttle": cmd.throttle,
                "action": cmd.action,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
            if cmd.action in {"stop", "auto_return", "drop_sos"}:
                self._add_incident("warn" if cmd.action == "stop" else "info", f"Rover Command: {cmd.action.upper()}")
            return self.rover_ip, dict(self.last_control)

    def snapshot(
        self,
        vision_stats: Dict[str, Any],
        usb_status: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        now_mono = time.monotonic()
        with self.lock:
            esp32_online = (now_mono - self.last_esp32_monotonic) <= 5.0
            link_type = "offline"
            if esp32_online:
                link_type = "usb" if (self.rover_ip or "").startswith("usb:") else "wifi"
            return {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "rover": {
                    "esp32_online": esp32_online,
                    "esp32_link": link_type,
                    "rover_ip": self.rover_ip,
                    "usb_serial": usb_status or {},
                    "last_control": dict(self.last_control),
                },
                "sensors": dict(self.sensors),
                "history": list(self.history),
                "vision": vision_stats,
                "incidents": list(self.incidents),
            }


def _forward_control_to_esp32(rover_ip: str, cmd: RoverControlCommand) -> None:
    """Best-effort HTTP forward to ESP32 rover over Wi-Fi (non-blocking)."""
    try:
        payload = json.dumps(cmd.model_dump()).encode("utf-8")
        req = urllib.request.Request(
            f"http://{rover_ip}/control",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=0.35):
            pass
    except Exception:
        pass


# -----------------------------------------------------------------------------
# 8. RUNTIME SINGLETONS & FASTAPI LIFESPAN
# -----------------------------------------------------------------------------
vision_service = LiveVisionService(
    source=os.getenv("ROVER_CAM_SOURCE") or default_camera_source(),
    serial_port=os.getenv("ROVER_SERIAL_PORT", "/dev/ttyUSB0"),
    serial_baud=int(os.getenv("ROVER_SERIAL_BAUD", "921600")),
    model_path=os.getenv("ROVER_MODEL", "") or None,
    imgsz=int(os.getenv("ROVER_IMGSZ", "320")),
    conf=float(os.getenv("ROVER_CONF", "0.45")),
    flip_180=os.getenv("ROVER_CAM_FLIP", "0") == "1",
    enabled=os.getenv("ROVER_DISABLE_CAMERA", "0") != "1",
)
state_store = LiveStateStore()
_main_loop: Optional[asyncio.AbstractEventLoop] = None


def _on_usb_telemetry(data: Dict[str, Any], link_source: str) -> None:
    try:
        payload = Esp32TelemetryIn(**data)
    except Exception:
        return
    state_store.update_from_esp32(payload, client_ip=link_source)
    if _main_loop is not None and _main_loop.is_running():
        snap = state_store.snapshot(vision_service.get_stats(), esp32_serial.get_status())
        asyncio.run_coroutine_threadsafe(ws_hub.broadcast(snap), _main_loop)


esp32_serial = Esp32SerialBridge(
    port=os.getenv("ESP32_SERIAL_PORT", "auto"),
    baud=int(os.getenv("ESP32_SERIAL_BAUD", "115200")),
    on_telemetry=_on_usb_telemetry,
    enabled=os.getenv("ESP32_DISABLE_SERIAL", "0") != "1",
)


class WebSocketHub:
    def __init__(self) -> None:
        self.connections: set[WebSocket] = set()

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        self.connections.add(ws)

    def disconnect(self, ws: WebSocket) -> None:
        self.connections.discard(ws)

    async def broadcast(self, message: Dict[str, Any]) -> None:
        dead: List[WebSocket] = []
        for ws in list(self.connections):
            try:
                await ws.send_json(message)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.connections.discard(ws)


ws_hub = WebSocketHub()


@asynccontextmanager
async def lifespan(_: FastAPI):
    global _main_loop
    _main_loop = asyncio.get_running_loop()
    vision_service.start()
    esp32_serial.start(loop=_main_loop)
    yield
    esp32_serial.stop()
    vision_service.stop()
    _main_loop = None


app = FastAPI(
    title="KAVACH Autonomous Mine Rescue AI Engine",
    description="Live ESP32-CAM YOLOv8, Wi-Fi Telemetry, LSTM Forecasting & A* Routing",
    version="3.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# -----------------------------------------------------------------------------
# 9. HEALTH, TELEMETRY, CONTROL, VISION & AI ENDPOINTS
# -----------------------------------------------------------------------------
@app.get("/api/health")
async def health() -> Dict[str, Any]:
    snap = state_store.snapshot(vision_service.get_stats(), esp32_serial.get_status())
    return {
        "status": "OK",
        "esp32_online": snap["rover"]["esp32_online"],
        "esp32_link": snap["rover"]["esp32_link"],
        "usb_serial": snap["rover"]["usb_serial"],
        "camera_connected": snap["vision"]["camera_connected"],
        "source": snap["vision"]["source"],
        "backend": snap["vision"]["backend"],
        "enhance": snap["vision"]["enhance"],
    }


@app.get("/api/live-state")
async def get_live_state() -> Dict[str, Any]:
    return state_store.snapshot(vision_service.get_stats(), esp32_serial.get_status())


@app.post("/api/telemetry/esp32")
async def ingest_esp32_telemetry(payload: Esp32TelemetryIn, request: Request) -> Dict[str, Any]:
    client_ip = request.client.host if request.client else None
    updated = state_store.update_from_esp32(payload, client_ip)
    await ws_hub.broadcast(state_store.snapshot(vision_service.get_stats(), esp32_serial.get_status()))
    return {"status": "OK", "sensors": updated}


@app.post("/api/rover/control")
async def send_rover_control(cmd: RoverControlCommand) -> Dict[str, Any]:
    rover_ip, recorded = state_store.record_control(cmd)
    forwarded_to: Optional[str] = None
    if esp32_serial.send_command(cmd.model_dump()):
        forwarded_to = esp32_serial.get_status().get("active_port")
    elif rover_ip and not rover_ip.startswith("usb:"):
        forwarded_to = rover_ip
        threading.Thread(
            target=_forward_control_to_esp32,
            args=(rover_ip, cmd),
            daemon=True,
        ).start()
    await ws_hub.broadcast(state_store.snapshot(vision_service.get_stats(), esp32_serial.get_status()))
    return {
        "status": "OK",
        "forwarded_to": forwarded_to,
        "command": recorded,
    }


@app.post("/api/vision/config")
async def update_vision_config(cfg: VisionConfigUpdate) -> Dict[str, Any]:
    try:
        stats = vision_service.update_config(
            enhance=cfg.enhance,
            source=cfg.source,
            serial_port=cfg.serial_port,
            conf=cfg.conf,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"status": "OK", "vision": stats}


@app.get("/video/{kind}.mjpg")
async def stream_video(kind: str) -> StreamingResponse:
    if kind not in {"yolo", "optical", "thermal"}:
        raise HTTPException(status_code=404, detail="Unknown stream kind")
    return StreamingResponse(
        vision_service.mjpeg_stream(kind),
        media_type="multipart/x-mixed-replace; boundary=frame",
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/video/snapshot/{kind}.jpg")
async def get_snapshot(kind: str) -> Response:
    if kind not in {"yolo", "optical", "thermal"}:
        raise HTTPException(status_code=404, detail="Unknown snapshot kind")
    jpeg = vision_service.get_jpeg(kind)
    if jpeg is None:
        raise HTTPException(status_code=503, detail="No frame available yet")
    return Response(content=jpeg, media_type="image/jpeg")


@app.websocket("/ws/live")
async def websocket_live(ws: WebSocket) -> None:
    await ws_hub.connect(ws)
    try:
        while True:
            await ws.send_json(state_store.snapshot(vision_service.get_stats(), esp32_serial.get_status()))
            await asyncio.sleep(0.45)
    except (WebSocketDisconnect, Exception):
        ws_hub.disconnect(ws)


@app.post("/api/kavach/telemetry-prediction")
async def process_telemetry_and_route(payload: TelemetryPayload) -> Dict[str, Any]:
    graph = TunnelGraph()
    forecasts_by_node: Dict[str, Any] = {}
    time_to_toxicity_map: Dict[str, Any] = {}
    diffusion_velocities: List[Dict[str, Any]] = []

    min_time_to_lethal = 999.0
    critical_gas = "None"
    critical_zone = "None"
    max_diffusion_v = 0.0

    for node in payload.nodes:
        history_seq = np.zeros((12, 6))
        for t in range(12):
            history_seq[t] = [
                node.ch4 * (0.85 + 0.012 * t),
                node.o3 * (0.88 + 0.010 * t),
                node.h2s * (0.90 + 0.008 * t),
                node.temperature,
                node.humidity,
                node.airflow_speed,
            ]

        node_forecast = forecast_node_gases(history_seq)
        forecasts_by_node[node.node_id] = node_forecast

        ch4_ttt = compute_time_to_toxicity(
            node.ch4,
            node_forecast["T+10"]["CH4"],
            node_forecast["T+20"]["CH4"],
            THRESHOLDS["CH4_LEL_PCT"],
        )
        h2s_ttt = compute_time_to_toxicity(
            node.h2s,
            node_forecast["T+10"]["H2S"],
            node_forecast["T+20"]["H2S"],
            THRESHOLDS["H2S_LETHAL_PPM"],
        )
        o3_ttt = compute_time_to_toxicity(
            node.o3,
            node_forecast["T+10"]["O3"],
            node_forecast["T+20"]["O3"],
            THRESHOLDS["O3_LETHAL_PPM"],
        )

        time_to_toxicity_map[node.node_id] = {
            "CH4_minutes": ch4_ttt,
            "H2S_minutes": h2s_ttt,
            "O3_minutes": o3_ttt,
        }

        for g_name, ttt in [
            ("Methane (CH4)", ch4_ttt),
            ("Hydrogen Sulfide (H2S)", h2s_ttt),
            ("Ozone (O3)", o3_ttt),
        ]:
            if ttt is not None and ttt < min_time_to_lethal:
                min_time_to_lethal = ttt
                critical_gas = g_name
                critical_zone = node.node_id

        graph.add_node(
            node.node_id,
            node.x,
            node.y,
            {
                "ch4": node.ch4,
                "o3": node.o3,
                "h2s": node.h2s,
                "airflow_speed": node.airflow_speed,
            },
        )

    for seg in payload.segments:
        graph.add_edge(seg.source, seg.target, seg.distance_meters)
        u_data = graph.node_data.get(seg.source, {})
        v_data = graph.node_data.get(seg.target, {})
        diff_v = calculate_diffusion_velocity(
            u_data.get("ch4", 0.0),
            v_data.get("ch4", 0.0),
            seg.distance_meters,
            u_data.get("airflow_speed", 0.5),
        )
        max_diffusion_v = max(max_diffusion_v, diff_v)
        diffusion_velocities.append(
            {
                "segment": f"{seg.source} <-> {seg.target}",
                "diffusion_velocity_m_s": diff_v,
            }
        )

    routing_result = dynamic_a_star(graph, payload.rover_node, payload.exit_node)
    gas_summary = {
        "critical_gas": critical_gas if min_time_to_lethal < 900 else "Atmosphere Sub-Lethal",
        "min_time_to_toxicity_min": round(min_time_to_lethal, 1) if min_time_to_lethal < 900 else None,
        "critical_zone": critical_zone,
        "max_diffusion_velocity": max_diffusion_v,
    }
    directive_text = generate_emergency_directive(routing_result, gas_summary)

    return {
        "status": "SUCCESS",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "emergency_directive": directive_text,
        "gas_hazard_summary": gas_summary,
        "time_to_toxicity": time_to_toxicity_map,
        "lstm_forecasts": forecasts_by_node,
        "diffusion_dynamics": diffusion_velocities,
        "evacuation_routing": routing_result,
    }


# Serve built dashboard if kavach/dist exists (handy for single-command deployment)
DIST_DIR = KAVACH_DIR / "dist"
if DIST_DIR.is_dir():
    app.mount("/assets", StaticFiles(directory=str(DIST_DIR / "assets")), name="assets")

    @app.get("/")
    async def serve_index() -> FileResponse:
        return FileResponse(str(DIST_DIR / "index.html"))


def main() -> None:
    parser = argparse.ArgumentParser(description="KAVACH Live Backend Server (Pi 5 / Laptop)")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument(
        "--source",
        default=os.getenv("ROVER_CAM_SOURCE") or default_camera_source(),
        help="Camera source: picam (Pi Camera), 0 (webcam), video path, or none",
    )
    parser.add_argument("--flip", action="store_true", help="Rotate camera feed 180 degrees")
    parser.add_argument("--serial-port", default=os.getenv("ROVER_SERIAL_PORT", "/dev/ttyUSB0"))
    parser.add_argument("--baud", type=int, default=int(os.getenv("ROVER_SERIAL_BAUD", "921600")))
    parser.add_argument("--imgsz", type=int, default=int(os.getenv("ROVER_IMGSZ", "320")))
    parser.add_argument("--enhance", default=os.getenv("ROVER_ENHANCE", "clahe"))
    parser.add_argument(
        "--esp-port",
        default=os.getenv("ESP32_SERIAL_PORT", "auto"),
        help="ESP32 USB serial port ('auto', '/dev/ttyUSB0', '/dev/ttyACM0', or 'none')",
    )
    parser.add_argument(
        "--esp-baud",
        type=int,
        default=int(os.getenv("ESP32_SERIAL_BAUD", "115200")),
        help="ESP32 USB serial baud rate (default: 115200)",
    )
    args = parser.parse_args()

    vision_service.update_config(
        enhance=args.enhance,
        source=args.source,
        serial_port=args.serial_port,
    )
    vision_service.flip_180 = args.flip or (os.getenv("ROVER_CAM_FLIP", "0") == "1")
    vision_service.imgsz = args.imgsz
    vision_service.serial_baud = args.baud
    esp32_serial.configured_port = args.esp_port
    esp32_serial.baud = args.esp_baud

    import uvicorn

    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
