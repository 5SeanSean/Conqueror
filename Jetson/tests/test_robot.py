"""End-to-end checks: fake phone + fake Arduino + stand-in vision model. Run: .venv/bin/python -m pytest -q tests"""
import asyncio, base64, json, os, pty, struct, sys, threading, time, tty
from pathlib import Path
import aiohttp, cv2, numpy as np, pytest
from aiohttp import web
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import config
from app.brain import clean_name
from app.memory import Memory
from app.motion import Motion
from app.track import Tracker
from app.vlm import check


def cfg(**k):
    return {**config.DEFAULTS, "token": "t", "invert_pan": False, **k}


def P(id, cx, h=0.5):
    return {"id": id, "cx": cx, "cy": 0.5, "w": 0.2, "h": h}


# ---- motion
def run(m, people, n=30, fov=40, cm=200, t0=100.0, live=True):
    out = []
    for i in range(n):
        t = t0 + i * 0.1
        ps = people(m) if callable(people) else people
        out.append(m.step(t, ps, t if live else 0, fov, cm))
    return out

def test_head_centres_on_target_and_settles():
    m = Motion(cfg()); m.set("track", 1); world = 25                      # target 25 degrees to the right
    out = run(m, lambda m: [P(1, 0.5 + (world - m.pan) / 40)])
    assert abs(m.pan - world) < 3 and all(b is None for _, b in out)
    assert max(abs(y[0] - x[0]) for x, y in zip(out, out[1:])) <= 6.1       # never faster than 60 deg/s
    m = Motion(cfg(invert_pan=True)); m.set("track", 1); run(m, [P(1, 0.9)], 5); assert m.pan < 0

def test_holds_still_on_stale_or_lost():
    m = Motion(cfg(allow_driving=True)); m.set("follow", 1)
    assert run(m, [P(1, 0.9)], 5, live=False)[-1] == (0, None)
    assert run(m, [P(2, 0.9)], 5)[-1] == (0, None)

def test_driving_needs_permission_distance_and_a_live_target():
    far = [P(1, 0.5, 0.2)]
    for c, cm, held, want in ((False, 200, False, None), (True, None, False, None), (True, 20, False, None),
                              (True, 200, True, None), (True, 200, False, ("forward", 100))):
        m = Motion(cfg(allow_driving=c)); m.set("follow", 1)
        assert run(m, [{**far[0], "held": held}], 3, cm=cm)[-1][1] == want
    m = Motion(cfg(allow_driving=True)); m.set("track", 1); assert run(m, far, 3)[-1][1] is None

def test_forward_with_the_head_turned_depends_on_where_the_sensor_is():
    m = Motion(cfg(allow_driving=True)); m.pan = 60; assert m.blocked(100) == "" and "in the way" in m.blocked(20)
    m = Motion(cfg(allow_driving=True, sensor_on_head=True)); m.pan = 60; assert "head" in m.blocked(100)
    m = Motion(cfg(allow_driving=True)); m.set("follow", 1); m.pan = 20                 # drives while looking a little aside
    assert run(m, [P(1, 0.5, 0.3)], 3)[-1][1][0] == "forward"
    m.pan = 30; assert run(m, [P(1, 0.5, 0.3)], 3, t0=200.0)[-1][1][0] == "right"                  # further round, turns first

def test_follow_stops_at_the_same_distance_at_any_zoom():
    for fov, h, goes in ((40, 0.4, True), (40, 0.6, False), (72, 0.2, True), (72, 0.3, False)):      # 72 is about 0.5x
        m = Motion(cfg(allow_driving=True)); m.set("follow", 1)
        assert (run(m, [P(1, 0.5, h)], 3, fov=fov)[-1][1] is not None) == goes

def test_body_turns_in_pulses_when_head_is_far_round():
    m = Motion(cfg(allow_driving=True)); m.set("track", 1); m.pan = 60
    out = [b for _, b in run(m, [P(1, 0.5)], 24)]
    assert out.count(("right", 150)) in range(4, 8) and None in out

def test_manual_drive_is_capped():
    m = Motion(cfg(allow_driving=True)); m.drive("forward", 60, 100.0)
    out = [b for _, b in run(m, [], 40)]
    assert out[0] == ("forward", 100) and out[21] is None and m.mode == "idle"
    m.drive("forward", 1, 200.0); assert run(m, [], 2, cm=10, t0=200)[0][1] is None and "in the way" in m.reason

