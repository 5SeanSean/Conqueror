"""Smoke tests for the gyro-drift and drive-speed calibrators (fake transport)."""
import time

import pytest

import skills.calibrate as cal


class FakeTransport:
    """Yaw drifts at 0.5 °/s; distance closes at 30 cm/s while driving."""

    def __init__(self):
        self.t0 = time.time()
        self.dist = 200.0
        self.driving = False
        self._last = time.time()

    def yaw_deg(self):
        return 100.0 + 0.5 * (time.time() - self.t0)

    def ultrasonic_cm(self):
        now = time.time()
        if self.driving:
            self.dist -= 30.0 * (now - self._last)
        self._last = now
        return self.dist

    def drive(self, left, right, duration_ms):
        self.driving = True
        self._last = time.time()

    def stop(self):
        self.driving = False

    def servo(self, pan, tilt):
        pass


@pytest.fixture
def fake(monkeypatch):
    t = FakeTransport()
    cfg = {}
    monkeypatch.setattr(cal, "get_transport", lambda: t)
    monkeypatch.setattr(cal, "load_config", lambda: dict(cfg))
    monkeypatch.setattr(cal, "save_config", cfg.update)
    return t, cfg


def test_gyro_drift(fake):
    _, cfg = fake
    out = cal.GyroDriftCalibrator(duration_s=1.5)()
    assert abs(out["value"]["drift_dps"] - 0.5) < 0.2
    assert abs(cfg["gyro_drift_dps"] - 0.5) < 0.2


def test_gyro_requires_imu(fake):
    t, _ = fake
    t.yaw_deg = lambda: None
    with pytest.raises(RuntimeError, match="IMU"):
        cal.GyroDriftCalibrator(duration_s=1.0)()


def test_gyro_large_drift_warns_not_raises(fake):
    # A big firmware bias (e.g. 100°/s) must be measured & stored, not blamed
    # on movement — that was the "yaw moved 780°/s, keep it still" bug.
    t, cfg = fake
    base = time.time()
    t.yaw_deg = lambda: 100.0 + 100.0 * (time.time() - base)
    out = cal.GyroDriftCalibrator(duration_s=1.0)()
    v = out["value"]
    assert v["drift_dps"] > 30
    assert "warning" in v and "bias" in v["warning"]
    assert cfg["gyro_drift_dps"] == v["drift_dps"]  # persisted regardless


def test_spin_profile_fits_model(monkeypatch):
    from transport.mock import MockTransport
    t = MockTransport()  # spins at ~2.5°/s per % (its simulation)
    cfg = {}
    monkeypatch.setattr(cal, "get_transport", lambda: t)
    monkeypatch.setattr(cal, "load_config", lambda: dict(cfg))
    monkeypatch.setattr(cal, "save_config", cfg.update)
    out = cal.SpinProfileCalibrator()()
    v = out["value"]
    assert v["points"] == 4
    assert abs(v["model"]["m"] - 2.5) < 0.3   # deg/s per %
    assert "spin_rate_model" in cfg


def test_distance(fake):
    _, cfg = fake
    out = cal.DriveSpeedCalibrator(drive_pct=40, drive_s=0.5)()
    v = out["value"]
    assert 15 <= v["cm_per_s"] <= 45
    assert cfg["drive_cm_per_s"]["pct"] == 40


def test_distance_needs_clearance(fake):
    t, _ = fake
    t.dist = 50.0
    with pytest.raises(RuntimeError, match="clearance"):
        cal.DriveSpeedCalibrator(drive_pct=40, drive_s=0.5)()
