"""Real transport for the Elegoo Conqueror over its ESP32 WiFi bridge.

Protocol (from Elegoo's Communication Protocol PDF + live probe):
- TCP socket to <robot_ip>:100, framed JSON commands, newline-terminated.
- Robot pushes `{Heartbeat}` periodically; commands return `{ok}` (or nothing).
- Camera lives on a separate ESP32-CAM webserver (standard Espressif endpoints):
    - http://<robot_ip>/capture        single JPEG
    - http://<robot_ip>:81/stream      MJPEG

Command numbers ("N") used here:
    1   set motor speed by side       D1=0/1/2 (all/L/R), D2=0..255
    3   direction + speed             D1=1..4 (L/R/F/B),  D2=0..255
    4   differential L/R              D1=L 0..255, D2=R 0..255
    5   servo (pan/tilt)              D1=port, D2=speed, D3=angle
    6   buzzer                        D1=freq, T=ms
    7   RGB                           D1=which, D2/D3/D4=RGB, T=ms
    24  yaw telemetry (custom fw)     reply {_<deg>}, unbounded, CW-positive
    25  combined dist+yaw (custom fw) reply {_<cm>:<deg>} — one round-trip
    100 clear all modes (used as stop)
    106 camera rotation direction     D1=1..4 (up/down/left/right)
"""
from __future__ import annotations

import json
import logging
import os
import socket
import threading
import time
from contextlib import contextmanager

log = logging.getLogger("transport.conqueror")

DEFAULT_IP = "192.168.4.1"
COMMAND_PORT = 100
SOCK_TIMEOUT = 3.0

# Below ~140/255 PWM one tread can't break static friction and an in-place
# spin degrades into a one-wheel pivot. The firmware floors it there too
# (SPIN_MIN_PWM); we floor on our side so slow spin requests still move both
# treads instead of silently stalling. 140/255 ≈ 55%.
SPIN_MIN_PCT = 55

# The firmware integrates yaw with `now = millis()*4`, so its dt — and thus the
# accumulated angle — is exactly 4× too large (MPU6050_getdata.cpp). Reported
# yaw is 4× the real rotation; scale it back so yaw_deg() returns true degrees
# and the radar/revolution counts sync 1:1 with the physical robot. Override
# with $ROBOT_YAW_SCALE if a reflashed firmware fixes the millis*4.
YAW_SCALE = float(os.environ.get("ROBOT_YAW_SCALE", "1"))