def test_hub_controls_stop_when_let_go():
    m = Motion(cfg(allow_driving=True)); m.hold("a", "forward", "right", 100.0)
    out = run(m, [], 8, cm=None); assert out[1][1] == ("forward", 255) and out[1][0] > 0      # moves and pans together
    assert out[5][1] is None and m.mode == "idle"                                             # nothing heard for 0.4 s
    m.hold("a", "left", None, 101.0); assert m.step(101.0, [], 0, 40, None)[1] == ("left", 255)
    m.stop(); m.hold("a", "left", None, 101.1); assert m.step(101.1, [], 0, 40, None)[1] is None    # same press after STOP
    m.hold("b", "left", None, 101.2); assert m.step(101.2, [], 0, 40, None)[1] == ("left", 255)
    m.hold("b", "back", None, 101.25, 0.5); assert m.step(101.25, [], 0, 40, None)[1] == ("back", 158)
    m.hold("b", None, None, 101.3); assert m.step(101.3, [], 0, 40, None)[1] is None and m.mode == "idle"
    m.pan = 0; m.hold("c", "forward", None, 102.0); assert m.step(102.0, [], 0, 40, 10)[1] is None and "in the way" in m.reason
    m.pan = 30; m.hold("d", None, "center", 103.0); run(m, [], 20, t0=103.0); assert m.pan == 0
    m = Motion(cfg(invert_pan=True)); m.hold("e", "forward", "right", 100.0); out = run(m, [], 3)
    assert out[2][0] < 0 and out[2][1] is None                                                # driving off: head only

# ---- tracking, names, model output
def test_ids_survive_movement():
    t = Tracker(); mk = lambda *x: [{k: v for k, v in P(0, c).items() if k != "id"} for c in x]
    a = t.update(mk(0.2, 0.8), 0); ids = [p["id"] for p in a]
    b = t.update(mk(0.76, 0.25), 0.1); assert [p["id"] for p in b] == ids[::-1]
    assert t.update(mk(0.5), 5)[0]["id"] not in ids

def test_names():
    assert clean_name("sam") == "Sam"
    assert clean_name("my mug") is None and clean_name("tired") is None

def test_model_output_is_checked():
    assert check('{"action":"look_at","target":9,"say":"x"}', [1])["action"] == "ask"
    assert check('{"action":"look_at","target":true,"say":"x"}', [1])["action"] == "ask"
    assert check("garbage", [1])["action"] == "ask"
    assert check('{"action":"drive_fast","target":1,"say":"hi"}', [1])["action"] == "answer"
    assert check('{"action":"look_at","target":1,"say":""}', [1])["target"] == 1

# ---- memory
def test_memory_survives_restart_and_forgets(tmp_path):
    db = tmp_path / "m.db"; m = Memory(db); rng = np.random.default_rng(0)
    a, b = rng.normal(size=(2, 128)); sam, alex = m.add_person("Sam"), m.add_person("Alex")
    for _ in range(25): m.add_face(sam, a + rng.normal(size=128) * 0.2)
    m.add_face(alex, b); m.add_fact("Sam likes tea", sam); m.add_fact("the fridge is in the kitchen")
    m.event("note", "Alex met Sam", alex)
    m = Memory(db)
    assert m.match(a)[0] == sam and m.match(b)[0] == alex
    assert {p["name"]: p["samples"] for p in m.people()} == {"Sam": 20, "Alex": 1}
    assert m.search("where is the fridge")[0]["text"] == "the fridge is in the kitchen"
    m.forget_person(sam)
    assert m.match(a)[1] < 0.5 and [f["text"] for f in m.facts()] == ["the fridge is in the kitchen"]
    assert m.db.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0


