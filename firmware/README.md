# KAVACH / MineSarthi Hardware & Demo Setup Guide

## 1. Rover ESP32 Wiring (`main.cpp` / `firmware/rover_esp32/rover_esp32.ino`)

Your Rover ESP32 connects directly to the **Raspberry Pi 5 via USB** (`115200` baud) to stream sensor telemetry and receive optional dashboard drive/stop commands, while keeping **ESP-NOW** locked on `ESPNOW_CHANNEL` for your physical joystick controller (`controller.cpp`).

### BTS7960 Motor Drivers
- **Left Motor**: `RPWM=GPIO 25`, `LPWM=GPIO 26`, `REN=GPIO 27`, `LEN=GPIO 14`
- **Right Motor**: `RPWM=GPIO 32`, `LPWM=GPIO 33`, `REN=GPIO 18`, `LEN=GPIO 19`

### Gas & Environment Sensors
> **Important**: If your MQ-4 / MQ-7 modules are powered at 5V, use a resistor voltage divider (e.g. `10kΩ` series + `20kΩ` to GND) on `AO` so the voltage into GPIO 34/35 never exceeds `3.3V`.

| Sensor | Signal | ESP32 Pin | Notes |
|---|---|---|---|
| **MQ-4 (Methane CH4)** | `AO` | `GPIO 34` (ADC1) | 5V VCC, common GND, divider on AO |
| **MQ-7 (CO)** | `AO` | `GPIO 35` (ADC1) | 5V VCC, common GND, divider on AO |
| **DHT22 (Temp/Hum)** | `DATA` | `GPIO 4` | 3.3V VCC (`DHT` library required) |

### USB Telemetry Packet Format (`115200` baud)
Every `500 ms` the ESP32 sends one JSON line over USB:
```json
{"type":"telemetry","ch4_pct":0.42,"mq4_raw":712,"co_ppm":6.5,"mq7_raw":640,"temperature":28.4,"humidity":57.2,"emergency_stop":false,"uptime_ms":12500}
```

---

## 2. Raspberry Pi 5 Lite Setup (Pi Camera + ESP32 USB)

1. Plug the **Raspberry Pi Camera** (or NoIR) into the CSI ribbon port and test:
   ```bash
   rpicam-hello -t 2000
   ```
2. Plug the **Rover ESP32** into any **USB port** on the Raspberry Pi 5 (shows up as `/dev/ttyUSB0` or `/dev/ttyACM0`).
3. Give your user serial port access and install Pi Camera + OpenCV packages:
   ```bash
   sudo usermod -aG dialout $USER
   sudo apt update && sudo apt install -y python3-picamera2 python3-opencv
   # Log out and back in once after usermod
   ```
4. Create the virtual environment and install backend dependencies:
   ```bash
   python3 -m venv --system-site-packages .venv
   source .venv/bin/activate
   pip install -r kavach/backend/requirements.txt
   ```
5. Start the KAVACH backend (auto-detects `picam` and ESP32 USB port):
   ```bash
   python kavach/backend/server.py --source picam --esp-port auto --imgsz 320 --enhance night --port 8000
   ```
   *(Add `--flip` if your Pi Camera is mounted upside-down. When testing on your laptop with the ESP32 plugged into laptop USB, `--source 0 --esp-port auto` works too!)*

---

## 3. Laptop KAVACH Dashboard (`kavach/`)

On your laptop (connected to the same Wi-Fi as the Raspberry Pi 5):
- Open `http://<RASPBERRY_PI_IP>:8000/` directly (served from `kavach/dist/`), **or** run Vite dev mode:
  ```bash
  cd kavach
  npm install
  npm run dev
  ```
  and open `http://localhost:3000/?pi=http://<RASPBERRY_PI_IP>:8000`.
