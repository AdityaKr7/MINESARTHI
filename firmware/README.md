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

## 2. Raspberry Pi 5 Lite Setup (Headless)

1. Connect **ESP32-CAM-MB** (running `espcam.cpp`) to the Raspberry Pi 5 via USB (`/dev/ttyUSB0`).
2. Ensure serial permissions:
   ```bash
   sudo usermod -aG dialout $USER
   # Log out and back in once
   ```
3. Copy this project to the Pi 5 and set up the Python environment:
   ```bash
   python3 -m venv --system-site-packages .venv
   source .venv/bin/activate
   pip install -r requirements-pi.txt
   ```
4. Start the unified KAVACH backend + YOLOv8 NCNN vision server on the Pi 5:
   ```bash
   python kavach/backend/server.py --source esp32cam --serial-port /dev/ttyUSB0 --imgsz 320 --enhance night --port 8000
   ```
   *(If testing on your laptop before moving to Pi 5, run with `--source 0` to use your laptop webcam!)*

---

## 3. Laptop KAVACH Dashboard (`kavach/`)

On your laptop (connected to the same Wi-Fi):
```bash
cd kavach
npm install
npm run dev
```
Open in your browser:
- **Connected to Pi 5**: `http://localhost:3000/?pi=http://<RASPBERRY_PI_IP>:8000`
- Or open the **Settings** tab in the sidebar, enter `http://<RASPBERRY_PI_IP>:8000`, click **Connect**, and switch to **Live Hardware Mode (ESP32 + YOLO)**!
