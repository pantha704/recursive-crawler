"""The ledger is the deliverable: JSONL records plus a disposable FTS5 index.

The corpus is exhaust — pages can be deleted once extracted. The ledger must survive, and
every record must carry the URL that justifies it.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS rec (
    id TEXT PRIMARY KEY, category TEXT, statement TEXT, quote TEXT,
    source_url TEXT, method TEXT, ts TEXT
);
CREATE VIRTUAL TABLE IF NOT EXISTS rec_fts USING fts5(
    statement, quote, category, source_url,
    content='rec', content_rowid='rowid', tokenize='porter unicode61'
);
"""


def build(run_dir: str | Path) -> int:
    run = Path(run_dir)
    ledger = run / "ledger.jsonl"
    db_path = run / "ledger.db"
    if db_path.exists():
        db_path.unlink()
    db = sqlite3.connect(db_path)
    db.executescript(SCHEMA)
    n = 0
    if ledger.exists():
        for line in ledger.open():
            try:
                r = json.loads(line)
            except Exception:
                continue
            db.execute("INSERT OR REPLACE INTO rec VALUES(?,?,?,?,?,?,?)",
                       (r.get("id"), r.get("category"), r.get("statement"),
                        r.get("quote"), r.get("source_url"), r.get("method"), r.get("ts")))
            n += 1
    db.execute("INSERT INTO rec_fts(rec_fts) VALUES('rebuild')")
    db.commit()
    db.close()
    return n


def search(run_dir: str | Path, query: str, n: int = 10,
           category: str | None = None) -> list[dict]:
    run = Path(run_dir)
    db = sqlite3.connect(run / "ledger.db")
    sql = ("SELECT r.id, r.category, r.statement, r.source_url, r.method "
           "FROM rec_fts f JOIN rec r ON r.rowid = f.rowid WHERE rec_fts MATCH ?")
    args: list = [query]
    if category:
        sql += " AND r.category = ?"
        args.append(category)
    sql += " ORDER BY rank LIMIT ?"
    args.append(n)
    try:
        rows = db.execute(sql, args).fetchall()
    except sqlite3.OperationalError as e:
        db.close()
        raise SystemExit(f"bad query: {e}")
    db.close()
    return [{"id": a, "category": b, "statement": c, "source_url": d, "method": e}
            for a, b, c, d, e in rows]


def summary(run_dir: str | Path) -> dict:
    run = Path(run_dir)
    ledger = run / "ledger.jsonl"
    cats: dict[str, int] = {}
    total = 0
    urls: set[str] = set()
    if ledger.exists():
        for line in ledger.open():
            try:
                r = json.loads(line)
            except Exception:
                continue
            total += 1
            cats[r.get("category", "?")] = cats.get(r.get("category", "?"), 0) + 1
            if r.get("source_url"):
                urls.add(r["source_url"])
    return {"records": total, "categories": dict(sorted(cats.items(), key=lambda x: -x[1])),
            "distinct_sources": len(urls)}
