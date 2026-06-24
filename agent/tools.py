"""Tool catalog for the in-process Ollama agent.

Each tool entry is {name, description, parameters (JSON Schema), call}.
`call` is a plain Python callable that runs the underlying skill.
"""
from __future__ import annotations

from typing import Any, Callable, TypedDict

import skills


class Tool(TypedDict):
    name: str
    description: str
    parameters: dict
    call: Callable[..., Any]


TOOLS: list[Tool] = [
    {
        "name": "describe_scene",
        "description": "Take a fresh picture with the robot's camera and return a one-sentence caption of what's visible.",
        "parameters": {"type": "object", "properties": {}, "required": []},
        "call": lambda **_: skills.describe_scene(),
    },
    {
        "name": "ask_scene",
        "description": "Ask a specific yes/no or short-answer question about what the camera currently sees.",
        "parameters": {
            "type": "object",
            "properties": {"question": {"type": "string", "description": "Question to ask about the current view."}},
            "required": ["question"],
        },
        "call": lambda question, **_: skills.ask_scene(question),
    },
    {
        "name": "nod",
        "description": "Move the robot's head to signal yes or no. answer must be 'yes' or 'no'.",
        "parameters": {
            "type": "object",
            "properties": {"answer": {"type": "string", "enum": ["yes", "no"]}},
            "required": ["answer"],
        },
        "call": lambda answer, **_: skills.nod(answer),
    },
    {
        "name": "look_at",
        "description": "Aim the camera. pan_deg in [-90, 90] (negative = left), tilt_deg in [-45, 45] (negative = up). Returns a fresh caption of the new view.",
        "parameters": {
            "type": "object",
            "properties": {
                "pan_deg": {"type": "integer"},
                "tilt_deg": {"type": "integer"},
            },
            "required": ["pan_deg", "tilt_deg"],
        },
        "call": lambda pan_deg, tilt_deg, **_: skills.look_at(int(pan_deg), int(tilt_deg)),
    },
    {
        "name": "drive",
        "description": (
            "Drive the tracks. left/right in [-100, 100] (forward = positive). "
            "duration_ms is clamped to 1500. Forward: drive(60, 60, 400). "
            "Spin right: drive(70, -70, 250). Backward: drive(-50, -50, 300)."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "left": {"type": "integer"},
                "right": {"type": "integer"},
                "duration_ms": {"type": "integer"},
            },
            "required": ["left", "right", "duration_ms"],
        },
        "call": lambda left, right, duration_ms, **_: skills.drive(int(left), int(right), int(duration_ms)),
    },
    {
        "name": "stop",
        "description": "Halt all motion immediately.",
        "parameters": {"type": "object", "properties": {}, "required": []},
        "call": lambda **_: skills.stop(),
    },
    {
        "name": "status",
        "description": "Return the robot's last-known state (servo angles, last drive command).",
        "parameters": {"type": "object", "properties": {}, "required": []},
        "call": lambda **_: skills.status(),
    },
    {
        "name": "follow",
        "description": (
            "Track the largest person in the camera view for `duration_s` seconds using "
            "fast on-board vision (YOLO) and proportional drive control. This is a "
            "closed-loop tracker — do NOT try to reimplement it with describe_scene+drive. "
            "When the user says 'follow me' or 'follow X', call THIS tool with a duration "
            "(default 30s) instead of chaining other tools."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "duration_s": {"type": "integer", "description": "How long to follow, seconds. Default 30."},
                "description": {"type": "string", "description": "Hint about which person to follow (currently informational)."},
            },
            "required": [],
        },
        "call": lambda duration_s=30, description="first person", **_: skills.follow(float(duration_s), description),
    },
    {
        "name": "remember_here",
        "description": "Save the current camera view as a named landmark. Overwrites any prior landmark with the same name.",
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "notes": {"type": "string"},
            },
            "required": ["name"],
        },
        "call": lambda name, notes="", **_: skills.remember_here(name, notes),
    },
    {
        "name": "list_landmarks",
        "description": "Return every saved landmark (name + caption). Use to check if you already know a place.",
        "parameters": {"type": "object", "properties": {}, "required": []},
        "call": lambda **_: skills.list_landmarks(),
    },
    {
        "name": "forget_landmark",
        "description": "Delete a landmark by name.",
        "parameters": {
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "required": ["name"],
        },
        "call": lambda name, **_: skills.forget_landmark(name),
    },
]


def ollama_tool_schemas() -> list[dict]:
    """Tool list in the shape Ollama's chat API expects."""
    return [
        {
            "type": "function",
            "function": {
                "name": t["name"],
                "description": t["description"],
                "parameters": t["parameters"],
            },
        }
        for t in TOOLS
    ]


def call_tool(name: str, args: dict) -> Any:
    """Dispatch a tool call by name. Returns the tool's return value (str/dict/list)."""
    for t in TOOLS:
        if t["name"] == name:
            return t["call"](**(args or {}))
    raise KeyError(f"unknown tool: {name}")
