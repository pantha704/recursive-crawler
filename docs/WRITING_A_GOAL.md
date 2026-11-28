# Writing a goal

`goal.toml` is the only thing that changes between fields. Get it wrong and the crawler
follows the web correctly into material you don't want.

## The three fields that matter

### `goal`
One sentence, the actual question. It is passed to the LLM extractor verbatim, so write it as
a question a person would ask, not as keywords.

```toml
goal = "what controls the rate of ion migration in mixed-halide perovskites"
```

### `terms`
The lexical filter. Used to score pages, rank anchors, and drive the offline extractor.
**8–15 terms** is the useful range.

Too few and everything looks relevant. Too many and nothing does:

```
terms = ["perovskite", "ion migration", "halide segregation", "activation energy",
         "photoinstability", "phase segregation", "mixed-halide"]
```

Rules that hold in practice:

- include **synonyms and abbreviations** — `XSS` and `cross-site scripting` are different terms
- include the **mechanism words**, not just the topic noun — `degradation` finds more than `stability`
- do **not** include generic words (`research`, `analysis`, `study`) — they carry no signal and
  inflate every page's score
- derive them once with `rcf init` and then edit by hand; the auto-derivation is a starting
  point, not an answer

### `[[categories]]`
What you want extracted. Categories are data — the extractor emits whatever you declare.
Each needs a name, a short description (used by the LLM backend), and `terms` (used by the
offline backend).

```toml
[[categories]]
name = "mechanism"
description = "a physical or chemical process that causes or prevents the phenomenon"
terms = ["migration", "segregation", "trapping", "recombination"]

[[categories]]
name = "methods"
description = "an experimental or computational technique used to measure it"
terms = ["pl", "xrd", "tof-sims", "dft", "impedance"]
```

Good categories are **mutually distinguishable**. If two categories overlap, the extractor
will split one sentence between them inconsistently. Test by asking: *could I sort a random
sentence into exactly one of these?*

## Crawl settings

| Field | Default | Guidance |
|---|---|---|
| `max_depth` | 4 | depth 2 is usually enough to reach a field's primary sources; depth 4+ is for citation chains |
| `max_pages` | 500 | set from budget, not ambition — 500 pages ≈ 15–40 min at 1 s/host |
| `per_page_link_cap` | 120 | split half on-topic anchors, half breadth |
| `host_delay` | 1.0 | 1 s is polite; 0.5 s will get you 429s on large sites |
| `follow_people` | true | turn off only if the corpus has no author metadata |
| `min_page_chars` | 500 | lower for abstract-heavy corpora |
| `user_agent` | library default | **put real contact details here** — see `FAILURES.md` §2 |

## A workflow that works

1. **Seed narrow.** 3–8 authoritative pages beat 100 random ones. A field's canonical review
   article is worth more than its entire news coverage.
2. **Crawl 50 pages, then stop and read.** `rcf status` shows the yield curve; `rcf extract`
   and `rcf report` show whether categories are producing anything.
3. **Fix the config, not the crawler.** If records are off-topic, the terms are wrong. If a
   category is empty, its terms are wrong. If everything is `general`, the categories don't
   match the corpus.
4. **Only then scale the budget.** Tripling pages on a bad config triples the noise.

## Anti-patterns

- **Goal as keywords** (`"perovskite stability degradation"`) — the LLM gets no question to
  answer and returns diffuse statements.
- **Twenty categories** — each one gets thinner; five focused categories beat twenty vague ones.
- **Seeding with a search-engine results page** — it is a hub of links, not a source; you will
  crawl the SERP's chrome and nothing else.
- **`max_pages` as a target** — it is a ceiling. A run that stops on `terrain dry` at 120 pages
  is a success, not a shortfall.
