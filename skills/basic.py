"""Prescripted behaviors. These are the closed-loop primitives the agent composes."""
from __future__ import annotations

import time

from perception import ask as vlm_ask, describe as vlm_describe
from transport import get_transport

try:
    from dashboard.bus import publish as _publish
except Exception:  # bus optional
    def _publish(_event):
        pass


def _emit(kind: str, **fields):
    _publish({"src": "skill", "kind": kind, **fields})


def describe_scene() -> str:
    """Return a one-sentence caption of what the camera currently sees."""
    _emit("describe_scene_start")
    out = vlm_describe()
    _emit("vlm_caption", text=out)
    return out


def ask_scene(question: str) -> str:
    """Ask a specific question about the current camera view."""
    _emit("ask_scene_start", question=question)
    out = vlm_ask(question)
    _emit("vlm_caption", question=question, text=out)
    return out


def nod(answer: str) -> str:
    _emit("nod", answer=answer)
    """Tilt the head up/down to signal yes; left/right pan to signal no.

    answer: 'yes' or 'no'.
    """
    t = get_transport()
    a = answer.strip().lower()
    if a in ("yes", "y", "true"):
        for _ in range(2):
            t.servo(0, 20); time.sleep(0.25)
            t.servo(0, -10); time.sleep(0.25)
        t.servo(0, 0)
        return "nodded yes"
    if a in ("no", "n", "false"):
        for _ in range(2):
            t.servo(-25, 0); time.sleep(0.25)
            t.servo(25, 0); time.sleep(0.25)
        t.servo(0, 0)
        return "shook head no"
    raise ValueError(f"answer must be yes or no, got {answer!r}")


def look_at(pan_deg: int, tilt_deg: int) -> str:
    """Aim the camera. pan: -90..90, tilt: -45..45. Returns a fresh scene caption."""
    _emit("look_at", pan=pan_deg, tilt=tilt_deg)
    get_transport().servo(pan_deg, tilt_deg)
    time.sleep(0.4)
    out = vlm_describe()
    _emit("vlm_caption", text=out)
    return out


def drive(left: int, right: int, duration_ms: int) -> str:
    """Differential drive. left/right in [-100, 100]; duration_ms <= 1500.

    Hard-clamped to short pulses so a runaway agent can't drive off forever.
    """
    duration_ms = max(0, min(1500, int(duration_ms)))
    _emit("drive", left=left, right=right, duration_ms=duration_ms)
    get_transport().drive(left, right, duration_ms)
    return f"drove l={left} r={right} {duration_ms}ms"


def stop() -> str:
    _emit("stop")
    get_transport().stop()
    return "stopped"


def status() -> dict:
    return get_transport().status()
