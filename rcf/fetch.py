"""Fetching and parsing — standard library only.

Two things matter here and nothing else does: reading a page into clean text, and finding
the two kinds of edges that make the crawl recursive — links and people.

Link selection is the difference between a crawler that converges and one that drowns in
navigation chrome. Every link carries its anchor text, and callers rank on that rather than
taking whatever order the HTML happened to be in.
"""

from __future__ import annotations

import gzip
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from dataclasses import dataclass, field
from html.parser import HTMLParser

# A descriptive agent is not politeness theatre: several large sites (Wikimedia among them)
# rate-limit undeclared crawlers to the point of returning 429 on every second request,
# while allowing a *declared* bot through at a sane rate. Measured on this codebase: a fake
# Chrome UA earned 9 x 429 from en.wikipedia.org at 1 req/s; the declared UA below does not.
# Override per run with `user_agent` in goal.toml, and put real contact details in it.
UA = "recursive-crawler-framework/0.1 (+https://github.com/; research crawler)"

SKIP_TAGS = {"script", "style", "nav", "footer", "header", "aside", "form",
             "noscript", "svg", "iframe", "template"}
BLOCK_TAGS = {"p", "div", "br", "li", "h1", "h2", "h3", "h4", "h5", "pre",
              "tr", "blockquote", "section", "article"}

# urls that are never content: assets, api endpoints, feeds, edit/admin actions
JUNK = re.compile(
    r"(?:"
    r"\.(?:png|jpe?g|gif|svg|webp|ico|bmp|css|js|woff2?|ttf|eot|mp4|mp3|zip|gz|exe|dmg)"
    r"|/w/(?:api|rest|index|load|static)\.php"
    r"|/api/|/rest\.php|/graphql"
    r"|action=(?:edit|history|raw|delete)"
    r"|Special:|/wiki/Special"
    r"|/feed/?$|\.rss$|\.atom$"
    r"|/login|/signin|/signup|/register|/cart|/checkout"
    r"|/(?:tag|category|author)/[^/]+/?$"      # index pages, not documents
    r"|#"
    r")", re.I)

# accepted for crawling even without a document extension; everything else that is not
# html-ish is filtered by content-type at fetch time
DOC_EXT = re.compile(r"\.(?:html?|php|aspx?|jsp|md|txt|pdf)$", re.I)


def is_content_url(url: str) -> bool:
    """Cheap pre-filter so obviously-non-document urls never enter the frontier."""
    if JUNK.search(url):
        return False
    path = urllib.parse.urlsplit(url).path
    if path in ("", "/"):
        return True
    if "." in path.rsplit("/", 1)[-1]:
        return bool(DOC_EXT.search(path))
    return True


@dataclass
class Page:
    url: str
    status: int
    title: str = ""
    text: str = ""
    links: list[str] = field(default_factory=list)
    anchors: dict[str, str] = field(default_factory=dict)
    people: list[str] = field(default_factory=list)
    error: str = ""


class _Parse(HTMLParser):
    def __init__(self, base: str):
        super().__init__(convert_charrefs=True)
        self.base = base
        self.out: list[str] = []
        self.links: list[str] = []
        self.anchors: dict[str, str] = {}
        self.people: list[str] = []
        self.title = ""
        self._skip = 0
        self._in_title = False
        self._in_author = False
        self._href: str | None = None
        self._anchor_parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in SKIP_TAGS:
            self._skip += 1
        if tag in BLOCK_TAGS:
            self.out.append("\n")
        if tag == "title":
            self._in_title = True

        if tag == "a" and a.get("href"):
            href = a["href"].strip()
            if not href.startswith(("javascript:", "mailto:", "tel:", "#")):
                absu = urllib.parse.urljoin(self.base, href)
                self.links.append(absu)
                self._href = absu
                self._anchor_parts = []
            if "author" in (a.get("rel") or "").lower():
                self._in_author = True

        if tag == "meta":
            name = (a.get("name") or a.get("property") or "").lower()
            if name in ("author", "article:author", "dc.creator", "twitter:creator"):
                v = (a.get("content") or "").strip()
                if v:
                    self.people.append(v)
        if tag in ("span", "div", "p", "a") and "author" in (a.get("class") or "").lower():
            self._in_author = True

    def handle_endtag(self, tag):
        if tag in SKIP_TAGS and self._skip:
            self._skip -= 1
        if tag == "title":
            self._in_title = False
        if tag == "a":
            if self._href:
                txt = " ".join(self._anchor_parts).strip()[:200]
                if txt:
                    self.anchors[self._href] = txt
            self._href = None
            self._anchor_parts = []
            self._in_author = False
        if tag in ("span", "div", "p"):
            self._in_author = False
        if tag in BLOCK_TAGS:
            self.out.append("\n")

    def handle_data(self, data):
        d = data.strip()
        if not d:
            return
        if self._in_title and not self.title:
            self.title = d[:300]
        if self._href is not None and len(self._anchor_parts) < 30:
            self._anchor_parts.append(d)
        if self._skip:
            return
        if self._in_author and 2 < len(d) < 80 and not d.lower().startswith(("by ", "posted")):
            self.people.append(d)
        self.out.append(d + " ")


