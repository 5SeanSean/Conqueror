"""Web server: the phone connects to /phone, the dashboard to /ui. Both need the token."""
import asyncio, base64, contextlib, hmac, json, logging, struct, time
from pathlib import Path
import aiohttp
from aiohttp import web, WSMsgType
import cv2
import numpy as np
from . import cable, config, trace
from .brain import Brain
from .drive import Drive
from .faces import Faces
from .memory import Memory
from .motion import Motion
from .track import Tracker, clean
from .vlm import VLM

log = logging.getLogger("robot")


class Robot:
    def __init__(self, cfg, drive=None):
        self.cfg, self.phone, self.uis, self.waiting, self.req = cfg, None, set(), {}, 0
        self.tracker, self.motion = Tracker(), Motion(cfg)
        self.drive = drive or Drive(cfg["serial_port"], cfg["tilt_deg"])
        self.mem, self.vlm = Memory(config.DATA / "memory.db"), VLM(cfg)
        self.brain = Brain(cfg, self.mem, Faces(), self.vlm, self.motion, self.get_frame, self.say, self.drive.distance, self.flip)
        self.body, self.tasks, self.fov, self.zoom = None, set(), 40.0, None
        self.down = None                              # which way is down in the picture, from the phone's tilt sensor
        self.sound = None                             # the phone's mic and voice switches, once it has told us
        self.warming = None
        self.says, self.timing = 0, {}                # replies sent, and the traces waiting for the phone to speak them
        self.moves, self.version, self.recent = trace.Moves(), trace.version(), [r for r in trace.load() if r["kind"] == "talk"][-8:]
        self.people_gap = None
        self.drive.timed = self.moves.add
        self.by_cable, self.cable_note = False, ""
        self.busy, self.latest, self.describing, self.scene = set(), None, False, ""

    def spawn(self, coro):
        t = asyncio.create_task(coro)
        self.tasks.add(t)
        def done(t):
            self.tasks.discard(t)
            if not t.cancelled() and t.exception():
                log.error("task failed", exc_info=t.exception())
        t.add_done_callback(done)
        return t

    async def send(self, ws, msg):
        with contextlib.suppress(ConnectionError, RuntimeError, asyncio.TimeoutError):
            await asyncio.wait_for(ws.send_json(msg), 2)

    async def say(self, text):
        log.info("robot: %s", text)
        self.says += 1
        t = trace.current.get()
        if t and t.say_at is None:                    # the first words of this answer
            t.said, t.say_at = text, time.monotonic()
            self.timing[self.says] = t
        for ws in ([self.phone] if self.phone else []) + list(self.uis):
            await self.send(ws, {"type": "say", "text": text, "id": self.says})

    async def get_frame(self, timeout=3):
        """Ask the phone for one picture. Returns (image, people in that picture) or None."""
        if not self.phone:
            return None
        self.req += 1
        rid, fut = self.req, asyncio.get_running_loop().create_future()
        self.waiting[rid] = fut
        try:
            await self.send(self.phone, {"type": "request_frame", "id": rid})
            with trace.step("photo"):
                return await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            return None
        finally:
            self.waiting.pop(rid, None)

    def hear(self, text, source="hub", ears=None):
        log.info("heard: %s", text)
        self.spawn(self.timed(trace.Trace(str(text), source, ears)))

    async def timed(self, t):
        trace.current.set(t)                          # only inside this task
        try:
            await self.brain.hear(t.text)
        finally:
            if t.say_at and self.phone and not t.done:
                await asyncio.sleep(4)                # the phone normally reports within this
            self.timing = {n: x for n, x in self.timing.items() if x is not t}
            self.keep(t)

    def keep(self, t, **k):
        row = t.finish(version=self.version, model=self.cfg["vlm_model"], link=("cable" if self.by_cable else "Wi-Fi") if self.phone else "none",
                       describing=self.describing, **k)
        if row:
            self.recent = (self.recent + [row])[-8:]
            name, s = trace.slowest(row)
            log.info("took %.1fs, mostly %s (%.1fs)", row["total"], trace.NAMES.get(name, name), s)
            trace.save(row)

    def on_phone(self, m):
        kind = m.get("type")
        if kind == "people":
            now = time.monotonic()
            if isinstance(m.get("age"), (int, float)) and 0 <= m["age"] < 5:
                self.moves.add("see", m["age"] * 1000)
            if self.people_gap and now - self.people_gap < 5:
                self.moves.add("gap", (now - self.people_gap) * 1000)
            self.people_gap = now
            people = [p for p in map(clean, (m.get("people") or [])[:40]) if p]
            if isinstance(m.get("fov"), (int, float)) and 5 < m["fov"] < 130:
                self.fov = float(m["fov"])
            d = m.get("down")
            d = [float(v) for v in d] if isinstance(d, list) and len(d) == 3 else None
            self.down = [round(v, 3) for v in d] if d and 0.5 < sum(v * v for v in d) < 2 else None
            z = m.get("zoom")                         # [now, widest, closest]; older phone apps don't send it
            self.zoom = [round(float(v), 2) for v in z] if isinstance(z, list) and len(z) == 3 else None
            self.sound = {"mic": m["mic"] is True, "muted": m.get("muted") is True} if "mic" in m else None
            self.motion.front_camera = m.get("front") is True
            self.brain.on_people(self.tracker.update(people, time.monotonic()))
        elif kind == "speech":
            self.hear(m.get("text", ""), "phone", m.get("ears") if isinstance(m.get("ears"), dict) else None)
        elif kind == "spoke":                         # the voice has just started
            t = self.timing.pop(m.get("id"), None)
            if t:
                self.keep(t, after=max(0.0, min(30.0, float(m["after"]))), arrived=time.monotonic())
        elif kind == "pong":
            self.moves.add("phone", (time.monotonic() - float(m["t"])) * 1000)
        elif kind == "stop":
            self.stop()
        elif kind == "shapes":                        # outlines for the hub to draw; nothing here depends on them
            w, h, data = int(m["w"]), int(m["h"]), str(m["map"])
            if 0 < w <= 200 and 0 < h <= 200 and len(data) == (w * h + 2) // 3 * 4:
                for ws in list(self.uis):
                    self.spawn(self.send(ws, {"type": "shapes", "w": w, "h": h, "map": data}))
        elif kind == "log":
            log.info("phone: %s", str(m.get("text", ""))[:200].replace("\n", " "))
        elif kind == "frame":
            fut = self.waiting.get(m.get("id"))
            if fut and not fut.done():
                img = cv2.imdecode(np.frombuffer(base64.b64decode(m.get("jpeg", "")), np.uint8), cv2.IMREAD_COLOR)
                people = [p for p in map(clean, (m.get("people") or [])[:40]) if p]
                fut.set_result((img, self.tracker.label(people)) if img is not None else None)

    def on_video(self, data):
        """Live picture: 4-byte length, JSON with that picture's boxes, then the JPEG. Passed on to dashboards."""
        n = struct.unpack(">I", data[:4])[0]
        meta = json.loads(data[4:4 + n])
        people = self.tracker.label([p for p in map(clean, (meta.get("people") or [])[:40]) if p])
        self.latest = data[4 + n:]
        head = json.dumps({"people": [{**p, "name": self.brain.name_of(p["id"])} for p in people],
                           "target": self.motion.target, "wall": self.wall()}).encode()
        out = struct.pack(">I", len(head)) + head + self.latest
        for ws in self.uis - self.busy:              # a slow viewer skips frames instead of falling behind
            self.busy.add(ws)
            self.spawn(self.pass_on(ws, out))

    async def pass_on(self, ws, data):
        try:
            await asyncio.wait_for(ws.send_bytes(data), 2)
        except (ConnectionError, RuntimeError, asyncio.TimeoutError):
            pass
        finally:
            self.busy.discard(ws)

    async def video_wanted(self):
        if self.phone:
            await self.send(self.phone, {"type": "video", "on": bool(self.uis)})

    async def flip(self):
        """Switch the phone to its other camera. Whatever was being tracked is out of view, so stop."""
        if not self.phone:
            return False
        self.stop()
        await self.send(self.phone, {"type": "flip"})
        return True

    def stop(self):
        self.brain.stop()
        self.drive.set(self.motion.pan, None)

    def on_ui(self, m):
        kind = m.get("type")
        if kind == "stop":
            self.stop()
        elif kind == "speech":
            self.hear(m.get("text", ""))
        elif kind == "hold":
            body, head = m.get("body"), m.get("head")
            if body in (None, "forward", "back", "left", "right") and head in (None, "left", "right", "center"):
                if self.motion.hold(str(m["press"]), body, head, time.monotonic(), float(m.get("speed", 1))):
                    self.brain.epoch += 1             # an answer still being worked out can't take over
                    if body:
                        self.drive.pressed = time.monotonic()
        elif kind == "ping":                          # the hub times its own connection
            if isinstance(m.get("was"), (int, float)) and 0 <= m["was"] < 10000:
                self.moves.add("hub", m["was"])
            for ws in list(self.uis):
                self.spawn(self.send(ws, {"type": "pong", "t": m.get("t")}))
        elif kind == "trace":
            text = trace.report(trace.load())
            for ws in list(self.uis):
                self.spawn(self.send(ws, {"type": "trace", "text": text}))
        elif kind == "driving":                       # until the robot restarts; config.json decides after that
            self.cfg["allow_driving"] = m.get("on") is True
            if not self.cfg["allow_driving"]:
                self.stop()
        elif kind in ("mic", "mute"):
            if self.phone:
                self.spawn(self.send(self.phone, {"type": kind, "on": m.get("on") is True}))
        elif kind == "zoom":
            x = float(m["x"])
            if self.phone and self.zoom and self.zoom[1] * 0.99 <= x <= self.zoom[2] * 1.01:
                self.spawn(self.send(self.phone, {"type": "zoom", "x": x}))
        elif kind == "flip":
            self.spawn(self.flip())
        elif kind in ("track", "follow"):
            self.brain.epoch += 1
            self.spawn(self.brain.move(kind, int(m["id"])))
        elif kind == "describe":
            self.describing, self.scene = bool(m.get("on")), ""
        elif kind == "forget_fact":
            self.mem.forget_fact(int(m["id"]))
        elif kind == "forget_person" and self.mem.person_by_id(int(m["id"])):
            pid = int(m["id"])
            self.mem.forget_person(pid)
            self.brain.names = {t: p for t, p in self.brain.names.items() if p != pid}

    async def socket(self, req):
        ws = web.WebSocketResponse(heartbeat=5, max_msg_size=6 * 1024 * 1024)
        await ws.prepare(req)
        is_phone = req.path == "/phone"
        try:
            hello = json.loads((await ws.receive(timeout=5)).data)
            ok = hmac.compare_digest(str(hello.get("token", "")).encode(), self.cfg["token"].encode())
        except (ValueError, TypeError, AttributeError, asyncio.TimeoutError):
            ok = False
        if not ok:
            await ws.close(code=4001, message=b"wrong token")
            return ws
        await self.talk(ws, is_phone)
        return ws

    async def cable_loop(self):
        """Whenever an iPhone with the app open is plugged in, use the cable. It takes over from Wi-Fi."""
        while True:
            try:
                async with cable.bridge() as port:
                    ws = await asyncio.wait_for(self.brain.http.ws_connect(
                        f"ws://127.0.0.1:{port}/", heartbeat=5, max_msg_size=6 * 1024 * 1024), 8)
                    self.cable_note = ""
                    log.info("phone connected by cable")
                    try:
                        await self.talk(ws, True, by_cable=True)
                    finally:
                        await ws.close()
            except cable.NoPhone as e:
                self.cable_note = str(e)
            except (aiohttp.ClientError, OSError, asyncio.TimeoutError, asyncio.IncompleteReadError, ValueError) as e:
                self.cable_note = f"cable problem: {type(e).__name__}"
            except Exception:
                log.exception("cable link failed")
            await asyncio.sleep(2)

    async def talk(self, ws, is_phone, by_cable=False):
        """Everything after connecting, the same for the dashboard, a phone on Wi-Fi and a phone on the cable."""
        await self.send(ws, {"type": "welcome", "name": self.cfg["name"], "pause": self.cfg["pause_s"]})
        if is_phone:
            self.by_cable = by_cable
            old, self.phone = self.phone, ws
            if old:
                self.spawn(old.close(code=4002, message=b"another phone connected"))
            log.info("phone connected")
        else:
            self.uis.add(ws)
        await self.video_wanted()
        try:
            async for msg in ws:
                try:
                    if msg.type == WSMsgType.BINARY and is_phone:
                        self.on_video(msg.data)
                    if msg.type != WSMsgType.TEXT:
                        continue
                    data = json.loads(msg.data)
                    if isinstance(data, dict):
                        (self.on_phone if is_phone else self.on_ui)(data)
                except (ValueError, TypeError, KeyError, struct.error, cv2.error) as e:
                    log.warning("bad message: %s", e)
        finally:
            if ws in self.uis:
                self.uis.discard(ws)
                await self.video_wanted()
            if is_phone and self.phone is ws:
                self.phone = self.latest = self.zoom = self.sound = self.down = None
                self.stop()
                log.info("phone disconnected, stopped")

    def wall(self):
        """What the hub needs to draw the distance reading into the picture. pan: which way the camera looks from
        straight ahead, right is positive. cm: 0 when nothing is in range, null when there's no reading."""
        pan = -self.motion.pan if self.cfg["invert_pan"] else self.motion.pan
        ahead = pan if self.motion.front_camera == (self.cfg["forward_camera"] == "front") else pan + 180
        return {"cm": 0 if self.drive.clear() else self.drive.distance(), "pan": round(ahead, 1), "fov": round(self.fov, 1),
                "down": self.down, "off": round(pan, 1) if self.cfg["sensor_on_head"] else 0,
                "height": self.cfg["camera_height_cm"], "near": self.cfg["min_clearance_cm"]}

    def state(self):
        b = self.brain
        return {"type": "state", "phone": bool(self.phone), "cable": self.by_cable, "front": self.motion.front_camera, "zoom": self.zoom, "sound": self.sound, "cable_note": self.cable_note, "arduino": self.drive.status, "vlm": self.vlm.status,
                "faces": b.faces.ok, "mode": self.motion.mode, "target": self.motion.target,
                "reason": self.motion.reason, "pan": round(-self.motion.pan if self.cfg["invert_pan"] else self.motion.pan), "body": self.body[0] if self.body else None,
                "volts": self.drive.volts, "distance": self.drive.distance(), "wall": self.wall(), "driving_on": self.cfg["allow_driving"],
                "timing": self.recent, "moves": self.moves.now(), "describing": self.describing, "scene": self.scene,
                "thinking": b.thinking, "people": [{**p, "name": b.name_of(p["id"])} for p in b.visible()],
                "log": b.log, "known": [{"id": p["id"], "name": p["name"], "samples": p["samples"]} for p in self.mem.people()],
                "facts": [{"id": f["id"], "text": f["text"]} for f in self.mem.facts()[:50]]}

    async def motor_loop(self):
        while True:
            b = self.brain
            try:
                pan, self.body = self.motion.step(time.monotonic(), b.people, b.people_at, self.fov, self.drive.distance())
            except Exception:
                log.exception("motion error, stopping")
                self.motion.stop()
                pan, self.body = self.motion.pan, None
            if self.motion.mode in (self.motion.LOOK, self.motion.FOLLOW):
                self.drive.seen_at = b.people_at
                if self.motion.off is not None:
                    self.moves.add("off", abs(self.motion.off))
                    self.motion.off = None
            self.drive.set(pan, self.body)
            await asyncio.sleep(0.05)

    async def slow_loop(self):
        next_vlm = next_scene = next_ping = next_moves = 0
        while True:
            try:
                await self.brain.auto_recognize()
                if self.uis:
                    s = self.state()
                    for ws in list(self.uis):
                        await self.send(ws, s)
                if self.vlm.status != "ready" and not self.brain.thinking and time.monotonic() > next_vlm:
                    if not self.warming or self.warming.done():       # a download outlasts the 30 s retry
                        self.warming = self.spawn(self.vlm.warm_up(self.brain.http))
                    next_vlm = time.monotonic() + 30
                now = time.monotonic()
                if self.phone and now > next_ping:
                    next_ping = now + 5
                    await self.send(self.phone, {"type": "ping", "t": now})
                if now > next_moves:
                    if next_moves and (ms := self.moves.take()):
                        trace.save({"kind": "moves", "at": round(time.time()), "version": self.version, "ms": ms})
                    next_moves = now + 60
                if self.describing and self.uis and self.latest and self.phone and now > next_scene \
                        and self.vlm.status == "ready" and not self.brain.thinking:
                    next_scene = now + self.cfg["describe_every_s"]
                    self.spawn(self.describe())
            except Exception:
                log.exception("background error")
            await asyncio.sleep(0.25)

    async def describe(self):
        img = cv2.imdecode(np.frombuffer(self.latest, np.uint8), cv2.IMREAD_COLOR)
        if img is not None:
            self.scene = await self.vlm.describe(self.brain.http, img) or self.scene


