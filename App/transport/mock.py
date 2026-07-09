"""Mock transport: logs commands, holds in-memory state. Swap for real MQTT when hardware is ready."""
from __future__ import annotations

import logging
import os
import time

log = logging.getLogger("transport.mock")


class MockTransport:
    """Logs commands and simulates a gyro so gyro-driven code runs headless.

    Yaw integrates the current spin rate over wall-clock, so a live sonar loop
    (or a test) reading yaw_deg() sees the angle advance as if the robot were
    really turning. Spin speed → deg/s is a rough stand-in for real hardware.
    """

    def __init__(self) -> None:
        self._state = {"left": 0, "right": 0, "pan": 0, "tilt": 0, "last_cmd_ts": None}
        self._yaw = 0.0
        self._spin_dps = 0.0
        self._spin_ts = time.time()

    def _advance_yaw(self) -> None:
        now = time.time()
        self._yaw += self._spin_dps * (now - self._spin_ts)
        self._spin_ts = now

    def spin(self, cw: bool, speed_pct: int, duration_ms: int) -> None:
        speed = max(55, min(100, int(speed_pct)))
        log.info("spin %s %d%% %dms", "cw" if cw else "ccw", speed, duration_ms)
        self._advance_yaw()
        # ~2.5 deg/s per % is a plausible in-place spin rate for this chassis.
        self._spin_dps = speed * 2.5 * (1 if cw else -1)
        self._state.update(left=speed if cw else -speed,
                           right=-speed if cw else speed, last_cmd_ts=time.time())

    def drive(self, left: int, right: int, duration_ms: int) -> None:
        left = max(-100, min(100, int(left)))
        right = max(-100, min(100, int(right)))
        if left > 0 > right or right > 0 > left:
            self.spin(left > 0 > right, max(abs(left), abs(right)), duration_ms)
            return
        log.info("drive l=%d r=%d %dms", left, right, duration_ms)
        self._state.update(left=left, right=right, last_cmd_ts=time.time())
        time.sleep(duration_ms / 1000)
        self._state.update(left=0, right=0)

    def stop(self) -> None:
        log.info("stop")
        self._advance_yaw()
        self._spin_dps = 0.0
        self._state.update(left=0, right=0, last_cmd_ts=time.time())

    def servo(self, pan_deg: int, tilt_deg: int) -> None:
        pan = max(-90, min(90, int(pan_deg)))
        tilt = max(-45, min(45, int(tilt_deg)))
        log.info("servo pan=%d tilt=%d", pan, tilt)
        self._state.update(pan=pan, tilt=tilt, last_cmd_ts=time.time())

    def servo_pan(self, pan_deg: int) -> None:
        self.servo(pan_deg, self._state.get("tilt", 0))

    def yaw_deg(self) -> float:
        self._advance_yaw()
        return round(self._yaw, 2)

    def ultrasonic_cm(self) -> float:
        # Cheap synthetic room: a wall that varies with bearing so the radar
        # shows structure instead of a flat circle.
        import math
        a = math.radians(self._yaw % 360.0)
        return round(90.0 + 40.0 * math.sin(a * 2), 1)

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
