# Failure catalogue

What breaks, what it looks like *first*, and what fixed it. Every entry here was observed
while building this framework, with the numbers that exposed it.

## 1. Front crawl looks fine, kept-rate is quietly terrible

**First symptom:** `done 9 · dead 14` — 39% kept-rate, and the log says nothing about why.

**Cause:** the frontier recorded only `status='dead'`, never the reason, so 429s, 404s,
PDFs and thin pages were indistinguishable. You cannot fix what you cannot count.

**Fix:** every terminal state now carries `queue.note`. `rcf status` can group them:

```
  11  http 429
   1  http 404
   1  http 403
   1  content-type application/pdf
   1  thin (497 chars)
```

**Lesson:** record the reason on the row, not in the log line. Logs rotate; rows don't.

## 2. A fake browser User-Agent gets you rate-limited to death

**First symptom:** 9 × `http 429` from `en.wikipedia.org` at 1 request/second, on a run
with a 1 s per-host delay already in place. The delay was not the problem.

**Cause:** the crawler sent a spoofed Chrome UA. Large sites treat an *undeclared* crawler as
hostile and throttle it far below its declared-bot allowance.

**Fix:** send an honest, descriptive agent.

```python
UA = "recursive-crawler-framework/0.1 (+https://github.com/; research crawler)"
```

**Measured effect on the same 20-page run:**

```
              urns 429   dead   kept-rate
fake Chrome        11     14        39%
declared UA         1      5        78%
```

**Lesson:** politeness is a protocol, not a delay. Identify yourself.

## 3. Link order is not link quality

**First symptom:** 3 seed pages produced **344 seen urls in 3 rounds**, almost all of them
navigation, favicons, `/w/api.php`, feeds, and edit links. Relevance of crawled pages: 0.00.

**Cause:** the crawler took `links[:120]` in document order. On a Wikipedia article that is
the sidebar.

**Fix, two parts:**

1. `is_content_url()` pre-filter — assets, API endpoints, feeds, edit/admin actions and
   index pages (`/tag/`, `/category/`) never enter the frontier.
2. Rank the survivors by **anchor text relevance**, half on-topic and half breadth.

**Measured effect:** mean relevance on crawled pages went from `0.00` to `0.52–1.00`, and
growth per round from ~115 urls to ~30–60.

**Lesson:** the frontier's quality is decided at enqueue time, not at fetch time.

## 4. A crashed run leaves rows in `working` forever

**Symptom:** after a kill, `pending` drops and pages silently never get visited.

**Fix:** `rcf crawl` calls `requeue_stuck()` at startup and prints how many it recovered.

## 5. Content-hash dedupe catches what URL dedupe can't

**Symptom:** the same article under `/post/x`, `/post/x/`, `?utm_source=…`, and a mirror
counts as four pages, four model calls, four sets of near-duplicate claims.

**Fix:** `bodies` table keyed on `sha1(text[:20000])`. A page whose body is already known is
skipped before extraction, whatever its URL.

## 6. Transient failures get recorded as permanent

**Symptom:** a host is blacklisted after three network blips.

**Fix:** one retry with backoff before a row is marked dead, and *no* retry for genuinely
permanent responses (`400/401/403/404/410`). A 429 is retried with a long backoff (6 s)
because it is a rate statement, not a verdict.

## 7. HTML→text that leaks reference markers

**Symptom:** extracted statements beginning `[ 53 ]\n\nAdvances in microbiology…`.

**Fix:** `clean()` strips `[NN]`-style citation markers before a sentence is considered.

**Lesson:** extraction quality is bounded by the text you hand the model, and stdlib
`html.parser` gives you text, not clean prose. Budget a cleaning pass.

## Non-failures worth knowing

- **PDFs are skipped, not lost.** They land in `queue` with `content-type application/pdf`
  so a later stage can handle them instead of them vanishing silently.
- **JS-rendered pages return thin text.** They hit the page gate as `thin (N chars)` and are
  recorded as such. This is a known boundary of a stdlib fetcher, not a bug.
- **Empty anchors score 0 and fall to breadth half.** Nothing is thrown away at the gate;
  it is only deprioritised.