# ---- the whole thing
class Tank:
    """Speaks like ConquerorCar_Driver, including the N:2 timer."""
    def __init__(self):
        self.fd, slave = pty.openpty(); tty.setraw(self.fd); tty.setraw(slave)
        self.port, self.cmds, self.cm, self.body, self.until, self.pan = os.ttyname(slave), [], 120, None, 0, 90
        threading.Thread(target=self.run, daemon=True).start()
    def run(self):
        buf = b""
        while True:
            buf += os.read(self.fd, 256); assert len(buf) <= 64, "would overflow the Uno's serial buffer"
            while b"}" in buf:
                raw, buf = buf.split(b"}", 1); c = json.loads(raw + b"}"); self.cmds.append(c); n = c["N"]
                assert n in (2, 21, 26, 100, 108)
                if n == 26: os.write(self.fd, b"{v_7.62}")
                if n == 21: os.write(self.fd, b"{%s_%d}" % (c["H"].encode(), self.cm))
                if n == 2: self.body, self.until = c["D1"], time.monotonic() + c["T"] / 1000
                if n == 100: self.body = None
                if n == 108: self.pan = c["D1"] / 10; assert c["D2"] == 1350
                buf = buf.lstrip(b"\n")
    def moving(self): return self.body if time.monotonic() < self.until else None


class Phone:
    def __init__(self, img): self.img, self.people, self.said, self.live, self.video, self.front, self.zoom = img, [], [], True, False, False, 0.5; self.mic, self.muted, self.talks = True, False, False
    async def run(self, http, port):
        self.ws = await http.ws_connect(f"http://127.0.0.1:{port}/phone")
        await self.ws.send_json({"token": "t"})
        await asyncio.gather(self.push(), self.read())
    async def push(self):
        while not self.ws.closed:
            if self.live: await self.ws.send_json({"type": "people", "people": self.people, "fov": 40, "age": 0.06, "down": [0, 0.98, -0.17], "front": self.front, "mic": self.mic, "muted": self.muted, "zoom": [self.zoom, 0.5, 4.0]})
            if self.video:
                h = json.dumps({"people": self.people}).encode()
                await self.ws.send_bytes(struct.pack(">I", len(h)) + h + cv2.imencode(".jpg", self.img)[1].tobytes())
            await asyncio.sleep(0.05)
    async def read(self):
        async for m in self.ws:
            d = json.loads(m.data)
            if d["type"] == "say":
                self.said.append(d["text"])
                if self.talks: await asyncio.sleep(0.1); await self.ws.send_json({"type": "spoke", "id": d["id"], "after": 0.1})
            if d["type"] == "ping": await self.ws.send_json({"type": "pong", "t": d["t"]})
            if d["type"] == "video": self.video = d["on"]
            if d["type"] == "mic": self.mic = d["on"]
            if d["type"] == "mute": self.muted = d["on"]
            if d["type"] == "zoom": self.zoom = d["x"]
            if d["type"] == "flip": self.front = not self.front
            if d["type"] == "request_frame":
                j = cv2.imencode(".jpg", self.img)[1]
                await self.ws.send_json({"type": "frame", "id": d["id"], "people": self.people, "jpeg": base64.b64encode(j).decode()})
    async def renumber(self):
        base, n = dict(self.people[0]), 500
        while True:
            n += 1; self.people = [{**base, "id": n}] if n % 3 else []; await asyncio.sleep(0.15)
    async def ask(self, text, want, timeout=8):
        n = len(self.said); await self.ws.send_json({"type": "speech", "text": text})
        return await self.wait(want, n, timeout)
    async def wait(self, want, n=0, timeout=8):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            hit = next((s for s in self.said[n:] if want.lower() in s.lower()), None)
            if hit: return hit
            await asyncio.sleep(0.02)
        raise AssertionError(f"wanted {want!r}, got {self.said[n:]}")


async def until(f, t=3):
    end = time.monotonic() + t
    while time.monotonic() < end:
        if f(): return True
        await asyncio.sleep(0.01)
    return False


