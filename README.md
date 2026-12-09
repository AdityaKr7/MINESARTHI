# Mine Safety Rover — YOLOv8 Human Detection

Real-time **YOLOv8n** human (`person`) detection with low-light and **Pi Camera NoIR** contrast enhancement. Built to test immediately on a **laptop webcam**, then deploy cleanly to a **Raspberry Pi** with **NCNN / ONNX** acceleration.

## Features

- **Human-only filtering**: Uses pretrained COCO `yolov8n.pt` filtered strictly to `person` (`class=0`).
- **Low-light & NoIR modes** (press `e` live to cycle):
  - `none` — Raw camera frames
  - `clahe` — LAB luminance CLAHE contrast boost (keeps natural colors)
  - `night` — Adaptive gamma brightening + CLAHE for dark mine/tunnel demos
  - `noir` — Monochrome IR-contrast normalization for Pi NoIR under IR LEDs
- **Laptop + Raspberry Pi presets**: Switch between laptop webcam (`--preset laptop`) and Pi Camera (`--preset pi`).
- **Fast Pi exports (`export_pi.py`)**: Export `yolov8n.pt` to **NCNN** (`yolov8n_ncnn_model/`) and **ONNX** (`yolov8n.onnx`).
- **Headless MJPEG stream**: Run over SSH on the rover (`--headless --mjpeg-port 8080`) and watch detections in your laptop browser.

---

## 1. Test on Your Laptop Webcam

Activate the local virtual environment:

```bash
source .venv/bin/activate
```

Run human detection with your laptop camera:

```bash
python detect.py
```

Useful laptop test options:

```bash
# Side-by-side raw vs low-light enhanced comparison
python detect.py --enhance night --compare

# Test on a video file or image instead of webcam
python detect.py --source path/to/video.mp4
```

**Interactive keyboard controls:**
- `e` — Cycle enhancement mode (`none` -> `clahe` -> `night` -> `noir`)
- `a` — Toggle side-by-side raw vs enhanced split view
- `s` — Save annotated snapshot to `captures/`
- `q` / `ESC` — Quit

---

## 2. Export Model for Raspberry Pi

Export `yolov8n.pt` to **NCNN** (fastest on Raspberry Pi 4/5 CPU) and **ONNX**:

```bash
python export_pi.py --format both --imgsz 320
```

> Tip: Use `--imgsz 320` for higher FPS on Pi, or `--imgsz 416` if you need to detect people farther away in a tunnel.

---

## 3. Deploy on Raspberry Pi (Pi Cam / Pi Cam NoIR)

Copy this folder (including `yolov8n_ncnn_model/` and/or `yolov8n.onnx`) to your Raspberry Pi, then on the Pi:

```bash
sudo apt update && sudo apt install -y python3-picamera2 python3-opencv
python3 -m venv --system-site-packages .venv
source .venv/bin/activate
pip install -r requirements-pi.txt
```

Run on Raspberry Pi with Pi Camera / NoIR (automatically selects `yolov8n_ncnn_model` -> `yolov8n.onnx` -> `yolov8n.pt`):

```bash
# With monitor connected
python detect.py --preset pi --enhance noir

# Headless rover mode (view live stream from laptop browser at http://<pi-ip>:8080)
python detect.py --preset pi --enhance night --headless --mjpeg-port 8080 --save-on-detect
```

---

## Project Layout

- `detect.py` — CLI entrypoint (`--preset laptop` / `--preset pi`)
- `export_pi.py` — Exports `yolov8n.pt` to NCNN & ONNX
- `rover_vision/cameras.py` — `OpenCVCamera` (webcam/video/image) & `PiCameraSource` (`picamera2` with `RGB888` OpenCV byte order)
- `rover_vision/enhance.py` — `none`, `clahe`, `night`, and `noir` preprocessors
- `rover_vision/detector.py` — YOLOv8 person detector (`PyTorch`, `ONNX`, `NCNN`)
- `rover_vision/hud.py` — Bounding boxes, FPS, human count, and alert banner
- `rover_vision/mjpeg.py` — Optional HTTP MJPEG server for headless viewing
