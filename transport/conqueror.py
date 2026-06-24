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
    100 clear all modes (used as stop)
    106 camera rotation direction     D1=1..4 (up/down/left/right)
"""
from __future__ import annotations

import json
import logging
import socket
import threading
import time
from contextlib import contextmanager

log = logging.getLogger("transport.conqueror")

DEFAULT_IP = "192.168.4.1"
COMMAND_PORT = 100
SOCK_TIMEOUT = 3.0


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

    def drive(self, left: int, right: int, duration_ms: int) -> None:
        """Differential-ish drive. Speeds in [-100, 100], duration in ms.

        Strategy: pick a direction (forward/back/left/right) from the sign
        pattern and send N:2 (timed drive) — the firmware auto-stops after
        `duration_ms`, so even if this process dies the robot halts.

        For asymmetric forward speeds we fall back to N:4 (untimed differential)
        and stop manually; the firmware has no timed differential primitive.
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
        # Spin in place: signs opposite → timed N:2 turn.
        if left > 0 > right:
            self._send({"N": 2, "D1": 2, "D2": max(l_abs, r_abs), "T": duration_ms}, expect_reply=False)
            self._state.update(left=left, right=right)
            return
        if right > 0 > left:
            self._send({"N": 2, "D1": 1, "D2": max(l_abs, r_abs), "T": duration_ms}, expect_reply=False)
            self._state.update(left=left, right=right)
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

    def ultrasonic_cm(self) -> float | None:
        """Robot replies use the form `{_<value>}` rather than strict JSON."""
        reply = self._send({"N": 21, "D1": 2}) or ""
        inner = reply.strip().lstrip("{").rstrip("}").lstrip("_")
        try:
            return float(inner)
        except ValueError:
            return None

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
