"""Sub-pixel inter-frame shift via cv2.phaseCorrelate — no model required.

Used to estimate angular velocity during a spin: convert horizontal pixel
shift to degrees via the camera's horizontal field of view.

OV2640 on the ESP32-CAM has ~66° horizontal FOV at default lens; override
with CAMERA_HFOV_DEG if you've swapped optics.
"""
from __future__ import annotations

import os

import cv2
import numpy as np

DEFAULT_HFOV_DEG = float(os.environ.get("CAMERA_HFOV_DEG", "66.0"))


def _to_gray_f32(frame_bgr: np.ndarray) -> np.ndarray:
    """Float32 grayscale + Hann window — phaseCorrelate's expected input."""
    gray = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY)
    gray = gray.astype(np.float32)
    h, w = gray.shape
    win = cv2.createHanningWindow((w, h), cv2.CV_32F)
    return gray * win


class AngularFlow:
    """Accumulates horizontal pixel shift between successive frames → degrees.

    Phase correlation is robust to gradual lighting change and gives sub-pixel
    accuracy, but only tracks the *dominant* shift — if half the frame moves
    differently from the other half (e.g. a close foreground object passes
    through), shorter shift windows will be more reliable than large ones.
    Spin slow enough that consecutive frames overlap by >50% and you're fine.
    """

    def __init__(self, hfov_deg: float = DEFAULT_HFOV_DEG) -> None:
        self.hfov_deg = float(hfov_deg)
        self._prev: np.ndarray | None = None
        self._frame_w: int | None = None
        self.total_deg: float = 0.0
        self.frames: int = 0

    @property
    def deg_per_pixel(self) -> float:
        if self._frame_w is None:
            return 0.0
        return self.hfov_deg / float(self._frame_w)

    def add_frame(self, frame_bgr: np.ndarray) -> float:
        """Return the *incremental* degrees of rotation since the last frame.

        Positive = clockwise robot rotation (image content drifts left).
        First call returns 0.0 and just seeds the previous-frame cache.
        """
        gray = _to_gray_f32(frame_bgr)
        if self._prev is None:
            self._prev = gray
            self._frame_w = gray.shape[1]
            return 0.0
        (dx, _dy), _resp = cv2.phaseCorrelate(self._prev, gray)
        self._prev = gray
        self.frames += 1
        # Image-content drift left == robot rotated right == positive CW.
        delta_deg = -float(dx) * self.deg_per_pixel
        self.total_deg += delta_deg
        return delta_deg

    def reset(self) -> None:
        self._prev = None
        self.total_deg = 0.0
        self.frames = 0
