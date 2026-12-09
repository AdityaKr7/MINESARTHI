"""Main detection loop for laptop preview and headless Raspberry Pi operation."""

from datetime import datetime
from pathlib import Path
import time

import cv2
import numpy as np

from rover_vision.cameras import open_source
from rover_vision.config import RoverConfig
from rover_vision.detector import HumanDetector
from rover_vision.enhance import FrameEnhancer
from rover_vision.hud import draw_hud, make_comparison_frame
from rover_vision.mjpeg import MjpegServer


WINDOW_TITLE = "Mine Safety Rover - YOLOv8 Human Detection"


def _save_snapshot(save_dir: Path, frame: np.ndarray) -> Path:
    save_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
    out_path = save_dir / f"human_{stamp}.jpg"
    cv2.imwrite(str(out_path), frame)
    return out_path


def run_app(config: RoverConfig) -> None:
    """Run the human detection pipeline until quit or stream end."""
    detector = HumanDetector(
        model_path=config.model_path,
        imgsz=config.imgsz,
        conf=config.conf,
        iou=config.iou,
        device=config.device,
    )
    enhancer = FrameEnhancer()

    mjpeg: MjpegServer | None = None
    if config.mjpeg_port is not None:
        mjpeg = MjpegServer(port=config.mjpeg_port)
        mjpeg.start()
        print(f"[INFO] MJPEG stream available at http://0.0.0.0:{config.mjpeg_port}/")

    mode = config.enhance
    compare = config.show_compare
    last_save_ts = 0.0
    last_log_ts = 0.0
    smoothed_fps = 0.0

    print(
        f"[INFO] Starting human detection | model={config.model_path} "
        f"({detector.backend_label}) | source={config.source} | imgsz={config.imgsz} "
        f"| enhance={mode.value}"
    )
    if not config.headless:
        print("[INFO] Controls: [q] quit | [e] cycle low-light mode | [a] raw/enhanced split | [s] snapshot")

    try:
        with open_source(
            config.source,
            width=config.width,
            height=config.height,
            serial_port=config.serial_port,
            baud=config.serial_baud,
        ) as cam:
            while True:
                t0 = time.perf_counter()
                ok, raw = cam.read()
                if not ok or raw is None:
                    print("[INFO] End of video stream.")
                    break

                processed = enhancer.apply(raw, mode)
                detections = detector.detect(processed)

                elapsed = max(time.perf_counter() - t0, 1e-6)
                inst_fps = 1.0 / elapsed
                smoothed_fps = inst_fps if smoothed_fps == 0.0 else (0.85 * smoothed_fps + 0.15 * inst_fps)

                annotated = draw_hud(
                    processed,
                    detections=detections,
                    fps=smoothed_fps,
                    mode=mode,
                    backend=detector.backend_label,
                    source_name=cam.name,
                )
                display = make_comparison_frame(raw, annotated) if compare else annotated

                now = time.monotonic()
                if config.save_on_detect and detections and (now - last_save_ts) >= config.save_cooldown_s:
                    saved = _save_snapshot(config.save_dir, annotated)
                    last_save_ts = now
                    print(f"[ALERT] Saved detection snapshot -> {saved}")

                if config.headless and (now - last_log_ts) >= 1.0:
                    last_log_ts = now
                    print(
                        f"[STAT] fps={smoothed_fps:.1f} humans={len(detections)} "
                        f"enhance={mode.value}"
                    )

                if mjpeg is not None:
                    mjpeg.update(display)

                if not config.headless:
                    cv2.imshow(WINDOW_TITLE, display)
                    key = cv2.waitKey(1) & 0xFF
                    if key in (ord("q"), 27):
                        break
                    if key == ord("e"):
                        mode = mode.next_mode()
                        print(f"[INFO] Enhance mode -> {mode.value}")
                    elif key == ord("a"):
                        compare = not compare
                        print(f"[INFO] Split comparison -> {'ON' if compare else 'OFF'}")
                    elif key == ord("s"):
                        saved = _save_snapshot(config.save_dir, display)
                        print(f"[INFO] Saved snapshot -> {saved}")
    except KeyboardInterrupt:
        print("\n[INFO] Interrupted by user.")
    finally:
        if mjpeg is not None:
            mjpeg.stop()
        if not config.headless:
            cv2.destroyAllWindows()