def test_end_to_end(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA", tmp_path)
    from skimage import data
    from app.server import Robot, make_app
    face = cv2.cvtColor(data.astronaut(), cv2.COLOR_RGB2BGR)
    here = {"cx": 0.43, "cy": 0.4, "w": 0.6, "h": 0.8}
    reqs, slow = [], [0]

    async def serve(app, port=0):
        r = web.AppRunner(app); await r.setup(); s = web.TCPSite(r, "127.0.0.1", port); await s.start()
        return r, s._server.sockets[0].getsockname()[1]

    async def go():
        ard = Tank()
        async def chat(req):
            b = await req.json(); reqs.append(b); await asyncio.sleep(slow[0])
            text = b["messages"][1]["content"]
            if "format" not in b: return web.json_response({"message": {"content": "An astronaut."}})
            if "tool" in b["format"]["properties"]:
                pick = next((v for k, v in {"wearing blue": ("track", "the person wearing blue"), "eyes off": ("track", "me"), "know my face": ("remember_person", ""),
                                            "tuesday": ("remember_fact", "trash day is tuesday"), "met before": ("who_is_this", ""),
                                            "that's enough": ("stop", "")}.items() if k in text), ("chat", ""))
                return web.json_response({"message": {"content": json.dumps(dict(zip(("tool", "value"), pick)))}})
            ids = b["format"]["properties"]["target"]["enum"][:-1]
            d = {"action": "look_at", "target": ids[-1], "say": ""} if "wearing blue" in text else {"action": "answer", "target": None, "say": "An astronaut."}
            return web.json_response({"message": {"content": json.dumps(d)}})
        fake = web.Application(); fake.router.add_post("/api/chat", chat)
        fake.router.add_post("/api/generate", lambda r: web.json_response({}))
        fr, fp = await serve(fake)
        c = cfg(serial_port=ard.port, vlm_url=f"http://127.0.0.1:{fp}")
        async with aiohttp.ClientSession() as http:
            bot = Robot(c); run, port = await serve(make_app(bot))
            ws = await http.ws_connect(f"http://127.0.0.1:{port}/phone"); await ws.send_json({"token": "bad"})
            await ws.receive(); assert ws.close_code == 4001 and bot.phone is None
            ph = Phone(face); task = asyncio.create_task(ph.run(http, port))
            assert await until(lambda: bot.drive.status == "ready", 6), bot.drive.status
            assert await until(lambda: bot.phone)

            await ph.ask("look at me", "can't see anyone")
            ph.people = [here]; assert await until(lambda: bot.brain.visible())
            await ph.ask("I want you to know my face", "your name"); await ph.ask("eileen", "okay if I save")
            await ph.ask("this is me, Eileen", "okay if I save")
            churn = asyncio.create_task(ph.renumber())                 # the phone keeps losing her and renumbering
            await ph.ask("yes", "remember you, Eileen"); churn.cancel(); ph.people = [here]
            await ph.ask("who is this?", "Eileen")
            await ph.ask("remember that Eileen likes rockets", "I'll remember: Eileen likes rockets")
            # loosely worded: the model picks the tool
            await ph.ask("trash day is tuesday, don't let me down", "I'll remember: trash day is tuesday")
            await ph.ask("have we met before?", "Eileen"); await ph.ask("don't take your eyes off me", "Tracking")
            assert bot.motion.mode == "track"; await ph.ask("okay that's enough", "stopping"); assert bot.motion.mode == "idle"
            await ph.ask("what do you see", "astronaut")
            assert "Eileen likes rockets" in reqs[-1]["messages"][1]["content"] and reqs[-1]["messages"][1]["images"]

            # person on the right -> head pans right; the tracks stay off until driving is allowed
            ph.people = [{**here, "cx": 0.15, "w": 0.2}, {**here, "cx": 0.9, "w": 0.2}]
            assert await until(lambda: len(bot.brain.visible()) == 2)
            await ph.ask("go forward", "switched off")
            await ph.ask("track the person wearing blue", "Tracking")
            assert await until(lambda: ard.pan > 100) and ard.moving() is None
            await ph.ask("track that guy", "left or the right"); await ph.ask("left", "Tracking")
            assert await until(lambda: ard.pan < 80)
            await ph.ask("stop", "Stopped"); bot.motion.pan = 0

            # objects from the phone: tracked by name, never mixed up with people
            ph.people = [{**here, "id": 80}, {"id": 90, "cx": 0.9, "cy": 0.6, "w": 0.1, "h": 0.2, "label": "chair"}]
            assert await until(lambda: [p["label"] for p in bot.brain.visible()] == ["person", "chair"])
            await ph.ask("track me", "Tracking"); assert bot.motion.target != 90
            await ph.ask("find the fridge", "don't see a refrigerator"); await ph.ask("track the chair", "Tracking the chair")
            assert bot.motion.target == 90 and await until(lambda: ard.pan > 100)
            await ph.ask("stop", "Stopped"); bot.motion.pan = 0; ph.people = [here]

            # driving: capped, distance checked, STOP is instant
            c["allow_driving"] = True
            await ph.ask("go forward for 9 seconds", "Going forward")
            assert await until(lambda: ard.moving() == 3)
            t = time.monotonic(); await ph.ws.send_json({"type": "stop"})
            assert await until(lambda: ard.moving() is None); stop_ms = (time.monotonic() - t) * 1000
            ard.cm = 15; await asyncio.sleep(0.3); await ph.ask("go forward", "in the way")
            ard.cm = 120; await asyncio.sleep(0.3); ph.people = [{**here, "cx": 0.5, "w": 0.2, "h": 0.2}]

            # dashboard: live video only while someone watches, follow button works
            assert ph.video is False
            async with http.get(f"http://127.0.0.1:{port}/") as r:
                assert r.headers["Cache-Control"] == "no-cache" and "Flip camera" in await r.text()
            ui = await http.ws_connect(f"http://127.0.0.1:{port}/ui"); await ui.send_json({"token": "t"}); vid = None
            async for m in ui:
                if m.type == aiohttp.WSMsgType.BINARY:
                    n = struct.unpack(">I", m.data[:4])[0]; vid = json.loads(m.data[4:4 + n])
                    if vid["people"]: break
            assert cv2.imdecode(np.frombuffer(m.data[4 + n:], np.uint8), 1).shape == face.shape
            await ui.send_json({"type": "follow", "id": vid["people"][0]["id"]})
            assert await until(lambda: ard.moving() == 3)
            assert await until(lambda: bot.drive.volts == 7.62, 8)
            # held buttons: move while held, stop on release, and STOP wins over a button still held
            await ui.send_json({"type": "stop"}); assert await until(lambda: ard.moving() is None)
            async def hold(press, body, n=6):
                for _ in range(n): await ui.send_json({"type": "hold", "press": press, "body": body, "head": None}); await asyncio.sleep(0.1)
            await hold("x", "back"); assert ard.moving() == 4
            await hold("x", None, 1); assert await until(lambda: ard.moving() is None, 0.3)
            await hold("y", "left"); assert ard.moving() == 1
            await ph.ws.send_json({"type": "stop"}); await asyncio.sleep(0.15); await hold("y", "left"); assert ard.moving() is None
            await hold("z", "left"); assert ard.moving() == 1; assert await until(lambda: ard.moving() is None, 0.9)
            await ui.send_json({"type": "driving", "on": False}); await hold("w", "left"); assert ard.moving() is None
            await ui.send_json({"type": "driving", "on": True}); await ui.send_json({"type": "follow", "id": bot.brain.visible()[0]["id"]})
            assert await until(lambda: ard.moving() == 3)
            # every answer is timed from the last word to the first sound of its voice
            from app import trace
            await ui.send_json({"type": "stop"}); ph.talks, slow[0] = True, 0.3; n = len(trace.load())
            await ph.ws.send_json({"type": "speech", "text": "what is out there", "ears": {"hear": 0.2, "finish": 1.1}})
            assert await until(lambda: any(r["kind"] == "talk" and "out there" in r["text"] for r in trace.load()[n:]), 6)
            row = [r for r in trace.load() if r["kind"] == "talk"][-1]; took = dict(map(tuple, row["steps"]))
            assert row["heard"] and row["said"] == "An astronaut." and took["hear"] == 0.2 and took["finish"] == 1.1 and took["voice"] == 0.1
            assert 0.3 <= took["pick"] < 0.5 and 0.3 <= took["answer"] < 0.5 and {"photo", "prepare", "send"} <= set(took), took
            assert abs(row["total"] - sum(s for _, s in row["steps"])) < 0.05 and [a["for"] for a in row["ai"]] == ["pick", "answer"]
            text = trace.report(trace.load()); assert "out there" in text and "choosing what to do" in text
            assert bot.moves.now()["see"][0] == 60 and bot.moves.now()["head"][0] < 250 and bot.moves.now()["press"][0] < 150, bot.moves.now()
            assert oct((config.DATA / "trace.jsonl").stat().st_mode)[-3:] == "600"
            ph.talks, slow[0] = False, 0
            await ui.send_json({"type": "mic", "on": False}); await ui.send_json({"type": "mute", "on": True})
            assert await until(lambda: bot.sound == {"mic": False, "muted": True})
            # outlines and tilt from the phone reach the hub; a wrong-sized outline doesn't
            await ph.ws.send_json({"type": "shapes", "w": 9, "h": 16, "map": "AAAA"})
            await ph.ws.send_json({"type": "shapes", "w": 9, "h": 16, "map": base64.b64encode(bytes(144)).decode()})
            got = []
            async def look():
                async for msg in ui:
                    if msg.type == aiohttp.WSMsgType.TEXT:
                        d = json.loads(msg.data)
                        if d["type"] == "shapes": got.append(len(d["map"]))
                        if d["type"] == "state" and got: return d
            st = await asyncio.wait_for(look(), 4); assert got == [192] and st["wall"]["down"] == [0, 0.98, -0.17]
            await ui.send_json({"type": "zoom", "x": 2}); assert await until(lambda: ph.zoom == 2 and bot.zoom == [2, 0.5, 4.0])
            await ui.send_json({"type": "zoom", "x": 50}); await asyncio.sleep(0.2); assert ph.zoom == 2
            # flip from the hub: stops, switches, and won't drive "towards" someone behind it
            await ui.send_json({"type": "flip"})
            assert await until(lambda: ph.front and bot.motion.front_camera and ard.moving() is None) and bot.motion.mode == "idle"
            await ui.send_json({"type": "follow", "id": bot.brain.visible()[0]["id"]})
            assert await until(lambda: "backwards" in bot.motion.reason) and ard.moving() is None
            await ph.ask("flip the camera", "Switching"); assert await until(lambda: not bot.motion.front_camera)
            await ui.send_json({"type": "follow", "id": bot.brain.visible()[0]["id"]}); assert await until(lambda: ard.moving() == 3)
            # phone goes quiet -> stops
            ph.live = False; t = time.monotonic()
            assert await until(lambda: ard.moving() is None); stale_ms = (time.monotonic() - t) * 1000
            ph.live = True; await ph.ask("stop", "Stopped")
            await ui.close(); assert await until(lambda: ph.video is False)
            # robot app dies mid-drive -> the firmware's own timer stops it
            bot.motion.drive("back", 2, time.monotonic()); assert await until(lambda: ard.moving() == 4)
            bot.drive.ser.close(); assert await until(lambda: ard.moving() is None, 0.8)
            n = len(ard.cmds)
            assert await until(lambda: bot.drive.status == "ready" and len(ard.cmds) > n + 5, 6); bot.stop()

            # stop while the model is still thinking: its late answer must not move anything
            ph.people = [{**here, "cx": 0.15, "w": 0.2}, {**here, "cx": 0.9, "w": 0.2}]; await asyncio.sleep(0.3)
            slow[0] = 0.8; await ph.ws.send_json({"type": "speech", "text": "track the person wearing blue"}); await asyncio.sleep(0.2)
            await ph.ask("stop", "Stopped"); await asyncio.sleep(1.2); slow[0] = 0
            assert bot.motion.mode == "idle"
            await ph.ws.close(); await asyncio.wait([task], timeout=2); await run.cleanup()

            # restart: memory is still there, and it recognizes her by itself
            ard2 = Tank(); c["serial_port"] = ard2.port; t = time.monotonic()
            bot = Robot(c); boot = time.monotonic() - t; bot.mem.db.execute("UPDATE people SET last_greeted=0"); bot.mem.db.commit()
            run, port = await serve(make_app(bot))
            ph = Phone(np.clip(cv2.convertScaleAbs(face, alpha=0.8, beta=15), 0, 255)); ph.people = [here]
            task = asyncio.create_task(ph.run(http, port)); await ph.wait("Hey Eileen")
            await ph.ask("forget me", "Delete Eileen"); await ph.ask("yes", "Done")
            assert not bot.mem.people() and [f["text"] for f in bot.mem.facts()] == ["trash day is tuesday"]
            await fr.cleanup(); await ph.ask("tell me a joke", "simple commands")
            await ph.ws.close(); await asyncio.wait([task], timeout=2); await run.cleanup()
            print(f"\nstop {stop_ms:.0f} ms, phone silence {stale_ms:.0f} ms, startup {boot:.2f} s")
    asyncio.run(go())
