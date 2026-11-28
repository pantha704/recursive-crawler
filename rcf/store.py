"""Frontier, dedupe guard, host/person productivity and run statistics.

Everything the crawler remembers lives here: what it has seen, what it still owes itself,
which hosts and people have earned more budget, and how much each round actually produced.
That last table is what makes termination a measurement instead of a decision.
"""

from __future__ import annotations

import hashlib
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

SCHEMA = """
PRAGMA journal_mode=WAL;

-- the frontier: every url we still owe a visit, or have visited
CREATE TABLE IF NOT EXISTS queue (
    id      INTEGER PRIMARY KEY,
    url     TEXT NOT NULL UNIQUE,
    parent  TEXT,
    depth   INTEGER NOT NULL DEFAULT 0,
    kind    TEXT NOT NULL DEFAULT 'link',   -- link | person | seed
    status  TEXT NOT NULL DEFAULT 'pending',
    score   REAL NOT NULL DEFAULT 1.0,
    ts      REAL NOT NULL DEFAULT 0,
    note    TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ix_queue_status ON queue(status, score DESC, depth ASC);
CREATE INDEX IF NOT EXISTS ix_queue_depth  ON queue(depth);

-- dedupe guard: canonical-url hashes. Constant memory, one row per url ever considered.
CREATE TABLE IF NOT EXISTS seen (
    h   TEXT PRIMARY KEY,
    url TEXT NOT NULL,
    ts  REAL NOT NULL
);

-- content hashes: loop closure. A page whose body we already have is not new information.
CREATE TABLE IF NOT EXISTS bodies (
    h   TEXT PRIMARY KEY,
    url TEXT NOT NULL,
    ts  REAL NOT NULL
);

-- hosts earn their place
CREATE TABLE IF NOT EXISTS hosts (
    host      TEXT PRIMARY KEY,
    seen      INTEGER NOT NULL DEFAULT 0,
    kept      INTEGER NOT NULL DEFAULT 0,
    dead      INTEGER NOT NULL DEFAULT 0,
    last_seen REAL    NOT NULL DEFAULT 0
);

-- people are the second expansion axis
CREATE TABLE IF NOT EXISTS people (
    name      TEXT PRIMARY KEY,
    urls      TEXT NOT NULL DEFAULT '[]',
    host      TEXT,
    seen      INTEGER NOT NULL DEFAULT 0,
    expanded  INTEGER NOT NULL DEFAULT 0,
    ts        REAL NOT NULL DEFAULT 0
);

-- one row per crawl round: the yield curve termination reads
CREATE TABLE IF NOT EXISTS rounds (
    id       INTEGER PRIMARY KEY,
    ts       REAL NOT NULL,
    pages    INTEGER NOT NULL DEFAULT 0,
    new_urls INTEGER NOT NULL DEFAULT 0,
    kept     INTEGER NOT NULL DEFAULT 0,
    novel    INTEGER NOT NULL DEFAULT 0,
    mean_rel REAL NOT NULL DEFAULT 0
);
"""


