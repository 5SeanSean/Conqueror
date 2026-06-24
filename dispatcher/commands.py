"""Slash-command router — direct skill execution, no LLM in the loop.

A slash command bypasses the brain entirely. Use it for deterministic,
prescripted behaviors where reasoning would only add latency and tokens.
"""
from __future__ import annotations

import json
import os
import shlex
import time
from pathlib import Path
from typing import Any, Callable

CONFIG_FILE = Path(__file__).resolve().parent.parent / ".robot_config.json"


def load_config() -> dict:
    try:
        return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_config(cfg: dict) -> None:
    CONFIG_FILE.write_text(json.dumps(cfg, indent=2), encoding="utf-8")


def apply_config_env() -> None:
    """Apply saved config to os.environ so child code sees the chosen models."""
    cfg = load_config()
    if cfg.get("brain"):
        os.environ["ROBOT_BRAIN"] = cfg["brain"]
    if cfg.get("ollama_model"):
        os.environ["OLLAMA_MODEL"] = cfg["ollama_model"]
    if cfg.get("vlm_model"):
        os.environ["VLM_MODEL"] = cfg["vlm_model"]
    if cfg.get("detector"):
        os.environ["DETECTOR"] = cfg["detector"]

try:
    from dashboard.bus import publish as _publish
except Exception:
    def _publish(_):
        pass


def _emit(kind: str, **fields):
    _publish({"src": "agent", "kind": kind, **fields})


def is_slash(prompt: str) -> bool:
    return prompt.lstrip().startswith("/")


# Common single-word intents that should bypass the brain entirely.
# Keys are lowercase; values are the slash form.
INTENT_SHORTCUTS = {
    "follow":     "/follow",
    "follow me":  "/follow",
    "stop":       "/stop",
    "halt":       "/stop",
    "describe":   "/describe",
    "what do you see": "/describe",
    "look":       "/describe",
    "watch":      "/watch",
}


def shortcut_for(prompt: str) -> str | None:
    """Return a slash form if the prompt matches a known intent, else None."""
    key = prompt.strip().lower().rstrip(".!?")
    return INTENT_SHORTCUTS.get(key)


def _parse(prompt: str) -> tuple[str, list[str]]:
    """Split '/foo 30 "person in red"' into ('foo', ['30', 'person in red'])."""
    raw = prompt.lstrip()
    assert raw.startswith("/")
    body = raw[1:]
    try:
        tokens = shlex.split(body)
    except ValueError:
        tokens = body.split()
    if not tokens:
        return "", []
    return tokens[0].lower(), tokens[1:]


# ── commands ──────────────────────────────────────────────────────────


def _cmd_watch(args: list[str]) -> dict:
    """/watch [duration_s] — run YOLO without driving, stream bboxes to dashboard."""
    from skills import watch as do_watch
    duration = 30.0
    if args:
        try:
            duration = float(args[0])
        except ValueError:
            pass
    return do_watch(duration_s=duration)


def _cmd_follow(args: list[str]) -> dict:
    """/follow [duration_s] [description...] — follow the first person on screen.

    Defaults: duration_s=30, description='first person'.
    """
    from skills import follow as do_follow
    duration = 30.0
    description = "first person"
    if args:
        try:
            duration = float(args[0])
            rest = args[1:]
        except ValueError:
            rest = args
        if rest:
            description = " ".join(rest)
    return do_follow(duration_s=duration, description=description)


def _cmd_stop(_args: list[str]) -> dict:
    from skills import stop as do_stop
    return {"result": do_stop()}


_LOOK_DIRECTIONS = {
    "left":      (-45, 0),
    "right":     (45, 0),
    "up":        (0, -20),
    "down":      (0, 20),
    "forward":   (0, 0),
    "center":    (0, 0),
    "far-left":  (-80, 0),
    "far-right": (80, 0),
}


def _cmd_look(args: list[str]) -> dict:
    """/look <direction|pan tilt> — aim camera.

    Directions: left, right, up, down, forward, center, far-left, far-right.
    Or supply two integers: /look <pan_deg> <tilt_deg>  (pan -90..90, tilt -45..45).
    """
    from skills import look_at
    if not args:
        return {
            "error": "usage: /look <direction>  or  /look <pan_deg> <tilt_deg>",
            "directions": sorted(_LOOK_DIRECTIONS.keys()),
        }
    # Named direction.
    if len(args) == 1 and args[0].lower() in _LOOK_DIRECTIONS:
        pan, tilt = _LOOK_DIRECTIONS[args[0].lower()]
        return {"caption": look_at(pan, tilt)}
    # Two integers.
    if len(args) >= 2:
        try:
            return {"caption": look_at(int(args[0]), int(args[1]))}
        except ValueError:
            pass
    return {
        "error": "usage: /look <direction>  or  /look <pan_deg> <tilt_deg>",
        "directions": sorted(_LOOK_DIRECTIONS.keys()),
    }


def _cmd_describe(_args: list[str]) -> dict:
    from skills import describe_scene
    return {"caption": describe_scene()}


def _cmd_remember(args: list[str]) -> dict:
    """/remember <name> [notes...] — save current view as a landmark."""
    from skills import remember_here
    if not args:
        return {"error": "usage: /remember <name> [notes...]"}
    name = args[0]
    notes = " ".join(args[1:])
    return {"result": remember_here(name, notes)}


def _cmd_landmarks(_args: list[str]) -> dict:
    from skills import list_landmarks
    return {"landmarks": list_landmarks()}


