"""Transport protocol. Real implementations (MQTT, WebSocket) drop in behind this."""
from __future__ import annotations

from typing import Protocol


class Transport(Protocol):
    def drive(self, left: int, right: int, duration_ms: int) -> None:
        """Set track speeds in [-100, 100] for `duration_ms`."""
        ...

    def stop(self) -> None:
        """Halt both tracks immediately."""
        ...

    def servo(self, pan_deg: int, tilt_deg: int) -> None:
        """Aim the camera head. 0,0 = forward/level."""
        ...

    def status(self) -> dict:
        """Return last-known robot state."""
        ...
