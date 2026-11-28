# Recursive Crawler Framework

**Give it a goal and a few seeds. It walks outward — links to links, people to people —
until the graph stops paying, then turns what it found into categorised, cited records.**

Not a scraper, not a sitemap follower. It is a *search process* that treats the web as a
graph, expands along two axes, and **stops on measured evidence** rather than on a page
count.

```
seeds → frontier → page gate → fetch → parse ─┬─→ links  (depth+1, anchor-ranked)
                                              └─→ people (bridge to other clusters)
                        ↓
              corpus → chunk gate → extraction → categories you declared
                        ↓
                 yield accounting → termination verdict → back to frontier
```

## Why recursive, and why it stops

A deep crawler dies of exhaustion: the web is infinite and every page adds more links than
it resolves. Three mechanisms make this converge instead:

| Mechanism | What it measures | When a branch closes |
|---|---|---|
| **Loop closure** | URL + body hashes already seen | an expansion round adds zero unseen nodes |
| **Sparsity** | novel material per round vs best round | yield falls below a ratio of its own peak |
| **Productivity** | kept pages per host, per person | hosts that consume budget without yielding sink |

Every stop is a number, printed in the log, and the verdict names which rule fired.

## Two expansion axes

- **Link to link** — outbound citations and references, ranked by *anchor text* relevance
  rather than document order. On a Wikipedia article the first 120 links are sidebar and
  policy pages; the article's actual sources are further down. Anchor ranking is the
  difference between a frontier full of chrome and one full of substance.
- **Person to person** — authors, `rel="author"`, `meta name="author"`, article bylines.
  People publish in places they don't link to, so this axis crosses clusters that link
  following never bridges.

## Quick start

```bash
pip install -e .

rcf init  --goal "perovskite solar cell stability" \
          --out ./run --categories mechanism,degradation,methods --max-pages 300

rcf seed  ./run seeds.txt          # one url per line, or pass urls directly
rcf crawl ./run                    # runs until a termination rule fires
rcf status ./run                   # yield curve + forecast
rcf extract ./run                  # heuristic (offline) or --backend llm
rcf index ./run
rcf search ./run "ion migration"
```

Real output from a small run (20-page budget, depth 2):

```
[000] pages=  3 new=  97 kept=  1 rel=1.00 | pending=   97 | CONTINUE — warming up
[001] pages=  7 new=  65 kept=  6 rel=1.00 | pending=  154 | CONTINUE — warming up
[002] pages=  7 new=  51 kept=  6 rel=0.89 | pending=  197 | CONTINUE — converging
[003] pages=  7 new=  31 kept=  5 rel=0.62 | pending=  225 | STOP — page budget reached

done 18 · dead 5 · kept-rate 78%
121 chunks → 163 records across 4 categories, 13 distinct sources
```

## Configuration is the goal

`goal.toml` is the only thing that changes between fields of study. Categories are data,
not code — the extractor reads them and emits whatever you declared.

```toml
goal  = "sourdough fermentation microbiology"
terms = ["fermentation", "microbiology", "sourdough"]

max_depth = 4
max_pages = 500
host_delay = 1.0          # seconds between requests to one host
follow_people = true

[[categories]]
name = "mechanism"
terms = ["enzyme", "acidification", "proteolysis"]

[[categories]]
name = "organisms"
terms = ["lactobacillus", "yeast", "firmicutes"]
```

See `config/example-goal.toml`.

## Extraction backends

| Backend | Needs | Character |
|---|---|---|
| `heuristic` (default) | nothing — stdlib only | deterministic, offline, sentence-level; the pipeline is fully testable without a model |
| `llm` | `RCF_API_KEY`, optional `RCF_BASE_URL` / `RCF_MODEL` | higher recall, atomic claims, verbatim quotes |

Both emit identical record shapes: `{id, category, statement, quote, source_url, method, ts}`.

## What it stores

```
run/
  goal.toml        the question
  frontier.db      queue · seen urls · body hashes · host stats · people · round history
  corpus/          fetched pages (optional, deletable after extraction)
  ledger.jsonl     the deliverable — every record cites its source
  ledger.db        disposable FTS5 index over the ledger
```

**The ledger is the deliverable, the corpus is exhaust.** Delete `corpus/` once extracted;
never delete `ledger.jsonl`.

## Requirements

### Core — nothing

Python **3.11+** (for `tomllib`). The whole framework is standard library: `urllib` for
fetching, `html.parser` for text, `sqlite3` for the frontier, `unittest` for tests. No pip
dependencies, no API keys, no browser. It runs offline against any http server.

### Optional — model-backed extraction

The `heuristic` backend needs nothing. For higher recall, point the `llm` backend at any
OpenAI-compatible endpoint:

```bash
export RCF_API_KEY=...                       # required for --backend llm
export RCF_BASE_URL=https://api.openai.com/v1 # optional, any compatible gateway
export RCF_MODEL=gpt-4o-mini                  # optional
rcf extract ./run --backend llm
```

