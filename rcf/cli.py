"""rcf — recursive crawler framework CLI.

    rcf init    --goal "..." --out ./run
    rcf seed    ./run urls.txt
    rcf crawl   ./run --max-pages 500
    rcf status  ./run
    rcf extract ./run --backend heuristic
    rcf index   ./run
    rcf search  ./run "query"
"""

from __future__ import annotations

import argparse
import json
import sys
import tomllib
from pathlib import Path

from . import ledger as L
from .crawl import Config, Crawl
from .extract import extract_run, load_categories
from .policy import termination
from .store import Store


def _load(run: Path) -> tuple[dict, Config]:
    cfg_path = run / "goal.toml"
    if not cfg_path.exists():
        raise SystemExit(f"no goal.toml in {run} — run `rcf init` first")
    raw = tomllib.loads(cfg_path.read_text())
    cfg = Config(
        goal=raw.get("goal", ""),
        terms=raw.get("terms", []),
        max_depth=int(raw.get("max_depth", 4)),
        max_pages=int(raw.get("max_pages", 500)),
        keep_corpus=bool(raw.get("keep_corpus", True)),
        min_page_chars=int(raw.get("min_page_chars", 500)),
        per_page_link_cap=int(raw.get("per_page_link_cap", 120)),
        follow_people=bool(raw.get("follow_people", True)),
        host_delay=float(raw.get("host_delay", 1.0)),
        user_agent=str(raw.get("user_agent", "")),
    )
    return raw, cfg


def cmd_init(a) -> int:
    run = Path(a.out)
    run.mkdir(parents=True, exist_ok=True)
    terms = [t.strip() for t in (a.terms or "").split(",") if t.strip()]
    if not terms:
        import re
        terms = sorted({w.lower() for w in re.findall(r"[a-zA-Z]{4,}", a.goal)})[:12]
    cats = [c.strip() for c in (a.categories or "general").split(",") if c.strip()]
    lines = [f'goal = {json.dumps(a.goal)}',
             f'terms = {json.dumps(terms)}',
             f'max_depth = {a.max_depth}',
             f'max_pages = {a.max_pages}',
             'per_page_link_cap = 120',
             'follow_people = true',
             'host_delay = 1.0',
             'keep_corpus = true',
             'min_page_chars = 500', '']
    for c in cats:
        lines += ["[[categories]]",
                  f'name = {json.dumps(c)}',
                  f'description = {json.dumps("")}',
                  f'terms = {json.dumps([c.replace("_", " ")])}', '']
    (run / "goal.toml").write_text("\n".join(lines))
    Store(run / "frontier.db").close()
    print(f"initialised {run}\n  goal       {a.goal}\n  terms      {', '.join(terms[:8])}"
          f"\n  categories {', '.join(cats)}\n\nnext: rcf seed {run} <urls.txt>")
    return 0


def cmd_seed(a) -> int:
    run = Path(a.run)
    _raw, cfg = _load(run)
    urls: list[str] = []
    for src in a.sources:
        p = Path(src)
        if p.exists():
            urls += [l.strip() for l in p.read_text().splitlines()
                     if l.strip().startswith("http")]
        elif src.startswith("http"):
            urls.append(src)
        else:
            print(f"skip (not a file or url): {src}", file=sys.stderr)
    c = Crawl(run, cfg)
    n = c.seed(urls)
    st = c.store.stats()
    print(f"seeded {n} new urls ({len(urls)} given) · pending {st.pending}")
    return 0


def cmd_crawl(a) -> int:
    run = Path(a.run)
    _raw, cfg = _load(run)
    if a.max_pages:
        cfg.max_pages = a.max_pages
    c = Crawl(run, cfg)
    stuck = c.store.requeue_stuck()
    if stuck:
        print(f"requeued {stuck} urls left in 'working' by a previous run")
    res = c.run_until(max_rounds=a.max_rounds, batch=a.batch)
    print(f"\nstopped: {res['reason']}"
          + (f" — {res.get('detail','')}" if res.get("detail") else ""))
    print(f"rounds {res['rounds']} · {res['seconds']}s")
    print(json.dumps(res["stats"], indent=2))
    return 0