def canon(url: str) -> str:
    """Canonicalise a url so trivial variants don't defeat the dedupe guard.

    Drops the fragment, normalises scheme/host case, default ports, a trailing slash,
    and a leading 'www.'  Tracking parameters are NOT stripped — that is a policy decision
    (a different query string can be a different page) and belongs to the caller.
    """
    from urllib.parse import urlsplit, urlunsplit

    p = urlsplit(url.strip())
    scheme = (p.scheme or "https").lower()
    host = (p.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    port = p.port
    netloc = host if port in (None, 80, 443) else f"{host}:{port}"
    path = p.path or "/"
    if len(path) > 1 and path.endswith("/"):
        path = path[:-1]
    return urlunsplit((scheme, netloc, path, p.query, ""))


def h_of(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8", "ignore")).hexdigest()[:20]


def host_of(url: str) -> str:
    from urllib.parse import urlsplit

    return (urlsplit(url).hostname or "").lower().lstrip("www.")[:200]


@dataclass
class Stats:
    pending: int
    done: int
    dead: int
    seen: int
    hosts: int
    people: int
    rounds: int
    last_novel: int
    last_pages: int


class Store:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, timeout=30)
        self.db.executescript(SCHEMA)
        # forward-compatible: older run dirs predate the note column
        cols = {r[1] for r in self.db.execute("pragma table_info(queue)")}
        if "note" not in cols:
            self.db.execute("ALTER TABLE queue ADD COLUMN note TEXT NOT NULL DEFAULT ''")
        self.db.commit()

    def close(self) -> None:
        self.db.close()

    # ---- frontier -------------------------------------------------------
    def push(self, url: str, parent: str | None, depth: int, kind: str = "link",
             score: float = 1.0) -> bool:
        """Enqueue unless already seen. Returns True if this url is new to the frontier."""
        c = canon(url)
        h = h_of(c)
        cur = self.db.execute("SELECT 1 FROM seen WHERE h=?", (h,))
        if cur.fetchone():
            return False
        self.db.execute("INSERT INTO seen(h,url,ts) VALUES(?,?,?)", (h, c, time.time()))
        try:
            self.db.execute(
                "INSERT INTO queue(url,parent,depth,kind,status,score,ts) VALUES(?,?,?,?, 'pending',?,0)",
                (c, canon(parent) if parent else None, depth, kind, score))
        except sqlite3.IntegrityError:
            pass
        return True

    def claim(self, n: int) -> list[tuple]:
        """Take up to n pending urls, best score first. Atomic under WAL."""
        rows = self.db.execute(
            "SELECT id,url,depth,kind FROM queue WHERE status='pending' "
            "ORDER BY score DESC, depth ASC LIMIT ?", (n,)).fetchall()
        for r in rows:
            self.db.execute("UPDATE queue SET status='working' WHERE id=?", (r[0],))
        self.db.commit()
        return rows

    def finish(self, qid: int, status: str, note: str = "") -> None:
        self.db.execute("UPDATE queue SET status=?, ts=?, note=? WHERE id=?",
                        (status, time.time(), note[:200], qid))

    def requeue_stuck(self) -> int:
        """Rows left 'working' by a crash would otherwise never be retried."""
        cur = self.db.execute("UPDATE queue SET status='pending' WHERE status='working'")
        self.db.commit()
        return cur.rowcount

    # ---- dedupe ---------------------------------------------------------
    def body_seen(self, body_hash: str) -> bool:
        return bool(self.db.execute("SELECT 1 FROM bodies WHERE h=?", (body_hash,)).fetchone())

    def remember_body(self, body_hash: str, url: str) -> None:
        self.db.execute("INSERT OR IGNORE INTO bodies(h,url,ts) VALUES(?,?,?)",
                        (body_hash, canon(url), time.time()))

    # ---- productivity ---------------------------------------------------
    def host_hit(self, host: str, kept: bool) -> None:
        self.db.execute(
            "INSERT INTO hosts(host,seen,kept,dead,last_seen) VALUES(?,1,?,0,?) "
            "ON CONFLICT(host) DO UPDATE SET seen=seen+1, kept=kept+?, last_seen=excluded.last_seen",
            (host, 1 if kept else 0, time.time(), 1 if kept else 0))

    def failure_reasons(self, n: int = 10) -> list[tuple[str, int]]:
        return self.db.execute(
            "SELECT note, count(*) FROM queue WHERE status IN ('dead','skipped') "
            "AND note != '' GROUP BY note ORDER BY 2 DESC LIMIT ?", (n,)).fetchall()

    def host_dead(self, host: str) -> None:
        self.db.execute(
            "INSERT INTO hosts(host,seen,kept,dead,last_seen) VALUES(?,0,0,1,?) "
            "ON CONFLICT(host) DO UPDATE SET dead=dead+1, last_seen=excluded.last_seen",
            (host, time.time()))

    def host_score(self, host: str) -> float:
        row = self.db.execute("SELECT seen,kept,dead FROM hosts WHERE host=?", (host,)).fetchone()
        if not row:
            return 1.0
        seen, kept, dead = row
        if seen == 0:
            return 1.0
        if dead >= 3 and kept == 0:
            return 0.0
        return round(kept / max(seen, 1), 4)

    def hosts_to_avoid(self, min_seen: int = 8, max_yield: float = 0.02) -> set[str]:
        rows = self.db.execute(
            "SELECT host FROM hosts WHERE seen>=? AND (CAST(kept AS REAL)/seen) <= ?",
            (min_seen, max_yield)).fetchall()
        return {r[0] for r in rows}

    def person_hit(self, name: str, url: str, host: str) -> None:
        import json

        name = name.strip()[:120]
        if not name:
            return
        row = self.db.execute("SELECT urls FROM people WHERE name=?", (name,)).fetchone()
        urls = set(json.loads(row[0])) if row else set()
        urls.add(canon(url))
        self.db.execute(
            "INSERT INTO people(name,urls,host,seen,expanded,ts) VALUES(?,?,?,1,0,?) "
            "ON CONFLICT(name) DO UPDATE SET urls=?, seen=seen+1, ts=excluded.ts",
            (name, json.dumps(sorted(urls)[:20]), host, time.time(), json.dumps(sorted(urls)[:20])))

    def people_unexpanded(self, limit: int = 20) -> list[tuple[str, str]]:
        return self.db.execute(
            "SELECT name, host FROM people WHERE expanded=0 AND seen>=1 "
            "ORDER BY seen DESC LIMIT ?", (limit,)).fetchall()

    def mark_person_expanded(self, name: str) -> None:
        self.db.execute("UPDATE people SET expanded=1 WHERE name=?", (name,))

    # ---- rounds ---------------------------------------------------------
    def round(self, pages: int, new_urls: int, kept: int, novel: int, mean_rel: float) -> None:
        self.db.execute(
            "INSERT INTO rounds(ts,pages,new_urls,kept,novel,mean_rel) VALUES(?,?,?,?,?,?)",
            (time.time(), pages, new_urls, kept, novel, mean_rel))
        self.db.commit()

    def recent_rounds(self, n: int = 5) -> list[tuple]:
        return self.db.execute(
            "SELECT pages,new_urls,kept,novel,mean_rel FROM rounds ORDER BY id DESC LIMIT ?",
            (n,)).fetchall()

    def commit(self) -> None:
        self.db.commit()

    def stats(self) -> Stats:
        q = lambda s: self.db.execute(s).fetchone()[0]
        last = self.recent_rounds(1)
        return Stats(
            pending=q("SELECT count(*) FROM queue WHERE status='pending'"),
            done=q("SELECT count(*) FROM queue WHERE status='done'"),
            dead=q("SELECT count(*) FROM queue WHERE status='dead'"),
            seen=q("SELECT count(*) FROM seen"),
            hosts=q("SELECT count(*) FROM hosts"),
            people=q("SELECT count(*) FROM people"),
            rounds=q("SELECT count(*) FROM rounds"),
            last_novel=last[0][3] if last else 0,
            last_pages=last[0][0] if last else 0,
        )
