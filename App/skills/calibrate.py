"""Calibration wizards — measure things on the robot, write results to config.

A wizard owns one calibration concern (sonar spin rate, drive-speed → cm/s,
servo trim, etc.). Common shape:

    class FooCalibrator(CalibrationWizard):
        name = "foo"
        config_key = "foo_value"
        def run(self) -> float: ...

The base class handles event emission and config persistence so each subclass
just implements `run()` and returns the measured value.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

import numpy as np

from dispatcher.commands import load_config, save_config
from transport import get_transport

CALIBRATIONS_DIR = Path(__file__).resolve().parent.parent / "calibrations"


def _safe_name(s: str) -> str:
    """Coerce a user-supplied profile name to something safe to put on disk."""
    s = (s or "").strip().lower()
    s = re.sub(r"[^a-z0-9_-]+", "_", s).strip("_")
    return s or "untitled"


def profiles_dir(kind: str) -> Path:
    d = CALIBRATIONS_DIR / kind
    d.mkdir(parents=True, exist_ok=True)
    return d


def list_profiles(kind: str) -> list[dict]:
    out = []
    for p in sorted(profiles_dir(kind).glob("*.json")):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        out.append({"name": p.stem, "path": str(p), **data})
    # Newest first.
    out.sort(key=lambda d: d.get("ts", 0), reverse=True)
    return out


def load_profile(kind: str, name: str) -> dict | None:
    p = profiles_dir(kind) / f"{_safe_name(name)}.json"
    if not p.exists():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def save_profile(kind: str, name: str, data: dict) -> Path:
    p = profiles_dir(kind) / f"{_safe_name(name)}.json"
    p.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return p


def delete_profile(kind: str, name: str) -> bool:
    p = profiles_dir(kind) / f"{_safe_name(name)}.json"
    if p.exists():
        p.unlink()
        return True
    return False


try:
    from dashboard.bus import publish as _publish
except Exception:
    def _publish(_):
        pass


def _emit(kind: str, **fields):
    _publish({"src": "skill", "kind": kind, **fields})


class CalibrationWizard:
    """Base class. Subclasses set `name` + `config_key` and implement `run()`."""

    name: str = "base"
    config_key: str = ""

    def __init__(self) -> None:
        self.started_at: float = 0.0

    def emit(self, kind: str, **fields) -> None:
        _emit(kind, wizard=self.name, **fields)

    def persist(self, value: Any) -> None:
        if not self.config_key:
            return
        cfg = load_config()
        cfg[self.config_key] = value
        save_config(cfg)
        self.emit("calibrate_saved", key=self.config_key, value=value)

    def __call__(self) -> dict:
        self.started_at = time.time()
        self.emit("calibrate_start")
        try:
            value = self.run()
        except Exception as e:
            self.emit("calibrate_error", error=str(e))
            raise
        elapsed = round(time.time() - self.started_at, 2)
        self.emit("calibrate_done", value=value, elapsed_s=elapsed)
        return {"wizard": self.name, "value": value, "elapsed_s": elapsed}

    def run(self) -> Any:
        raise NotImplementedError


# ── gyro drift calibrator ─────────────────────────────────────────────────

class GyroDriftCalibrator(CalibrationWizard):
    """Measure stationary gyro drift and store it so scans can subtract it.

    The firmware's N:24 yaw is integrated on demand: each read adds
    (gyro_bias × dt) where dt is the wall-time since the *previous* N:24 call.
    So the first read after any gap carries a huge dt and jumps — we throw
    away a few warm-up reads to flush that, then sample at a steady cadence
    and fit a line. The slope is the drift; a large slope means the firmware's
    gyro bias (gzo) is off, not that you moved the robot — power-cycle and let
    it sit still through boot so the firmware re-zeros the bias.
    """

    name = "gyro"
    config_key = "gyro_drift_dps"

    SAMPLE_DT = 0.1
    WARMUP_READS = 4      # flush the stale-dt firmware jump before measuring
    LARGE_DRIFT_DPS = 30.0  # above this the gyro bias needs a firmware re-zero

    def __init__(self, duration_s: float = 10.0) -> None:
        super().__init__()
        self.duration_s = max(1.0, float(duration_s))

    def run(self) -> dict:
        t = get_transport()
        _yaw = getattr(t, "yaw_deg", None)
        probe = None
        if _yaw is not None:
            try:
                probe = _yaw()
            except Exception:
                probe = None
        if probe is None:
            raise RuntimeError(
                "no IMU yaw reply (stock firmware?) — gyro calibration "
                "needs the custom N:24 firmware"
            )
        t.stop()  # make sure nothing is driving

        # Warm-up: repeated reads at the sampling cadence so the firmware's
        # internal dt settles to ~SAMPLE_DT before we trust any value.
        for _ in range(self.WARMUP_READS):
            try:
                _yaw()
            except Exception:
                pass
            time.sleep(self.SAMPLE_DT)

        ts: list[float] = []
        ys: list[float] = []
        t0 = time.time()
        while time.time() - t0 < self.duration_s:
            try:
                y = _yaw()
            except Exception:
                y = None
            if y is not None:
                ts.append(time.time() - t0)
                ys.append(y)
            time.sleep(self.SAMPLE_DT)
        if len(ys) < 8:
            raise RuntimeError(
                f"only {len(ys)} yaw samples in {self.duration_s:.0f}s — "
                f"IMU replies flaky, check the connection"
            )
        drift, intercept = np.polyfit(ts, ys, 1)
        resid = np.array(ys) - (drift * np.array(ts) + intercept)
        drift = round(float(drift), 4)
        # The measured drift IS the calibration — always store it.
        self.persist(drift)
        result = {"drift_dps": drift, "noise_deg": round(float(resid.std()), 3),
                  "yaw_span_deg": round(float(max(ys) - min(ys)), 1),
                  "samples": len(ys), "duration_s": round(ts[-1], 2)}
        if abs(drift) > self.LARGE_DRIFT_DPS:
            result["warning"] = (
                f"large drift ({drift:.0f}°/s) — the firmware gyro bias is off, "
                f"not movement. Power-cycle the robot and leave it still on the "
                f"ground through boot so it re-zeros, then recalibrate."
            )
            self.emit("calibrate_warning", **result)
        return result


def calibrate_gyro(duration_s: float = 10.0) -> dict:
    return GyroDriftCalibrator(duration_s=duration_s)()


# ── spin-rate model ───────────────────────────────────────────────────────

class SpinProfileCalibrator(CalibrationWizard):
    """Measure the in-place spin rate (°/s) at several speeds and fit a line.

    Gives `deg/s ≈ m·pct + b`, so the app can predict how long a scan of N
    turns takes at any speed — the "perfect time to spin" for consistent
    results. Angle comes from the (scale-corrected) gyro, so it's physical.
    """

    name = "spin"
    config_key = "spin_rate_model"

    SPEEDS = (55, 70, 85, 100)
    SETTLE_S = 0.6   # let the spin reach steady state before timing
    MEASURE_S = 2.0  # window over which we measure the rate

    def run(self) -> dict:
        t = get_transport()
        _yaw = getattr(t, "yaw_deg", None)
        if _yaw is None or _yaw() is None:
            raise RuntimeError("no IMU yaw (N:24) — spin profile needs the gyro")
        points: list[list[float]] = []
        try:
            for pct in self.SPEEDS:
                # One timed spin covers settle + measure; firmware auto-stops.
                t.spin(True, pct, int((self.SETTLE_S + self.MEASURE_S) * 1000) + 400)
                time.sleep(self.SETTLE_S)
                y0 = _yaw()
                ts0 = time.time()
                time.sleep(self.MEASURE_S)
                y1 = _yaw()
                ts1 = time.time()
                t.stop()
                time.sleep(0.5)  # coast to rest before the next speed
                if y0 is None or y1 is None or ts1 <= ts0:
                    continue
                dps = abs(y1 - y0) / (ts1 - ts0)
                points.append([pct, round(dps, 1)])
                self.emit("calibrate_progress", phase="spin_point",
                          pct=pct, dps=round(dps, 1))
        finally:
            t.stop()
        if len(points) < 2:
            raise RuntimeError(
                f"spin profile failed — only {len(points)} valid speed points "
                f"(robot not spinning, or off the ground?)"
            )
        xs = np.array([p[0] for p in points], dtype=float)
        ys = np.array([p[1] for p in points], dtype=float)
        m, b = np.polyfit(xs, ys, 1)
        model = {"m": round(float(m), 4), "b": round(float(b), 2), "points": points}
        self.persist(model)
        return {"dps_per_pct": round(float(m), 3), "intercept_dps": round(float(b), 1),
                "points": len(points), "model": model}


def calibrate_spin() -> dict:
    return SpinProfileCalibrator()()


# ── drive-speed (distance) calibrator ─────────────────────────────────────

class DriveSpeedCalibrator(CalibrationWizard):
    """Drive at a wall and time the closing rate on the head-mounted sonar.

    Centers the head so the sensor faces forward, medians a burst of pings,
    drives forward for `drive_s`, pings again: cm/s = Δdistance / Δtime.
    Aborts early if anything comes within STOP_CM.
    """

    name = "distance"
    config_key = "drive_cm_per_s"

    PCT = 40
    MIN_CLEARANCE_CM = 100.0
    STOP_CM = 30.0
    PINGS = 5
    MIN_TRAVEL_CM = 5.0

    def __init__(self, drive_pct: int | None = None, drive_s: float = 1.5) -> None:
        super().__init__()
        self.drive_pct = max(5, min(100, int(drive_pct if drive_pct is not None else self.PCT)))
        self.drive_s = max(0.2, float(drive_s))

    def _median_ping(self, t) -> float:
        vals = []
        for _ in range(self.PINGS):
            cm = t.ultrasonic_cm()
            if cm is not None and 2.0 <= cm <= 400.0:
                vals.append(cm)
            time.sleep(0.06)
        if not vals:
            raise RuntimeError(
                "ultrasonic returned no valid readings — sensor wired and "
                "aimed at something within 4 m?"
            )
        return float(np.median(vals))

    def run(self) -> dict:
        t = get_transport()
        t.servo(0, 0)  # sonar rides the head — square it forward first
        time.sleep(0.4)
        d0 = self._median_ping(t)
        if d0 < self.MIN_CLEARANCE_CM:
            raise RuntimeError(
                f"only {d0:.0f} cm of clearance — face a wall at least "
                f"{self.MIN_CLEARANCE_CM:.0f} cm away and retry"
            )
        self.emit("calibrate_progress", phase="drive",
                  start_cm=round(d0, 1), pct=self.drive_pct)
        t0 = time.time()
        t.drive(self.drive_pct, self.drive_pct, int(self.drive_s * 1000))
        # Firmware auto-stops the timed drive; poll the sonar meanwhile so we
        # bail before touching the wall.
        while time.time() - t0 < self.drive_s:
            cm = t.ultrasonic_cm()
            if cm is not None and cm < self.STOP_CM:
                break
            time.sleep(0.05)
        t.stop()
        moved_s = time.time() - t0
        time.sleep(0.4)  # coast to rest before the after-pings
        d1 = self._median_ping(t)
        travel = d0 - d1
        if travel < self.MIN_TRAVEL_CM:
            raise RuntimeError(
                f"only moved {travel:.1f} cm — treads stalled? try "
                f"/calibrate distance {min(100, self.drive_pct + 20)}"
            )
        cm_per_s = round(travel / moved_s, 1)
        # ponytail: single-point fit; per-pct speed table if turns need it
        value = {"pct": self.drive_pct, "cm_per_s": cm_per_s}
        self.persist(value)
        return {**value, "start_cm": round(d0, 1), "end_cm": round(d1, 1),
                "drive_s": round(moved_s, 2)}


def calibrate_distance(drive_pct: int | None = None) -> dict:
    return DriveSpeedCalibrator(drive_pct=drive_pct)()
