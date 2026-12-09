"""Export YOLOv8n to NCNN and/or ONNX for fast Raspberry Pi inference."""

import argparse
from pathlib import Path

from ultralytics import YOLO


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Export YOLOv8n for Raspberry Pi (NCNN and ONNX)"
    )
    parser.add_argument(
        "--model",
        default="yolov8n.pt",
        help="Source PyTorch weights (auto-downloaded if missing, default: yolov8n.pt)",
    )
    parser.add_argument(
        "--format",
        choices=("ncnn", "onnx", "both"),
        default="both",
        help="Export target format (default: both)",
    )
    parser.add_argument(
        "--imgsz",
        type=int,
        default=320,
        help="Fixed input size for exported model (320 recommended for Pi FPS, 416 for range)",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    model = YOLO(args.model)

    targets = ["ncnn", "onnx"] if args.format == "both" else [args.format]
    for fmt in targets:
        print(f"[INFO] Exporting {args.model} -> {fmt.upper()} (imgsz={args.imgsz})...")
        exported_path = model.export(format=fmt, imgsz=args.imgsz)
        print(f"[DONE] Exported {fmt.upper()}: {Path(str(exported_path)).resolve()}")


if __name__ == "__main__":
    main()
