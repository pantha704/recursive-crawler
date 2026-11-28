# The three gates

Each gate stops a different kind of waste. They are cheap, local, and each records why it
rejected something so the reason is countable later.

## 1. Page gate — "was this worth a fetch?"

Runs after fetch, before expansion. Rejects:

- **thin** — fewer than `min_page_chars` (default 500) of text. Error pages, consent walls,
  JS shells.
- **blocked/error** — the first 600 chars contain `404 not found`, `access denied`,
  `enable javascript`, `captcha`, `subscribe to continue`, `sign in to continue`.

```python
page_gate(url, text, min_chars=500) -> (keep: bool, reason: str)
```

Tuning: on a corpus of short abstracts, lower `min_page_chars` to ~300. On a corpus of long
articles, raise it to 1200 to cut junk faster.

## 2. Chunk gate — "was this fragment worth a model call?"

Runs before every extraction call. Costs nothing and saves the most money.

- **short** — under 400 chars.
- **navigation mush** — more than 90% of lines are ≤4 words. Menus, tag clouds, and link
  lists produce this signature and nothing else.

```python
chunk_gate(chunk, min_chars=400, max_signal_ratio=0.9) -> (keep: bool, reason: str)
```

The mush detector is the important one. A page can pass the page gate with 40 KB of text and
still be 95% navigation; without this gate you pay for the menu.

## 3. Claim gate — "does this belong in the ledger?"

Applied at extraction, per candidate record:

- the statement must be **atomic** (one claim, no "and also")
- it must **stand alone** — readable without the surrounding paragraph
- it must carry a **verbatim quote** from the source text
- it must map to one of **your declared categories**

Rejected candidates are counted (`stats.records` vs `stats.chunks`) and, in `llm` mode,
simply not written. The `heuristic` backend applies the goal-term rule as a proxy.

## Gate interaction, measured

The gates are not independent — each changes what reaches the next:

```
25 pages fetched
  page gate      → 18 kept   (5 dead: 403/429/PDF, 2 thin)
  chunk gate     → 121 chunks from 18 pages   (≈6.7 chunks/page)
  claim gate     → 163 records from 121 chunks  (≈1.3 records/chunk)
```

If `records / chunks` is near zero, the chunk gate is letting mush through or your categories
are wrong. If `chunks / pages` is very low, pages are thin or the chunk size is too large.

## Anti-pattern: gates that silently drop

A gate that removes data without recording why makes every later question unanswerable.
Where a rejection is a *judgement* rather than a *fact* (a low-relevance page), the item is
**deprioritised, not deleted** — it stays in the frontier with a lower score and can still be
reached if the budget allows.