def fetch(url: str, timeout: int = 20, retries: int = 1,
          max_bytes: int = 3_000_000, ua: str | None = None) -> Page:
    """GET a url with one retry. Returns a Page with .error set on failure; never raises.

    The retry exists because a single 429 or reset from a busy host says nothing about the
    url. Without it, transient failures are recorded as dead pages and a good host gets
    blacklisted on noise.
    """
    last: Page | None = None
    for attempt in range(retries + 1):
        p = _fetch_once(url, timeout, max_bytes, ua or UA)
        if not p.error:
            return p
        last = p
        if p.status in (400, 401, 403, 404, 410):
            return p          # permanent: do not retry
        # 429 means "you are the problem" — back off hard, and let the caller's per-host
        # delay take over. A 1.5s retry against a rate limiter just earns another 429.
        time.sleep(6.0 if p.status == 429 else 1.5 * (attempt + 1))
    return last or Page(url=url, status=0, error="unknown")


def _fetch_once(url: str, timeout: int, max_bytes: int, ua: str) -> Page:
    req = urllib.request.Request(url, headers={
        "User-Agent": ua,
        "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5",
        "Accept-Language": "en",
        "Accept-Encoding": "gzip, deflate",
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read(max_bytes)
            enc = (r.headers.get("Content-Encoding") or "").lower()
            if enc == "gzip":
                raw = gzip.decompress(raw)
            elif enc == "deflate":
                raw = zlib.decompress(raw, -zlib.MAX_WBITS)
            ctype = (r.headers.get("Content-Type") or "").lower()
            if not any(t in ctype for t in ("html", "xml", "text")):
                return Page(url=url, status=r.status, error=f"content-type {ctype[:40]}")
            html = raw.decode("utf-8", "ignore")
            return _page(url, r.status, html)
    except urllib.error.HTTPError as e:
        return Page(url=url, status=e.code, error=f"http {e.code}")
    except Exception as e:
        return Page(url=url, status=0, error=f"{type(e).__name__}: {str(e)[:80]}")


def _page(url: str, status: int, html: str) -> Page:
    p = _Parse(url)
    try:
        p.feed(html)
    except Exception:
        pass
    text = "".join(p.out)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text).strip()
    seen, links, anchors = set(), [], {}
    for u in p.links:
        c = u.split("#")[0]
        if c in seen or len(c) > 500:
            continue
        seen.add(c)
        links.append(c)
        if u in p.anchors:
            anchors[c] = p.anchors[u]
    people = list(dict.fromkeys(x.strip() for x in p.people if x.strip()))[:20]
    return Page(url=url, status=status, title=p.title, text=text,
                links=links[:400], anchors=anchors, people=people)


def relevance(text: str, terms: set[str]) -> float:
    """Cheap lexical relevance in [0,1]: share of goal terms present, damped by length."""
    if not terms:
        return 0.5
    low = text.lower()
    hits = sum(1 for t in terms if t in low)
    cover = hits / max(len(terms), 1)
    size_factor = min(1.0, len(text) / 1200.0)
    return round(cover * (0.4 + 0.6 * size_factor), 4)


def anchor_relevance(anchor: str, terms: set[str]) -> float:
    """Score a link by its anchor text. Navigation chrome has empty or generic anchors."""
    if not anchor:
        return 0.0
    low = anchor.lower()
    if len(anchor.split()) <= 1 and len(anchor) < 4:
        return 0.0
    hits = sum(1 for t in terms if t in low)
    return round(min(1.0, hits / max(len(terms), 1) * 1.5), 4) if hits else 0.0
