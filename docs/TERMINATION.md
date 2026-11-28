# Termination — the yield maths

Stopping is the hardest part of an open-ended crawler and the part usually left to vibes.
Here it is a pure function of recorded rounds, and every verdict names the rule that fired.

```python
termination(pending, pages_done, max_pages, rounds) -> Verdict(stop, reason, detail)
```

`rounds` is newest-first: `(pages, new_urls, kept, novel_chars, mean_relevance)`.

## The five verdicts

| Rule | Condition | Meaning |
|---|---|---|
| `frontier empty` | `pending == 0` | nothing left to visit |
| `page budget reached` | `pages_done >= max_pages` | your ceiling, not the terrain's |
| `loop closed` | last `closure_rounds` rounds added **0** new urls | expansion is exhausted |
| `terrain dry` | `mean_novel / best_novel < sparsity_ratio` | the branch is played out |
| `relevance collapse` | `mean_relevance < 0.05` over `2×min_rounds` | still crawling, nothing on topic |

Plus `CONTINUE — warming up` until `min_rounds` exist, because the first rounds are noise:
they always look productive since the frontier is entirely new.

## Why ratio-to-peak, not ratio-to-previous

Comparing to the previous round is unstable — one lucky page and the next round looks like a
collapse. Comparing to the **best round so far** is a fixed landmark, so the curve can only
sink below it once, and it can't be reset by a single good page.

```python
best   = max(r.novel for r in rounds) or 1
recent = mean(r.novel for r in rounds[:3])
dry    = recent / best < 0.08
```

`best >= 5` guards the degenerate case where nothing was ever produced and the ratio is
meaningless.

## Worked example

A healthy converging run, `sparsity_ratio = 0.08`:

```
round   novel_chars   vs best   share
  0        42,000     42,000   100%
  1        31,000     42,000    74%
  2        18,400     42,000    44%
  3         6,100     42,000    15%
  4         2,900     42,000     7%   ← below 8% over the last 3 rounds → terrain dry
```

At round 4 the mean of rounds 2–4 is `9,133 / 42,000 = 22%` — still above the line. It stops
a round later once the mean crosses. That lag is deliberate: three rounds is a trend, one
round is an accident.

## Tuning

| Symptom | Change |
|---|---|
| stops too early, frontier still rich | lower `sparsity_ratio` (0.08 → 0.03), raise `min_rounds` |
| crawls forever, records flat | raise `sparsity_ratio` (0.08 → 0.15) |
| stops on `relevance collapse` while finding good pages | your `terms` are too narrow — see `WRITING_A_GOAL.md` |
| never stops, pending grows every round | link selection is passing chrome; see `GATES.md` |

## The honest caveat

`novel_chars` measures *text that is new*, not *knowledge that is new*. A page of new boilerplate
counts as novel. That is why `kept` and the extraction ledger exist: the true signal is
records-per-round after extraction, and the framework records enough to compute it, but v0.1
does not yet feed extraction yield back into termination. Treat `novel_chars` as an upper bound
on productivity, and check `rcf report` before trusting a stop decision on a new corpus.
