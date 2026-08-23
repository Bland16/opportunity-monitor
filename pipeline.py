"""The refresh pipeline: fetch, normalize, label, dedupe, reconcile, ghost-check.

Ordering here is load-bearing, and most of it exists because of a specific failure:

1. Build the fetch plan as a **set** of source units. One unit is fetched once per
   refresh no matter how many categories route to it.
2. Fetch **unfiltered**, recording an outcome per unit.
3. Normalize into cards with stable identity keys.
4. **Label** with every matching category -- never drop before dedupe, or a listing
   that matches ``hardware`` but not ``jobs`` is destroyed by the ``jobs`` pass and
   the cross-category union is lost.
5. Dedupe on ``url_key`` **or** ``content_key``, unioning sources and categories.
6. Reconcile against the ledger: first-seen, seen counts, rebounds, cold start.
7. Ghost-check, gated on outcomes and on the filter fingerprint.
8. Report.

Nothing here computes ``status``, ``tier`` or any score. Those are feed-build
concerns, and keeping them out is what makes the feed rebuildable from the ledger
after any crash.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Iterable, Sequence

import filter as filters
import normalize
import store

#: Consecutive misses before a listing is considered ghosted.
GHOST_AFTER_MISSES: int = 2

#: A single-run drop larger than this is treated as a failed scrape rather than
#: mass closure. Boards do not lose 80% of their postings overnight; scrapers do.
CLIFF_RATIO: float = 0.80


@dataclass(slots=True)
class FetchResult:
    """What one source unit returned this run."""

    unit: str
    outcome: str = "ok"
    opportunities: list[Any] = field(default_factory=list)
    error: str | None = None


@dataclass(slots=True)
class RunReport:
    """Human-readable summary of one refresh."""

    started_at: str = ""
    finished_at: str = ""
    units_ok: int = 0
    units_missing: int = 0
    units_failed: int = 0
    fetched: int = 0
    dropped_by_filter: int = 0
    dropped_by_rule: int = 0
    new: int = 0
    carried: int = 0
    rebounded: int = 0
    ghosted: int = 0
    baseline_only: list[str] = field(default_factory=list)
    cliffs: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def lines(self) -> list[str]:
        out = [
            f"  sources    {self.units_ok} ok, {self.units_missing} missing, "
            f"{self.units_failed} failed",
            f"  fetched    {self.fetched} listings",
            f"  filtered   {self.dropped_by_filter} did not match any category, "
            f"{self.dropped_by_rule} dropped by level/location",
            f"  ledger     {self.new} new, {self.carried} carried over, "
            f"{self.rebounded} rebounded",
            f"  ghosted    {self.ghosted}",
        ]
        if self.baseline_only:
            out.append(f"  baseline   ghost check skipped for {len(self.baseline_only)} "
                       f"unit(s) after a filter change")
        for unit in self.cliffs:
            out.append(f"  ! cliff    {unit} lost >80% of its listings; treated as failed")
        for err in self.errors[:8]:
            out.append(f"  ! {err}")
        return out


# --- Normalization ---------------------------------------------------------

def to_card(opp: Any, unit: str) -> dict:
    """Turn a scraper ``Opportunity`` into a normalized card.

    Args:
        opp: Anything with title/url/source/date_posted/description attributes.
        unit: The source unit that produced it, e.g. ``greenhouse:formlabs``.

    Returns:
        A plain dict of facts only. No status, no score.
    """
    url = getattr(opp, "url", "") or ""
    title = (getattr(opp, "title", "") or "").strip()
    description = getattr(opp, "description", "") or ""
    company = (getattr(opp, "company", "") or "").strip()
    location = (getattr(opp, "location", "") or "").strip()

    # Older scrapers pack "company — location" into description; recover both so
    # identity and location filtering have something to work with.
    if (not company or not location) and "—" in description:
        head, _, tail = description.partition("—")
        company = company or head.strip()
        location = location or tail.strip()

    posted_at, precision = normalize.parse_date(getattr(opp, "date_posted", None))
    canonical = normalize.canonicalize(url)
    url_key = normalize.url_key(url) if canonical else ""
    content_key = normalize.content_key(company or unit, title, location)

    return {
        "id": url_key or content_key,
        "url": url,
        "canonical_url": canonical,
        "url_key": url_key,
        "content_key": content_key,
        "aliases": [],
        "title": title,
        "company": company,
        "location": location,
        "description": description[:2000],
        "tags": normalize.extract_tags(title, description),
        "sources": [unit],
        "categories": [],
        "primary_category": None,
        "origin": "scraped",
        "posted_at": posted_at,
        "date_source": "source" if posted_at else "first_seen",
        "date_precision": precision,
        "deadline": None,
        "last_modified": getattr(opp, "last_modified", None),
        "applicants": None,
        "closed_marker": normalize.has_closed_marker(f"{title} {description}"),
    }


def dedupe(cards: Iterable[dict]) -> list[dict]:
    """Merge cards that share a URL key **or** a content key.

    Content keys are what merge the same role across two ATSes -- Shield AI runs a
    Lever board and an Ashby board simultaneously, with different hosts and opaque
    ids that no amount of URL canonicalization can reconcile.

    Merging is commutative: the result must not depend on which copy arrived first.
    """
    by_key: dict[str, dict] = {}
    merged: list[dict] = []

    for card in cards:
        keys = [k for k in (card.get("url_key"), card.get("content_key")) if k]
        hit = next((by_key[k] for k in keys if k in by_key), None)

        if hit is None:
            merged.append(card)
            for key in keys:
                by_key[key] = card
            continue

        hit["sources"] = sorted(set(hit["sources"]) | set(card["sources"]))
        hit["categories"] = sorted(set(hit["categories"]) | set(card["categories"]))
        hit["aliases"] = sorted(set(hit["aliases"]) | set(keys) - {hit.get("url_key"),
                                                                  hit.get("content_key")})
        # Prefer a real posting date over none, and the earlier of two real ones.
        if card.get("posted_at") and (
            not hit.get("posted_at") or card["posted_at"] < hit["posted_at"]
        ):
            hit["posted_at"] = card["posted_at"]
            hit["date_source"] = "source"
            hit["date_precision"] = card["date_precision"]
        if len(card.get("description") or "") > len(hit.get("description") or ""):
            hit["description"] = card["description"]
        hit["closed_marker"] = hit["closed_marker"] or card["closed_marker"]
        for key in keys:
            by_key.setdefault(key, hit)

    return merged


# --- Reconciliation --------------------------------------------------------

def reconcile(
    cards: Sequence[dict],
    ledger: dict[str, store.LedgerEntry],
    now: datetime,
    cold_start: bool,
) -> tuple[int, int, int]:
    """Fold this run's cards into the ledger.

    Returns:
        ``(new, carried, rebounded)``.
    """
    stamp = now.isoformat()
    cycle = store.cycle_for(now)
    new = carried = rebounded = 0

    for card in cards:
        key = card["id"]
        entry = ledger.get(key)

        if entry is None:
            ledger[key] = store.LedgerEntry(
                opportunity=card,
                first_seen=stamp, last_seen=stamp, last_checked_at=stamp,
                seen_count=1, miss_streak=0,
                # On a category's very first run every listing looks brand new,
                # including a program open since 2019. Marking them keeps them out
                # of the fresh tiers instead of flooding the deck.
                backfilled=cold_start,
                still_live=True, still_live_checked_at=stamp,
                cycle=cycle,
            )
            new += 1
            continue

        carried += 1
        if entry.miss_streak > 0 or entry.ghosted_at:
            rebounded += 1
            entry.rebound_count += 1
            entry.last_rebound_at = stamp
            entry.ghosted_at = None

        entry.miss_streak = 0
        entry.last_seen = stamp
        entry.last_checked_at = stamp
        entry.seen_count += 1
        entry.still_live = True
        entry.still_live_checked_at = stamp

        previous = entry.opportunity or {}
        # A listing that gains a real posting date stops being backfilled.
        if card.get("posted_at") and previous.get("date_source") != "source":
            entry.backfilled = False
        card["first_seen_note"] = previous.get("first_seen_note")
        entry.opportunity = card

    return new, carried, rebounded


# --- Ghosting --------------------------------------------------------------

def ghost_check(
    ledger: dict[str, store.LedgerEntry],
    present_ids: dict[str, set[str]],
    outcomes: dict[str, str],
    previous_counts: dict[str, int],
    now: datetime,
) -> tuple[int, list[str]]:
    """Increment miss streaks and ghost listings that vanished from their board.

    A listing is only ghostable when **its own source unit** reported ``ok`` this
    run. That gate is the whole safety story: a rate-limited board returns an empty
    list, and without per-unit outcomes an empty list is indistinguishable from a
    board that genuinely closed every posting.

    Args:
        ledger: The ledger, already reconciled with this run's cards.
        present_ids: ``{unit: {card ids seen this run}}``, unfiltered.
        outcomes: ``{unit: "ok"|"missing"|"failed"|"truncated"}``.
        previous_counts: ``{unit: how many ids that unit returned last run}``.
        now: Reference time.

    Returns:
        ``(ghosted_count, units_treated_as_cliffs)``.
    """
    stamp = now.isoformat()
    cliffs: list[str] = []

    healthy = {u for u, o in outcomes.items() if o == "ok"}

    # A board does not lose four fifths of its listings overnight. A scraper does.
    for unit in list(healthy):
        before = previous_counts.get(unit, 0)
        after = len(present_ids.get(unit, ()))
        if before >= 20 and after < before * (1 - CLIFF_RATIO):
            healthy.discard(unit)
            cliffs.append(f"{unit} ({before} -> {after})")

    ghosted = 0
    for entry in ledger.values():
        card = entry.opportunity or {}
        if card.get("origin") == "manual":
            # No board to vanish from. Nothing automated ever kills a coffee date.
            continue

        units = set(card.get("sources") or [])
        checkable = units & healthy
        if not checkable:
            continue  # not scraped, or scraped badly: conclude nothing

        seen_now = any(card.get("id") in present_ids.get(u, ()) for u in checkable)
        if seen_now:
            continue

        entry.miss_streak += 1
        entry.last_checked_at = stamp
        entry.still_live = False
        entry.still_live_checked_at = stamp
        if entry.miss_streak >= GHOST_AFTER_MISSES and not entry.ghosted_at:
            entry.ghosted_at = stamp
            ghosted += 1

    return ghosted, cliffs


# --- The pipeline ----------------------------------------------------------

def refresh(
    config: dict,
    fetchers: dict[str, Callable[[], tuple[list[Any], str]]],
    routing: dict[str, Sequence[str]],
    now: datetime | None = None,
) -> RunReport:
    """Run one refresh end to end.

    Args:
        config: ``{"profile": {...}, "categories": {...}, "category_precedence": [...]}``.
        fetchers: ``{unit: callable}`` returning ``(opportunities, outcome)``. Injected
            so this is testable without a network.
        routing: ``{unit: [categories that route to it]}``, used for fingerprints.
        now: Reference time.

    Returns:
        A :class:`RunReport`. The ledger, presence and run journal are written.
    """
    now = now or datetime.now(timezone.utc)
    report = RunReport(started_at=now.isoformat())
    categories = config.get("categories", {})
    profile = config.get("profile", {})
    precedence = config.get("category_precedence", [])

    with store.exclusive():
        ledger = store.load_ledger()
        presence = store.load_presence()
        runs = store.load_runs()

        fingerprints = filters.units_for(categories, routing)
        previous_counts = {u: len(p.get("ids", [])) for u, p in presence.items()}

        # --- fetch -------------------------------------------------------
        outcomes: dict[str, str] = {}
        present_ids: dict[str, set[str]] = {}
        raw_cards: list[dict] = []

        for unit, fetch in fetchers.items():
            try:
                items, outcome = fetch()
            except Exception as exc:  # noqa: BLE001 - one bad source must not end the run
                outcomes[unit] = "failed"
                report.errors.append(f"{unit}: {exc}")
                store.record_run(runs, unit, "failed")
                continue

            outcomes[unit] = outcome
            store.record_run(runs, unit, outcome)
            cards = [to_card(item, unit) for item in items]
            present_ids[unit] = {c["id"] for c in cards if c["id"]}
            raw_cards.extend(cards)
            report.fetched += len(cards)

        report.units_ok = sum(1 for o in outcomes.values() if o == "ok")
        report.units_missing = sum(1 for o in outcomes.values() if o == "missing")
        report.units_failed = len(outcomes) - report.units_ok - report.units_missing

        # --- label, then filter ------------------------------------------
        kept: list[dict] = []
        for card in raw_cards:
            verdict = filters.label(
                card["title"], card["description"], card["location"],
                categories, profile, precedence, card.get("company", ""),
                card.get("posted_at"),
            )
            if not verdict.categories:
                report.dropped_by_filter += 1
                continue
            if verdict.dropped_reason:
                report.dropped_by_rule += 1
                continue
            card["categories"] = verdict.categories
            card["primary_category"] = verdict.primary
            card["penalties"] = verdict.penalties
            card["blockers"] = verdict.blockers
            # Stored as a fact, not as a verdict. Which terms you are hunting is a
            # config value that changes every August; what the listing said it was
            # for does not, and re-reading it from a description we may no longer
            # have is not a migration worth owing ourselves.
            card["terms"] = verdict.terms
            card["term_source"] = verdict.term_source
            kept.append(card)

        merged = dedupe(kept)

        # --- reconcile ---------------------------------------------------
        cold = not ledger
        report.new, report.carried, report.rebounded = reconcile(merged, ledger, now, cold)

        # --- ghost check -------------------------------------------------
        gateable: dict[str, str] = {}
        for unit, outcome in outcomes.items():
            stored = presence.get(unit, {}).get("filter_fingerprint")
            current = fingerprints.get(unit)
            if stored is not None and current is not None and stored != current:
                # Filters changed since the last run, so absence proves nothing.
                report.baseline_only.append(unit)
                continue
            gateable[unit] = outcome

        report.ghosted, report.cliffs = ghost_check(
            ledger, present_ids, gateable, previous_counts, now
        )

        # --- persist -----------------------------------------------------
        for unit in outcomes:
            presence[unit] = {
                "run_count": runs.get(unit, {}).get("count", 1),
                "last_run_at": now.isoformat(),
                "last_outcome": outcomes[unit],
                "ids": sorted(present_ids.get(unit, ())),
                "prev_ids_n": previous_counts.get(unit, 0),
                "filter_fingerprint": fingerprints.get(unit),
            }

        store.save_ledger(ledger)
        store.save_presence(presence)
        store.save_runs(runs)

    report.finished_at = datetime.now(timezone.utc).isoformat()
    return report


# --- Self-check ------------------------------------------------------------

if __name__ == "__main__":
    import shutil
    import tempfile
    from pathlib import Path

    sandbox = Path(tempfile.mkdtemp(prefix="jobmon-pipeline-"))
    store.HOME = sandbox
    store.LEDGER = sandbox / "ledger.json"
    store.DECISIONS_LOG = sandbox / "decisions.jsonl"
    store.DECISIONS = sandbox / "decisions.json"
    store.PRESENCE = sandbox / "presence.json"
    store.RUNS = sandbox / "runs.json"
    store.DESCRIPTIONS = sandbox / "descriptions"
    store.LOCK = sandbox / ".lock"

    checks: list[tuple[str, bool]] = []

    def check(label_text: str, condition: bool) -> None:
        checks.append((label_text, condition))

    class Fake:
        def __init__(self, title, url, company="Acme", location="Boston, MA",
                     date_posted=None, description="Robots and firmware."):
            self.title, self.url, self.company = title, url, company
            self.location, self.date_posted, self.description = location, date_posted, description
            self.source = "test"
            self.last_modified = None

    CONFIG = {
        "profile": {"levels": ["internship"], "locations": ["United States"],
                    "remote_ok": True, "work_auth": "us-citizen"},
        "category_precedence": ["hardware", "jobs"],
        "categories": {
            "hardware": {"enabled": True, "keywords": ["robotics", "firmware", "embedded"],
                         "exclude_keywords": ["senior"]},
            "jobs": {"enabled": True, "keywords": ["software engineer"],
                     "exclude_keywords": ["senior"]},
        },
    }
    ROUTING = {"greenhouse:acme": ["hardware", "jobs"]}

    A = Fake("Robotics Engineer Intern", "https://boards.greenhouse.io/acme/jobs/1")
    B = Fake("Firmware Intern", "https://boards.greenhouse.io/acme/jobs/2")
    C = Fake("Senior Robotics Engineer", "https://boards.greenhouse.io/acme/jobs/3")

    r1 = refresh(CONFIG, {"greenhouse:acme": lambda: ([A, B, C], "ok")}, ROUTING)
    check("first run adds the matching listings", r1.new == 2)
    check("a senior title is excluded", r1.dropped_by_filter == 1)
    check("first run marks entries backfilled",
          all(e.backfilled for e in store.load_ledger().values()))

    r2 = refresh(CONFIG, {"greenhouse:acme": lambda: ([A, B], "ok")}, ROUTING)
    check("second run carries them over", r2.carried == 2 and r2.new == 0)

    # B disappears from a HEALTHY board -> miss streak, then ghosted.
    r3 = refresh(CONFIG, {"greenhouse:acme": lambda: ([A], "ok")}, ROUTING)
    check("one miss does not ghost", r3.ghosted == 0)
    r4 = refresh(CONFIG, {"greenhouse:acme": lambda: ([A], "ok")}, ROUTING)
    check("two consecutive misses ghost", r4.ghosted == 1)

    # A FAILED unit must never ghost anything, even returning nothing.
    r5 = refresh(CONFIG, {"greenhouse:acme": lambda: ([], "failed")}, ROUTING)
    check("a failed unit ghosts nothing", r5.ghosted == 0)

    # Rebound: B comes back.
    r6 = refresh(CONFIG, {"greenhouse:acme": lambda: ([A, B], "ok")}, ROUTING)
    check("a returning listing is a rebound, not a new listing",
          r6.rebounded >= 1 and r6.new == 0)

    # Editing a keyword must not ghost anything.
    edited = {**CONFIG, "categories": {
        **CONFIG["categories"],
        "hardware": {**CONFIG["categories"]["hardware"], "keywords": ["firmware"]},
    }}
    r7 = refresh(edited, {"greenhouse:acme": lambda: ([A, B], "ok")}, ROUTING)
    check("a filter change makes the run baseline-only",
          r7.baseline_only == ["greenhouse:acme"] and r7.ghosted == 0)

    # Cliff guard.
    many = [Fake(f"Firmware Intern {i}", f"https://boards.greenhouse.io/acme/jobs/1{i}")
            for i in range(40)]
    refresh(CONFIG, {"greenhouse:acme": lambda: (many, "ok")}, ROUTING)
    r9 = refresh(CONFIG, {"greenhouse:acme": lambda: (many[:2], "ok")}, ROUTING)
    check("an 80% single-run collapse is treated as a failure, not mass closure",
          r9.cliffs and r9.ghosted == 0)

    # Dedupe across two ATSes.
    lever = Fake("Robotics Engineer Intern", "https://jobs.lever.co/acme/xyz-987")
    cards = [to_card(A, "greenhouse:acme"), to_card(lever, "lever:acme")]
    check("the same role on two boards collapses to one card", len(dedupe(cards)) == 1)
    check("both sources are kept on the merged card",
          set(dedupe(cards)[0]["sources"]) == {"greenhouse:acme", "lever:acme"})

    # A dated copy should win over an undated one, whichever arrives first.
    undated = to_card(Fake("Test Role", "https://a.com/1"), "u1")
    dated = to_card(Fake("Test Role", "https://b.com/2", date_posted="2026-08-01"), "u2")
    check("dedupe prefers a real posting date, order-independently",
          dedupe([undated, dated])[0]["date_source"] == "source"
          and dedupe([dated, undated])[0]["date_source"] == "source")

    shutil.rmtree(sandbox, ignore_errors=True)

    failed = [t for t, ok in checks if not ok]
    for t, ok in checks:
        print(f"  {'ok  ' if ok else 'FAIL'}  {t}")
    print(f"\n{len(checks) - len(failed)}/{len(checks)} passed")
    raise SystemExit(1 if failed else 0)
