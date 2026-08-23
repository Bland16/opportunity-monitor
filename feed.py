"""Build ``feed.json`` -- the only thing the UI reads.

The feed is **purely derived** from the ledger plus decisions. Nothing here is a
source of truth, which is what makes a crash recoverable: delete the feed and the
next build reproduces it exactly.

Two partitions matter:

* Decided cards are **marked, not dropped**. Dropping them left undo with nothing
  to restore, gave the matches list no card bodies, and reported saved listings as
  dead after a partial refresh.
* :func:`publish` writes a **whitelist projection**, never a blacklist redaction.
  The published file goes to a public GitHub Pages repo, and a blacklist over key
  names would happily ship ``interest_pct`` -- which is decision-derived -- along
  with your company watchlist and your citizenship status.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Final, Iterable

import filter as filters
import normalize
import rank as ranker
import store

FEED_VERSION: int = 1

#: Days a saved-but-unapplied match survives before it becomes an Exfling.
EXFLING_DAYS: float = 5.0

#: Exactly what a published card may contain. Anything not on this list is dropped,
#: including fields that do not exist yet.
PUBLIC_FIELDS: frozenset[str] = frozenset({
    "id", "title", "company", "location", "remote", "description", "tags",
    "url", "canonical_url", "posted_at", "date_source", "deadline", "status",
    "age_days", "portrait_index",
})


def _portrait_index(card: dict, pool_size: int = 28) -> int:
    """Stable avatar for a company.

    Hashing the company rather than the listing means every Anduril role shows the
    same face across refreshes, which is what makes the roster read as recognition
    instead of decoration.
    """
    import hashlib

    key = (card.get("company") or card.get("sources", [""])[0] or "?").strip().lower()
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
    hardware = {"hardware", "robotics", "embedded", "mechatronics", "pcb", "controls"}
    tags = set(card.get("tags") or [])
    if tags & hardware and card.get("origin") != "manual":
        return 14 + int(digest, 16) % 14        # robot half of the roster
    return int(digest, 16) % 14                  # human half


def _match_score(card: dict, categories: dict[str, dict]) -> float:
    """Keyword overlap, 0..1, with title hits weighted above body hits."""
    best = 0.0
    for name in card.get("categories") or []:
        config = categories.get(name) or {}
        keywords = config.get("keywords") or []
        if not keywords:
            best = max(best, 0.4)  # a browse-everything category is weak evidence
            continue
        result = filters.match_category(
            card.get("title", ""), card.get("description", ""), keywords,
            config.get("exclude_keywords") or [],
        )
        if not result.matched:
            continue
        coverage = min(1.0, len(result.terms) / max(1, min(3, len(keywords))))
        best = max(best, 0.55 * coverage + (0.45 if result.in_title else 0.0))
    return round(best, 4)


def _public_card(card: dict, ranked: ranker.Ranked, lane: str | None = None) -> dict:
    """Assemble what the UI receives for one card."""
    out = {
        "id": card["id"],
        "title": card.get("title", ""),
        "company": card.get("company", ""),
        "location": card.get("location", ""),
        "description": card.get("description", ""),
        "tags": card.get("tags") or [],
        "categories": card.get("categories") or [],
        "primary_category": card.get("primary_category"),
        "url": card.get("url", ""),
        "apply_url": card.get("url", ""),
        "origin": card.get("origin", "scraped"),
        "posted_at": card.get("posted_at"),
        "date_source": card.get("date_source"),
        "deadline": card.get("deadline"),
        "age_days": round(ranked.age_days, 2) if ranked.dated else None,
        "days_left": round(ranked.days_left, 1) if ranked.days_left is not None else None,
        "ttl_days": round(ranked.ttl_days, 1),
        "urgency": round(ranked.urgency, 3),
        "status": ranked.status,
        "statusIcon": {"hot": "hot", "fresh": "fresh", "warm": "fresh",
                       "stale": "cooling", "undated": "cooling",
                       "ghosted": "ghosted", "expired": "exfling"}[ranked.status],
        "tier": ranked.tier,
        "terms": _terms_of(card),
        "interest_pct": ranked.interest_pct,
        "fit_pct": card.get("fit_pct"),
        "requirements": card.get("requirements") or [],
        "blockers": card.get("blockers") or [],
        "portrait_index": _portrait_index(card),
        "lane": lane,
        "referral": bool(card.get("referral")),
        "warmth": card.get("warmth"),
        "still_live": None if card.get("origin") == "manual" else True,
        "link_ok": card.get("link_ok"),
        "link_note": card.get("link_note"),
    }
    return out


#: What the deck does with a listing that names no term at all. ``"keep"`` is the
#: default and shows it: three listings in four name no season, plenty of real
#: internships leave it to the JD body, and silence is not evidence of the wrong
#: cycle. ``"exclude"`` narrows the deck to listings that positively say so.
UNKNOWN_POLICIES: Final[tuple[str, ...]] = ("keep", "exclude")


def _terms_of(card: dict) -> list[str]:
    """The terms a card is for, read off it or derived from its text.

    Entries written before terms existed carry no field, and treating those as
    unknown would have made the gate a coin flip on the age of the row rather than
    on what the listing says. Derived terms are cached back onto the card so the UI
    shows the same evidence the gate used; the ledger is not rewritten for it,
    since the next refresh records the field for real.
    """
    terms = card.get("terms")
    if terms is None:
        terms, _ = normalize.parse_terms(
            card.get("title") or "", card.get("description") or "",
            card.get("posted_at"))
        card["terms"] = terms
    return terms


def _gate_reason(card: dict, profile: dict) -> str | None:
    """Why this card is held out of the deck, or None when it belongs there.

    Both gates are off unless configured, and either can be turned off on its own.
    Neither removes anything: the ledger keeps every listing the scrapers found,
    and clearing the setting brings the cards straight back on the next rebuild.
    """
    wanted_kinds = [str(k).lower() for k in (profile.get("kinds") or []) if k]
    if wanted_kinds:
        kinds = normalize.detect_kinds(card.get("title") or "")
        if not any(k in wanted_kinds for k in kinds):
            # Title-only, so this is silence rather than contradiction -- but a
            # title is how a listing announces what it is, and an internship that
            # does not say so in the title is rare enough to be worth the miss.
            return f"title names no {' or '.join(wanted_kinds)}"

    wanted_terms = profile.get("terms") or []
    if wanted_terms:
        verdict = normalize.term_matches(_terms_of(card), wanted_terms)
        if verdict.drop:
            return verdict.reason
        if verdict.unknown:
            policy = str(profile.get("terms_unknown", "keep")).lower()
            if policy == "exclude":
                return "names no term"
    return None


def build(config: dict, now: datetime | None = None, deck_size: int = 40) -> dict:
    """Assemble the feed from the ledger and decisions.

    Args:
        config: The v3 config dict.
        now: Reference time.
        deck_size: How many cards the deck holds.

    Returns:
        The feed as a plain dict; also written to ``<store>/feed.json``.
    """
    now = now or datetime.now(timezone.utc)
    categories = config.get("categories", {})
    profile = config.get("profile", {})
    weights = profile.get("weights")

    ledger = store.load_ledger()
    decisions = store.load_decisions()
    runs = store.load_runs()
    total_runs = max((r.get("count", 0) for r in runs.values()), default=0)

    saves = sum(1 for d in decisions.values() if d.get("verdict") in ("saved", "applied"))
    type_active = False  # Your Type is not built yet; the gate stays shut.

    scored: list[tuple[str, Any, ranker.Ranked]] = []
    for key, entry in ledger.items():
        card = entry.opportunity or {}
        card["match_score"] = _match_score(card, categories)
        result = ranker.rank(entry, now, weights, saves, type_active, total_runs)
        scored.append((key, entry, result))

    # --- the deck gates ------------------------------------------------------
    # This is the whole enforcement point. The scrapers fetch everything and the
    # ledger keeps everything; what you are hunting this season decides only what
    # the deck draws from. That ordering matters twice over: ghosting compares
    # source presence between runs and needs the unfiltered set, and a preference
    # that changes every August must never be able to delete a listing.
    #
    # Only the deck is gated. Matches and exflings are your own decisions, and a
    # saved card must not disappear because you moved the target cycle in August.
    held: list[tuple[str, Any, ranker.Ranked]] = []
    on_target: list[tuple[str, Any, ranker.Ranked]] = []
    for key, entry, result in scored:
        if key in decisions:
            continue
        reason = _gate_reason(entry.opportunity or {}, profile)
        (held if reason is not None else on_target).append((key, entry, result))

    undecided = on_target
    deck_ids = ranker.compose_deck(
        [(k, e, r) for k, e, r in undecided if not r.archived], deck_size, type_active
    )
    by_id = {k: (e, r) for k, e, r in scored}

    deck = []
    for card_id in deck_ids:
        entry, result = by_id[card_id]
        lane = ranker.lane_for(card_id, deck_ids, type_active)
        deck.append(_public_card(entry.opportunity, result, lane))

    matches, exflings, archive = [], [], []
    for key, entry, result in scored:
        decision = decisions.get(key)
        card = entry.opportunity or {}
        if decision and decision.get("verdict") in ("saved", "applied"):
            public = _public_card(card, result)
            public["verdict"] = decision["verdict"]
            public["decided_at"] = decision.get("decided_at")
            public["still_live"] = (
                None if card.get("origin") == "manual" else bool(entry.still_live)
            )
            decided = ranker._iso(decision.get("decided_at"))
            stale_save = (
                decision["verdict"] == "saved"
                and decided is not None
                and (now - decided) > timedelta(days=EXFLING_DAYS)
                and card.get("origin") != "manual"
            )
            (exflings if stale_save else matches).append(public)
        elif result.archived and not decision:
            archive.append(_public_card(card, result))

    hot = sum(1 for c in deck if c["status"] == "hot")
    feed = {
        "version": FEED_VERSION,
        "generated_at": now.isoformat(),
        "last_refresh_at": max((r.get("last_run_at", "") for r in runs.values()),
                               default=""),
        "stats": {
            "ledger": len(ledger),
            "deck": len(deck),
            "pool": len(undecided),
            "matches": len(matches),
            "exflings": len(exflings),
            "archived": len(archive),
            # A gated deck and an empty pipeline look identical from the deck, so
            # what the gates held back is reported next to what they let through.
            "held_back": len(held),
            "terms": list(profile.get("terms") or []),
            "terms_unknown": profile.get("terms_unknown", "keep"),
            "kinds": list(profile.get("kinds") or []),
            "decided": len(decisions),
            "hot": hot,
            "applied": sum(1 for d in decisions.values() if d.get("verdict") == "applied"),
            "passed": sum(1 for d in decisions.values() if d.get("verdict") == "passed"),
            "by_category": _by_category(scored),
        },
        "sources": {
            unit: {"ok": info.get("last_outcome") == "ok",
                   "n": len(info.get("ids", [])),
                   "checked_at": info.get("last_run_at")}
            for unit, info in store.load_presence().items()
        },
        "your_type": {"active": type_active, "n_saves": saves},
        "deck": deck,
        "matches": matches,
        "exflings": exflings,
        "nudges": _nudges(matches, exflings, now),
        "applications": [],
        "rejections": [],
        "archive_count": len(archive),
    }

    store.write_json(store.HOME / "feed.json", feed)
    store.write_json(store.HOME / "archive.json",
                     {"version": FEED_VERSION, "generated_at": now.isoformat(),
                      "archive": archive})
    return feed


def _by_category(scored: Iterable[tuple[str, Any, ranker.Ranked]]) -> dict[str, int]:
    """Count cards by primary category, so each is counted exactly once."""
    counts: dict[str, int] = {}
    for _key, entry, _result in scored:
        primary = (entry.opportunity or {}).get("primary_category") or "other"
        counts[primary] = counts.get(primary, 0) + 1
    return dict(sorted(counts.items(), key=lambda kv: -kv[1]))


def _nudges(matches: list[dict], exflings: list[dict], now: datetime) -> list[dict]:
    """Build the nudge lane.

    Everything is computed here, on demand. There is no scheduler and nothing is
    pushed -- if the app is not open, the nudge does not exist.
    """
    out: list[dict] = []
    for card in exflings[:3]:
        out.append({
            "title": "Exfling", "action": "APPLY NOW",
            "body": f"You saved {card['company']} more than {EXFLING_DAYS:.0f} days "
                    f"ago and never applied.",
        })
    soon = [c for c in matches if c.get("days_left") is not None
            and c["urgency"] > 0 and c["days_left"] < 3]
    for card in soon[:2]:
        out.append({
            "title": "Deadline close", "action": "OPEN PORTAL",
            "body": f"{card['company']} closes in {card['days_left']:.0f} days.",
        })
    return out


# --- Publishing ------------------------------------------------------------

def publish(dest: Path | str = "docs") -> dict[str, int]:
    """Write a redacted feed for a public host.

    A whitelist projection, not a blacklist: the published card carries exactly
    :data:`PUBLIC_FIELDS` and nothing else, and the deck is ordered by
    ``posted_at`` rather than by ``interest_pct`` -- the ranking is itself a
    decision-derived artifact.

    Args:
        dest: Directory to write into.

    Returns:
        Counts of what was published.

    Raises:
        store.StoreError: If personal data is found inside the destination tree.
    """
    dest = Path(dest)
    for risky in ("applications.json", "decisions.json", "decisions.jsonl", "ledger.json"):
        if (dest / risky).exists():
            raise store.StoreError(
                f"Refusing to publish: {dest / risky} exists inside the publish tree."
            )

    feed = store.read_json(store.HOME / "feed.json", None)
    if not feed:
        raise store.StoreError("No feed to publish. Run a refresh first.")

    cards = [
        {k: v for k, v in card.items() if k in PUBLIC_FIELDS}
        for card in feed.get("deck", [])
    ]
    cards.sort(key=lambda c: c.get("posted_at") or "", reverse=True)

    public = {
        "version": FEED_VERSION,
        "generated_at": feed.get("generated_at"),
        "deck": cards,
        "sources": {
            "units_ok": sum(1 for s in feed.get("sources", {}).values() if s.get("ok")),
            "units_failed": sum(1 for s in feed.get("sources", {}).values()
                                if not s.get("ok")),
        },
    }

    dest.mkdir(parents=True, exist_ok=True)
    store.write_json(dest / "feed.json", public)
    return {"cards": len(cards)}


def assert_no_leak(public: dict, private: dict) -> list[str]:
    """Return every private key that leaked into a published payload.

    Set equality on keys at every level, because a blacklist over names cannot
    catch a decision-derived field like ``interest_pct`` that shares no name with
    anything in the decisions file.
    """
    leaks: list[str] = []
    for key in ("matches", "exflings", "your_type", "nudges", "applications",
                "rejections", "stats"):
        if key in public:
            leaks.append(f"top-level {key!r}")
    for card in public.get("deck", []):
        for key in card:
            if key not in PUBLIC_FIELDS:
                leaks.append(f"card field {key!r}")
    return sorted(set(leaks))


# --- Self-check ------------------------------------------------------------

if __name__ == "__main__":
    import shutil
    import tempfile

    sandbox = Path(tempfile.mkdtemp(prefix="jobmon-feed-"))
    store.configure(sandbox)

    NOW = datetime(2026, 8, 21, 12, 0, tzinfo=timezone.utc)
    CONFIG = {"profile": {"levels": ["internship"], "locations": ["United States"]},
              "categories": {"hardware": {"enabled": True,
                                          "keywords": ["robotics", "firmware"],
                                          "exclude_keywords": []}}}

    def make(key, title, days, company="Acme", origin="scraped"):
        return store.LedgerEntry(
            opportunity={"id": key, "title": title, "company": company,
                         "location": "Boston, MA", "description": "Robots.",
                         "tags": ["robotics"], "categories": ["hardware"],
                         "primary_category": "hardware", "origin": origin,
                         "url": f"https://x.test/{key}",
                         "posted_at": (NOW - timedelta(days=days)).isoformat(),
                         "date_source": "source", "closed_marker": False},
            first_seen=(NOW - timedelta(days=days)).isoformat(),
            last_seen=NOW.isoformat(), seen_count=3, still_live=True)

    ledger = {f"c{i}": make(f"c{i}", f"Robotics Intern {i}", i * 0.2) for i in range(30)}
    store.save_ledger(ledger)

    store.append_decision({"id": "c0", "verdict": "saved",
                           "decided_at": (NOW - timedelta(days=9)).isoformat()})
    store.append_decision({"id": "c1", "verdict": "saved", "decided_at": NOW.isoformat()})
    store.append_decision({"id": "c2", "verdict": "applied", "decided_at": NOW.isoformat()})
    store.append_decision({"id": "c3", "verdict": "passed", "decided_at": NOW.isoformat()})

    feed = build(CONFIG, NOW, deck_size=12)
    checks: list[tuple[str, bool]] = []

    def check(t, c):
        checks.append((t, c))

    check("the deck fills", len(feed["deck"]) == 12)
    check("decided cards are not in the deck",
          not any(c["id"] in {"c0", "c1", "c2", "c3"} for c in feed["deck"]))
    check("a stale save becomes an Exfling",
          [c["id"] for c in feed["exflings"]] == ["c0"])
    check("recent saves stay matches",
          {c["id"] for c in feed["matches"]} == {"c1", "c2"})
    check("an applied card keeps its verdict",
          any(c["verdict"] == "applied" for c in feed["matches"]))
    check("a pass appears in neither list",
          not any(c["id"] == "c3" for c in feed["matches"] + feed["exflings"]))
    check("the Exfling raises a nudge", any(n["title"] == "Exfling" for n in feed["nudges"]))
    check("a fresh undecided card is hot in the deck",
          feed["stats"]["hot"] >= 1
          and any(c["status"] == "hot" for c in feed["deck"]))
    check("cards carry an apply url", all(c["apply_url"] for c in feed["deck"]))

    # --- the deck gates ------------------------------------------------------
    gatecase = dict(ledger)

    def termed(key, title, terms):
        gatecase[key] = make(key, title, 0.1)
        gatecase[key].opportunity["terms"] = terms
        return gatecase[key]

    termed("s27", "Robotics Intern", ["summer-2027"])
    termed("f26", "Robotics Intern", ["fall-2026"])
    termed("both", "Robotics Intern", ["winter-2027", "summer-2027"])
    termed("none", "Robotics Intern", [])
    termed("fulltime", "Robotics Engineer", ["summer-2027"])
    termed("prog", "Robotics Rotational Program", [])
    # c1 is a save, and it is for the wrong cycle on purpose.
    gatecase["c1"].opportunity["terms"] = ["fall-2026"]
    store.save_ledger(gatecase)

    hunting = {**CONFIG, "profile": {**CONFIG["profile"], "terms": ["Summer 2027"]}}
    gated = build(hunting, NOW, deck_size=60)
    ids = {c["id"] for c in gated["deck"]}
    check("the right cycle is in the deck", "s27" in ids)
    check("the wrong cycle is not", "f26" not in ids)
    check("a listing offering several terms counts if any of them match",
          "both" in ids)
    check("an unstated term is shown by default", "none" in ids)
    check("the gate reports what it held back", gated["stats"]["held_back"] == 1)
    check("the deck says which terms it is showing",
          gated["stats"]["terms"] == ["Summer 2027"])
    check("a save for the wrong cycle stays a match",
          "c1" in {c["id"] for c in gated["matches"]})

    strict = {**CONFIG, "profile": {**CONFIG["profile"], "terms": ["summer-2027"],
                                    "terms_unknown": "exclude"}}
    only = build(strict, NOW, deck_size=60)
    check("excluding unstated terms leaves only the ones that say so",
          {c["id"] for c in only["deck"]} == {"s27", "both", "fulltime"})
    check("the gate still keeps decided cards",
          "c1" in {c["id"] for c in only["matches"]})

    kinds = {**CONFIG, "profile": {**CONFIG["profile"],
                                   "kinds": ["internship", "program"]}}
    kinded = build(kinds, NOW, deck_size=60)
    kids = {c["id"] for c in kinded["deck"]}
    check("an internship title passes the kind gate", "s27" in kids)
    check("a program title passes the kind gate", "prog" in kids)
    check("a plain engineer title does not", "fulltime" not in kids)
    check("the kind gate is reported",
          kinded["stats"]["kinds"] == ["internship", "program"])

    both_gates = {**CONFIG, "profile": {**CONFIG["profile"],
                                        "terms": ["summer-2027"],
                                        "terms_unknown": "exclude",
                                        "kinds": ["internship"]}}
    check("the gates compose",
          {c["id"] for c in build(both_gates, NOW, deck_size=60)["deck"]}
          == {"s27", "both"})

    check("no preference at all restores the whole deck",
          len(build(CONFIG, NOW, deck_size=60)["deck"]) > len(only["deck"]))

    store.save_ledger(ledger)
    feed = build(CONFIG, NOW, deck_size=12)
    check("portraits are stable per company",
          len({c["portrait_index"] for c in feed["deck"]}) == 1)
    check("a lane label appears on the tenth slot",
          feed["deck"][9]["lane"] is not None)

    pub_dir = sandbox / "docs"
    publish(pub_dir)
    published = json.loads((pub_dir / "feed.json").read_text(encoding="utf-8"))
    leaks = assert_no_leak(published, feed)
    check("nothing private is published", leaks == [])
    check("the published deck is ordered by date, not by score",
          [c["posted_at"] for c in published["deck"]]
          == sorted((c["posted_at"] for c in published["deck"]), reverse=True))
    check("published sources are an aggregate only",
          set(published["sources"]) == {"units_ok", "units_failed"})

    (pub_dir / "ledger.json").write_text("{}", encoding="utf-8")
    try:
        publish(pub_dir)
        check("publish refuses when personal data sits in the tree", False)
    except store.StoreError:
        check("publish refuses when personal data sits in the tree", True)

    shutil.rmtree(sandbox, ignore_errors=True)
    failed = [t for t, ok in checks if not ok]
    for t, ok in checks:
        print(f"  {'ok  ' if ok else 'FAIL'}  {t}")
    print(f"\n{len(checks) - len(failed)}/{len(checks)} passed")
    raise SystemExit(1 if failed else 0)
