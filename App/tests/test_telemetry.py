"""The dashboard telemetry poller: emits gyro-positioned sonar pings, stands
down while the dispatcher owns the robot, and auto-cancels stationary drift."""
import threading
import time

import dashboard.app as app
import dispatcher.commands as dc


def _collect(monkeypatch, transport, *, dispatcher_busy=False,
             last_drive_ts=0.0, seconds=0.5):
    evs = []
    monkeypatch.setattr(app, "_dashboard_transport", lambda: transport)
    monkeypatch.setattr(app.bus, "publish", evs.append)
    monkeypatch.setattr(dc, "load_config", lambda: {})  # clean seed (no drift)

    class Proc:
        def poll(self): return None if dispatcher_busy else 0
    app._dispatcher_proc = Proc() if dispatcher_busy else None
    app._last_drive_ts = last_drive_ts
    app._telemetry_stop.clear()
    th = threading.Thread(target=app._telemetry_loop, args=(30,), daemon=True)
    th.start()
    time.sleep(seconds)
    app._telemetry_stop.set()
    th.join(timeout=1)
    return [e for e in evs if e.get("kind") == "sonar_ping"]


class TurningT:
    """First read = 0 (becomes the zero reference), then a fixed 90° bearing."""
    def __init__(self): self.n = 0
    def servo(self, *a): pass
    def ultrasonic_cm(self): return 100.0
    def yaw_deg(self):
        self.n += 1
        return 0.0 if self.n < 2 else 90.0


class DriftingT:
    """Stationary robot whose gyro yaw creeps at a constant rate (drift)."""
    def __init__(self, dps): self.dps = dps; self.t0 = time.monotonic()
    def servo(self, *a): pass
    def ultrasonic_cm(self): return 100.0
    def yaw_deg(self): return self.dps * (time.monotonic() - self.t0)


def test_bearing_tracks_gyro_while_driving(monkeypatch):
    # "driving" ⇒ recent drive ts ⇒ no drift-learning ⇒ bearing = yaw − yaw0.
    pings = _collect(monkeypatch, TurningT(), last_drive_ts=time.monotonic(), seconds=0.4)
    assert pings, "poller should emit sonar_ping events"
    assert any(abs(p["angle"] - 90.0) < 1.0 for p in pings)
    assert pings[0]["dist_cm"] == 100.0


def test_stands_down_while_dispatcher_busy(monkeypatch):
    pings = _collect(monkeypatch, TurningT(), dispatcher_busy=True)
    assert not pings, "poller must not touch the robot while dispatcher owns it"


def test_learns_and_cancels_stationary_drift(monkeypatch):
    pings = _collect(monkeypatch, DriftingT(1.0), last_drive_ts=0.0, seconds=2.5)
    assert len(pings) > 20
    # Online estimate converged toward the true 1°/s…
    assert abs(pings[-1]["drift_dps"] - 1.0) < 0.3
    # …and the corrected heading holds nearly still by the end.
    late = [p["angle"] for p in pings[-8:]]
    assert max(late) - min(late) < 5.0
