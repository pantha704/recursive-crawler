"""The crawl loop: one round = claim → fetch → gate → expand → account → decide."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path

from . import fetch as F
from .policy import next_depth_score, page_gate, termination
from .store import Store, h_of, host_of


@dataclass
class Config:
    goal: str
    terms: list[str]
    max_depth: int = 4
    max_pages: int = 500
    concurrency: int = 4          # sequential in this build; the fleet wrapper batches
    keep_corpus: bool = True
    min_page_chars: int = 500
    per_page_link_cap: int = 120
    follow_people: bool = True
    host_delay: float = 1.0        # seconds between requests to the same host
    user_agent: str = ""           # empty = library default (declared crawler)


class Crawl:
    def __init__(self, run_dir: str | Path, cfg: Config):
        self.run = Path(run_dir)
        self.run.mkdir(parents=True, exist_ok=True)
        self.corpus = self.run / "corpus"
        self.corpus.mkdir(exist_ok=True)
        self.store = Store(self.run / "frontier.db")
        self.cfg = cfg
        self.terms = {t.lower() for t in cfg.terms if t}
        self._last_hit: dict[str, float] = {}

    # ---- seeding --------------------------------------------------------
    def seed(self, urls: list[str]) -> int:
        n = sum(1 for u in urls if self.store.push(u, None, 0, kind="seed", score=1.0))
        self.store.commit()
        return n

    # ---- one round ------------------------------------------------------
    def round(self, batch: int = 20) -> dict:
        rows = self.store.claim(batch)
        if not rows:
            return {"pages": 0, "new_urls": 0, "kept": 0, "novel": 0, "mean_rel": 0.0}

        avoid = self.store.hosts_to_avoid()
        pages = kept = 0
        new_urls = 0
        rels: list[float] = []
        novel_text = 0

        for qid, url, depth, kind in rows:
            host = host_of(url)
            if host in avoid:
                self.store.finish(qid, "skipped")
                continue

            # politeness: never hammer one host. This is the difference between 11 x 429
            # and a clean run — measured, not assumed.
            wait = self.cfg.host_delay - (time.time() - self._last_hit.get(host, 0.0))
            if wait > 0:
                time.sleep(wait)
            self._last_hit[host] = time.time()

            p = F.fetch(url, ua=self.cfg.user_agent or None)
            pages += 1

            if p.error:
                self.store.finish(qid, "dead", p.error)
                self.store.host_dead(host)
                continue

            ok, why = page_gate(p.url, p.text, self.cfg.min_page_chars)
            if not ok:
                self.store.finish(qid, "skipped", why)
                self.store.host_hit(host, kept=False)
                continue

            # content-level loop closure: same body seen under a different url
            bh = h_of(p.text[:20000])
            if self.store.body_seen(bh):
                self.store.finish(qid, "skipped")
                continue
            self.store.remember_body(bh, p.url)

            rel = F.relevance(p.text, self.terms)
            rels.append(rel)
            kept += 1
            novel_text += len(p.text)
            self.store.host_hit(host, kept=True)

            if self.cfg.keep_corpus:
                fn = self.corpus / f"{h_of(p.url)}.md"
                fn.write_text(f"url: {p.url}\ntitle: {p.title}\n"
                              f"relevance: {rel}\ndepth: {depth}\n\n{p.text}\n")

            # ---- expand: links ------------------------------------------
            # Rank by anchor text, not document order. On Wikipedia the first 120 links are
            # sidebar and policy pages; the article's actual references are further down.
            # Without this the frontier fills with chrome and the crawl never converges.
            if depth < self.cfg.max_depth:
                hy = self.store.host_score(host)
                cands: list[tuple[float, str]] = []
                for link in p.links:
                    if not F.is_content_url(link):
                        continue
                    ar = F.anchor_relevance(p.anchors.get(link, ""), self.terms)
                    cands.append((ar, link))
                cands.sort(key=lambda x: -x[0])
                half = max(4, self.cfg.per_page_link_cap // 2)
                on_topic = [l for ar, l in cands if ar > 0][:half]
                breadth = [l for ar, l in cands if ar == 0][:half]
                anchor_of = {l: ar for ar, l in cands}
                for link in on_topic + breadth:
                    sc = next_depth_score(depth + 1, hy, rel, self.cfg.max_depth)
                    sc = round(min(3.0, sc * (1.0 + 1.5 * anchor_of.get(link, 0.0))), 4)
                    if self.store.push(link, p.url, depth + 1, "link", sc):
                        new_urls += 1

            # ---- expand: people -----------------------------------------
            if self.cfg.follow_people:
                for name in p.people:
                    self.store.person_hit(name, p.url, host)

            self.store.finish(qid, "done")

        for name, phost in self.store.people_unexpanded(5):
            # a person's own pages are the bridge to clusters links don't cross
            row = self.store.db.execute("SELECT urls FROM people WHERE name=?", (name,)).fetchone()
            if row:
                for u in json.loads(row[0])[:10]:
                    if self.store.push(u, None, 1, "person", 1.2):
                        new_urls += 1
            self.store.mark_person_expanded(name)

        mean_rel = round(sum(rels) / len(rels), 4) if rels else 0.0
        self.store.round(pages, new_urls, kept, novel_text, mean_rel)
        self.store.commit()
        return {"pages": pages, "new_urls": new_urls, "kept": kept,
                "novel": novel_text, "mean_rel": mean_rel}

    # ---- the run --------------------------------------------------------
    def run_until(self, max_rounds: int = 200, batch: int = 20, verbose: bool = True) -> dict:
        t0 = time.time()
        for i in range(max_rounds):
            r = self.round(batch)
            st = self.store.stats()
            rounds = self.store.recent_rounds(6)
            v = termination(pending=st.pending, pages_done=st.done + st.dead,
                            max_pages=self.cfg.max_pages, rounds=rounds)
            if verbose:
                print(f"[{i:03d}] pages={r['pages']:3} new={r['new_urls']:4} "
                      f"kept={r['kept']:3} rel={r['mean_rel']:.2f} | "
                      f"pending={st.pending:5} | {v}")
            if v.stop:
                self.store.commit()
                return {"stopped": True, "reason": v.reason, "detail": v.detail,
                        "rounds": i + 1, "seconds": round(time.time() - t0, 1),
                        "stats": st.__dict__}
        return {"stopped": True, "reason": "max rounds", "rounds": max_rounds,
                "seconds": round(time.time() - t0, 1),
                "stats": self.store.stats().__dict__}
