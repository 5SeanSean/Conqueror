"""Sonar — gyro-driven in-place spin sampling the head-mounted ultrasonic.

Angle comes exclusively from the IMU yaw accumulator (firmware N:24). The robot
spins via the transport's symmetric spin() primitive — both treads at equal and
opposite PWM, so a spin can never degrade into a one-wheel pivot — and every
ping is tagged with `(yaw - yaw0) mod 360`. There is no clock-based dead
reckoning and no spin-rate calibration: the gyro *is* the angle source, so spin
speed only changes how fast the sweep fills in, never its accuracy.

`sonar_sweep()` is the no-drive alternative: pan the head servo instead of
spinning the chassis (exact servo angles, 180° span).

Hard limits: 18 Hz pings (HC-SR04 round-trip + transport rate cap), 1 h scan
ceiling even in continuous mode. The dispatcher's /cancel path terminates this
process and the dashboard sends a safety stop, so a runaway spin is bounded.
"""
from __future__ import annotations

import time

from transport import get_transport

try:
    from dashboard.bus import publish as _publish
except Exception:
    def _publish(_):
        pass


def _emit(kind: str, **fields):
    _publish({"src": "skill", "kind": kind, **fields})


DEFAULT_REVS = 2.0        # scan length is measured in revolutions, not seconds
DEFAULT_SPIN_PCT = 60     # a reliable in-place spin speed (well above stiction)
DEFAULT_PING_HZ = 18.0
MAX_PING_HZ = 18.0
DRIVE_REFRESH_S = 0.7
STALL_EPS_DEG = 5.0    # yaw must advance this much to count as still spinning
STALL_TIMEOUT_S = 3.0  # no advance for this long = not actually spinning → abort
SENSOR_MIN_CM = 2.0
SENSOR_MAX_CM = 400.0
CONTINUOUS_CAP_S = 3600.0


def scan_head_pose() -> tuple[int, int]:
    """Servo (pan, tilt) at which the head-mounted sensor points chassis-forward.

    The sensor is mounted on the camera head, so servo-center (0,0) does NOT
    aim it straight ahead — the mounting offsets it. This trim is that offset;
    scans aim the head here so pings are chassis-relative. Set it from the UI.
    """
    try:
        from dispatcher.commands import load_config
        c = load_config()
        return int(c.get("sonar_head_pan", 0)), int(c.get("sonar_head_tilt", 0))
    except Exception:
        return 0, 0


def sonar_sweep(
    step_deg: float = 5.0,
    span_deg: float = 180.0,
    passes: int = 1,
    settle_s: float = 0.06,
) -> dict:
    """Pan the head-mounted sonar across the span, pinging at each step.

    No chassis motion: exact angles straight from the servo command, immune
    to tread stall and surface friction. Span is centered on forward (0°);
    the pan servo limits it to 180° total. Use the spin scan for full 360°.
    Passes alternate direction (boustrophedon) so there's no rewind.
    """
    t = get_transport()
    step = max(1.0, min(45.0, float(step_deg)))
    half = max(step, min(90.0, float(span_deg) / 2.0))
    passes = max(1, min(1000, int(passes)))
    settle = max(0.0, float(settle_s))
    # ConquerorTransport has single-axis servo_pan (1 command/step); fall
    # back to the two-axis servo() for transports without it. Pans are offset
    # by the sensor-forward trim so bearing 0 = straight ahead.
    pan0, tilt0 = scan_head_pose()
    _servo_pan = getattr(t, "servo_pan", None)
    set_pan = (lambda p: _servo_pan(pan0 + p)) if _servo_pan else (lambda p: t.servo(pan0 + p, tilt0))

    stops: list[float] = []
    a = -half
    while a <= half + 1e-6:
        stops.append(round(a, 1))
        a += step

    _emit("sonar_start", revs=None, spin_pct=0, continuous=passes > 1,
          direction="sweep", ping_hz=None,
          angle_source="servo", step_deg=step, span_deg=2 * half, passes=passes)

    t.servo(pan0, tilt0)  # sensor-forward trim
    time.sleep(0.3)
    t0 = time.time()
    samples = 0
    capped = False
    try:
        for p in range(passes):
            if capped:
                break
            seq = stops if p % 2 == 0 else stops[::-1]
            for i, pan in enumerate(seq):
                if time.time() - t0 >= CONTINUOUS_CAP_S:
                    capped = True
                    break
                set_pan(int(round(pan)))
                if settle:
                    time.sleep(settle)
                cm = t.ultrasonic_cm()
                angle = pan % 360.0
                turn = round(p + i / len(seq), 3)
                if cm is None:
                    _emit("sonar_skip", reason="no_reply", angle=round(angle, 1),
                          elapsed_s=round(time.time() - t0, 2))
                    continue
                if not (SENSOR_MIN_CM <= cm <= SENSOR_MAX_CM):
                    _emit("sonar_skip", reason="out_of_range", angle=round(angle, 1),
                          dist_cm=round(cm, 1), elapsed_s=round(time.time() - t0, 2))
                    continue
                _emit("sonar_ping", angle=round(angle, 1),
                      dist_cm=round(cm, 1), turn=turn)
                samples += 1
    finally:
        try:
            set_pan(0)  # leave the head facing forward
        except Exception:
            pass
        _emit("sonar_done", samples=samples,
              duration_s=round(time.time() - t0, 2), continuous=False)
    return {"samples": samples, "duration_s": round(time.time() - t0, 2),
            "mode": "sweep"}