def cmd_status(a) -> int:
    run = Path(a.run)
    _raw, cfg = _load(run)
    s = Store(run / "frontier.db")
    st = s.stats()
    rounds = s.recent_rounds(8)
    print(f"goal        {cfg.goal}")
    print(f"frontier    pending {st.pending:,} · done {st.done:,} · dead {st.dead:,}")
    print(f"seen urls   {st.seen:,} · hosts {st.hosts:,} · people {st.people:,}")
    v = termination(pending=st.pending, pages_done=st.done + st.dead,
                    max_pages=cfg.max_pages, rounds=rounds)
    print(f"termination {v}")
    if rounds:
        print("\nrecent rounds (newest first):  pages  new_urls  kept  novel_chars  rel")
        for pages, new, kept, novel, rel in rounds:
            print(f"                              {pages:6} {new:9} {kept:5} {novel:12,} {rel:5.2f}")
    s.close()
    return 0


def cmd_extract(a) -> int:
    run = Path(a.run)
    raw, _cfg = _load(run)
    cats = load_categories(raw.get("categories", ["general"]))
    stats = extract_run(run, goal=raw.get("goal", ""), categories=cats,
                        backend=a.backend, limit=a.limit)
    print(json.dumps(stats, indent=2))
    if a.backend == "heuristic":
        print("\nnote: heuristic backend is deterministic and offline; use --backend llm "
              "with RCF_API_KEY for higher recall")
    return 0


def cmd_index(a) -> int:
    n = L.build(a.run)
    print(f"indexed {n:,} records -> {Path(a.run) / 'ledger.db'}")
    return 0


def cmd_search(a) -> int:
    rows = L.search(a.run, a.query, a.n, a.category)
    if not rows:
        print("no matches")
        return 0
    for r in rows:
        print(f"\n[{r['category']}] {r['statement'][:220]}")
        print(f"  {r['source_url']}")
    return 0


def cmd_report(a) -> int:
    s = L.summary(a.run)
    print(f"records {s['records']:,} · distinct sources {s['distinct_sources']:,}")
    if s["categories"]:
        print("\nby category:")
        for c, n in s["categories"].items():
            print(f"  {c:28} {n:,}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="rcf", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("init", help="create a run directory from a goal")
    p.add_argument("--goal", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--terms", default="", help="comma separated; default derived from goal")
    p.add_argument("--categories", default="general", help="comma separated category names")
    p.add_argument("--max-depth", type=int, default=4)
    p.add_argument("--max-pages", type=int, default=500)
    p.set_defaults(fn=cmd_init)

    p = sub.add_parser("seed", help="enqueue seed urls")
    p.add_argument("run")
    p.add_argument("sources", nargs="+", help="urls or a file of urls (one per line)")
    p.set_defaults(fn=cmd_seed)

    p = sub.add_parser("crawl", help="run the crawl loop until termination")
    p.add_argument("run")
    p.add_argument("--max-pages", type=int, default=None)
    p.add_argument("--batch", type=int, default=20)
    p.add_argument("--max-rounds", type=int, default=200)
    p.set_defaults(fn=cmd_crawl)

    p = sub.add_parser("status", help="frontier health and yield curve")
    p.add_argument("run")
    p.set_defaults(fn=cmd_status)

    p = sub.add_parser("extract", help="turn corpus into categorised records")
    p.add_argument("run")
    p.add_argument("--backend", choices=["heuristic", "llm"], default="heuristic")
    p.add_argument("--limit", type=int, default=None)
    p.set_defaults(fn=cmd_extract)

    p = sub.add_parser("index", help="(re)build the search index")
    p.add_argument("run")
    p.set_defaults(fn=cmd_index)

    p = sub.add_parser("search", help="query the ledger")
    p.add_argument("run")
    p.add_argument("query")
    p.add_argument("--n", type=int, default=10)
    p.add_argument("--category", default=None)
    p.set_defaults(fn=cmd_search)

    p = sub.add_parser("report", help="ledger summary")
    p.add_argument("run")
    p.set_defaults(fn=cmd_report)

    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    raise SystemExit(main())
