"""Goal-driven extraction: turn crawled pages into categorised, cited records.

The categories are not code — they come from the goal config. Two backends:

* ``heuristic``  — deterministic, dependency-free, no model. Extracts sentences that actually
  contain goal terms. Lower recall, zero cost, and it is what makes the pipeline testable and
  runnable offline.
* ``llm``        — posts a chunk plus the category schema to any OpenAI-compatible endpoint
  (``RCF_API_KEY`` / ``RCF_BASE_URL`` / ``RCF_MODEL``). Higher recall, needs a key.

Both emit the same record shape, so downstream code never cares which ran.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from .policy import chunk_gate


@dataclass
class Category:
    name: str
    description: str = ""
    terms: list[str] = field(default_factory=list)


def load_categories(raw: list[dict]) -> list[Category]:
    out = []
    for c in raw:
        if isinstance(c, str):
            out.append(Category(name=c, terms=[c.replace("_", " ")]))
        else:
            out.append(Category(name=c["name"], description=c.get("description", ""),
                                terms=c.get("terms", [c["name"].replace("_", " ")])))
    return out


def chunk(text: str, size: int = 4000) -> list[str]:
    sents = re.split(r"(?<=[.!?])\s+", text)
    out, cur, ln = [], [], 0
    for s in sents:
        if ln + len(s) > size and cur:
            out.append(" ".join(cur))
            cur, ln = [], 0
        cur.append(s)
        ln += len(s) + 1
    if cur:
        out.append(" ".join(cur))
    chunks = []
    for c in out:
        ok, _why = chunk_gate(c)
        if ok:
            chunks.append(c)
    return chunks[:40]


# ---------------------------------------------------------------- heuristic

REF_MARK = re.compile(r"\[\s*\d+\s*\]|\[\s*(?:citation needed|edit|note \d+)\s*\]", re.I)


def clean(s: str) -> str:
    """Strip reference markers and stray whitespace that survive html->text conversion."""
    s = REF_MARK.sub(" ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _heuristic(ch, cats: list[Category], goal_terms: set[str]) -> list[dict]:
    picks = []
    for sent in re.split(r"(?<=[.!?])\s+", ch):
        s = clean(sent)
        if not (40 <= len(s) <= 600):
            continue
        low = s.lower()
        hit = None
        for c in cats:
            if any(t.lower() in low for t in c.terms):
                hit = c
                break
        if hit is None:
            if sum(1 for t in goal_terms if t in low) < 2:
                continue
            hit = Category(name="general")
        picks.append({"category": hit.name, "statement": s})
        if len(picks) >= 6:
            break
    return picks


# ---------------------------------------------------------------------- llm

PROMPT = """You are extracting knowledge for this goal: {goal}

Categories (name — description):
{cats}

Return ONLY a JSON array. Each element:
{{"category": "<one of the category names>", "statement": "<one atomic, self-contained claim>",
  "quote": "<the exact sentence from the text that supports it>"}}

Rules:
- One claim per element. No compound statements.
- The statement must stand alone without the surrounding text.
- Quote must be verbatim from the text below.
- If nothing belongs to a category, return [].
- No preamble, no markdown fences.

TEXT:
{text}"""


def _llm(ch: str, cats: list[Category], goal: str) -> list[dict]:
    key = os.environ.get("RCF_API_KEY")
    if not key:
        raise RuntimeError("RCF_API_KEY not set (use --backend heuristic for offline runs)")
    base = os.environ.get("RCF_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    model = os.environ.get("RCF_MODEL", "gpt-4o-mini")
    schema = "\n".join(f"- {c.name} — {c.description}" for c in cats)
    body = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": PROMPT.format(
            goal=goal, cats=schema, text=ch[:12000])}],
        "temperature": 0,
    }).encode()
    req = urllib.request.Request(f"{base}/chat/completions", data=body, headers={
        "Content-Type": "application/json", "Authorization": f"Bearer {key}"})
    with urllib.request.urlopen(req, timeout=120) as r:
        data = json.loads(r.read())
    txt = data["choices"][0]["message"]["content"].strip()
    txt = re.sub(r"^```(?:json)?|```$", "", txt, flags=re.M).strip()
    try:
        rows = json.loads(txt)
    except Exception:
        return []
    out = []
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict) and row.get("statement"):
            out.append({"category": str(row.get("category", "general"))[:60],
                        "statement": str(row["statement"])[:800],
                        "quote": str(row.get("quote", ""))[:600]})
    return out


# --------------------------------------------------------------------- main

def extract_run(run_dir: str | Path, *, goal: str, categories: list[Category],
                backend: str = "heuristic", limit: int | None = None) -> dict:
    run = Path(run_dir)
    corpus = run / "corpus"
    ledger = run / "ledger.jsonl"
    done = set()
    if ledger.exists():
        for line in ledger.open():
            try:
                done.add(json.loads(line)["source_url"])
            except Exception:
                pass

    goal_terms = {t.lower() for t in re.findall(r"[a-zA-Z]{4,}", goal)}
    pages = sorted(corpus.glob("*.md"))
    stats = {"pages": 0, "skipped": 0, "chunks": 0, "records": 0, "errors": 0}
    n = 0

    with ledger.open("a") as out:
        for p in pages:
            if limit and n >= limit:
                break
            raw = p.read_text(errors="ignore")
            head, _, text = raw.partition("\n\n")
            url = ""
            for line in head.splitlines():
                if line.startswith("url: "):
                    url = line[5:].strip()
            if not url or url in done:
                stats["skipped"] += 1
                continue
            stats["pages"] += 1
            n += 1
            for ch in chunk(text):
                stats["chunks"] += 1
                try:
                    rows = (_llm(ch, categories, goal) if backend == "llm"
                            else _heuristic(ch, categories, goal_terms))
                except Exception:
                    stats["errors"] += 1
                    continue
                for row in rows:
                    rec = {"id": f"r{int(time.time() * 1000) % 10**12}{stats['records']:04d}",
                           "category": row["category"], "statement": row["statement"],
                           "quote": row.get("quote", ""), "source_url": url,
                           "method": backend, "ts": time.strftime("%Y-%m-%dT%H:%M:%S")}
                    out.write(json.dumps(rec, ensure_ascii=False) + "\n")
                    stats["records"] += 1
    return stats
