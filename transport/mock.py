"""Mock transport: logs commands, holds in-memory state. Swap for real MQTT when hardware is ready."""
from __future__ import annotations

import logging
import os
import time

log = logging.getLogger("transport.mock")


class MockTransport:
    def __init__(self) -> None:
        self._state = {"left": 0, "right": 0, "pan": 0, "tilt": 0, "last_cmd_ts": None}

    def drive(self, left: int, right: int, duration_ms: int) -> None:
        left = max(-100, min(100, int(left)))
        right = max(-100, min(100, int(right)))
        log.info("drive l=%d r=%d %dms", left, right, duration_ms)
        self._state.update(left=left, right=right, last_cmd_ts=time.time())
        time.sleep(duration_ms / 1000)
        self._state.update(left=0, right=0)

    def stop(self) -> None:
        log.info("stop")
        self._state.update(left=0, right=0, last_cmd_ts=time.time())

    def servo(self, pan_deg: int, tilt_deg: int) -> None:
        pan = max(-90, min(90, int(pan_deg)))
        tilt = max(-45, min(45, int(tilt_deg)))
        log.info("servo pan=%d tilt=%d", pan, tilt)
        self._state.update(pan=pan, tilt=tilt, last_cmd_ts=time.time())

    def status(self) -> dict:
        return dict(self._state)


_singleton: MockTransport | None = None


def get_transport():
    """Return the process-wide transport. Selected via ROBOT_TRANSPORT env var.

    mock      → MockTransport (logs commands)
    conqueror → real Conqueror over TCP:100 at $ROBOT_IP (default 192.168.4.1)
    """
    global _singleton
    if _singleton is None:
        backend = os.environ.get("ROBOT_TRANSPORT", "mock")
        if backend == "mock":
            _singleton = MockTransport()
        elif backend == "conqueror":
            from .conqueror import ConquerorTransport
            ip = os.environ.get("ROBOT_IP", "192.168.4.1")
            _singleton = ConquerorTransport(ip=ip)
            try:
                from dashboard.bus import publish
                _singleton.set_event_hook(publish)
            except Exception:
                pass  # dashboard not importable in some envs; transport still works
        else:
            raise NotImplementedError(f"transport backend {backend!r} not wired yet")
    return _singleton
