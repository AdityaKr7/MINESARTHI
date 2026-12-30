# KAVACH / MineSarthi Hardware & Demo Setup Guide

## 1. Rover ESP32 Wiring (`firmware/rover_esp32/rover_esp32.ino`)

### BTS7960 Motor Drivers (unchanged from `main.cpp`)
- **Left Motor**: `RPWM=GPIO 25`, `LPWM=GPIO 26`, `REN=GPIO 27`, `LEN=GPIO 14`
- **Right Motor**: `RPWM=GPIO 32`, `LPWM=GPIO 33`, `REN=GPIO 18`, `LEN=GPIO 19`

### Gas & Environment Sensors (ADC1 + Digital — Safe with Wi-Fi)
> **Important**: ESP32 ADC2 pins fail when Wi-Fi is active, so MQ-4 and MQ-7 **must** use ADC1 pins (`34`, `35`). If your MQ modules are powered at 5V, use a resistor voltage divider (e.g., `10kΩ` series + `20kΩ` to GND) on `AO` so the voltage into GPIO 34/35 never exceeds `3.3V`.

| Sensor | Signal | ESP32 Pin | Notes |
|---|---|---|---|
| **MQ-4 (Methane CH4)** | `AO` | `GPIO 34` (ADC1) | 5V VCC, common GND, divider on AO |
| **MQ-7 (CO)** | `AO` | `GPIO 35` (ADC1) | 5V VCC, common GND, divider on AO |
| **DHT22 (Temp/Hum)** | `DATA` | `GPIO 4` | 3.3V VCC, `10kΩ` pull-up if bare sensor |

### Wi-Fi + ESP-NOW Channel Sync
1. Edit `WIFI_SSID`, `WIFI_PASS`, and `PI_TELEMETRY_URL` (`http://<RASPBERRY_PI_IP>:8000/api/telemetry/esp32`) in `rover_esp32.ino`.
2. Flash `rover_esp32.ino` and open Serial Monitor (`115200` baud). Note the printed line:
   `Wi-Fi connected! IP=192.168.x.x | channel=X`
3. Set `ESPNOW_CHANNEL = X` in `firmware/controller_esp32/control_packet.h` and flash `controller_esp32.ino` so your physical joystick and Wi-Fi telemetry work simultaneously!

---

## 2. Raspberry Pi 5 Lite Setup (Pi Camera via CSI Ribbon Cable)

1. Connect your **Raspberry Pi Camera** (or Pi Camera NoIR) to one of the CSI ports on the Raspberry Pi 5 and test it quickly:
   ```bash
   rpicam-hello -t 2000
   ```
2. Install `picamera2` and OpenCV system packages, then create a venv with `--system-site-packages`:
   ```bash
   sudo apt update && sudo apt install -y python3-picamera2 python3-opencv
   python3 -m venv --system-site-packages .venv
   source .venv/bin/activate
   pip install -r kavach/backend/requirements.txt
   ```
3. Start the unified KAVACH backend + YOLOv8 NCNN vision server on the Pi 5 (auto-selects `picam` when `picamera2` is installed):
   ```bash
   python kavach/backend/server.py --source picam --imgsz 320 --enhance night --port 8000
   ```
   *(Add `--flip` if the Pi Camera is mounted upside-down on the rover. When testing on your laptop, `--source 0` is selected automatically!)*

---

## 3. Laptop KAVACH Dashboard (`kavach/`)

On your laptop (connected to the same Wi-Fi):
```bash
cd kavach
npm install
npm run dev
```
Open in your browser:
- `http://localhost:3000/?pi=http://<RASPBERRY_PI_IP>:8000`
- Or open `http://<RASPBERRY_PI_IP>:8000/` directly (FastAPI serves `kavach/dist/`).
