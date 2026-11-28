# Architecture

## Module map

```
rcf/
  store.py    frontier · dedupe guard · host & person productivity · round history
  fetch.py    http (stdlib urllib) · html→text · link & author extraction · relevance
  policy.py   the three gates · termination verdict · frontier scoring
  crawl.py    the round loop: claim → fetch → gate → expand → account → decide
  extract.py  chunking · category schema · heuristic and llm backends
  ledger.py   JSONL ledger + disposable FTS5 index
  cli.py      init · seed · crawl · status · extract · index · search · report
```

No external dependencies. Python ≥ 3.11 (for `tomllib`).

## Data model

```
queue(id, url, parent, depth, kind, status, score, ts, note)
  status  pending | working | done | dead | skipped
  kind    seed | link | person
  score   frontier priority, recomputed at enqueue from depth, host yield, anchor relevance
  note    why it ended — the failure catalogue depends on this column existing

seen(h, url, ts)        canonical-url hash — the dedupe guard, one row per url ever considered
bodies(h, url, ts)      body hash — loop closure at content level
hosts(host, seen, kept, dead, last_seen)
people(name, urls, host, seen, expanded, ts)
rounds(id, ts, pages, new_urls, kept, novel, mean_rel)
```

## Stage contracts

| Stage | Accepts | Emits | Fails how |
|---|---|---|---|
| `seed` | urls or a file of urls | frontier rows, canonicalised | reports how many were already seen |
| `claim` | n | up to n `pending` rows, best score first | empty list when frontier is dry |
| `fetch` | url | `Page(text, links, anchors, people)` | `Page.error` set; never raises |
| `page gate` | Page | keep / reject + reason | reason stored in `queue.note` |
| `expand` | Page + config | new frontier rows | dedupe guard absorbs repeats |
| `account` | round counters | `rounds` row | — |
| `terminate` | rounds + config | `Verdict(stop, reason, detail)` | pure function, unit-tested |
| `extract` | corpus files + categories | ledger records | per-chunk errors counted, not fatal |
| `index` | ledger.jsonl | FTS5 db | rebuildable from JSONL at any time |

## Why the ledger and the index are separate

`ledger.jsonl` is append-only, diffable, and survives any tool change. `ledger.db` is derived
and disposable — delete it and rebuild with `rcf index`. That separation is what lets you
archive the corpus and keep the knowledge.

## Frontend scoring

`next_depth_score(depth, host_yield, parent_rel, max_depth)` returns a priority:

```
(0.35 + 0.65·host_yield) · (0.3 + 0.7·parent_rel) · depth_decay
```

then multiplied at enqueue by `1 + 1.5·anchor_relevance`. Consequences:

- a page that yielded well gets its children promoted;
- a deep off-topic child of an off-topic page sinks to near-zero but is never dropped;
- an on-topic anchor can lift a deep link above a shallow generic one.

## Concurrency

v0.1 is sequential per process with a **per-host delay**. The honest reason: politeness
budgets are per host, and a naive thread pool serialises on the same lock anyway while
making rate-limit accounting harder. Scale out with **separate processes per seed cluster**,
each with its own run directory, then merge ledgers — that keeps dedupe local and avoids
shared-state bugs.

## Extension points

- **New extraction target shape** — change the record dict in `extract.py`; nothing else
  reads fields by position.
- **New fetch backend** (headless browser, proxy pool) — implement `fetch(url) -> Page` and
  swap the import in `crawl.py`.
- **New termination rule** — add a clause to `policy.termination()`. It is a pure function;
  add a test next to the others.
- **New expansion axis** (e.g. citation databases, conference proceedings) — enqueue in
  `Crawl.round()` alongside links and people, with a `kind` of its own.
