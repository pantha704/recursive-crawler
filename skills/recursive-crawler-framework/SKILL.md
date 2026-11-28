---
name: recursive-crawler-framework
description: Design and build a goal-driven recursive crawler that expands link-to-link and person-to-person until it converges, then extracts into user-defined categories.
---

# Recursive Crawler Framework

A general framework for **exploratory knowledge harvesting from any field**: give it a goal
and a few seeds, and it walks outward — links to links, people to people — until the frontier
closes (anymore crawling returns nothing new) or the terrain runs dry (relevant material per
page falls to zero). Whatever it finds is then extracted into the categories *you* declared.

It is not a site scraper and not a sitemap follower. It is a **search process** that treats
the web as a graph and stops when the graph stops paying.

## The one invariant

> **Crawl until new relevant material per page approaches zero — and prove it with numbers,
> not vibes.**

Every termination decision must be justified by a measured yield curve. "I think we have
enough" is not a stopping condition. "The last 200 pages produced 0.3% novel claims across
two hops, and the frontier's mean relevance score fell below 0.1" is.

## What makes it recursive rather than merely deep

Depth alone is a loop that dies of exhaustion. Three mechanisms make it converge:

1. **Loop closure** — the dedupe guard holds a hash of every URL *and* every page body ever
   seen. When an expansion round adds zero unseen nodes, that branch is closed permanently.
2. **Sparsity termination** — yield is tracked per hop. When a hop produces less than a
   configurable fraction of the previous hop's novel material, the branch is judged played out.
3. **Host and person productivity** — every host and every author is scored on how much
   usable material it has produced. Hosts that consume budget without yielding are dropped;
   hosts and people that yield are expanded first. Effort follows evidence.

## Two expansion axes

| Axis | What it follows | Why it matters |
|---|---|---|
| **Link to link** | outbound citations, references, "further reading", canonical sources | finds the corpus an author considers authoritative |
| **Person to person** | authors, maintainers, cited researchers, co-authors, conference speakers | finds the *next* corpus, which link-following alone cannot reach — people publish in places they don't link to |

Person expansion is the higher-leverage axis and the harder one. A field's literature clusters
around a few dozen people; following them crosses clusters that links never bridge.

## The stages

```
seed → frontier → page gate → fetch → parse (links + people) → chunk gate
     → extraction (goal-driven categories) → claim gate → ledger → index
                          ↓
                 yield accounting → termination decision → back to frontier
```

Each stage has a contract: what it accepts, what it emits, and how it can fail loudly.

## Quick start

```bash
pip install -e .
rcf init --goal "perovskite solar cell stability" --out ./run
rcf seed ./run seeds.txt
rcf crawl ./run --max-pages 500
rcf status ./run             # yield curve, frontier health, termination forecast
rcf extract ./run
rcf search ./run "degradation mechanism"
```

## Documentation

- `docs/ARCHITECTURE.md` — components, data model, stage contracts
- `docs/TERMINATION.md` — the yield math, in full
- `docs/GATES.md` — the three gates and how to tune them
- `docs/WRITING_A_GOAL.md` — turning a research question into a config
- `docs/FAILURES.md` — what breaks and what it looks like first

## Design principles

- **The ledger is the deliverable, the corpus is exhaust.** Raw pages can be deleted once
  their claims are extracted; the ledger must survive.
- **Every claim cites an openable source.** A claim without provenance is a rumour.
- **Extraction is goal-shaped.** Categories come from config, not from code.
- **Quarantine, never silently drop.** Rejected items go to a quarantine ledger with a reason.
- **Measured ceilings.** Concurrency, depth, and budget are set by measurement, then respected.
