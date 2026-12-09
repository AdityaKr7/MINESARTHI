"""Configuration models and presets for laptop and Raspberry Pi deployment."""

from dataclasses import dataclass
from enum import Enum
from pathlib import Path


class EnhanceMode(str, Enum):
    """Low-light and Pi Camera NoIR image enhancement modes."""

    NONE = "none"
    CLAHE = "clahe"
    NIGHT = "night"
    NOIR = "noir"

    @classmethod
    def cycle_order(cls) -> tuple["EnhanceMode", ...]:
        """Return modes in interactive cycling order."""
        return (cls.NONE, cls.CLAHE, cls.NIGHT, cls.NOIR)

    def next_mode(self) -> "EnhanceMode":
        """Return the next enhancement mode in the cycle."""
        order = self.cycle_order()
        return order[(order.index(self) + 1) % len(order)]


@dataclass(slots=True)
class RoverConfig:
    """Runtime settings for human detection."""

    source: str = "0"
    model_path: str = "yolov8n.pt"
    imgsz: int = 416
    conf: float = 0.45
    iou: float = 0.45
    enhance: EnhanceMode = EnhanceMode.CLAHE
    width: int = 640
    height: int = 480
    serial_port: str = "/dev/ttyUSB0"
    serial_baud: int = 921600
    headless: bool = False
    mjpeg_port: int | None = None
    save_dir: Path = Path("captures")
    save_on_detect: bool = False
    save_cooldown_s: float = 3.0
    show_compare: bool = False
    device: str | None = None

    @classmethod
    def resolve_pi_model(cls, preferred: str | None = None) -> str:
        """Pick the fastest available exported model for Raspberry Pi."""
        if preferred:
            return preferred
        for candidate in ("yolov8n_ncnn_model", "yolov8n.onnx", "yolov8n.pt"):
            if Path(candidate).exists():
                return candidate
        return "yolov8n.pt"