BRAIN_PRESETS = {
    "qwen": ("ollama", "qwen3:8b"),
    "qwen3": ("ollama", "qwen3:8b"),
    "llama": ("ollama", "llama3.1:8b-instruct-q4_K_M"),
    "llama3": ("ollama", "llama3.1:8b-instruct-q4_K_M"),
    "llama3.1": ("ollama", "llama3.1:8b-instruct-q4_K_M"),
    "claude": ("claude", None),
}


def _cmd_brain(args: list[str]) -> dict:
    """/brain [name] — show or set the active brain.

    name: qwen | llama | claude | <raw ollama model id>
    """
    cfg = load_config()
    if not args:
        return {
            "brain": cfg.get("brain", os.environ.get("ROBOT_BRAIN", "ollama")),
            "ollama_model": cfg.get("ollama_model", os.environ.get("OLLAMA_MODEL", "qwen3:8b")),
            "presets": sorted(BRAIN_PRESETS.keys()),
        }
    key = args[0].lower()
    if key in BRAIN_PRESETS:
        brain, model = BRAIN_PRESETS[key]
        cfg["brain"] = brain
        if model:
            cfg["ollama_model"] = model
        elif "ollama_model" in cfg:
            del cfg["ollama_model"]
    else:
        # Treat as raw ollama model id; brain implied as ollama.
        cfg["brain"] = "ollama"
        cfg["ollama_model"] = args[0]
    save_config(cfg)
    return {"set": cfg}


def _cmd_vlm(args: list[str]) -> dict:
    """/vlm [model] — show or set the VLM (llava:7b, moondream)."""
    cfg = load_config()
    if not args:
        return {"vlm_model": cfg.get("vlm_model", os.environ.get("VLM_MODEL", "llava:7b"))}
    cfg["vlm_model"] = args[0]
    save_config(cfg)
    return {"set": cfg}


def _cmd_detector(args: list[str]) -> dict:
    """/detector [yolo|vlm] — show or set person detector."""
    cfg = load_config()
    if not args:
        return {"detector": cfg.get("detector", os.environ.get("DETECTOR", "yolo"))}
    choice = args[0].lower()
    if choice not in ("yolo", "vlm"):
        return {"error": "detector must be 'yolo' or 'vlm'"}
    cfg["detector"] = choice
    save_config(cfg)
    return {"set": cfg}


def _cmd_config(_args: list[str]) -> dict:
    cfg = load_config()
    defaults = {
        "ROBOT_BRAIN": "ollama",
        "OLLAMA_MODEL": "qwen3:8b",
        "VLM_MODEL": "llava:7b",
        "DETECTOR": "yolo",
    }
    effective = {k: os.environ.get(k) or defaults[k] for k in defaults}
    return {"effective": effective, "config_file": cfg}


def _cmd_help(_args: list[str]) -> dict:
    return {"commands": sorted(COMMANDS.keys())}


COMMANDS: dict[str, Callable[[list[str]], Any]] = {
    "follow":    _cmd_follow,
    "watch":     _cmd_watch,
    "stop":      _cmd_stop,
    "look":      _cmd_look,
    "describe":  _cmd_describe,
    "remember":  _cmd_remember,
    "landmarks": _cmd_landmarks,
    "brain":     _cmd_brain,
    "vlm":       _cmd_vlm,
    "detector":  _cmd_detector,
    "config":    _cmd_config,
    "help":      _cmd_help,
}


# Display catalog used by the dashboard's autocomplete popup.
COMMAND_DOCS: list[dict] = [
    {"name": "follow",    "syntax": "/follow [duration_s] [description]", "summary": "Track first person via YOLO + proportional drive."},
    {"name": "watch",     "syntax": "/watch [duration_s]",                "summary": "Stream YOLO bboxes; no driving."},
    {"name": "stop",      "syntax": "/stop",                              "summary": "Halt motion immediately."},
    {"name": "look",      "syntax": "/look <direction | pan tilt>",       "summary": "Aim camera. Directions: left/right/up/down/center/etc."},
    {"name": "describe",  "syntax": "/describe",                          "summary": "One-shot VLM caption of the current view."},
    {"name": "remember",  "syntax": "/remember <name> [notes]",           "summary": "Save current view as a named landmark."},
    {"name": "landmarks", "syntax": "/landmarks",                         "summary": "List every saved landmark."},
    {"name": "brain",     "syntax": "/brain [qwen|llama|claude|<model>]", "summary": "Show or set the active brain."},
    {"name": "vlm",       "syntax": "/vlm [llava:7b|moondream|<model>]",  "summary": "Show or set the VLM for captions."},
    {"name": "detector",  "syntax": "/detector [yolo|vlm]",               "summary": "Toggle person detector."},
    {"name": "config",    "syntax": "/config",                            "summary": "Dump current effective settings."},
    {"name": "help",      "syntax": "/help",                              "summary": "List every available slash command."},
]


def run_slash(prompt: str) -> int:
    """Dispatch a slash command. Emits agent events around it."""
    name, args = _parse(prompt)
    if name not in COMMANDS:
        _emit("slash_unknown", command=name, available=sorted(COMMANDS.keys()))
        return 2
    started = time.time()
    _emit("slash_start", command=name, args=args)
    try:
        result = COMMANDS[name](args)
    except Exception as e:
        _emit("slash_error", command=name, error=str(e))
        return 1
    duration_ms = int((time.time() - started) * 1000)
    _emit("slash_done", command=name, duration_ms=duration_ms, result=result)
    # Also emit a 'final' so the dashboard's busy state clears uniformly.
    _emit(
        "final",
        text=f"/{name} {' '.join(args)}".strip(),
        duration_ms=duration_ms,
        output_tokens=0,
        cache_state="local",
        num_turns=0,
        brain="slash",
    )
    return 0
