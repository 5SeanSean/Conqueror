"""USB link to the tank's own firmware (ConquerorCar_Driver), which takes small JSON commands.

Only commands that are safe to mix are used here:
  N:2   timed drive. The firmware stops by itself after T ms, so a crash here can't leave it driving.
  N:108 head pan and tilt. (N:5 is avoided: it cancels N:2's timer while the motors keep running.)
  N:21  distance.   N:26 battery volts (only our newer firmware answers).   N:100 stop."""
import contextlib, json, logging, re, threading, time
import serial
from serial.tools import list_ports

log = logging.getLogger("robot")
DIRS = {"left": 1, "right": 2, "forward": 3, "back": 4}
HOLD_MS = 350          # how long the firmware keeps going without hearing from us
GAP = 0.04             # the Uno's serial buffer is 64 bytes, so send one command at a time


class Drive:
    def __init__(self, port="auto", tilt=135):
        self.want, self.tilt, self.ser, self.status = port, tilt, None, "not connected"
        self.pan, self.body, self.set_at, self.alive = None, None, 0.0, True
        self.cm, self.cm_at, self.real_at = None, 0.0, -1e9
        self.volts = None
        self.timed = lambda name, ms: None             # told how long commands took to go out
        self.pressed = self.seen_at = None
        self.kick = threading.Event()
        threading.Thread(target=self._run, daemon=True).start()

    def set(self, pan, body):
        stopping = self.body and not body
        self.pan, self.body, self.set_at = pan, body, time.monotonic()
        if stopping:
            self.kick.set()

    def distance(self):
        """cm, or None when unknown. 0 from the sensor means no echo: clear, if it was working recently."""
        now = time.monotonic()
        if self.cm is None or now - self.cm_at > 0.6:
            return None
        if self.cm == 0:
            return 150 if now - self.real_at < 60 else None
        return self.cm

    def clear(self):
        """Nothing within the sensor's range, so distance() is only a stand-in."""
        return self.cm == 0 and self.distance() is not None

    def close(self):
        self.body, self.alive = None, False
        self.kick.set()
        time.sleep(0.15)

    def _send(self, **cmd):
        self.ser.write((json.dumps(cmd, separators=(",", ":")) + "\n").encode())

    def _read(self, buf):
        buf = (buf + self.ser.read(self.ser.in_waiting or 0))[-256:]
        for m in re.finditer(rb"\{j_(\d+)\}", buf):
            self.cm, self.cm_at = int(m[1]), time.monotonic()
            if self.cm:
                self.real_at = self.cm_at
        for m in re.finditer(rb"\{v_(\d+\.\d+)\}", buf):
            self.volts = float(m[1])
        return buf[buf.rfind(b"}") + 1:]

    def _connect(self):
        ports = [self.want] if self.want != "auto" else \
            [p.device for p in list_ports.comports() if "ttyACM" in p.device or "ttyUSB" in p.device]
        if not ports:
            self.status = "not connected"
        for dev in ports:
            try:
                self.ser = serial.Serial(dev, 115200, timeout=0.02, write_timeout=0.2)
                self.status, self.cm_at, buf, end = "starting", 0.0, b"", time.monotonic() + 9
                while time.monotonic() < end and self.alive:      # it restarts and calibrates its gyro first
                    self._send(H="j", N=21, D1=2)
                    time.sleep(0.3)
                    buf = self._read(buf)
                    if self.cm_at:
                        self.status = "ready"
                        return True
                self.status = f"{dev} isn't answering. Is the shield's switch on the upload side?"
                self.ser.close()
            except Exception as e:
                self.status = f"can't open {dev}: {e}"
            self.ser = None
        return False

    def _run(self):
        while self.alive:
            if not self._connect():
                time.sleep(2)
                continue
            sent_pan, moving, stops, drive_at, ask_at, volts_at, buf = None, None, 1, 0.0, 0.0, 0.0, b""
            try:
                while self.alive or moving:
                    now = time.monotonic()
                    body = self.body if self.alive and now - self.set_at < 0.25 else None
                    if moving and not body:
                        moving, stops = None, 2
                    if stops:
                        self._send(N=100)
                        stops -= 1
                    elif body and (body != moving or now - drive_at > 0.15):
                        self._send(N=2, D1=DIRS[body[0]], D2=int(body[1]), T=HOLD_MS)
                        moving, drive_at = body, now
                        if self.pressed:
                            self.timed("press", (time.monotonic() - self.pressed) * 1000)
                            self.pressed = None
                    elif self.pan is not None and (sent_pan is None or abs(self.pan - sent_pan) >= 0.5):
                        self._send(N=108, D1=round((90 + self.pan) * 10), D2=round(self.tilt * 10))
                        sent_pan = self.pan
                        if self.seen_at:
                            self.timed("head", (time.monotonic() - self.seen_at) * 1000)
                            self.seen_at = None
                    elif now - volts_at > 5:
                        self._send(H="v", N=26)
                        volts_at = now
                    elif now - ask_at > 0.12:
                        self._send(H="j", N=21, D1=2)
                        ask_at = now
                    self.kick.wait(GAP)
                    self.kick.clear()
                    buf = self._read(buf)
                self.ser.close()
            except Exception as e:                # whatever goes wrong, this thread has to survive and reconnect
                log.warning("tank link lost: %r", e)
                with contextlib.suppress(Exception):
                    self.ser.close()
            self.ser, self.cm, self.volts, self.status = None, None, None, "not connected"
