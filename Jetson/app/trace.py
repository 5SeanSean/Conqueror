"""Times every step between you finishing a sentence and the robot's voice starting, and how quickly it moves.
Always on. Kept in data/trace.jsonl on this robot only. Read it with: robot trace"""
import contextlib, contextvars, json, os, sys, time
from collections import deque
from statistics import median
from . import config

current = contextvars.ContextVar("trace", default=None)       # the request the running code belongs to
MAX_BYTES = 2_000_000
NAMES = {"finish": "waiting to be sure you'd finished", "hear": "turning speech into text", "pick": "choosing what to do",
         "photo": "getting a picture from the phone", "prepare": "preparing the picture", "answer": "writing the answer",
         "send": "sending it to the phone", "voice": "starting the voice", "other": "everything else"}
MOVES = {"see": "camera to robot app (finding people)", "gap": "time between position updates", "phone": "Jetson to phone and back",
         "hub": "hub to Jetson and back", "head": "position update to head command", "press": "button press to wheel command",
         "off": "how far off-centre while tracking"}


def version():
    with contextlib.suppress(OSError):
        return (config.ROOT / ".update" / "version").read_text().strip()[:60]
    return "?"


class Trace:
    def __init__(self, text, source, ears=None):
        self.text, self.source, self.at, self.t0 = text, source, time.time(), time.monotonic()
        self.steps, self.ai, self.said, self.say_at, self.done = [], [], None, None, False
        for name in ("hear", "finish"):                     # measured on the phone, before the text got here
            s = (ears or {}).get(name)
            if isinstance(s, (int, float)) and 0 <= s < 30:
                self.steps.append([name, round(float(s), 3)])
        self.before = sum(s for _, s in self.steps)

    @contextlib.contextmanager
    def step(self, name):
        t = time.monotonic()
        try:
            yield
        finally:
            if self.say_at is None:                         # only what delayed the first words counts
                self.steps.append([name, round(time.monotonic() - t, 3)])

    def finish(self, after=None, arrived=None, **extra):
        """after: seconds the phone took from getting the reply to speaking. arrived: when the phone's report got here."""
        if self.done:
            return None
        self.done = True
        end = self.say_at or time.monotonic()
        here = end - self.t0
        known = sum(s for n, s in self.steps) - self.before
        self.steps.append(["other", round(max(0.0, here - known), 3)])
        total = self.before + here
        if after is not None and self.say_at is not None:
            send = max(0.0, arrived - self.say_at - after) / 2          # there and back, so half
            self.steps += [["send", round(send, 3)], ["voice", round(after, 3)]]
            total += send + after
        return {"kind": "talk", "at": round(self.at), "text": self.text[:120], "from": self.source, "said": (self.said or "")[:160],
                "total": round(total, 3), "steps": self.steps, "ai": self.ai, "heard": after is not None, **extra}


@contextlib.contextmanager
def step(name):
    t = current.get()
    if t is None:
        yield
    else:
        with t.step(name):
            yield


def ai(name, model, wall, d, others):
    """What Ollama itself reports about one call, which shows whether reading, writing or waiting is slow."""
    t = current.get()
    if t is None or t.say_at is not None:
        return
    s = lambda k: round((d.get(k) or 0) / 1e9, 2)
    t.ai.append({"for": name, "model": model, "wall": round(wall, 2), "load": s("load_duration"), "read": s("prompt_eval_duration"),
                 "read_tokens": d.get("prompt_eval_count") or 0, "write": s("eval_duration"), "write_tokens": d.get("eval_count") or 0,
                 "queue": round(max(0.0, wall - s("total_duration")), 2) if d.get("total_duration") else None, "others": others})


