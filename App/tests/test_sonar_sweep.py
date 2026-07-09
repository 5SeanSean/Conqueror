"""Smoke tests for the head-pan sweep and the gyro-driven revolution scan."""
import pytest

import skills.sonar as sonar
from transport.mock import MockTransport


class FakeTransport:
    def __init__(self):
        self.pans = []

    def servo(self, pan, tilt):
        pass

    def servo_pan(self, pan):
        self.pans.append(pan)

    def ultrasonic_cm(self):
        return 123.0

    def stop(self):
        pass


def test_sweep_covers_span_and_alternates(monkeypatch):
    t = FakeTransport()
    events = []
    monkeypatch.setattr(sonar, "get_transport", lambda: t)
    monkeypatch.setattr(sonar, "_publish", events.append)
    monkeypatch.setattr(sonar, "scan_head_pose", lambda: (0, 0))

    out = sonar.sonar_sweep(step_deg=30, passes=2, settle_s=0.0)

    pings = [e for e in events if e["kind"] == "sonar_ping"]
    # 7 stops (-90..90 by 30) x 2 passes
    assert out["samples"] == len(pings) == 14
    # first pass left-to-right, second reversed, final recenter to 0
    assert t.pans[0] == -90 and t.pans[6] == 90
    assert t.pans[7] == 90 and t.pans[13] == -90
    assert t.pans[-1] == 0
    angles = {p["angle"] for p in pings}
    assert {270.0, 0.0, 90.0} <= angles  # left, forward, right
    assert all(p["dist_cm"] == 123.0 for p in pings)
    assert events[-1]["kind"] == "sonar_done"


def test_sweep_applies_head_trim(monkeypatch):
    t = FakeTransport()
    monkeypatch.setattr(sonar, "get_transport", lambda: t)
    monkeypatch.setattr(sonar, "_publish", lambda e: None)
    monkeypatch.setattr(sonar, "scan_head_pose", lambda: (-15, 10))  # left/down trim

    sonar.sonar_sweep(step_deg=90, passes=1, settle_s=0.0)
    # Servo pans are offset by the -15 trim; bearing 0 (forward) → servo -15.
    assert t.pans[0] == -105  # -90 sweep + -15 trim
    assert t.pans[-1] == -15  # recenter to sensor-forward, not servo-center


def test_scan_stops_after_requested_revolutions(monkeypatch):
    t = MockTransport()  # simulates a gyro that advances while spinning
    events = []
    monkeypatch.setattr(sonar, "get_transport", lambda: t)
    monkeypatch.setattr(sonar, "_publish", events.append)
    monkeypatch.setattr(sonar, "scan_head_pose", lambda: (0, 0))

    out = sonar.sonar_scan(revolutions=1, spin_pct=80, ping_hz=18)
    assert not out["continuous"]
    assert 0.9 <= out["revs"] <= 1.4      # stops just past one full turn
    assert out["samples"] > 0
    start = next(e for e in events if e["kind"] == "sonar_start")
    assert start["revs"] == 1


def test_scan_requires_gyro(monkeypatch):
    class NoGyro:
        def servo(self, *a): pass
        def stop(self): pass
    monkeypatch.setattr(sonar, "get_transport", lambda: NoGyro())
    monkeypatch.setattr(sonar, "_publish", lambda e: None)
    with pytest.raises(RuntimeError, match="IMU"):
        sonar.sonar_scan(revolutions=1)
