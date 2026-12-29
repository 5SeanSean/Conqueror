"""Keeps the same ID on a person between messages, for phone apps that don't send IDs."""


def clean(raw):
    """Validate one person from the phone. All numbers are 0..1 of the upright image, origin top left."""
    try:
        p = {k: float(raw[k]) for k in ("cx", "cy", "w", "h")}
    except (KeyError, TypeError, ValueError):
        return None
    if not all(-0.5 <= v <= 1.5 for v in p.values()) or p["w"] <= 0 or p["h"] <= 0:
        return None
    if type(raw.get("id")) is int:
        p["id"] = raw["id"]
    p["label"] = str(raw.get("label") or "person")[:30]
    p["held"] = raw.get("held") is True       # the phone is guessing: it lost sight a moment ago
    return p


class Tracker:
    def __init__(self, max_jump=0.18, keep_s=1.5):
        self.max_jump, self.keep_s = max_jump, keep_s
        self.tracks, self.next_id = {}, 1

    def _pairs(self, people):
        pairs = []
        for i, p in enumerate(people):
            for tid, (t, _) in self.tracks.items():
                if p.get("label") != t.get("label"):
                    continue
                d = ((p["cx"] - t["cx"]) ** 2 + (p["cy"] - t["cy"]) ** 2) ** 0.5 + 0.5 * abs(p["h"] - t["h"])
                if d <= self.max_jump:
                    pairs.append((d, i, tid))
        used_i, used_t, out = set(), set(), {}
        for _, i, tid in sorted(pairs):
            if i not in used_i and tid not in used_t:
                used_i.add(i); used_t.add(tid); out[i] = tid
        return out

    def label(self, people):
        """IDs for boxes from a still image, without changing the tracks."""
        if all("id" in p for p in people):
            return people
        m = self._pairs(people)
        return [{**p, "id": m[i]} for i, p in enumerate(people) if i in m]

    def update(self, people, now):
        if people and all("id" in p for p in people):
            for p in people:
                self.tracks[p["id"]] = (p, now)
        else:
            m = self._pairs(people)
            for i, p in enumerate(people):
                p["id"] = m.get(i)
                if p["id"] is None:
                    p["id"], self.next_id = self.next_id, self.next_id + 1
                self.tracks[p["id"]] = (p, now)
        self.tracks = {k: v for k, v in self.tracks.items() if now - v[1] <= self.keep_s}
        return people