class Moves:
    """Rolling times for moving and tracking. Milliseconds, except "off", which is degrees."""
    def __init__(self):
        self.recent, self.fresh = {k: deque(maxlen=300) for k in MOVES}, {k: [] for k in MOVES}

    def add(self, name, value):
        self.recent[name].append(value)
        if len(self.fresh[name]) < 5000:
            self.fresh[name].append(value)

    @staticmethod
    def sum_up(values):
        v = sorted(values)
        return [round(median(v), 1), round(v[int(len(v) * .95)] if len(v) > 1 else v[0], 1), len(v)]

    def now(self):
        return {k: self.sum_up(v) for k, v in self.recent.items() if v}

    def take(self):
        out = {k: self.sum_up(v) for k, v in self.fresh.items() if v}
        self.fresh = {k: [] for k in MOVES}
        return out


def path():
    return config.DATA / "trace.jsonl"


def save(row):
    p = path()
    with contextlib.suppress(OSError):
        if p.exists() and p.stat().st_size > MAX_BYTES:
            p.replace(p.with_suffix(".old.jsonl"))
        with open(os.open(p, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a") as f:
            f.write(json.dumps(row, separators=(",", ":")) + "\n")


def load():
    rows = []
    for p in (path().with_suffix(".old.jsonl"), path()):
        with contextlib.suppress(OSError):
            for line in p.read_text().splitlines():
                with contextlib.suppress(ValueError):
                    rows.append(json.loads(line))
    return rows


def slowest(row):
    sums = {}
    for n, s in row["steps"]:
        sums[n] = sums.get(n, 0) + s
    return max(sums.items(), key=lambda x: x[1]) if sums else ("other", 0)


def report(rows, last=12):
    """Plain text, made to be pasted into a chat."""
    talk, out = [r for r in rows if r["kind"] == "talk"], []
    if not talk:
        out.append("Nothing recorded yet. Talk to the robot, then look again.")
    groups = {}
    for r in talk:
        groups.setdefault((r.get("version", "?"), r.get("model", "?"), r.get("link", "?")), []).append(r)
    for (v, model, link), rs in list(groups.items())[-4:]:
        rs = [r for r in rs if r.get("said")]
        if not rs:
            continue
        m = Moves.sum_up([r["total"] * 1000 for r in rs])
        out.append(f"== {v} | {model} | phone by {link} | {len(rs)} answers | typical {m[0] / 1000:.1f} s, slow ones {m[1] / 1000:.1f} s")
        for n in NAMES:
            got = [sum(s for k, s in r["steps"] if k == n) for r in rs if any(k == n for k, _ in r["steps"])]
            if got and max(got) >= 0.01:
                out.append(f"   {NAMES[n]:<36}{median(got):6.2f} s   in {len(got)} of {len(rs)}")
    if talk:
        out.append(f"\n== Last {min(last, len(talk))}")
    for r in talk[-last:]:
        n, s = slowest(r)
        out.append(f"{time.strftime('%m-%d %H:%M:%S', time.localtime(r['at']))}  {r['total']:5.2f} s  \"{r['text']}\" -> \"{r['said'] or 'no answer'}\"")
        out.append("   " + ", ".join(f"{k} {v:.2f}" for k, v in r["steps"]) + f"   slowest: {NAMES.get(n, n)}"
                   + ("" if r.get("heard") else "   (up to sending; no report from the phone)"))
        for a in r["ai"]:
            out.append(f"   AI {a['for']}: {a['wall']:.2f} s = load {a['load']}, read {a['read_tokens']} tokens {a['read']}, write {a['write_tokens']} tokens {a['write']}"
                       + (f", waited {a['queue']}" if a.get("queue") else "") + (f", {a['others']} other AI jobs running" if a.get("others") else ""))
    moves = [r for r in rows if r["kind"] == "moves"][-10:]
    if moves:
        out.append("\n== Moving (typical / slow / count), newest last")
        for n, label in MOVES.items():
            got = [r["ms"][n] for r in moves if n in r["ms"]]
            if got:
                out.append(f"   {label:<38}" + "  ".join(f"{a:g}/{b:g}{'°' if n == 'off' else ' ms'}({c})" for a, b, c in got[-4:]))
    return "\n".join(out)


if __name__ == "__main__":
    if sys.argv[1:] == ["clear"]:
        for p in (path(), path().with_suffix(".old.jsonl")):
            p.unlink(missing_ok=True)
        print("Cleared.")
    else:
        print(report(load()))
