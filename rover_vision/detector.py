"""YOLOv8 human detector supporting PyTorch (.pt), ONNX (.onnx), and NCNN."""

from dataclasses import dataclass
from pathlib import Path

import numpy as np
from ultralytics import YOLO


PERSON_CLASS_ID = 0


@dataclass(slots=True)
class Detection:
    """Single detected human bounding box in pixel coordinates."""

    x1: int
    y1: int
    x2: int
    y2: int
    confidence: float


class HumanDetector:
    """Runs YOLOv8 inference filtered strictly to the COCO 'person' class."""

    def __init__(
        self,
        model_path: str = "yolov8n.pt",
        imgsz: int = 416,
        conf: float = 0.45,
        iou: float = 0.45,
        device: str | None = None,
    ) -> None:
        self.model_path = model_path
        self.imgsz = imgsz
        self.conf = conf
        self.iou = iou
        self.device = device
        self._model = YOLO(model_path, task="detect")

    @property
    def backend_label(self) -> str:
        """Short label describing the loaded model format."""
        path = Path(self.model_path)
        if path.is_dir() or self.model_path.endswith("_ncnn_model"):
            return "NCNN"
        if path.suffix == ".onnx":
            return "ONNX"
        return "PyTorch"

    def detect(self, frame: np.ndarray) -> list[Detection]:
        """Detect humans in a BGR frame."""
        kwargs: dict[str, object] = {
            "source": frame,
            "imgsz": self.imgsz,
            "conf": self.conf,
            "iou": self.iou,
            "classes": [PERSON_CLASS_ID],
            "verbose": False,
        }
        if self.device is not None:
            kwargs["device"] = self.device

        results = self._model.predict(**kwargs)
        detections: list[Detection] = []
        if not results:
            return detections

        boxes = results[0].boxes
        if boxes is None or len(boxes) == 0:
            return detections

        coords = boxes.xyxy.cpu().numpy()
        confs = boxes.conf.cpu().numpy()
        for (x1, y1, x2, y2), score in zip(coords, confs):
            detections.append(
                Detection(
                    x1=int(x1),
                    y1=int(y1),
                    x2=int(x2),
                    y2=int(y2),
                    confidence=float(score),
                )
            )
        return detections
