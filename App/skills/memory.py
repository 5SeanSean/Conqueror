"""Spatial memory skills — capture a place by name, recall it later."""
from __future__ import annotations

import base64

from memory import get_store
from perception import ask as vlm_ask, grab_frame_b64

try:
    from dashboard.bus import publish as _publish
except Exception:
    def _publish(_):
        pass


def _emit(kind: str, **fields):
    _publish({"src": "skill", "kind": kind, **fields})


def remember_here(name: str, notes: str = "") -> str:
    """Capture the current camera view and save it under `name`.

    Use to mark a useful spot: 'kitchen entrance', 'Sean's desk',
    'living room couch'. Re-using a name overwrites the previous landmark.
    """
    _emit("remember_here_start", name=name)
    image_b64 = grab_frame_b64()
    caption = vlm_ask(
        "Describe this scene in one short sentence. Name the room or area, "
        "key objects, and any distinctive landmarks a robot could use to "
        "recognize the spot.",
        image_b64=image_b64,
    )
    image_bytes = base64.b64decode(image_b64)
    lm = get_store().save(name=name, caption=caption, image_bytes=image_bytes, notes=notes)
    _emit("remember_here_done", name=lm.name, caption=lm.caption, id=lm.id)
    return f"saved '{lm.name}': {lm.caption}"


def list_landmarks() -> list[dict]:
    """Return every saved landmark with its name, caption, and id.

    Use this to answer "do I know where X is?" — scan the list, pick the
    closest match, then decide next action.
    """
    rows = get_store().list()
    out = [
        {"name": r.name, "caption": r.caption, "id": r.id, "notes": r.notes}
        for r in rows
    ]
    _emit("list_landmarks", count=len(out))
    return out


def forget_landmark(name: str) -> str:
    """Delete a landmark by name."""
    ok = get_store().forget(name)
    _emit("forget_landmark", name=name, removed=ok)
    return f"forgot '{name}'" if ok else f"no landmark named '{name}'"
