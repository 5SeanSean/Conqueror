"""Smoke tests. Skip if Ollama or camera isn't reachable."""
from __future__ import annotations

import httpx
import pytest


def ollama_up() -> bool:
    try:
        return httpx.get("http://localhost:11434/api/tags", timeout=2).status_code == 200
    except Exception:
        return False


@pytest.mark.skipif(not ollama_up(), reason="ollama not running")
def test_describe_returns_text():
    from perception import describe
    out = describe()
    assert isinstance(out, str) and len(out) > 5
