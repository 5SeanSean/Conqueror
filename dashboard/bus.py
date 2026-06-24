"""Pub/sub bus for transport + skills + dispatcher events.

In-process subscribers (the dashboard SSE handler) get events instantly.
Out-of-process publishers (the MCP server, dispatcher) POST to /ingest
when the env var DASHBOARD_URL is set — keeps everything single-bus.
"""
from __future__ import annotations

import asyncio
import os
import threading
import time
from collections import deque
from typing import Any

import httpx

_subscribers: list[asyncio.Queue] = []
_subscribers_lock = threading.Lock()
_history: deque[dict] = deque(maxlen=200)
_loop: asyncio.AbstractEventLoop | None = None
_remote_url = os.environ.get("DASHBOARD_URL")  # set in MCP server subprocess
_remote_client: httpx.Client | None = None


def attach_loop(loop: asyncio.AbstractEventLoop) -> None:
    """Called by the dashboard once its asyncio loop exists."""
    global _loop
    _loop = loop


def publish(event: dict[str, Any]) -> None:
    """Synchronous publish — safe to call from any thread."""
    event.setdefault("ts", time.time())
    loop = _loop
    if loop is not None:
        _history.append(event)
        with _subscribers_lock:
            subs = list(_subscribers)
        for q in subs:
            try:
                loop.call_soon_threadsafe(q.put_nowait, event)
            except Exception:
                pass
        return
    # No local loop — we're in a child process. Forward to the dashboard.
    if _remote_url:
        global _remote_client
        if _remote_client is None:
            _remote_client = httpx.Client(timeout=1.0)
        try:
            _remote_client.post(f"{_remote_url.rstrip('/')}/ingest", json=event)
        except Exception:
            pass  # never let the bus break the caller


def subscribe() -> asyncio.Queue:
    q: asyncio.Queue = asyncio.Queue(maxsize=500)
    with _subscribers_lock:
        _subscribers.append(q)
    # Prime with recent history so a fresh tab sees the last ~200 events.
    for evt in list(_history):
        try:
            q.put_nowait(evt)
        except asyncio.QueueFull:
            break
    return q


def unsubscribe(q: asyncio.Queue) -> None:
    with _subscribers_lock:
        if q in _subscribers:
            _subscribers.remove(q)
