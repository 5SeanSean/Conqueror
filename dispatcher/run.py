"""Headless Claude invoker. Trigger source = CLI for now; event bus later.

Usage:
    python -m dispatcher.run "what do you see?"
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SYSTEM = (
    "You are the brain of a small tank robot. You have tools to see (camera), "
    "move servos, drive, and report status. Use them. Be concise. "
    "If asked a yes/no question, also call `nod` to signal physically."
)


def _claude_bin() -> str:
    override = os.environ.get("CLAUDE_CMD")
    if override:
        return override
    found = shutil.which("claude") or shutil.which("claude.cmd")
    if found:
        return found
    # Common Windows npm-global location
    candidate = Path("H:/npm-global/claude.cmd")
    if candidate.exists():
        return str(candidate)
    raise RuntimeError("claude CLI not found; set CLAUDE_CMD or add it to PATH")


DASHBOARD_URL = os.environ.get("DASHBOARD_URL", "http://127.0.0.1:8765")


def _publish(event: dict) -> None:
    try:
        import httpx
        httpx.post(f"{DASHBOARD_URL.rstrip('/')}/ingest", json=event, timeout=1.0)
    except Exception:
        pass


SESSION_FILE = ROOT / ".last_session"
STATS_FILE = ROOT / ".session_stats.json"
HANDOFF_FILE = ROOT / ".session_handoff.md"

# Tunable thresholds for rotating the session into a handoff summary.
HANDOFF_INPUT_TOKENS = int(os.environ.get("HANDOFF_INPUT_TOKENS", "80000"))
HANDOFF_MAX_TURNS = int(os.environ.get("HANDOFF_MAX_TURNS", "30"))


def _save_session(sid: str) -> None:
    try:
        SESSION_FILE.write_text(sid, encoding="utf-8")
    except Exception:
        pass


def _load_session() -> str | None:
    try:
        sid = SESSION_FILE.read_text(encoding="utf-8").strip()
        return sid or None
    except FileNotFoundError:
        return None


def _wipe_session() -> None:
    for f in (SESSION_FILE, STATS_FILE):
        try:
            f.unlink(missing_ok=True)
        except Exception:
            pass


def _load_stats() -> dict:
    try:
        return json.loads(STATS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {"input_tokens": 0, "num_turns": 0}


def _save_stats(stats: dict) -> None:
    try:
        STATS_FILE.write_text(json.dumps(stats), encoding="utf-8")
    except Exception:
        pass


def _load_handoff() -> str:
    try:
        return HANDOFF_FILE.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return ""


def _save_handoff(text: str) -> None:
    try:
        HANDOFF_FILE.write_text(text, encoding="utf-8")
    except Exception:
        pass


def _handle_stream_event(evt: dict) -> None:
    """Translate one stream-json event from claude into a dashboard event."""
    etype = evt.get("type")
    if etype == "assistant":
        msg = evt.get("message", {})
        for block in msg.get("content", []):
            btype = block.get("type")
            if btype == "text":
                _publish({"src": "agent", "kind": "thought", "text": block.get("text", "")})
            elif btype == "tool_use":
                _publish({
                    "src": "agent", "kind": "tool_call",
                    "tool": block.get("name"),
                    "input": block.get("input"),
                })
    elif etype == "user":
        msg = evt.get("message", {})
        for block in msg.get("content", []):
            if block.get("type") == "tool_result":
                content = block.get("content")
                if isinstance(content, list):
                    text = " ".join(
                        c.get("text", "") for c in content if isinstance(c, dict)
                    )
                else:
                    text = str(content)
                _publish({"src": "agent", "kind": "tool_result", "text": text[:500]})
    elif etype == "result":
        usage = evt.get("usage") or {}
        cache_create = usage.get("cache_creation_input_tokens", 0) or 0
        cache_read = usage.get("cache_read_input_tokens", 0) or 0
        cache_state = "cold" if cache_create > 0 else ("warm" if cache_read > 0 else "none")
        sid = evt.get("session_id")
        if sid:
            _save_session(sid)
        # Track the highwater of input usage; cache_read on resume grows monotonically
        # with the session so it's a good proxy for "how big has this session got".
        input_total = (usage.get("input_tokens") or 0) + cache_read + cache_create
        stats = _load_stats()
        stats["input_tokens"] = max(stats.get("input_tokens", 0), input_total)
        stats["num_turns"] = stats.get("num_turns", 0) + (evt.get("num_turns") or 1)
        _save_stats(stats)
        _publish({
            "src": "agent", "kind": "final",
            "text": evt.get("result", ""),
            "duration_ms": evt.get("duration_ms"),
            "output_tokens": usage.get("output_tokens"),
            "cache_state": cache_state,
            "cache_create": cache_create,
            "cache_read": cache_read,
            "num_turns": evt.get("num_turns"),
            "session_id": sid,
            "cumulative_turns": stats["num_turns"],
            "cumulative_input": stats["input_tokens"],
        })
    elif etype == "system":
        _publish({"src": "agent", "kind": "system", "subtype": evt.get("subtype")})


def _stream_lines(stream, sink) -> None:
    for raw in stream:
        line = raw.rstrip()
        if not line:
            continue
        try:
            evt = json.loads(line)
        except json.JSONDecodeError:
            sink(line)
            continue
        _handle_stream_event(evt)


def _system_with_handoff() -> str:
    """Prepend the persistent handoff summary (if any) to the system prompt."""
    handoff = _load_handoff()
    if not handoff:
        return SYSTEM
    return (
        "PRIOR SESSION HANDOFF (carry forward this state):\n"
        f"{handoff}\n\n"
        f"{SYSTEM}"
    )


def _should_handoff() -> tuple[bool, str]:
    stats = _load_stats()
    if stats.get("input_tokens", 0) > HANDOFF_INPUT_TOKENS:
        return True, f"input_tokens={stats['input_tokens']} > {HANDOFF_INPUT_TOKENS}"
    if stats.get("num_turns", 0) > HANDOFF_MAX_TURNS:
        return True, f"num_turns={stats['num_turns']} > {HANDOFF_MAX_TURNS}"
    return False, ""


def _do_handoff() -> None:
    """Ask the current session for a concise summary, save it, wipe the session."""
    sid = _load_session()
    if not sid:
        _wipe_session()
        return
    _publish({"src": "agent", "kind": "handoff_start", "reason": _should_handoff()[1]})
    summary_prompt = (
        "Output a CONCISE handoff summary for the next session. Cover:\n"
        "- Landmarks remembered and what each is (one line each)\n"
        "- Current robot pose / orientation if known\n"
        "- Any task that is mid-flight\n"
        "- Key facts about the environment you've learned\n"
        "No filler, no apologies, no markdown headers. Max ~300 words."
    )
    cmd = [
        _claude_bin(),
        "-p", summary_prompt,
        "--resume", sid,
        "--output-format", "json",
    ]
    try:
        res = subprocess.run(
            cmd, cwd=str(ROOT), capture_output=True, text=True,
            stdin=subprocess.DEVNULL, timeout=60,
        )
        data = json.loads(res.stdout or "{}")
        text = (data.get("result") or "").strip()
    except Exception as e:
        text = ""
        _publish({"src": "agent", "kind": "handoff_error", "error": str(e)})
    if text:
        _save_handoff(text)
        _publish({"src": "agent", "kind": "handoff_saved", "chars": len(text)})
    _wipe_session()


def _run_claude(prompt: str, fresh: bool) -> int:
    if not fresh:
        should, why = _should_handoff()
        if should:
            _publish({"src": "agent", "kind": "handoff_trigger", "reason": why})
            _do_handoff()
            fresh = True
    if fresh:
        _wipe_session()
    _publish({"src": "agent", "kind": "prompt", "text": prompt, "fresh": fresh, "brain": "claude"})
    cmd = [
        _claude_bin(),
        "-p", prompt,
        "--append-system-prompt", _system_with_handoff(),
        "--mcp-config", str(ROOT / ".mcp.json"),
        "--output-format", "stream-json",
        "--verbose",
        "--allowedTools",
        "mcp__robot__describe_scene,mcp__robot__ask_scene,mcp__robot__nod,"
        "mcp__robot__look_at,mcp__robot__drive,mcp__robot__stop,mcp__robot__status,"
        "mcp__robot__remember_here,mcp__robot__list_landmarks,mcp__robot__forget_landmark",
    ]
    if not fresh:
        sid = _load_session()
        if sid:
            cmd[3:3] = ["--resume", sid]
    print(f"[dispatcher] $ {' '.join(cmd)}", file=sys.stderr)
    env = os.environ.copy()
    env.setdefault("DASHBOARD_URL", DASHBOARD_URL)
    proc = subprocess.Popen(
        cmd, cwd=str(ROOT), env=env,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        bufsize=1, text=True,
        stdin=subprocess.DEVNULL,
    )
    t_out = threading.Thread(target=_stream_lines, args=(proc.stdout, sys.stdout.write), daemon=True)
    t_err = threading.Thread(target=lambda: [sys.stderr.write(l) for l in proc.stderr], daemon=True)
    t_out.start(); t_err.start()
    rc = proc.wait()
    t_out.join(timeout=2); t_err.join(timeout=2)
    _publish({"src": "agent", "kind": "done", "exit_code": rc, "brain": "claude"})
    return rc


def _run_ollama(prompt: str) -> int:
    # In-process — no subprocess, no MCP overhead. Skills run directly.
    from agent.ollama import run as ollama_run
    result = ollama_run(prompt)
    _publish({"src": "agent", "kind": "done", "exit_code": 0 if result.get("ok") else 1, "brain": "ollama"})
    return 0 if result.get("ok") else 1


PID_LOCK = ROOT / ".dispatcher.pid"


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        import psutil  # optional; fast path
        return psutil.pid_exists(pid)
    except ImportError:
        pass
    # Windows-friendly fallback via os.kill(pid, 0) → permission/no-process.
    try:
        os.kill(pid, 0)
        return True
    except (ProcessLookupError, OSError):
        return False


def _acquire_pid_lock() -> bool:
    """Return True if we won the lock. Refuse if another dispatcher is alive."""
    if PID_LOCK.exists():
        try:
            other = int(PID_LOCK.read_text().strip())
        except (ValueError, OSError):
            other = 0
        if other and other != os.getpid() and _pid_alive(other):
            _publish({"src": "agent", "kind": "lock_conflict", "other_pid": other})
            print(f"another dispatcher is running (pid={other}); refusing", file=sys.stderr)
            return False
    try:
        PID_LOCK.write_text(str(os.getpid()), encoding="utf-8")
    except OSError:
        pass
    return True


def _release_pid_lock() -> None:
    try:
        if PID_LOCK.exists():
            try:
                pid = int(PID_LOCK.read_text().strip())
            except (ValueError, OSError):
                pid = 0
            if pid == os.getpid():
                PID_LOCK.unlink(missing_ok=True)
    except OSError:
        pass


def run(prompt: str, *, fresh: bool = False, brain: str | None = None) -> int:
    # Apply saved config (brain/model overrides) before anything else.
    from .commands import apply_config_env, is_slash, run_slash, shortcut_for
    apply_config_env()
    if not _acquire_pid_lock():
        return 75  # EX_TEMPFAIL — another dispatcher owns the robot right now
    try:
        # Intent shortcut: "follow" → "/follow", etc. Skips the brain entirely.
        shortcut = shortcut_for(prompt)
        if shortcut:
            _publish({"src": "agent", "kind": "intent_shortcut", "from": prompt, "to": shortcut})
            prompt = shortcut
        return _run_dispatch(prompt, fresh=fresh, brain=brain)
    finally:
        _release_pid_lock()


def _run_dispatch(prompt: str, *, fresh: bool, brain: str | None) -> int:
    from .commands import is_slash, run_slash
    # Slash commands skip the LLM entirely.
    if is_slash(prompt):
        return run_slash(prompt)
    chosen = (brain or os.environ.get("ROBOT_BRAIN", "ollama")).lower()
    if chosen == "claude":
        return _run_claude(prompt, fresh)
    if chosen == "ollama":
        return _run_ollama(prompt)
    print(f"unknown ROBOT_BRAIN={chosen!r}; expected 'ollama' or 'claude'", file=sys.stderr)
    return 2


if __name__ == "__main__":
    args = list(sys.argv[1:])
    fresh = False
    brain: str | None = None
    if "--fresh" in args:
        fresh = True
        args.remove("--fresh")
    if "--new" in args:
        fresh = True
        args.remove("--new")
    if "--ollama" in args:
        brain = "ollama"
        args.remove("--ollama")
    if "--claude" in args:
        brain = "claude"
        args.remove("--claude")
    if not args:
        print("usage: python -m dispatcher.run [--fresh] [--ollama|--claude] <prompt>", file=sys.stderr)
        sys.exit(2)
    sys.exit(run(" ".join(args), fresh=fresh, brain=brain))
