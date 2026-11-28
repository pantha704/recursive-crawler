"""Tests — stdlib unittest only, no network required.

The end-to-end test serves fixture pages from a local HTTP server, so the whole loop
(frontier → fetch → gate → expand → loop closure → extract → index → search) is exercised
deterministically and offline.
"""

from __future__ import annotations

import http.server
import json
import socketserver
import tempfile
import threading
import unittest
from pathlib import Path

from rcf import ledger as L
from rcf.crawl import Config, Crawl
from rcf.extract import Category, chunk, extract_run
from rcf.fetch import anchor_relevance, is_content_url, relevance
from rcf.policy import chunk_gate, page_gate, termination
from rcf.store import Store, canon

PAGES = {
    "/": """<html><head><title>Fermentation overview</title>
        <meta name="author" content="A. Researcher"></head><body>
        <nav><a href="/tag/x">tag</a> <a href="/feed">feed</a></nav>
        <h1>Fermentation</h1>
        <p>Fermentation is a metabolic process that produces chemical changes in organic
        substrates through the action of enzymes. Microbiology studies the organisms
        responsible, and sourdough is a common example of the process in food.</p>
        <p>The microbiology of sourdough depends on lactic acid bacteria and yeast working
        together, and fermentation rate is governed by temperature and hydration.</p>
        <a href="/detail">Enzymes in detail</a>
        <a href="/missing">broken</a>
        </body></html>""",
    "/detail": """<html><head><title>Enzymes</title></head><body>
        <p>Enzymes catalyse the fermentation reactions that define sourdough microbiology.
        Proteolysis and amylase activity shape the final texture of the bread.</p>
        <p>Fermentation continues until substrate is exhausted, at which point the
        microbiology of the dough stabilises and the process slows markedly.</p>
        <a href="/">back to overview</a>
        </body></html>""",
}


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = PAGES.get(self.path)
        if body is None:
            self.send_error(404)
            return
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


class TestCanon(unittest.TestCase):
    def test_variants_collapse(self):
        # scheme is preserved on purpose: http and https are different origins, and
        # conflating them can silently drop a page. Duplicate bodies are caught later by
        # the content-hash guard, which is the honest place to catch them.
        self.assertEqual(canon("https://www.Example.com/a/"), canon("https://example.com/a"))
        self.assertEqual(canon("https://example.com/a#frag"), canon("https://example.com/a"))
        self.assertEqual(canon("https://example.com:443/a"), canon("https://example.com/a"))

    def test_query_is_preserved(self):
        self.assertNotEqual(canon("https://e.com/a?p=1"), canon("https://e.com/a?p=2"))


class TestStore(unittest.TestCase):
    def test_dedupe_guard(self):
        with tempfile.TemporaryDirectory() as d:
            s = Store(Path(d) / "f.db")
            self.assertTrue(s.push("https://e.com/a", None, 0))
            self.assertFalse(s.push("https://e.com/a", None, 0))
            self.assertFalse(s.push("https://www.e.com/a/", None, 0))  # canonicalises to same
            self.assertTrue(s.push("https://e.com/b", None, 0))
            self.assertEqual(s.stats().pending, 2)
            s.close()

    def test_body_dedupe(self):
        with tempfile.TemporaryDirectory() as d:
            s = Store(Path(d) / "f.db")
            s.remember_body("abc", "https://e.com/a")
            self.assertTrue(s.body_seen("abc"))
            self.assertFalse(s.body_seen("zzz"))
            s.close()

    def test_requeue_stuck(self):
        with tempfile.TemporaryDirectory() as d:
            s = Store(Path(d) / "f.db")
            s.push("https://e.com/a", None, 0)
            s.claim(1)
            self.assertEqual(s.stats().pending, 0)
            self.assertEqual(s.requeue_stuck(), 1)
            self.assertEqual(s.stats().pending, 1)
            s.close()


class TestTermination(unittest.TestCase):
    def test_frontier_empty(self):
        v = termination(pending=0, pages_done=10, max_pages=100, rounds=[(5, 5, 5, 500, 0.5)] * 3)
        self.assertTrue(v.stop)
        self.assertEqual(v.reason, "frontier empty")

    def test_budget(self):
        v = termination(pending=50, pages_done=100, max_pages=100, rounds=[(5, 5, 5, 500, .5)] * 3)
        self.assertEqual(v.reason, "page budget reached")

    def test_loop_closed(self):
        rounds = [(5, 0, 5, 500, 0.5), (5, 0, 5, 500, 0.5), (5, 9, 5, 500, 0.5)]
        v = termination(pending=10, pages_done=15, max_pages=100, rounds=rounds)
        self.assertTrue(v.stop)
        self.assertEqual(v.reason, "loop closed")

    def test_terrain_dry(self):
        rounds = [(5, 3, 5, 200, .5), (5, 3, 5, 300, .5), (5, 3, 5, 400, .5),
                  (5, 30, 5, 10000, .5), (5, 30, 5, 12000, .5)]
        v = termination(pending=40, pages_done=25, max_pages=1000, rounds=rounds)
        self.assertTrue(v.stop)
        self.assertEqual(v.reason, "terrain dry")

    def test_warming_up_never_stops(self):
        v = termination(pending=40, pages_done=5, max_pages=1000, rounds=[(5, 90, 5, 9000, .9)])
        self.assertFalse(v.stop)

    def test_continue_when_healthy(self):
        rounds = [(5, 40, 5, 9000, .8)] * 4
        v = termination(pending=40, pages_done=20, max_pages=1000, rounds=rounds)
        self.assertFalse(v.stop)


