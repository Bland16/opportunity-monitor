"""Check whether a listing's apply URL still resolves.

Ghost detection catches a role disappearing from a board we scrape. It cannot
catch a role disappearing from a board we *don't* -- an aggregator can keep
listing something as active for days after the company pulls it, and the first
you learn of it is a 404 when you sit down to apply.

So this asks the only question that matters at that moment: does the link work?

Results are written back onto the ledger card as ``link_ok`` and
``link_checked_at``, so the feed can render a dead link rather than letting you
discover it yourself.

    python monitor.py check-links            # matches and the top of the deck
    python monitor.py check-links --all      # everything undecided too
"""

from __future__ import annotations

import concurrent.futures
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Iterable

import store

#: A browser-ish agent: several ATS hosts return 403 to anything that looks automated.
_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; job-monitor/2.0; +personal use)",
    "Accept": "text/html,application/xhtml+xml",
}

#: Statuses that mean the posting is genuinely gone, as opposed to defended.
DEAD_STATUSES: frozenset[int] = frozenset({404, 410})


@dataclass(slots=True)
class LinkResult:
    """Outcome of one link check."""

    card_id: str
    url: str
    status: object = None
    ok: bool = True
    note: str = ""


def check_one(card_id: str, url: str, timeout: float = 12.0) -> LinkResult:
    """Fetch a URL and decide whether the posting is still there.

    Only 404 and 410 count as dead. A 403 usually means the host dislikes
    automated traffic, and a timeout means nothing at all -- treating either as
    "gone" would quietly bury live postings, which is the failure this whole
    project keeps having to design around.
    """
    if not url:
        return LinkResult(card_id, url, None, True, "no url")
    try:
        request = urllib.request.Request(url, headers=_HEADERS)
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return LinkResult(card_id, url, response.status, True)
    except urllib.error.HTTPError as exc:
        if exc.code in DEAD_STATUSES:
            return LinkResult(card_id, url, exc.code, False, "posting removed")
        return LinkResult(card_id, url, exc.code, True, "host refused a bot")
    except Exception as exc:  # noqa: BLE001 - a network blip is not evidence
        return LinkResult(card_id, url, type(exc).__name__, True, "unreachable this time")


def check_many(cards: Iterable[tuple[str, str]], workers: int = 8) -> list[LinkResult]:
    """Check links concurrently, politely."""
    cards = list(cards)
    if not cards:
        return []
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(lambda pair: check_one(*pair), cards))


def run(include_pool: bool = False, limit: int = 400) -> dict[str, int]:
    """Check links and record the outcome on the ledger.

    Args:
        include_pool: Also check undecided listings, not just saved ones.
        limit: Cap on how many to check in one pass.

    Returns:
        Counts of what was found.
    """
    decisions = store.load_decisions()
    ledger = store.load_ledger()

    saved = [k for k, d in decisions.items()
             if d.get("verdict") in ("saved", "applied") and k in ledger]
    targets = list(saved)
    if include_pool:
        targets += [k for k in ledger if k not in decisions]
    targets = targets[:limit]

    pairs = [(k, (ledger[k].opportunity or {}).get("url", "")) for k in targets]
    results = check_many(pairs)

    stamp = datetime.now(timezone.utc).isoformat()
    dead = 0
    with store.exclusive():
        ledger = store.load_ledger()
        for result in results:
            entry = ledger.get(result.card_id)
            if entry is None:
                continue
            entry.opportunity["link_ok"] = result.ok
            entry.opportunity["link_checked_at"] = stamp
            if not result.ok:
                entry.opportunity["link_note"] = result.note
                dead += 1
        store.save_ledger(ledger)

    return {"checked": len(results), "dead": dead,
            "saved_checked": len([r for r in results if r.card_id in saved])}


def report(results: list[LinkResult], ledger: dict) -> None:
    """Print the dead ones."""
    dead = [r for r in results if not r.ok]
    if not dead:
        print("  every link resolved")
        return
    for result in dead:
        card = (ledger.get(result.card_id).opportunity or {}) if result.card_id in ledger else {}
        print(f"  {str(result.status):>5}  {card.get('company', '?')[:26]:26s} "
              f"{card.get('title', '?')[:40]}")
        print(f"         {result.url[:96]}")