def sonar_scan(
    revolutions: float = DEFAULT_REVS,
    spin_pct: int | None = None,
    continuous: bool = False,
    direction: str = "cw",
    ping_hz: float | None = None,
) -> dict:
    """Spin in place (gyro-driven) sampling the ultrasonic. One `sonar_ping`/read.

    revolutions  how many full 360° turns to scan (measured on the gyro, not
                 the clock). <=0 or continuous=True → spin until cancelled.
    spin_pct     spin speed 5..100; floored to a reliable value by spin()
    continuous   keep spinning + scanning until cancelled
    direction    'cw' or 'ccw'
    ping_hz      target sample rate; capped at MAX_PING_HZ

    Angle is read straight from the IMU yaw accumulator — no calibration. Each
    ping costs two commands (ping + yaw read), so effective rate tops out near
    ~10 Hz at the 20 cmd/s transport cap.
    """
    t = get_transport()
    _yaw = getattr(t, "yaw_deg", None)
    yaw0 = None
    if _yaw is not None:
        try:
            yaw0 = _yaw()
        except Exception:
            yaw0 = None
    if yaw0 is None:
        raise RuntimeError(
            "no IMU yaw reply (N:24) — gyro-driven sonar needs the custom "
            "firmware. Use /sonar sweep to scan with the head servo instead."
        )

    spin = max(5, min(100, int(spin_pct if spin_pct is not None else DEFAULT_SPIN_PCT)))
    cw = str(direction).lower() != "ccw"
    revs = 0.0 if continuous else max(0.0, float(revolutions))
    unbounded = continuous or revs <= 0.0
    target_deg = None if unbounded else revs * 360.0
    effective_hz = MAX_PING_HZ if ping_hz is None else max(0.5, min(MAX_PING_HZ, float(ping_hz)))

    _emit("sonar_start", revs=None if unbounded else revs, spin_pct=spin,
          continuous=unbounded, direction="cw" if cw else "ccw",
          ping_hz=effective_hz, angle_source="imu")

    # Sensor rides the camera head and is offset from servo-center — aim it at
    # the sensor-forward trim so bearings stay chassis-relative.
    pan0, tilt0 = scan_head_pose()
    t.servo(pan0, tilt0)
    time.sleep(0.3)

    min_ping_dt = 1.0 / effective_hz
    t0 = time.time()
    last_drive = 0.0
    last_ping = 0.0
    samples = 0
    a = 0.0
    last_move_a = 0.0
    last_move_t = t0
    try:
        while True:
            now = time.time()
            elapsed = now - t0
            if elapsed >= CONTINUOUS_CAP_S:  # absolute safety ceiling
                break
            if target_deg is not None and a >= target_deg:
                break
            if now - last_drive >= DRIVE_REFRESH_S:
                t.spin(cw, spin, int(DRIVE_REFRESH_S * 1000) + 300)
                last_drive = now
            if now - last_ping < min_ping_dt:
                time.sleep(0.005)
                continue
            cm = t.ultrasonic_cm()
            last_ping = time.time()
            y = _yaw()
            if y is None:
                continue
            rel = y - yaw0
            a = abs(rel)
            # Not-spinning watchdog: yaw should keep advancing. If it flatlines
            # the robot is off the ground or the motors stalled — abort rather
            # than keep firing spin commands at a stuck chassis.
            if a - last_move_a >= STALL_EPS_DEG:
                last_move_a = a
                last_move_t = last_ping
            elif last_ping - last_move_t >= STALL_TIMEOUT_S:
                raise RuntimeError(
                    f"robot not spinning — yaw stuck near {rel:.0f}° for "
                    f"{STALL_TIMEOUT_S:.0f}s. Off the ground, or motors stalled?"
                )
            # Yaw is CW-positive; the modulo folds a CCW spin's negative rel
            # onto the same 0..360 display convention.
            angle = rel % 360.0
            turns = a / 360.0
            if cm is None:
                _emit("sonar_skip", reason="no_reply",
                      angle=round(angle, 1), elapsed_s=round(elapsed, 2))
                continue
            if not (SENSOR_MIN_CM <= cm <= SENSOR_MAX_CM):
                _emit("sonar_skip", reason="out_of_range",
                      angle=round(angle, 1), dist_cm=round(cm, 1),
                      elapsed_s=round(elapsed, 2))
                continue
            _emit("sonar_ping", angle=round(angle, 1),
                  dist_cm=round(cm, 1), turn=round(turns, 3))
            samples += 1
    finally:
        t.stop()
        _emit("sonar_done", samples=samples,
              duration_s=round(time.time() - t0, 2),
              revs=round(a / 360.0, 2), continuous=unbounded)
    return {"samples": samples,
            "duration_s": round(time.time() - t0, 2),
            "revs": round(a / 360.0, 2),
            "continuous": unbounded}