def make_app(robot):
    app = web.Application()
    page = Path(__file__).with_name("dashboard.html")

    async def hub(req):               # always check for a newer page, or updates stay hidden behind the browser's copy
        return web.FileResponse(page, headers={"Cache-Control": "no-cache"})
    app.router.add_get("/", hub)
    app.router.add_get("/phone", robot.socket)
    app.router.add_get("/ui", robot.socket)

    async def life(app):
        async with aiohttp.ClientSession() as http:
            robot.brain.http = http
            loops = [asyncio.create_task(robot.motor_loop()), asyncio.create_task(robot.slow_loop()), asyncio.create_task(robot.cable_loop())]
            yield
            for t in loops + list(robot.tasks):
                t.cancel()
            await asyncio.gather(*loops, return_exceptions=True)
            robot.stop()
            robot.drive.close()
    app.cleanup_ctx.append(life)
    return app


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)
    t = time.monotonic()
    cfg = config.load()
    robot = Robot(cfg)
    log.info("%s is up in %.1fs on port %s. Knows %d people and %d facts.", cfg["name"], time.monotonic() - t,
             cfg["port"], len(robot.mem.people()), len(robot.mem.facts()))
    web.run_app(make_app(robot), port=cfg["port"], print=None, shutdown_timeout=2)
