"""USB Serial bridge for reading ESP32 sensor telemetry (MQ-4, MQ-7, DHT22) and sending rover drive commands."""

from __future__ import annotations

import asyncio
import glob
import json
import threading
import time
from typing import Any, Callable, Optional


def discover_esp32_port(preferred: str = "auto") -> Optional[str]:
    """Return explicit port or auto-detect a connected USB serial device on Linux/macOS/Windows."""
    if preferred and preferred.lower() not in {"auto", "usb"}:
        return preferred

    candidates: list[str] = []
    # Prefer stable USB-serial paths on Linux/Raspberry Pi
    for pattern in (
        "/dev/serial/by-id/*",
        "/dev/ttyUSB*",
        "/dev/ttyACM*",
        "/dev/cu.usbserial*",
        "/dev/cu.SLAB_USBtoUART*",
        "/dev/cu.wchusbserial*",
    ):
        candidates.extend(sorted(glob.glob(pattern)))

    return candidates[0] if candidates else None


class Esp32SerialBridge:
    """Background daemon reading JSON sensor lines from ESP32 over USB Serial."""

    def __init__(
        self,
        port: str = "auto",
        baud: int = 115200,
        on_telemetry: Optional[Callable[[dict[str, Any], str], None]] = None,
        enabled: bool = True,
    ) -> None:
        self.configured_port = port
        self.baud = baud
        self.on_telemetry = on_telemetry
        self.enabled = enabled

        self._lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._ser: Any = None
        self._active_port: Optional[str] = None
        self._connected: bool = False
        self._last_error: Optional[str] = None
        self._packets_received: int = 0
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    def start(self, loop: Optional[asyncio.AbstractEventLoop] = None) -> None:
        """Start background USB serial reader thread."""
        self._loop = loop
        if not self.enabled:
            return
        if self.configured_port.lower() in {"none", "off", "disabled"}:
            return
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Stop serial reader thread and close port."""
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        self._close_serial()

    def get_status(self) -> dict[str, Any]:
        """Return current USB serial link diagnostics."""
        with self._lock:
            return {
                "enabled": self.enabled,
                "configured_port": self.configured_port,
                "active_port": self._active_port,
                "connected": self._connected,
                "packets_received": self._packets_received,
                "last_error": self._last_error,
            }

    def send_command(self, payload: dict[str, Any]) -> bool:
        """Write a JSON control line over USB Serial to the ESP32."""
        line = (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")
        with self._write_lock:
            if self._ser is None or not getattr(self._ser, "is_open", False):
                return False
            try:
                self._ser.write(line)
                self._ser.flush()
                return True
            except Exception as exc:
                with self._lock:
                    self._last_error = str(exc)
                return False

    def _close_serial(self) -> None:
        with self._write_lock:
            if self._ser is not None:
                try:
                    self._ser.close()
                except Exception:
                    pass
                self._ser = None
        with self._lock:
            self._connected = False

    def _open_serial(self, port: str) -> Any:
        import serial  # type: ignore[import-untyped]

        ser = serial.Serial()
        ser.port = port
        ser.baudrate = self.baud
        ser.timeout = 0.5
        ser.dsrdtr = False
        ser.rtscts = False
        ser.open()
        ser.dtr = False
        ser.rts = False
        return ser

    def process_line(self, raw_line: str, port_label: str) -> Optional[dict[str, Any]]:
        """Parse one serial line; return dict if it is a valid telemetry JSON packet."""
        text = raw_line.strip()
        if not text.startswith("{"):
            return None
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            return None
        if not isinstance(data, dict):
            return None
        # Accept packets containing at least one sensor measurement
        if not any(k in data for k in ("ch4_pct", "co_ppm", "temperature", "humidity")):
            return None
        with self._lock:
            self._packets_received += 1
        if self.on_telemetry is not None:
            self.on_telemetry(data, f"usb:{port_label}")
        return data

    def _run_loop(self) -> None:
        try:
            import serial  # type: ignore[import-untyped]  # noqa: F401
        except ImportError as exc:
            with self._lock:
                self._last_error = f"pyserial not installed: {exc}"
            return

        while not self._stop_event.is_set():
            port = discover_esp32_port(self.configured_port)
            if not port:
                with self._lock:
                    self._connected = False
                    self._active_port = None
                    self._last_error = "Waiting for ESP32 USB connection (/dev/ttyUSB* or /dev/ttyACM*)"
                time.sleep(1.5)
                continue

            try:
                ser = self._open_serial(port)
                with self._write_lock:
                    self._ser = ser
                with self._lock:
                    self._active_port = port
                    self._connected = True
                    self._last_error = None

                while not self._stop_event.is_set():
                    raw = ser.readline()
                    if not raw:
                        continue
                    line = raw.decode("utf-8", errors="ignore")
                    self.process_line(line, port)
            except Exception as exc:
                with self._lock:
                    self._last_error = str(exc)
                self._close_serial()
                time.sleep(1.5)
        self._close_serial()
