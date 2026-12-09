"""Smoke tests for enhancement modes, HUD rendering, CLI presets, and detector backends."""

from pathlib import Path
import numpy as np

from detect import build_config
from rover_vision.config import EnhanceMode, RoverConfig
from rover_vision.detector import Detection, HumanDetector
from rover_vision.enhance import FrameEnhancer
from rover_vision.hud import draw_hud, make_comparison_frame


def test_enhancer_preserves_shape() -> None:
    frame = np.full((240, 320, 3), 25, dtype=np.uint8)
    enhancer = FrameEnhancer()
    for mode in EnhanceMode:
        out = enhancer.apply(frame, mode)
        assert out.shape == frame.shape
        assert out.dtype == np.uint8


def test_hud_and_compare_rendering() -> None:
    frame = np.zeros((240, 320, 3), dtype=np.uint8)
    dets = [Detection(x1=40, y1=30, x2=120, y2=200, confidence=0.87)]
    annotated = draw_hud(
        frame,
        detections=dets,
        fps=18.5,
        mode=EnhanceMode.NIGHT,
        backend="PyTorch",
        source_name="cam:0",
    )
    assert annotated.shape == frame.shape
    split = make_comparison_frame(frame, annotated)
    assert split.shape == (240, 640, 3)


def test_detector_runs_on_all_exported_backends() -> None:
    frame = np.zeros((320, 320, 3), dtype=np.uint8)
    for model_path, expected_label in [
        ("yolov8n.pt", "PyTorch"),
        ("yolov8n_ncnn_model", "NCNN"),
        ("yolov8n.onnx", "ONNX"),
    ]:
        if not Path(model_path).exists():
            continue
        detector = HumanDetector(model_path=model_path, imgsz=320, conf=0.45)
        dets = detector.detect(frame)
        assert isinstance(dets, list)
        assert detector.backend_label == expected_label


def test_presets_and_pi_model_resolution() -> None:
    import argparse

    pi_args = argparse.Namespace(
        preset="pi",
        source=None,
        model=None,
        imgsz=None,
        conf=0.45,
        iou=0.45,
        enhance=None,
        width=640,
        height=480,
        serial_port="/dev/ttyUSB0",
        baud=921600,
        compare=False,
        headless=True,
        mjpeg_port=8080,
        save_dir=Path("captures"),
        save_on_detect=False,
        device=None,
    )
    cfg = build_config(pi_args)
    assert cfg.source == "picam"
    assert cfg.imgsz == 320
    assert cfg.enhance == EnhanceMode.NIGHT
    assert RoverConfig.resolve_pi_model("custom.onnx") == "custom.onnx"