class ConquerorTransport:
    """Persistent TCP connection to the robot. Reconnects on demand.

    The robot pushes `{Heartbeat}` continuously and `{ok}` replies to most
    commands. We run a background reader thread that drains everything; the
    main thread can choose to block on a reply by registering a waiter, or
    fire-and-forget without leaving bytes piling up in the socket buffer
    (which Windows eventually aborts with WSAECONNABORTED).
    """

    PAN_PORT = 1   # servo 1
    TILT_PORT = 2  # servo 2

    def __init__(self, ip: str = DEFAULT_IP, port: int = COMMAND_PORT) -> None:
        self.ip = ip
        self.port = port
        self._sock: socket.socket | None = None
        self._lock = threading.Lock()
        self._reader: threading.Thread | None = None
        self._stopping = threading.Event()
        self._reply_waiter: tuple[threading.Event, list[str]] | None = None
        self._state = {"left": 0, "right": 0, "pan": 0, "tilt": 0, "last_cmd_ts": None}
        self._on_event = None  # optional callback(dict) for the dashboard

    def set_event_hook(self, hook) -> None:
        """Register a callback that receives transport-level events."""
        self._on_event = hook

    def _emit(self, kind: str, **fields) -> None:
        if self._on_event is None:
            return
        try:
            self._on_event({"src": "transport", "kind": kind, "ts": time.time(), **fields})
        except Exception:  # never let the hook break the transport
            log.exception("event hook raised")

    # ── connection ────────────────────────────────────────────────────────

    MIN_SEND_INTERVAL_S = 0.05  # 50 ms — hard cap of 20 sends/sec total

    def _connect(self) -> socket.socket:
        s = socket.create_connection((self.ip, self.port), timeout=SOCK_TIMEOUT)
        s.settimeout(0.25)  # short read timeout so the reader loop stays responsive
        # Disable Nagle's algorithm: our protocol is tiny request/reply packets,
        # and Nagle would buffer them up to ~40 ms waiting to coalesce — pure
        # added latency per command. TCP_NODELAY sends each immediately.
        try:
            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass
        # TCP keepalive so the ESP32 doesn't quietly drop an idle connection.
        # On Windows we also tune the keepalive interval via SIO_KEEPALIVE_VALS.
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        except OSError:
            pass
        try:  # Windows-specific keepalive tuning: on, 2s idle, 500ms probes
            s.ioctl(socket.SIO_KEEPALIVE_VALS, (1, 2000, 500))  # type: ignore[attr-defined]
        except (AttributeError, OSError):
            pass
        log.info("connected to %s:%d", self.ip, self.port)
        self._emit("connected")
        return s

    def _ensure(self) -> socket.socket:
        if self._sock is None:
            self._sock = self._connect()
            self._stopping.clear()
            self._reader = threading.Thread(
                target=self._reader_loop, name="conqueror-reader", daemon=True
            )
            self._reader.start()
        return self._sock

    def close(self) -> None:
        self._stopping.set()
        with self._lock:
            if self._sock is not None:
                try:
                    self._sock.close()
                except OSError:
                    pass
                self._sock = None
        if self._reader is not None and self._reader.is_alive():
            self._reader.join(timeout=1.0)
        self._reader = None

    # ── reader loop: drains heartbeats, delivers replies to waiters ───────

    def _reader_loop(self) -> None:
        """Drain `{...}` units off the socket. Echo `{Heartbeat}` immediately —
        the ESP32 firmware (CameraWebServer_AP.cpp lines 76-94) drops the
        connection after ~3-4 seconds without an echoed heartbeat. NOT echoing
        was the root cause of every WinError 10053 we've debugged.
        """
        buf = ""
        while not self._stopping.is_set():
            sock = self._sock
            if sock is None:
                return
            try:
                chunk = sock.recv(512)
            except socket.timeout:
                continue
            except OSError:
                return
            if not chunk:
                return
            buf += chunk.decode("ascii", errors="replace")
            # Replies are `{...}` units. Split them out.
            while "{" in buf and "}" in buf[buf.find("{"):]:
                start = buf.find("{")
                end = buf.find("}", start)
                if end == -1:
                    break
                msg = buf[start:end + 1]
                buf = buf[end + 1:]
                if msg == "{Heartbeat}":
                    try:
                        sock.sendall(b"{Heartbeat}")
                    except OSError:
                        return
                    self._emit("heartbeat_echo")
                    continue
                self._emit("reply", msg=msg)
                waiter = self._reply_waiter
                if waiter is not None:
                    waiter[1].append(msg)
                    waiter[0].set()

    # ── low-level send ────────────────────────────────────────────────────

    def _send(self, payload: dict, expect_reply: bool = True, reply_timeout_s: float = 1.5) -> str | None:
        """Send a JSON command. If expect_reply, block briefly for the next reply."""
        line = (json.dumps(payload, separators=(",", ":")) + "\n").encode("ascii")
        with self._lock:
            # Hard rate-limit: even though the follow loop coalesces, defend the
            # ESP32 from any other path bursting commands faster than ~20/sec.
            last_ts = self._state.get("last_cmd_ts")
            if last_ts is not None:
                elapsed = time.time() - last_ts
                if elapsed < self.MIN_SEND_INTERVAL_S:
                    time.sleep(self.MIN_SEND_INTERVAL_S - elapsed)
            for attempt in (1, 2):
                sock = self._ensure()
                evt: threading.Event | None = None
                box: list[str] | None = None
                if expect_reply:
                    evt = threading.Event()
                    box = []
                    self._reply_waiter = (evt, box)
                try:
                    sock.sendall(line)
                    self._state["last_cmd_ts"] = time.time()
                    self._emit("send", payload=payload)
                    if not expect_reply:
                        return None
                    if evt.wait(reply_timeout_s) and box:
                        return box[0]
                    return ""
                except (OSError, socket.timeout) as e:
                    log.warning("send failed (%s); reconnecting", e)
                    self._emit("send_failed", error=str(e))
                    self.close()
                    if attempt == 2:
                        raise
                finally:
                    self._reply_waiter = None
        return None

    # ── Transport protocol ────────────────────────────────────────────────

    def spin(self, cw: bool, speed_pct: int, duration_ms: int) -> None:
        """In-place rotation via the firmware's symmetric Left/Right primitive.

        The firmware drives BOTH treads at the same PWM in opposite directions
        (case Left/Right) — this method exposes a single speed and a direction,
        so there is no way to command one tread faster than the other. Speed is
        floored to SPIN_MIN_PCT so the spin can't collapse into a one-wheel
        pivot. Yaw is clockwise-positive, so cw=True → firmware Right (D1=2).
        Timed N:2, so the firmware auto-stops after duration_ms even if we die.
        """
        speed = max(SPIN_MIN_PCT, min(100, int(speed_pct)))
        d2 = int(speed * 2.55)
        duration_ms = max(0, min(20000, int(duration_ms)))
        self._send({"N": 2, "D1": 2 if cw else 1, "D2": d2, "T": duration_ms},
                   expect_reply=False)
        self._state.update(left=speed if cw else -speed,
                           right=-speed if cw else speed)

    def drive(self, left: int, right: int, duration_ms: int) -> None:
        """Differential-ish drive. Speeds in [-100, 100], duration in ms.

        Straight/back go through timed N:2 (firmware auto-stops). Opposite
        signs = an in-place spin, which routes through spin() so every spin in
        the codebase shares the one symmetric primitive. Asymmetric same-sign
        pairs fall back to N:4/N:3 with a software stop.
        """
        left = max(-100, min(100, int(left)))
        right = max(-100, min(100, int(right)))
        duration_ms = max(0, min(20000, int(duration_ms)))
        l_abs = int(abs(left) * 2.55)
        r_abs = int(abs(right) * 2.55)

        # Pure forward, equal speeds → timed N:2 forward.
        if left == right and left > 0:
            self._send({"N": 2, "D1": 3, "D2": l_abs, "T": duration_ms}, expect_reply=False)
            self._state.update(left=left, right=right)
            return
        # Pure backward, equal speeds → timed N:2 backward.
        if left == right and left < 0:
            self._send({"N": 2, "D1": 4, "D2": l_abs, "T": duration_ms}, expect_reply=False)
            self._state.update(left=left, right=right)
            return
        # Spin in place: opposite signs → the one symmetric spin primitive.
        if left > 0 > right:
            self.spin(True, max(abs(left), abs(right)), duration_ms)
            return
        if right > 0 > left:
            self.spin(False, max(abs(left), abs(right)), duration_ms)
            return
        # Asymmetric same-sign → untimed N:4 with software stop.
        if left >= 0 and right >= 0:
            self._send({"N": 4, "D1": l_abs, "D2": r_abs}, expect_reply=False)
        else:
            self._send({"N": 3, "D1": 4, "D2": max(l_abs, r_abs)}, expect_reply=False)
        self._state.update(left=left, right=right)
        if duration_ms > 0:
            time.sleep(duration_ms / 1000)
            self.stop()

    def stop(self) -> None:
        self._send({"N": 100}, expect_reply=False)
        self._state.update(left=0, right=0)

    def servo(self, pan_deg: int, tilt_deg: int) -> None:
        """Aim camera. Convenience that sets both axes."""
        self.servo_pan(pan_deg)
        self.servo_tilt(tilt_deg)

    def servo_pan(self, pan_deg: int) -> None:
        """Set pan only. pan_deg in [-90, 90] → absolute angle in [0, 180]."""
        pan = max(-90, min(90, int(pan_deg)))
        self._send({"N": 5, "D1": self.PAN_PORT, "D2": 90 + pan}, expect_reply=False)
        self._state["pan"] = pan

    def servo_tilt(self, tilt_deg: int) -> None:
        """Set tilt only. tilt_deg in [-45, 45] → absolute angle in [45, 135]."""
        tilt = max(-45, min(45, int(tilt_deg)))
        self._send({"N": 5, "D1": self.TILT_PORT, "D2": 90 + tilt}, expect_reply=False)
        self._state["tilt"] = tilt

    def buzz(self, freq: int = 1000, ms: int = 200) -> None:
        self._send({"N": 6, "D1": int(freq), "T": int(ms)}, expect_reply=False)

    def servo_slew(self, axis: int, direction: int, speed_dps: float = 80.0) -> None:
        """Firmware N:107 — continuous servo motion (held-button semantics).

        axis        1=pan, 2=tilt
        direction   0=stop, 1=positive, 2=negative
        speed_dps   degrees per second (firmware defaults to 80 if <1)
        """
        if axis not in (1, 2):
            raise ValueError(f"axis must be 1 (pan) or 2 (tilt), got {axis}")
        if direction not in (0, 1, 2):
            raise ValueError(f"direction must be 0/1/2, got {direction}")
        self._send(
            {"N": 107, "D1": int(axis), "D2": int(direction), "D3": float(speed_dps)},
            expect_reply=False,
        )

    def ultrasonic_cm(self) -> float | None:
        """Robot replies use the form `{_<value>}` rather than strict JSON."""
        reply = self._send({"N": 21, "D1": 2}) or ""
        inner = reply.strip().lstrip("{").rstrip("}").lstrip("_")
        try:
            return float(inner)
        except ValueError:
            return None

    def yaw_deg(self) -> float | None:
        """Firmware N:24 (custom) — gyro-integrated yaw in TRUE degrees.

        Unbounded accumulator (no ±180 wrap), clockwise-positive, so
        successive reads can be differenced directly. The raw firmware value
        is 4× inflated by its millis*4 dt bug; we apply YAW_SCALE so callers
        get real physical degrees. Returns None on stock firmware (no case 24
        → reply times out empty).
        """
        reply = self._send({"N": 24}) or ""
        inner = reply.strip().lstrip("{").rstrip("}").lstrip("_")
        try:
            return float(inner) * YAW_SCALE
        except ValueError:
            return None

    def read_telemetry(self) -> tuple[float | None, float | None]:
        """Combined distance + yaw in ONE round-trip (custom firmware N:25).

        Reply form `{_<cm>:<yaw>}`, e.g. `{_35:106.47}`. Halves the round-trips
        vs. calling ultrasonic_cm() + yaw_deg() separately. Returns
        (cm, yaw_deg) — cm is None when out of range / no echo (0), yaw is
        scaled to true degrees. On firmware without N:25 the reply is empty →
        (None, None), and callers fall back to the separate reads.
        """
        reply = self._send({"N": 25}) or ""
        inner = reply.strip().lstrip("{").rstrip("}").lstrip("_")
        if ":" not in inner:
            return None, None
        cm_s, yaw_s = inner.split(":", 1)
        try:
            cm = float(cm_s)
        except ValueError:
            cm = None
        if cm is not None and cm <= 0:   # 0 = no echo
            cm = None
        try:
            yaw = float(yaw_s) * YAW_SCALE
        except ValueError:
            yaw = None
        return cm, yaw

    @staticmethod
    def parse_bool_reply(reply: str | None) -> bool | None:
        """Parse `{_true}` / `{_false}` / `{true}` / `{false}` replies."""
        if not reply:
            return None
        inner = reply.strip().lstrip("{").rstrip("}").lstrip("_").lower()
        if inner in ("true", "1"):
            return True
        if inner in ("false", "0"):
            return False
        return None

    def is_off_ground(self) -> bool | None:
        return self.parse_bool_reply(self._send({"N": 23}))

    def obstacle_detected(self) -> bool | None:
        return self.parse_bool_reply(self._send({"N": 21, "D1": 1}))

    def status(self) -> dict:
        return dict(self._state)


@contextmanager
def connect(ip: str = DEFAULT_IP):
    t = ConquerorTransport(ip=ip)
    try:
        yield t
    finally:
        t.close()
