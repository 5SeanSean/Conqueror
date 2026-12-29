"""Everything the robot remembers, in one SQLite file (data/memory.db)."""
import re, sqlite3, time
import numpy as np

MAX_SAMPLES = 20
SCHEMA = """
CREATE TABLE IF NOT EXISTS people(id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE COLLATE NOCASE,
  created REAL NOT NULL, last_seen REAL, last_greeted REAL);
CREATE TABLE IF NOT EXISTS faces(id INTEGER PRIMARY KEY,
  person_id INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE, vec BLOB NOT NULL, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS facts(id INTEGER PRIMARY KEY, text TEXT NOT NULL,
  person_id INTEGER REFERENCES people(id) ON DELETE CASCADE, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, kind TEXT NOT NULL, text TEXT NOT NULL,
  person_id INTEGER REFERENCES people(id) ON DELETE CASCADE, created REAL NOT NULL);
"""
STOP = set("a an and are at be do does for from have he her his i in is it me my of on or our she that the their "
           "them they this to was we what when where which who will with you your about know remember tell".split())


def words(text):
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in STOP}


class Memory:
    def __init__(self, path):
        self.db = sqlite3.connect(str(path))
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA secure_delete=ON")   # "forget me" really erases
        self.db.executescript(SCHEMA)
        self._load_faces()

    def _load_faces(self):
        rows = self.db.execute("SELECT person_id, vec FROM faces").fetchall()
        self._owners = np.array([r["person_id"] for r in rows], dtype=int)
        self._vecs = (np.stack([np.frombuffer(r["vec"], np.float32) for r in rows])
                      if rows else np.zeros((0, 128), np.float32))

    # people
    def person(self, name):
        return self.db.execute("SELECT * FROM people WHERE name=?", (name.strip(),)).fetchone()

    def person_by_id(self, pid):
        return self.db.execute("SELECT * FROM people WHERE id=?", (pid,)).fetchone()

    def people(self):
        return self.db.execute("SELECT p.*, COUNT(f.id) AS samples FROM people p LEFT JOIN faces f "
                               "ON f.person_id=p.id GROUP BY p.id ORDER BY p.name").fetchall()

    def add_person(self, name):
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO people(name, created) VALUES(?,?)", (name.strip(), time.time()))
        return self.person(name)["id"]

    def add_face(self, pid, vec):
        vec = np.asarray(vec, np.float32).ravel()
        vec = vec / (np.linalg.norm(vec) + 1e-9)
        with self.db:
            self.db.execute("INSERT INTO faces(person_id, vec, created) VALUES(?,?,?)", (pid, vec.tobytes(), time.time()))
            rows = self.db.execute("SELECT id, vec FROM faces WHERE person_id=? ORDER BY id", (pid,)).fetchall()
            if len(rows) > MAX_SAMPLES:          # drop the sample most like the others
                m = np.stack([np.frombuffer(r["vec"], np.float32) for r in rows])
                sim = m @ m.T
                np.fill_diagonal(sim, -1)
                self.db.execute("DELETE FROM faces WHERE id=?", (rows[int(sim.max(1).argmax())]["id"],))
        self._load_faces()

    def match(self, vec):
        """Best match as (person_id, score, lead over the runner-up). Best sample per person counts."""
        if not len(self._owners):
            return None, 0.0, 0.0
        vec = np.asarray(vec, np.float32).ravel()
        scores = self._vecs @ (vec / (np.linalg.norm(vec) + 1e-9))
        best = sorted(((float(scores[self._owners == p].max()), int(p)) for p in set(self._owners.tolist())), reverse=True)
        lead = best[0][0] - best[1][0] if len(best) > 1 else 1.0
        return best[0][1], best[0][0], lead

    def forget_person(self, pid):
        with self.db:
            name = self.person_by_id(pid)["name"]
            pat = re.compile(rf"\b{re.escape(name)}\b", re.I)
            for table in ("facts", "events"):
                for r in self.db.execute(f"SELECT id, text FROM {table}").fetchall():
                    if pat.search(r["text"]):
                        self.db.execute(f"DELETE FROM {table} WHERE id=?", (r["id"],))
            self.db.execute("DELETE FROM people WHERE id=?", (pid,))
        self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        self._load_faces()

    def seen(self, pid, greeted=False):
        with self.db:
            self.db.execute("UPDATE people SET last_seen=? WHERE id=?", (time.time(), pid))
            if greeted:
                self.db.execute("UPDATE people SET last_greeted=? WHERE id=?", (time.time(), pid))

    # facts and events
    def add_fact(self, text, pid=None):
        with self.db:
            self.db.execute("INSERT INTO facts(text, person_id, created) VALUES(?,?,?)", (text.strip(), pid, time.time()))

    def facts(self):
        return self.db.execute("SELECT * FROM facts ORDER BY id DESC").fetchall()

    def forget_fact(self, fid):
        with self.db:
            self.db.execute("DELETE FROM facts WHERE id=?", (fid,))

    def search(self, query, pids=(), limit=6):
        """Facts sharing words with the query, plus facts about people in view. Newest wins ties."""
        q, scored = words(query), []
        for f in self.facts():
            s = 2 * len(q & words(f["text"])) + (1 if f["person_id"] in pids else 0)
            if s:
                scored.append((s, f["id"], f))
        return [f for _, _, f in sorted(scored, key=lambda x: x[:2], reverse=True)[:limit]]

    def event(self, kind, text, pid=None):
        with self.db:
            self.db.execute("INSERT INTO events(kind, text, person_id, created) VALUES(?,?,?,?)", (kind, text, pid, time.time()))
