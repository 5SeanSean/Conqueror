"""Continuous person detection without motor control.

Drives nothing — just runs YOLO on the camera feed and publishes detections
to the dashboard so the SVG overlay can render bounding boxes. Useful for
calibrating thresholds, visualizing what YOLO sees, or providing a
'security camera' mode.
"""
from __future__ import annotations

import os
import time

from perception import grab_frame_b64
from perception.detect import detect_persons

try:
    from dashboard.bus import publish as _publish
except Exception:
    def _publish(_):
        pass


def _emit(kind: str, **fields):
    _publish({"src": "skill", "kind": kind, **fields})


HZ = float(os.environ.get("WATCH_HZ", "5"))


def watch(duration_s: float = 30.0) -> dict:
    """Stream bbox detections for duration_s seconds at WATCH_HZ rate."""
    duration_s = max(1.0, float(duration_s))
    period = 1.0 / max(0.5, HZ)
    started = time.time()
    detections = 0
    with_person = 0
    _emit("watch_start", duration_s=duration_s, hz=HZ)
    try:
        while True:
            now = time.time()
            if now - started >= duration_s:
                break
            try:
                img = grab_frame_b64()
                boxes = detect_persons(img)
                detections += 1
                if boxes:
                    with_person += 1
                _emit(
                    "yolo_detect",
                    n=len(boxes),
                    boxes=[
                        {
                            "cx": round(b.cx, 3),
                            "cy": round(b.cy, 3),
                            "w": round(b.w, 3),
                            "h": round(b.h, 3),
                            "conf": round(b.confidence, 2),
                        }
                        for b in boxes
                    ],
                )
            except Exception as e:
                _emit("yolo_detect_error", error=str(e))
            elapsed_loop = time.time() - now
            sleep_for = max(0.0, period - elapsed_loop)
            if sleep_for:
                time.sleep(sleep_for)
    finally:
        _emit("watch_done", detections=detections, with_person=with_person, elapsed_s=round(time.time() - started, 1))
    return {"detections": detections, "with_person": with_person, "elapsed_s": round(time.time() - started, 1)}
