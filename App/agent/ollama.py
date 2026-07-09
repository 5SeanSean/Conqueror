"""Local agent loop using Ollama for reasoning + tool calling.

Runs in-process: skills are called directly, no MCP server, no subprocess.
Streams the same shape of events to the dashboard as the Claude path
(thought / tool_call / tool_result / final) so the UI is unchanged.
"""
from __future__ import annotations

import json
import os
import time
from typing import Any

import ollama

from .tools import call_tool, ollama_tool_schemas

try:
    from dashboard.bus import publish as _publish
except Exception:
    def _publish(_):
        pass


SYSTEM = (
    "You are the brain of a small tank robot. You have tools to see (camera), "
    "move servos, drive the tracks, save/list/forget landmarks, and report "
    "status. Always use a tool when the user asks for an action — do not "
    "describe what you would do without doing it. Be concise. "
    "If asked a yes/no question, also call `nod` to physically signal."
)

MODEL = os.environ.get("OLLAMA_MODEL", "qwen3:8b")
HOST = os.environ.get("OLLAMA_URL", "http://localhost:11434")
MAX_ITERATIONS = int(os.environ.get("OLLAMA_MAX_ITERATIONS", "8"))


def _truncate(text: Any, limit: int = 600) -> str:
    s = text if isinstance(text, str) else json.dumps(text, default=str)
    return s if len(s) <= limit else s[:limit] + "…"


def run(user_prompt: str, *, system: str | None = None) -> dict:
    """Run one prompt through the Ollama agent loop. Returns the final result dict."""
    client = ollama.Client(host=HOST)
    messages: list[dict] = [
        {"role": "system", "content": (system or SYSTEM)},
        {"role": "user", "content": user_prompt},
    ]
    tools = ollama_tool_schemas()
    _publish({"src": "agent", "kind": "prompt", "text": user_prompt, "brain": "ollama", "model": MODEL})

    started = time.time()
    total_in = 0
    total_out = 0
    num_tool_calls = 0
    final_text = ""

    for iteration in range(MAX_ITERATIONS):
        try:
            resp = client.chat(model=MODEL, messages=messages, tools=tools)
        except Exception as e:
            _publish({"src": "agent", "kind": "error", "error": str(e)})
            return {"ok": False, "error": str(e)}

        total_in += int(resp.get("prompt_eval_count", 0) or 0)
        total_out += int(resp.get("eval_count", 0) or 0)
        msg = resp.get("message", {}) or {}
        text = (msg.get("content") or "").strip()
        tool_calls = msg.get("tool_calls") or []

        if text:
            _publish({"src": "agent", "kind": "thought", "text": text})
            final_text = text

        if not tool_calls:
            break  # done — model produced a final answer

        # Echo the assistant turn into the conversation, then run each tool.
        messages.append({"role": "assistant", "content": text, "tool_calls": tool_calls})
        for tc in tool_calls:
            func = tc.get("function", {}) or {}
            tname = func.get("name") or ""
            targs = func.get("arguments") or {}
            if isinstance(targs, str):
                try:
                    targs = json.loads(targs)
                except json.JSONDecodeError:
                    targs = {}
            num_tool_calls += 1
            _publish({"src": "agent", "kind": "tool_call", "tool": tname, "input": targs})
            try:
                result = call_tool(tname, targs)
            except Exception as e:
                result = f"ERROR: {e}"
            _publish({"src": "agent", "kind": "tool_result", "text": _truncate(result)})
            messages.append({"role": "tool", "name": tname, "content": _truncate(result, 2000)})
    else:
        _publish({"src": "agent", "kind": "iteration_cap", "limit": MAX_ITERATIONS})

    duration_ms = int((time.time() - started) * 1000)
    _publish({
        "src": "agent", "kind": "final",
        "text": final_text,
        "duration_ms": duration_ms,
        "output_tokens": total_out,
        "input_tokens": total_in,
        "cache_state": "local",
        "num_turns": iteration + 1,
        "num_tool_calls": num_tool_calls,
        "brain": "ollama",
        "model": MODEL,
    })
    return {
        "ok": True,
        "text": final_text,
        "duration_ms": duration_ms,
        "input_tokens": total_in,
        "output_tokens": total_out,
        "num_tool_calls": num_tool_calls,
    }


if __name__ == "__main__":
    import sys
    if len(sys.argv) < 2:
        print("usage: python -m agent.ollama <prompt>", file=sys.stderr)
        sys.exit(2)
    result = run(" ".join(sys.argv[1:]))
    print(json.dumps(result, indent=2))
