"""Webcam + llava:7b via Ollama. Webcam stands in for the robot camera until hardware is wired."""
from __future__ import annotations

import base64
import os
from contextlib import contextmanager

import cv2
import httpx

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
VLM_MODEL = os.environ.get("VLM_MODEL", "llava:7b")
CAMERA_INDEX = os.environ.get("CAMERA_INDEX")  # explicit override, else autoscan
CAMERA_FALLBACK_IMAGE = os.environ.get("CAMERA_FALLBACK_IMAGE")  # path; last-resort
# Robot's ESP32-CAM single-frame endpoint (preferred when set).
ROBOT_CAPTURE_URL = os.environ.get("ROBOT_CAPTURE_URL")  # e.g. http://192.168.4.1/capture

_BACKENDS = [
    ("MSMF", cv2.CAP_MSMF),
    ("DSHOW", cv2.CAP_DSHOW),
    ("ANY", cv2.CAP_ANY),
]


def _open_camera():
    indices = [int(CAMERA_INDEX)] if CAMERA_INDEX is not None else [0, 1, 2]
    for idx in indices:
        for name, backend in _BACKENDS:
            cap = cv2.VideoCapture(idx, backend)
            if cap.isOpened():
                ok, _ = cap.read()
                if ok:
                    return cap, f"index={idx} backend={name}"
                cap.release()
    return None, None


@contextmanager
def _camera():
    cap, info = _open_camera()
    if cap is None:
        raise RuntimeError("no camera could be opened on indices 0..2 across MSMF/DSHOW")
    try:
        for _ in range(3):
            cap.read()
        yield cap
    finally:
        cap.release()


def _has_camera() -> bool:
    cap, _ = _open_camera()
    if cap is None:
        return False
    cap.release()
    return True


def grab_frame_b64() -> str:
    # 1. Robot camera (preferred when robot is reachable)
    if ROBOT_CAPTURE_URL:
        try:
            with httpx.Client(timeout=5.0) as client:
                r = client.get(ROBOT_CAPTURE_URL)
                r.raise_for_status()
                return base64.b64encode(r.content).decode("ascii")
        except Exception:
            pass  # fall through to webcam / fixture
    # 2. Static fixture (offline dev)
    if CAMERA_FALLBACK_IMAGE and not _has_camera():
        with open(CAMERA_FALLBACK_IMAGE, "rb") as f:
            return base64.b64encode(f.read()).decode("ascii")
    # 3. Local webcam
    with _camera() as cap:
        ok, frame = cap.read()
        if not ok:
            raise RuntimeError("frame capture failed")
        ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
        if not ok:
            raise RuntimeError("jpeg encode failed")
        return base64.b64encode(buf.tobytes()).decode("ascii")


def ask(question: str, image_b64: str | None = None) -> str:
    """Ask the VLM a question about the current camera frame (or a supplied one)."""
    if image_b64 is None:
        image_b64 = grab_frame_b64()
    payload = {
        "model": VLM_MODEL,
        "prompt": question,
        "images": [image_b64],
        "stream": False,
    }
    with httpx.Client(timeout=120.0) as client:
        r = client.post(f"{OLLAMA_URL}/api/generate", json=payload)
        r.raise_for_status()
        return r.json()["response"].strip()


def describe() -> str:
    """One-shot caption of the current camera view."""
    return ask(
        "Describe what you see in one or two short sentences. "
        "Name objects, people, and the apparent room or setting."
    )
