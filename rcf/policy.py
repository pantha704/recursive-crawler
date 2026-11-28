"""Gates and termination — the part that decides when to stop, and must justify it.

Termination is the hardest part of an open-ended crawler and the part people hand-wave.
Here it is a pure function of the yield curve, and every verdict carries the numbers that
produced it so the log can be read afterwards.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Verdict:
    stop: bool
    reason: str
    detail: str = ""

    def __str__(self) -> str:
        return f"{'STOP' if self.stop else 'CONTINUE'} — {self.reason}" + (
            f" ({self.detail})" if self.detail else "")


def page_gate(url: str, text: str, min_chars: int = 500) -> tuple[bool, str]:
    """Is this a page worth spending a fetch-and-parse on? Cheap rejections only."""
    if len(text) < min_chars:
        return False, f"thin ({len(text)} chars)"
    low = text[:600].lower()
    for bad in ("404 not found", "page not found", "access denied", "enable javascript",
                "captcha", "subscribe to continue", "sign in to continue"):
        if bad in low:
            return False, f"blocked/error page ({bad})"
    return True, ""


def chunk_gate(chunk: str, min_chars: int = 400, max_signal_ratio: float = 0.9) -> tuple[bool, str]:
    """Is this fragment worth a model call?

    Rejects navigation mush: text that is mostly one-or-two-word lines scores high on
    line-count-per-sentence and low on sentence length.
    """
    if len(chunk) < min_chars:
        return False, "short"
    lines = [l for l in chunk.split("\n") if l.strip()]
    if not lines:
        return False, "empty"
    short = sum(1 for l in lines if len(l.split()) <= 4)
    if short / len(lines) > max_signal_ratio:
        return False, "navigation mush"
    return True, ""


def termination(
    *,
    pending: int,
    pages_done: int,
    max_pages: int,
    rounds: list[tuple],          # newest first: (pages, new_urls, kept, novel, mean_rel)
    min_rounds: int = 3,
    sparsity_ratio: float = 0.08,  # yield below this fraction of the best round = dry
    closure_rounds: int = 2,       # consecutive rounds adding zero new urls = closed
) -> Verdict:
    """Decide whether to stop. Pure function of the numbers, so it can be tested and logged."""
    if pending == 0:
        return Verdict(True, "frontier empty", "no queued urls remain")
    if pages_done >= max_pages:
        return Verdict(True, "page budget reached", f"{pages_done}/{max_pages}")

    if len(rounds) < min_rounds:
        return Verdict(False, "warming up", f"{len(rounds)}/{min_rounds} rounds recorded")

    # loop closure: expansion has stopped producing unseen nodes
    if len(rounds) >= closure_rounds and all(r[1] == 0 for r in rounds[:closure_rounds]):
        return Verdict(True, "loop closed",
                       f"last {closure_rounds} rounds added 0 new urls")

    # sparsity: novel yield relative to the best round seen so far
    best = max(r[3] for r in rounds) or 1
    recent = rounds[:min_rounds]
    mean_novel = sum(r[3] for r in recent) / len(recent)
    if best >= 5 and mean_novel / best < sparsity_ratio:
        return Verdict(True, "terrain dry",
                       f"novel/round {mean_novel:.1f} vs best {best} "
                       f"({mean_novel / best:.1%} < {sparsity_ratio:.0%})")

    # relevance collapse: pages are still arriving but none of them are on topic
    mean_rel = sum(r[4] for r in recent) / len(recent)
    if len(rounds) >= 2 * min_rounds and mean_rel < 0.05:
        return Verdict(True, "relevance collapse", f"mean relevance {mean_rel:.3f}")

    return Verdict(False, "converging",
                   f"novel/round {mean_novel:.1f} · rel {mean_rel:.2f} · best {best}")


def next_depth_score(depth: int, host_yield: float, parent_rel: float,
                     max_depth: int = 6) -> float:
    """Rank frontier entries. Deeper, low-yield, off-topic offshoots sink to the back."""
    depth_decay = max(0.0, 1.0 - (depth / max(max_depth, 1)) * 0.7)
    return round(max(0.01, (0.35 + 0.65 * host_yield) * (0.3 + 0.7 * parent_rel) * depth_decay), 4)
