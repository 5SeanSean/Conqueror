"""Decides what to do. Simple commands are handled here instantly; the rest goes to the vision model."""
import asyncio, re, time
from .labels import label_in
from .motion import Motion
from . import tools

STOP_RE = re.compile(r"\b(stop|halt|freeze|whoa|don'?t move|stay there)\b", re.I)
YES_RE = re.compile(r"^(yes|yeah|yep|yup|sure|ok|okay|correct|do it|please do|that'?s right)\b", re.I)
NO_RE = re.compile(r"^(no|nope|nah|don'?t|cancel|never ?mind)\b", re.I)
NOT_NAMES = set("me him her them it the a an my your his this that person people someone somebody man woman guy girl boy "
                "wearing in on with who what where not just here there going so very really at to for left right one and "
                "how why when blue red green black white okay ok fine good great tired hungry back home ready done "
                "sorry sure happy sad cold hot".split())


def clean_name(s):
    parts = re.sub(r"[^\w' -]", "", s).strip().split()
    if not 1 <= len(parts) <= 3 or any(p.lower() in NOT_NAMES or not p[0].isalpha() for p in parts):
        return None
    return " ".join(p[0].upper() + p[1:] for p in parts)


class Brain:
    def __init__(self, cfg, memory, faces, vlm, motion, get_frame, say, distance=lambda: None, flip=None, http=None):
        self.cfg, self.mem, self.faces, self.vlm, self.motion = cfg, memory, faces, vlm, motion
        self.get_frame, self.say, self.distance, self.http = get_frame, say, distance, http
        self.people, self.people_at = [], 0.0
        self.names = {}           # track id -> person id
        self.checked = {}         # track id -> (tries, last try)
        self.first_seen = {}
        self.pending = None       # (question kind, data, expires)
        self.epoch = 0            # goes up on every command, so late AI answers can't move the robot
        self.flip = flip          # switches the phone's camera
        self.log = []             # recent conversation
        self.thinking = False

    # helpers
    def visible(self):
        return self.people if time.monotonic() - self.people_at < self.cfg["stale_s"] else []

    def name_of(self, tid):
        r = self.mem.person_by_id(self.names[tid]) if tid in self.names else None
        return r["name"] if r else None

    def track_of(self, pid):
        return next((p["id"] for p in self.visible() if self.names.get(p["id"]) == pid), None)

    async def speak(self, text):
        self.log = (self.log + [("robot", text)])[-12:]
        await self.say(text)

    def ask(self, kind, data=None, seconds=30):
        self.pending = (kind, data, time.monotonic() + seconds)

    def stop(self):
        self.epoch += 1
        self.pending = None
        self.motion.stop()

    def on_people(self, people):
        now = time.monotonic()
        self.people, self.people_at = people, now
        live = {p["id"] for p in people}
        for tid in live:
            self.first_seen.setdefault(tid, now)
        keep = {t for t in self.first_seen if t in live or t == self.motion.target}
        self.gone = getattr(self, "gone", {})
        for t in list(self.first_seen):
            if t in keep:
                self.gone.pop(t, None)
            elif now - self.gone.setdefault(t, now) > 3:      # a track gone 3 s loses its name
                for d in (self.first_seen, self.names, self.checked, self.gone):
                    d.pop(t, None)

    # commands
    async def hear(self, text):
        text = re.sub(r"\s+", " ", str(text)).strip()[:500]
        if not text:
            return
        self.log = (self.log + [("user", text)])[-12:]
        if STOP_RE.search(text):
            self.stop()
            return await self.speak("Stopped.")
        self.epoch += 1
        pending, self.pending = self.pending, None
        if pending and time.monotonic() < pending[2] and await self.answer(pending[0], pending[1], text):
            return
        low = text.lower().rstrip("?.! ")
        name = re.escape(self.cfg["name"].lower())
        low = re.sub(rf"^(hey |ok |okay )?{name}[, ]+", "", low)
        low = re.sub(r"^(please|can you|could you|will you) ", "", low)
        raw = text.rstrip("?.! ")[-len(low):] if low else ""

        m = re.match(r"(?:no,? )?(?:that'?s|that is|it'?s) (?:not \w+,? (?:it'?s|that'?s) )?(.+)", raw, re.I)
        if m and low.startswith("no") and clean_name(m[1]):
            return await self.enroll_question(clean_name(m[1]), correction=True)
        m = re.match(r"(?:this is(?: me,?)?|it'?s me,?|meet|my name is|my name'?s|i'?m|i am|remember me as|call me) (.+)", raw, re.I)
        lazy = re.match(r"i'?m |i am ", raw, re.I)          # "I'm lost" isn't a name, "I'm Sam" is
        if m and clean_name(m[1]) and (not lazy or m[1][0].isupper()):
            return await self.enroll_question(clean_name(m[1]))
        m = re.match(r"(?:forget|delete) (?:about )?(.+)", raw, re.I)
        if m:
            return await self.forget_question(m[1])
        m = re.match(r"remember (?:that )?(.+)", raw, re.I)
        if m and m[1].lower() not in ("me", "my face"):
            return await self.save_fact(m[1])
        if re.fullmatch(r"(flip|switch|change|swap|turn around)( to)?( the| your)?( other)? (camera|cam|cameras)( around)?", low):
            return await self.speak("Switching cameras." if self.flip and await self.flip() else "The phone isn't connected.")
        if low in ("remember me", "remember my face"):
            self.ask("name")
            return await self.speak("Sure. What's your name?")
        if re.match(r"(who is (this|that|here)|who'?s (this|that|here)|who am i|who do you see|do you know me)$", low):
            return await self.who()
        if re.match(r"(who do you know|who do you remember)$", low):
            names = [p["name"] for p in self.mem.people()]
            return await self.speak("I know " + ", ".join(names) + "." if names else "I haven't met anyone yet.")
        m = re.match(r"(?:go|drive|move|turn|spin|back) ?(forwards?|straight|ahead|backwards?|back|up|left|right|around)?"
                     r"(?: (?:for )?(?:a|an|one|(\d+(?:\.\d+)?)) ?(?:seconds?|secs?|s|bit|little))?$", low)
        if m and (m[1] or low.startswith("back")) and (m[1] != "up" or low.startswith("back")):
            return await self.drive(m[1] or "back", float(m[2]) if m[2] else None)
        m = re.match(r"(look at|look for|find|track|watch|face|turn to|turn towards?|follow|come to|go to) (.+)", raw, re.I)
        if m:
            mode = Motion.FOLLOW if m[1].lower() in ("follow", "come to") else Motion.LOOK
            if await self.go_to(mode, m[2].strip()):
                return
        await self.use_tool(text)

    async def use_tool(self, text):
        """No exact phrase matched, so the model works out what they want."""
        epoch, self.thinking = self.epoch, True
        try:
            got = await tools.pick(self.vlm, self.http, text)
        finally:
            self.thinking = False
        if epoch != self.epoch:
            return
        if got is None:
            return await self.speak("My vision model isn't running, so I can only do simple commands right now.")
        tool, value = got
        if tool == "stop":
            self.stop()
            await self.speak("Okay, stopping.")
        elif tool == "remember_person":
            name = clean_name(value)
            if name:
                return await self.enroll_question(name)
            self.ask("name")
            await self.speak("Sure. What's your name?")
        elif tool == "remember_fact":
            await self.save_fact(value)
        elif tool == "forget":
            await self.forget_question(value)
        elif tool in ("track", "follow"):
            if not await self.go_to(Motion.FOLLOW if tool == "follow" else Motion.LOOK, value):
                await self.think(text, moving=True)
        elif tool == "drive":
            await self.drive(value, None)
        elif tool == "who_is_this":
            await self.who()
        else:
            await self.think(text)

    async def save_fact(self, fact):
        fact = fact.strip(" .!")
        pid = next((p["id"] for p in self.mem.people() if re.search(rf"\b{re.escape(p['name'])}\b", fact, re.I)), None)
        self.mem.add_fact(fact, pid)
        await self.speak(f"Got it. I'll remember: {fact}.")        # said back, so a mistake is easy to hear

    async def answer(self, kind, data, text):
        """Handle a reply to something the robot asked. False means it was a new command."""
        if kind == "name":
            t = re.sub(r"^(it'?s|i'?m|i am|my name is|call me) ", "", text.rstrip(".! "), flags=re.I)
            if clean_name(t):
                await self.enroll_question(clean_name(t))
                return True
            return False
        if kind == "which":
            mode, ids = data
            seen = sorted((p for p in self.visible() if p["id"] in ids), key=lambda p: p["cx"])
            low = text.lower()
            pick = None
            if seen and re.search(r"\bleft\b", low): pick = seen[0]
            elif seen and re.search(r"\bright\b", low): pick = seen[-1]
            elif len(seen) == 3 and re.search(r"\b(middle|center|centre)\b", low): pick = seen[1]
            if pick:
                await self.move(mode, pick["id"])
                return True
            return False
        if NO_RE.search(text) and not re.search(r"that'?s|it'?s", text, re.I):
            await self.speak("Okay, I won't.")
            return True
        if YES_RE.search(text):
            if kind == "enroll":
                await self.enroll(*data)
            elif kind == "forget_person":
                self.mem.forget_person(data)
                self.names = {t: p for t, p in self.names.items() if p != data}
                await self.speak("Done. I've deleted their face and everything I had about them.")
            elif kind == "forget_fact":
                self.mem.forget_fact(data)
                await self.speak("Forgotten.")
            return True
        return False

    async def go_to(self, mode, who):
        people = [p for p in self.visible() if p.get("label", "person") == "person"]
        person = self.mem.person(who)
        if person:
            tid = self.track_of(person["id"])
            if tid is None:
                await self.speak(f"I don't see {person['name']} right now.")
            else:
                await self.move(mode, tid)
            return True
        if re.fullmatch(r"me|us|him|her|them|(this|that|the) (person|guy|man|woman|girl|boy|dude)", who, re.I):
            if not people:
                await self.wait_for_someone()
                people = [p for p in self.visible() if p.get("label", "person") == "person"]
            if not people:
                await self.speak("I can't see anyone right now.")
            elif len(people) == 1:
                await self.move(mode, people[0]["id"])
            else:
                self.ask("which", (mode, [p["id"] for p in people]))
                await self.speak(f"I see {len(people)} people. Are you on the left or the right?")
            return True
        label = label_in(who)
        if label:
            found = [p for p in self.visible() if p.get("label") == label]
            if not found:
                await self.speak(f"I don't see {'an' if label[0] in 'aeiou' else 'a'} {label} right now.")
            elif len(found) == 1:
                await self.move(mode, found[0]["id"])
            else:
                self.ask("which", (mode, [p["id"] for p in found]))
                await self.speak(f"I see {len(found)} of those. The one on the left or the right?")
            return True
        return False

    async def drive(self, word, seconds):
        direction = "forward" if word[:3] in ("for", "str", "ahe") else word if word in ("left", "right") else \
            "right" if word == "around" else "back"
        if not self.cfg["allow_driving"]:
            return await self.speak("Driving is switched off in my settings.")
        if direction == "forward":
            why = self.motion.blocked(self.distance())
            if why:
                return await self.speak(f"I can't go forward: {why}.")
        self.motion.drive(direction, seconds or (0.5 if direction in ("left", "right") else 1.0), time.monotonic())
        await self.speak("Going forward." if direction == "forward" else "Backing up." if direction == "back" else f"Turning {direction}.")

    async def move(self, mode, tid):
        if tid not in [p["id"] for p in self.visible()]:
            return await self.speak("I lost sight of them. Can you ask me again?")
        self.motion.set(mode, tid)
        name = self.name_of(tid)
        thing = next(p for p in self.visible() if p["id"] == tid)
        name = name or ("you" if thing.get("label", "person") == "person" else "the " + thing["label"])
        if mode == Motion.FOLLOW and not self.cfg["allow_driving"]:
            return await self.speak(f"I'll keep my head on {name}, but driving is switched off in my settings.")
        await self.speak(("Following " if mode == Motion.FOLLOW else "Tracking ") + name + ".")

    # people
    def subject(self):
        """The one person a name could be about: the target, or the only person there."""
        people = [p for p in self.visible() if p.get("label", "person") == "person"]
        t = next((p for p in people if p["id"] == self.motion.target), None)
        return t or (people[0] if len(people) == 1 else None)

    async def enroll_question(self, name, correction=False):
        if not self.faces.ok:
            return await self.speak("My face models aren't installed, so I can't learn faces yet.")
        await self.wait_for_someone()
        s = self.subject()
        if not s:
            return await self.speak("I need to see just one person to learn a face." if self.visible()
                                    else "I can't see anyone right now.")
        known = self.mem.person(name)
        self.ask("enroll", (name, s["id"], correction), 45)
        if known:
            return await self.speak(f"Should I save another look at {known['name']}?")
        await self.speak(f"Nice to meet you, {name}. Is it okay if I save your face so I recognize you next time?")

    async def look(self, tid):
        """Fresh picture plus this person's box in it. The phone gives people a new number after losing them, so
        when only one person is around it's still them: box None then means 'the only face in the picture'."""
        shot = await self.get_frame()
        if not shot:
            return None, None
        img, people = shot
        box = next((p for p in people if p["id"] == tid), None)
        around = {p["id"] for p in people + self.visible() if p.get("label", "person") == "person"}
        return (img, box) if box or len(around) <= 1 else (None, None)

    async def enroll(self, name, tid, correction=False):
        epoch = self.epoch
        await self.speak("Okay, look at me and turn your head slowly.")
        vecs = []
        for _ in range(8):
            img, p = await self.look(tid)
            v = await asyncio.to_thread(self.faces.embed, img, p)
            if v is not None and vecs and float(v @ vecs[0]) < 0.3:
                v = None                          # someone else's face got in
            if epoch != self.epoch:
                return
            if v is not None:
                vecs.append(v)
            if len(vecs) >= 5:
                break
            await asyncio.sleep(0.35)
        if len(vecs) < 2:
            return await self.speak("I couldn't get a clear look at your face. Try standing a few feet back, facing me, with more light.")
        known = self.mem.person(name)
        pid, score, _ = self.mem.match(vecs[0])
        if pid and score >= self.cfg["face_match"] and not correction and (not known or known["id"] != pid):
            other = self.mem.person_by_id(pid)["name"]
            return await self.speak(f"Hmm, you look like {other} to me. If I'm wrong, say: no, that's {name}.")
        pid = self.mem.add_person(name)
        for v in vecs:
            self.mem.add_face(pid, v)
        now = self.subject()
        self.names[now["id"] if now and tid not in [p["id"] for p in self.visible()] else tid] = pid
        self.mem.seen(pid, greeted=True)
        self.mem.event("learned", f"Learned {name}'s face", pid)
        await self.speak(f"Got it. I'll remember you, {name}.")

    async def forget_question(self, what):
        what = re.sub(r"^that ", "", what.strip(), flags=re.I)
        if what.lower() in ("me", "my face"):
            s = self.subject()
            p = self.mem.person_by_id(self.names[s["id"]]) if s and s["id"] in self.names else None
            if not p:
                return await self.speak("I don't recognize you right now. Tell me the name to forget.")
        else:
            p = self.mem.person(what)
        if p:
            self.ask("forget_person", p["id"])
            return await self.speak(f"Delete {p['name']}'s face and everything I know about them?")
        hits = self.mem.search(what, limit=1)
        if hits:
            self.ask("forget_fact", hits[0]["id"])
            return await self.speak(f"Forget this: {hits[0]['text']}?")
        await self.speak("I don't have anything saved about that.")

    async def identify(self, tid):
        """'match', 'unsure' or 'unknown' plus the person id. None means no clear face."""
        img, p = await self.look(tid)
        v = await asyncio.to_thread(self.faces.embed, img, p)
        if v is None:
            return None, None
        pid, score, lead = self.mem.match(v)
        if pid and score >= self.cfg["face_match"] and lead >= self.cfg["face_margin"]:
            self.names[tid] = pid
            self.mem.seen(pid)
            return "match", pid
        return ("unsure", pid) if pid and score >= self.cfg["face_unsure"] else ("unknown", None)

    async def wait_for_someone(self, seconds=1.0):
        """The phone loses people for a moment now and then, so don't give up at the first empty look."""
        end = time.monotonic() + seconds
        while time.monotonic() < end and not any(p.get("label", "person") == "person" for p in self.visible()):
            await asyncio.sleep(0.05)

    async def who(self):
        await self.wait_for_someone()
        people = sorted((p for p in self.visible() if p.get("label", "person") == "person"), key=lambda p: p["cx"])
        if not people:
            return await self.speak("I can't see anyone right now.")
        out = []
        for p in people[:4]:
            if p["id"] not in self.names:
                kind, pid = await self.identify(p["id"])
                if kind == "unsure":
                    out.append(f"maybe {self.mem.person_by_id(pid)['name']}, but I'm not sure")
                    continue
                if kind is None:
                    out.append("someone whose face I can't see clearly")
                    continue
            out.append(self.name_of(p["id"]) or "someone I haven't met")
        await self.speak("I see " + (", and ".join(out)) + ".")

    async def auto_recognize(self):
        """Background: put names on new people. Nothing is saved about strangers."""
        now = time.monotonic()
        if not self.faces.ok or not self.mem.people() or self.thinking:
            return
        for p in self.visible():
            tid = p["id"]
            if p.get("label", "person") != "person" or p.get("held"):
                continue
            tries, last = self.checked.get(tid, (0, 0))
            if tid in self.names or tries >= 5 or now - last < 2 or now - self.first_seen.get(tid, now) < 0.8:
                continue
            self.checked[tid] = (tries + 1, now)
            kind, pid = await self.identify(tid)
            if kind == "match":
                r = self.mem.person_by_id(pid)
                if (self.cfg["greet_known_people"] and not self.pending
                        and time.time() - (r["last_greeted"] or 0) > self.cfg["greet_again_hours"] * 3600):
                    self.mem.seen(pid, greeted=True)
                    await self.speak(f"Hey {r['name']}, good to see you.")
            return

    # vision model
    def context(self, text):
        known = {t: self.name_of(t) for t in (p["id"] for p in self.visible()) if self.name_of(t)}
        facts = self.mem.search(text, [self.names[t] for t in known])
        lines = ["Known people in view: " + (", ".join(f"box {t} is {n}" for t, n in known.items()) or "none")]
        if facts:
            lines.append("Things you remember:\n" + "\n".join("- " + f["text"] for f in facts))
        if len(self.log) > 1:
            lines.append("Recent conversation:\n" + "\n".join(f"{a}: {b}" for a, b in self.log[-4:-1]))
        return "\n".join(lines)

    async def think(self, text, moving=False):
        epoch, self.thinking = self.epoch, True
        try:
            shot = await self.get_frame()
            img, people = shot if shot else (None, [])
            d = await self.vlm.decide(self.http, text, img, people, self.context(text), moving)
        finally:
            self.thinking = False
        if epoch != self.epoch:                   # a newer command or "stop" came in
            return
        if d is None:
            return await self.speak("My vision model isn't running, so I can only do simple commands right now.")
        if d["action"] in ("look_at", "follow"):
            return await self.move(Motion.FOLLOW if d["action"] == "follow" else Motion.LOOK, d["target"])
        await self.speak(d["say"])