### Optional — JavaScript-rendered pages

The stdlib fetcher returns **thin text** for single-page apps; those pages hit the page gate
as `thin (N chars)` and are recorded as such, not silently lost. Roughly a fifth of the
public web needs a real browser, so for those corpora wire one into the fetch stage.

**Plain Playwright:**

```bash
pip install playwright
playwright install chromium     # MUST match the installed playwright version
```

**CloakBrowser** — a stealth Chromium build for sites that fingerprint headless browsers.
It ships a patched Chromium plus a Playwright shim:

```bash
# install per its own instructions, then verify:
~/.cloakbrowser/chromium-*/chrome --version     # e.g. Chromium 146.0.7680.177

# point Playwright at it as an executable instead of its bundled build
python -c "from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    b = p.chromium.launch(executable_path='$HOME/.cloakbrowser/chromium-146.0.7680.177.5/chrome')
    print(b.version); b.close()"
```

Then implement the fetch contract against it — nothing else in the framework changes:

```python
from playwright.sync_api import sync_playwright
from rcf.fetch import _page          # reuse the same html->text parser

CHROME = "/home/you/.cloakbrowser/chromium-146.0.7680.177.5/chrome"

def fetch(url, timeout=30, **_):
    with sync_playwright() as p:
        b = p.chromium.launch(executable_path=CHROME, headless=True)
        pg = b.new_page()
        try:
            # networkidle, NOT domcontentloaded: an SPA's body is empty at DOMContentLoaded
            r = pg.goto(url, timeout=timeout * 1000, wait_until="networkidle")
        except Exception:
            r = None            # long-polling pages never go idle; keep what rendered
        pg.wait_for_timeout(1500)
        html = pg.content()
        b.close()
    return _page(url, r.status if r else 0, html)
```

**Measured, on the same page, three ways:**

```
stdlib urllib           44 chars      9 links    (the JS shell)
playwright, domcontentloaded  44 chars   0 links  (still the shell)
playwright, networkidle + 1.5s  5,256 chars  18 links   (the article)
```

`domcontentloaded` is the trap: it fires before the framework has rendered anything, so you
get the same empty shell the stdlib fetcher did, plus browser startup cost. Wait for
`networkidle`, tolerate its timeout, and give the renderer a moment to settle.

**Version mismatch is the classic failure.** Playwright pins an exact browser build; after an
upgrade you get:

```
BrowserType.launch: Executable doesn't exist at .../chromium_headless_shell-1255/...
```

That is not a missing browser, it is a *stale* one — run `playwright install chromium` and it
downloads the build the library expects. A separate copy of Chromium already on the machine
(including CloakBrowser's) does **not** satisfy it; use `executable_path` for that. Tested:
the bundled lookup fails while `executable_path` to CloakBrowser launches Chromium
146.0.7680.177 and renders correctly.

Keep the browser on the same per-host delay as the stdlib path. A headless browser is a
politeness problem before it is a rendering one.

### Operational

- **Disk** — corpus pages are ~5–60 KB each; 10k pages ≈ a few hundred MB. Delete `corpus/`
  after extraction, keep `ledger.jsonl`.
- **Network** — one request per `host_delay` per host. Large sites will rate-limit a
  concurrent crawl; that is their right and your problem.
- **Legal** — respect `robots.txt`, terms of service, and local law. This is a general
  research tool, not a compliance tool, and it will happily do the wrong thing if you point
  it at the wrong place.

## Design principles

- **Termination is arithmetic.** "We probably have enough" is not a stopping condition.
- **Every claim cites an openable source.** Provenance is not optional metadata.
- **Hosts and people earn their place.** Budget follows measured yield.
- **Declare your user agent.** A fake browser UA gets rate-limited into uselessness;
  a declared crawler with contact details is allowed at a sane rate. This was measured, not
  assumed — see `docs/FAILURES.md`.
- **Quarantine, never silently drop.** Rejected items keep a reason (`queue.note`).
- **Measured ceilings.** Depth, concurrency, and delay are set by measurement, then respected.

## Limitations, stated plainly

- Live crawling only. No search-engine API — you supply seeds, it supplies recursion.
- JS-rendered pages return thin text; a headless browser is out of scope for v0.1.
- PDFs are skipped (recorded as `content-type application/pdf`, not silently lost).
- Politeness delay is per-host and per-process; there is no global rate limiter.
- Not a compliance tool. Respect robots.txt, terms of service, and the law in your jurisdiction.

## Docs

| File | Contents |
|---|---|
| `docs/ARCHITECTURE.md` | components, data model, stage contracts |
| `docs/TERMINATION.md` | the yield maths, with worked examples |
| `docs/GATES.md` | the three gates and how to tune them |
| `docs/WRITING_A_GOAL.md` | turning a research question into a config |
| `docs/FAILURES.md` | what breaks, what it looks like first, what fixed it |

## License

MIT — see `LICENSE`.
