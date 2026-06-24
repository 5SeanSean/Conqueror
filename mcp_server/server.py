"""FastMCP server exposing robot skills to Claude Code."""
from __future__ import annotations

import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mcp.server.fastmcp import FastMCP

from skills import basic as skills

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")

mcp = FastMCP("robot")


@mcp.tool()
def describe_scene() -> str:
    """Return a short caption of what the robot's camera currently sees."""
    return skills.describe_scene()


@mcp.tool()
def ask_scene(question: str) -> str:
    """Ask a specific question about what the robot sees right now."""
    return skills.ask_scene(question)


@mcp.tool()
def nod(answer: str) -> str:
    """Nod yes or shake no with the camera head. answer = 'yes' or 'no'."""
    return skills.nod(answer)


@mcp.tool()
def look_at(pan_deg: int, tilt_deg: int) -> str:
    """Aim the camera (pan -90..90, tilt -45..45) and report what is now in view."""
    return skills.look_at(pan_deg, tilt_deg)


@mcp.tool()
def drive(left: int, right: int, duration_ms: int) -> str:
    """Drive the tracks. left/right speed in [-100, 100]; duration_ms is clamped to 1500.

    Examples: forward = drive(60, 60, 400); spin right = drive(70, -70, 250);
    backward = drive(-50, -50, 300).
    """
    return skills.drive(left, right, duration_ms)


@mcp.tool()
def stop() -> str:
    """Halt the robot."""
    return skills.stop()


@mcp.tool()
def status() -> dict:
    """Return last-known robot state (servo angles, last drive command)."""
    return skills.status()


@mcp.tool()
def remember_here(name: str, notes: str = "") -> str:
    """Save the current camera view as a landmark named `name`. Re-using a name overwrites.

    Use for spots you want to be able to recall later: 'kitchen', 'Sean's desk', etc.
    """
    from skills.memory import remember_here as _r
    return _r(name, notes)


@mcp.tool()
def list_landmarks() -> list[dict]:
    """List every saved landmark (name, caption, id). Scan to find a known spot."""
    from skills.memory import list_landmarks as _l
    return _l()


@mcp.tool()
def forget_landmark(name: str) -> str:
    """Delete a landmark by name."""
    from skills.memory import forget_landmark as _f
    return _f(name)


if __name__ == "__main__":
    mcp.run()
