"""CLI entrypoint for YOLOv8 mine safety rover human detection."""

import argparse
from pathlib import Path

from rover_vision.app import run_app
from rover_vision.config import EnhanceMode, RoverConfig


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="YOLOv8 Human Detection for Mine Safety Rover (Laptop & Raspberry Pi)"
    )
    parser.add_argument(
        "--preset",
        choices=("laptop", "pi"),
        default="laptop",
        help="Defaults for laptop webcam testing or Raspberry Pi deployment (default: laptop)",
    )
    parser.add_argument(
        "--source",
        default=None,
        help="Camera index (0), video/image path, stream URL, 'picam', or 'esp32cam' (/dev/ttyUSB0)",
    )
    parser.add_argument(
        "--serial-port",
        default="/dev/ttyUSB0",
        help="USB serial port for ESP32-CAM-MB when --source esp32cam (default: /dev/ttyUSB0)",
    )
    parser.add_argument(
        "--baud",
        type=int,
        default=921600,
        help="Baud rate for ESP32-CAM USB serial (default: 921600)",
    )
    parser.add_argument(
        "--model",
        default=None,
        help="Path to .pt, .onnx, or _ncnn_model directory",
    )
    parser.add_argument(
        "--imgsz",
        type=int,
        default=None,
        help="YOLO inference size (e.g., 640 for laptop, 320 or 416 for Raspberry Pi)",
    )
    parser.add_argument("--conf", type=float, default=0.45, help="Confidence threshold (default: 0.45)")
    parser.add_argument("--iou", type=float, default=0.45, help="NMS IoU threshold (default: 0.45)")
    parser.add_argument(
        "--enhance",
        choices=[m.value for m in EnhanceMode],
        default=None,
        help="Low-light / NoIR enhancement mode (none, clahe, night, noir)",
    )
    parser.add_argument("--width", type=int, default=640, help="Capture width (default: 640)")
    parser.add_argument("--height", type=int, default=480, help="Capture height (default: 480)")
    parser.add_argument(
        "--compare",
        action="store_true",
        help="Show side-by-side RAW vs enhanced+annotated view",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="Disable OpenCV GUI window (useful over SSH on Raspberry Pi)",
    )
    parser.add_argument(
        "--mjpeg-port",
        type=int,
        default=None,
        help="Optional HTTP port for live MJPEG preview stream (e.g. 8080)",
    )
    parser.add_argument(
        "--save-on-detect",
        action="store_true",
        help="Automatically save annotated snapshots when humans are detected",
    )
    parser.add_argument(
        "--save-dir",
        type=Path,
        default=Path("captures"),
        help="Directory for saved snapshots (default: captures)",
    )
    parser.add_argument(
        "--device",
        default=None,
        help="Inference device override (e.g. 'cpu', '0')",
    )
    return parser.parse_args()


def build_config(args: argparse.Namespace) -> RoverConfig:
    if args.preset == "pi":
        source = args.source or "picam"
        model_path = RoverConfig.resolve_pi_model(args.model)
        imgsz = args.imgsz or 320
        enhance = EnhanceMode(args.enhance) if args.enhance else EnhanceMode.NIGHT
    else:
        source = args.source or "0"
        model_path = args.model or "yolov8n.pt"
        imgsz = args.imgsz or 416
        enhance = EnhanceMode(args.enhance) if args.enhance else EnhanceMode.CLAHE

    return RoverConfig(
        source=source,
        model_path=model_path,
        imgsz=imgsz,
        conf=args.conf,
        iou=args.iou,
        enhance=enhance,
        width=args.width,
        height=args.height,
        serial_port=getattr(args, "serial_port", "/dev/ttyUSB0"),
        serial_baud=getattr(args, "baud", 921600),
        headless=args.headless,
        mjpeg_port=args.mjpeg_port,
        save_dir=args.save_dir,
        save_on_detect=args.save_on_detect,
        show_compare=args.compare,
        device=args.device,
    )


def main() -> None:
    args = parse_args()
    config = build_config(args)
    run_app(config)


if __name__ == "__main__":
    main()
