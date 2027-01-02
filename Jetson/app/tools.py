"""Works out what a message wants done. The model picks one tool from this list by reading the words only.
Then check() makes sure the choice fits what was actually said. brain.py carries it out; the model never does."""
import json, logging, re
from . import trace

log = logging.getLogger("robot")
TOOLS = {
    "remember_person": "they tell you who they are, or who someone in view is, or ask you to remember them. value: the name, or empty",
    "remember_fact": "they want you to remember a piece of information. value: the information",
    "forget": "they want something or someone deleted from your memory. value: what or who",
    "track": "keep your camera on someone or something, look at it, watch it, or find it. value: who or what",
    "follow": "drive after someone or something, or come along. value: who or what",
    "drive": "move or turn your body. value: forward, back, left or right",
    "stop": "stop moving, tracking or following",
    "who_is_this": "they ask who someone in view is, or whether you recognize them",
    "describe": "they ask about anything you can see right now",
    "chat": "anything else: greetings, questions, conversation",
}
SCHEMA = {"type": "object", "required": ["tool", "value"], "properties": {
    "tool": {"type": "string", "enum": list(TOOLS)}, "value": {"type": "string"}}}
EXAMPLES = [
    ("hey it's me, Priya", "remember_person", "Priya"), ("I want you to know my face", "remember_person", ""),
    ("don't forget my doctor's appointment is Friday", "remember_fact", "my doctor's appointment is Friday"),
    ("I left the scissors in the garage", "remember_fact", "the scissors are in the garage"),
    ("wipe what you know about Marcus", "forget", "Marcus"),
    ("don't take your eyes off the dog", "track", "the dog"), ("where did my cup go, look for it", "track", "the cup"),
    ("stick with the lady in the red coat", "follow", "the lady in the red coat"), ("come along with me", "follow", "me"),
    ("scoot up a bit", "drive", "forward"), ("okay that's enough", "stop", ""),
    ("have we met before?", "who_is_this", ""), ("is the door open?", "describe", ""), ("what color is this shirt", "describe", ""),
    ("where did I leave the scissors?", "chat", ""), ("how do you follow people?", "chat", ""), ("what are you made of?", "chat", ""), ("good morning", "chat", ""),
]
SYSTEM = ("You sort messages sent to a small home robot. Pick the one tool that fits what the user wants. Reply only with JSON.\n"
          + "\n".join(f"{k}: {v}" for k, v in TOOLS.items())
          + "\nA question about something is not a command to do it.\nExamples:\n"
          + "\n".join(f"{t} -> {json.dumps({'tool': k, 'value': v})}" for t, k, v in EXAMPLES))

QUESTION = re.compile(r"^(what|who|whose|why|how|when|where|which|is|are|was|were|am|does|did|has|(do|have) (you|i|we|they))\b", re.I)
DIRECTION = [("back", r"back(wards?)?|reverse|away"), ("forward", r"forwards?|ahead|straight|closer|up|toward"),
             ("left", r"left"), ("right", r"right|around")]
SKIP = set("the a an my your his her their our that this to of is are in on at it and i you me".split())


def _words(s):
    return set(re.findall(r"[a-z0-9']+", s.lower())) - SKIP


def check(reply, text):
    """(tool, value), falling back to chat whenever the choice doesn't match the words that were said."""
    try:
        d = json.loads(reply)
        tool, value = d["tool"], str(d.get("value") or "").strip()[:300]
    except (ValueError, KeyError, TypeError, AttributeError):
        return "chat", ""
    if tool not in TOOLS:
        return "chat", ""
    said = _words(text)
    if tool in ("track", "follow", "drive") and QUESTION.match(text) and not re.search(r"[,.] *(please )?(look|find|go|watch|track|follow)\b", text, re.I):
        return "describe", ""                              # a question never moves the robot
    if tool == "remember_person" and value and not _words(value) <= said:
        value = ""                                         # made-up name: ask for it instead
    if tool == "remember_fact":
        if QUESTION.match(text) or not said:
            return "chat", ""
        w = _words(value)
        if not w or len(w & said) < 0.6 * len(w):          # not what they said: keep their own words
            value = re.sub(r"^(please |hey |ok(ay)? )*(can you |could you )?(don'?t forget|remember|note|keep in mind)( that| to)? ", "", text, flags=re.I)
    if tool == "forget" and not (_words(value) & said or value.lower() in ("me", "my face")):
        return "chat", ""
    if tool in ("track", "follow") and not (_words(value) & said) and not re.search(rf"\b{re.escape(value or '?')}\b", text, re.I):
        value = "me" if re.search(r"\b(me|us|i'?m)\b", text, re.I) else text
    if tool == "drive":
        value = next((d for d, p in DIRECTION if re.search(rf"\b({p})\b", text, re.I)), "")
        if not value:
            return "chat", ""
    return tool, value


async def pick(vlm, http, text):
    """None when the model can't be reached."""
    body = {"model": vlm.cfg["vlm_model"], "stream": False, "keep_alive": -1, "think": False, "format": SCHEMA,
            "options": {"temperature": 0, "num_ctx": 4096, "num_predict": 80},
            "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": text}]}
    with trace.step("pick"):
        reply = await vlm.answer(http, body, "pick")
    if reply is None:
        return None
    tool, value = check(reply, text)
    log.info("tool: %s %r (model said %s)", tool, value, reply[:120].replace("\n", " "))
    return tool, value
