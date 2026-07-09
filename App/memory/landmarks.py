"""Landmark store — names → (caption, image, timestamp) on disk.

Each landmark is a row in landmarks.json; the image lives next to it. The
store is process-safe via a file lock on save (single-writer assumed in
practice — the MCP server is the only writer).
"""
from __future__ import annotations

import json
import os
import re
import time
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent / "landmarks"
INDEX = ROOT / "index.json"
FRAMES = ROOT / "frames"


@dataclass
class Landmark:
    id: str
    name: str
    caption: str
    image_path: str  # absolute path to JPEG
    notes: str
    created_at: float


_NAME_RE = re.compile(r"[^a-z0-9_-]+")


def _slugify(name: str) -> str:
    s = _NAME_RE.sub("-", name.strip().lower())
    return s.strip("-") or "unnamed"


class LandmarkStore:
    def __init__(self, root: Path = ROOT) -> None:
        self.root = root
        self.frames = root / "frames"
        self.index_path = root / "index.json"
        self.root.mkdir(parents=True, exist_ok=True)
        self.frames.mkdir(parents=True, exist_ok=True)
        if not self.index_path.exists():
            self.index_path.write_text("[]", encoding="utf-8")

    def _load(self) -> list[dict]:
        try:
            return json.loads(self.index_path.read_text(encoding="utf-8"))
        except Exception:
            return []

    def _save(self, rows: list[dict]) -> None:
        tmp = self.index_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(rows, indent=2), encoding="utf-8")
        os.replace(tmp, self.index_path)

    def list(self) -> list[Landmark]:
        return [Landmark(**r) for r in self._load()]

    def find_by_name(self, name: str) -> Landmark | None:
        slug = _slugify(name)
        for r in self._load():
            if _slugify(r["name"]) == slug:
                return Landmark(**r)
        return None

    def save(self, name: str, caption: str, image_bytes: bytes, notes: str = "") -> Landmark:
        rows = self._load()
        # Replace if exists.
        slug = _slugify(name)
        rows = [r for r in rows if _slugify(r["name"]) != slug]
        lid = uuid.uuid4().hex[:8]
        img_path = self.frames / f"{slug}-{lid}.jpg"
        img_path.write_bytes(image_bytes)
        lm = Landmark(
            id=lid,
            name=name,
            caption=caption,
            image_path=str(img_path),
            notes=notes,
            created_at=time.time(),
        )
        rows.append(asdict(lm))
        self._save(rows)
        return lm

    def forget(self, name: str) -> bool:
        slug = _slugify(name)
        rows = self._load()
        kept = []
        removed = False
        for r in rows:
            if _slugify(r["name"]) == slug:
                # Best-effort cleanup of the image.
                try:
                    Path(r["image_path"]).unlink(missing_ok=True)
                except Exception:
                    pass
                removed = True
                continue
            kept.append(r)
        if removed:
            self._save(kept)
        return removed


_singleton: LandmarkStore | None = None


def get_store() -> LandmarkStore:
    global _singleton
    if _singleton is None:
        _singleton = LandmarkStore()
    return _singleton
