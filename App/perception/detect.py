"""Person detection.

Default backend: YOLOv8n via ultralytics (torch CPU is fine — ~50ms/frame).
Fallback backend: llava with a JSON-position prompt (slow, ~3s/frame).

The bbox-returning API is what /follow uses for proportional control. The
old `detect_person()` shape is kept as a thin shim so anything that imports
it keeps working.
"""
from __future__ import annotations

import base64
import io
import json
import os
import re
import time
from dataclasses import dataclass
from typing import Optional

import httpx

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
VLM_MODEL = os.environ.get("VLM_MODEL", "llava:7b")
DETECTOR = os.environ.get("DETECTOR", "yolo")  # 'yolo' | 'vlm'
YOLO_MODEL = os.environ.get("YOLO_MODEL", "yolov8n.pt")
YOLO_CONF = float(os.environ.get("YOLO_CONF", "0.4"))
PERSON_CLASS_ID = 0  # COCO class 0 = person


@dataclass
class BBox:
    """Normalized bbox: all values in [0, 1]."""
    cx: float
    cy: float
    w: float
    h: float
    confidence: float

    @property
    def area(self) -> float:
        return self.w * self.h


@dataclass
class Detection:
    """Coarse compat shape kept for the older /follow code path."""
    present: bool
    position: Optional[str]
    distance: Optional[str]
    raw: str
    ts: float


# ── YOLO backend ──────────────────────────────────────────────────────

_yolo_model = None
_yolo_lock = None


def _get_yolo():
    """Lazy-load YOLO once per process."""
    global _yolo_model, _yolo_lock
    if _yolo_model is not None:
        return _yolo_model
    import threading
    if _yolo_lock is None:
        _yolo_lock = threading.Lock()
    with _yolo_lock:
        if _yolo_model is None:
            from ultralytics import YOLO
            _yolo_model = YOLO(YOLO_MODEL)
    return _yolo_model


def detect_persons_yolo(image_b64: str) -> list[BBox]:
    """Run YOLO. Returns normalized bboxes of all persons sorted by area desc."""
    import numpy as np
    import cv2

    img_bytes = base64.b64decode(image_b64)
    arr = np.frombuffer(img_bytes, dtype=np.uint8)
    frame = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if frame is None:
        return []
    h, w = frame.shape[:2]
    model = _get_yolo()
    results = model.predict(frame, conf=YOLO_CONF, classes=[PERSON_CLASS_ID], verbose=False)
    out: list[BBox] = []
    for r in results:
        boxes = r.boxes
        if boxes is None:
            continue
        for i in range(len(boxes)):
            x1, y1, x2, y2 = boxes.xyxy[i].tolist()
            conf = float(boxes.conf[i].item())
            cx = ((x1 + x2) / 2.0) / w
            cy = ((y1 + y2) / 2.0) / h
            bw = (x2 - x1) / w
            bh = (y2 - y1) / h
            out.append(BBox(cx, cy, bw, bh, conf))
    out.sort(key=lambda b: b.area, reverse=True)
    return out


# ── VLM (llava) fallback backend ──────────────────────────────────────

_VLM_PROMPT = (
    "Return ONLY a single JSON object describing whether a PERSON is in this "
    "image. Schema: {\"present\": true|false, \"position\": \"left\"|\"center\"|\"right\"|null, "
    "\"distance\": \"near\"|\"medium\"|\"far\"|null}. Position uses the left/center/right "
    "third of the frame. No prose, no markdown."
)
_JSON_RE = re.compile(r"\{[^{}]*\}", re.DOTALL)


def _parse_vlm(text: str) -> Detection:
    raw = text.strip()
    m = _JSON_RE.search(raw)
    if not m:
        return Detection(False, None, None, raw, time.time())
    try:
        obj = json.loads(m.group(0))
    except json.JSONDecodeError:
        return Detection(False, None, None, raw, time.time())
    pos = obj.get("position")
    if isinstance(pos, str) and pos.lower() in ("left", "center", "right"):
        pos = pos.lower()
    else:
        pos = None
    dist = obj.get("distance")
    if isinstance(dist, str) and dist.lower() in ("near", "medium", "far"):
        dist = dist.lower()
    else:
        dist = None
    return Detection(bool(obj.get("present")), pos, dist, raw, time.time())


def detect_person_vlm(image_b64: str) -> Detection:
    payload = {
        "model": VLM_MODEL,
        "prompt": _VLM_PROMPT,
        "images": [image_b64],
        "stream": False,
        "options": {"num_predict": 80, "temperature": 0.0},
        "format": "json",
    }
    with httpx.Client(timeout=20.0) as client:
        r = client.post(f"{OLLAMA_URL}/api/generate", json=payload)
        r.raise_for_status()
        return _parse_vlm(r.json().get("response", ""))


# ── Compat shim used by older follow.py code ──────────────────────────

def _bbox_to_detection(boxes: list[BBox]) -> Detection:
    if not boxes:
        return Detection(False, None, None, "yolo:empty", time.time())
    b = boxes[0]
    # Position by horizontal third.
    if b.cx < 1 / 3:
        pos = "left"
    elif b.cx > 2 / 3:
        pos = "right"
    else:
        pos = "center"
    # Distance by area (rough; tune as needed).
    if b.area > 0.25:
        dist = "near"
    elif b.area > 0.06:
        dist = "medium"
    else:
        dist = "far"
    return Detection(True, pos, dist, f"yolo:{b.confidence:.2f}", time.time())


def detect_person(image_b64: str) -> Detection:
    """Return a coarse Detection — uses YOLO if available, else VLM."""
    if DETECTOR == "yolo":
        try:
            return _bbox_to_detection(detect_persons_yolo(image_b64))
        except Exception:
            pass  # fall through to VLM if YOLO fails
    return detect_person_vlm(image_b64)


def detect_persons(image_b64: str) -> list[BBox]:
    """Return all person bboxes (YOLO only). Empty list if backend unavailable."""
    if DETECTOR == "yolo":
        try:
            return detect_persons_yolo(image_b64)
        except Exception:
            return []
    return []