class TestGates(unittest.TestCase):
    def test_page_gate_thin(self):
        ok, why = page_gate("https://e.com", "short")
        self.assertFalse(ok)
        self.assertIn("thin", why)

    def test_page_gate_blocked(self):
        ok, why = page_gate("https://e.com", "404 not found " + "x" * 600)
        self.assertFalse(ok)

    def test_page_gate_ok(self):
        ok, _ = page_gate("https://e.com", "real content " * 60)
        self.assertTrue(ok)

    def test_chunk_gate_mush(self):
        mush = "\n".join(["Home", "About", "Contact", "Blog", "Shop"] * 20)
        ok, why = chunk_gate(mush)
        self.assertFalse(ok)
        self.assertEqual(why, "navigation mush")

    def test_chunk_gate_ok(self):
        ok, _ = chunk_gate("This is a full sentence with real words in it. " * 12)
        self.assertTrue(ok)


class TestUrlFilter(unittest.TestCase):
    def test_rejects_junk(self):
        for u in ("https://e.com/a.png", "https://e.com/w/api.php?action=x",
                  "https://e.com/feed", "https://e.com/login", "https://e.com/tag/python"):
            self.assertFalse(is_content_url(u), u)

    def test_accepts_articles(self):
        for u in ("https://e.com/article", "https://e.com/a/b.html",
                  "https://e.com/2026/05/post", "https://e.com/"):
            self.assertTrue(is_content_url(u), u)


class TestScoring(unittest.TestCase):
    def test_relevance(self):
        terms = {"fermentation", "yeast"}
        self.assertGreater(relevance("fermentation with yeast " * 60, terms), 0.8)
        self.assertEqual(relevance("nothing here at all " * 60, terms), 0.0)

    def test_anchor(self):
        terms = {"fermentation"}
        self.assertGreater(anchor_relevance("All about fermentation", terms), 0)
        self.assertEqual(anchor_relevance("", terms), 0.0)


class TestExtraction(unittest.TestCase):
    def test_chunk_splits(self):
        text = ("Sentence number one is here. " * 400).strip()
        cs = chunk(text, size=2000)
        self.assertGreater(len(cs), 1)
        self.assertTrue(all(len(c) <= 2200 for c in cs))

    def test_heuristic(self):
        tmp = Path(tempfile.mkdtemp())
        (tmp / "corpus").mkdir()
        # the chunk gate rejects anything under 400 chars, so the fixture must be realistic
        body = (
            "Fermentation is driven by enzymes produced by microorganisms in the dough. "
            "The microbiology of sourdough involves yeast and bacteria working together. "
            "Enzyme activity is temperature dependent, and the fermentation rate rises "
            "with hydration until the substrate becomes limiting in the mixture. "
            "Bacterial metabolism produces lactic and acetic acids that lower the pH. "
            "Yeast metabolism produces carbon dioxide that leavens the dough over time. "
        ) * 3
        (tmp / "corpus" / "x.md").write_text(
            "url: https://e.com/a\ntitle: t\nrelevance: 1\ndepth: 0\n\n" + body)
        cats = [Category("organisms", terms=["yeast", "bacteria"]),
                Category("mechanism", terms=["enzyme"])]
        st = extract_run(tmp, goal="fermentation microbiology", categories=cats,
                         backend="heuristic")
        self.assertGreater(st["records"], 0)
        rows = [json.loads(l) for l in (tmp / "ledger.jsonl").open()]
        self.assertTrue(all("source_url" in r and r["source_url"] for r in rows))
        self.assertTrue({r["category"] for r in rows} & {"organisms", "mechanism"})


class TestEndToEnd(unittest.TestCase):
    """Full loop against a local server: crawl → loop closure → extract → index → search."""

    def test_small_crawl_converges_and_extracts(self):
        with socketserver.TCPServer(("127.0.0.1", 0), Handler) as srv:
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                with tempfile.TemporaryDirectory() as d:
                    run = Path(d)
                    cfg = Config(goal="fermentation microbiology",
                                 terms=["fermentation", "microbiology", "sourdough"],
                                 max_depth=2, max_pages=10, host_delay=0.0,
                                 min_page_chars=100, per_page_link_cap=10)
                    c = Crawl(run, cfg)
                    c.seed([f"http://127.0.0.1:{port}/"])
                    res = c.run_until(max_rounds=6, batch=4, verbose=False)

                    st = c.store.stats()
                    self.assertGreaterEqual(st.done, 2)          # both pages fetched
                    self.assertGreater(st.seen, 2)               # frontier expanded
                    self.assertTrue(res["stopped"])
                    # /missing 404s and /tag, /feed are filtered or dead — never 'done'
                    rows = c.store.db.execute(
                        "select url,status from queue where status='done'").fetchall()
                    self.assertTrue(all("missing" not in u for u, _ in rows))

                    cats = [Category("mechanism", terms=["enzyme", "fermentation"])]
                    est = extract_run(run, goal="fermentation microbiology",
                                      categories=cats, backend="heuristic")
                    self.assertGreater(est["records"], 0)

                    n = L.build(run)
                    self.assertGreater(n, 0)
                    hits = L.search(run, "fermentation")
                    self.assertTrue(hits)
                    self.assertTrue(all(h["source_url"].startswith("http") for h in hits))
                    c.store.close()
            finally:
                srv.shutdown()


if __name__ == "__main__":
    unittest.main(verbosity=2)
