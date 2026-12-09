"""Low-light and Pi Camera NoIR frame enhancement utilities."""

from functools import lru_cache

import cv2
import numpy as np

from rover_vision.config import EnhanceMode


@lru_cache(maxsize=64)
def _gamma_lut(gamma_hundredths: int) -> np.ndarray:
    """Build a cached 256-entry lookup table for gamma correction."""
    gamma = max(0.25, gamma_hundredths / 100.0)
    table = ((np.arange(256, dtype=np.float32) / 255.0) ** gamma) * 255.0
    return np.clip(table, 0, 255).astype(np.uint8)


class FrameEnhancer:
    """Fast frame enhancer tuned for dim mines and NoIR camera feeds."""

    def __init__(self) -> None:
        self._clahe_soft = cv2.createCLAHE(clipLimit=2.2, tileGridSize=(8, 8))
        self._clahe_strong = cv2.createCLAHE(clipLimit=3.2, tileGridSize=(8, 8))

    def apply(self, frame: np.ndarray, mode: EnhanceMode) -> np.ndarray:
        """Return an enhanced BGR frame according to the selected mode."""
        if mode == EnhanceMode.NONE:
            return frame
        if mode == EnhanceMode.CLAHE:
            return self._apply_lab_clahe(frame, self._clahe_soft)
        if mode == EnhanceMode.NIGHT:
            return self._apply_night(frame)
        if mode == EnhanceMode.NOIR:
            return self._apply_noir(frame)
        return frame

    def _apply_lab_clahe(self, frame: np.ndarray, clahe: cv2.CLAHE) -> np.ndarray:
        """Boost local contrast on luminance only so colors stay natural."""
        lab = cv2.cvtColor(frame, cv2.COLOR_BGR2LAB)
        l_ch, a_ch, b_ch = cv2.split(lab)
        l_ch = clahe.apply(l_ch)
        return cv2.cvtColor(cv2.merge((l_ch, a_ch, b_ch)), cv2.COLOR_LAB2BGR)

    def _apply_night(self, frame: np.ndarray) -> np.ndarray:
        """Adaptive gamma brightening + CLAHE for very dark environments."""
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        mean_luma = float(np.mean(gray))
        # Dark scenes get stronger lift; well-lit scenes stay near gamma=1.0
        if mean_luma < 120.0:
            gamma = max(0.42, min(0.95, 0.42 + (mean_luma / 120.0) * 0.53))
            lut = _gamma_lut(int(round(gamma * 100)))
            frame = cv2.LUT(frame, lut)
        return self._apply_lab_clahe(frame, self._clahe_strong)

    def _apply_noir(self, frame: np.ndarray) -> np.ndarray:
        """Normalize Pi NoIR tint/cast into crisp 3-channel monochrome IR contrast."""
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        enhanced = self._clahe_strong.apply(gray)
        return cv2.cvtColor(enhanced, cv2.COLOR_GRAY2BGR)
