"""Freshness, status, tiers and the match score.

Two rules shape everything here:

* **Age never archives.** Applying an age-based TTL to real data archived 85% of
  currently-open, applicable postings -- live Fall internships at 50-70 days old.
  Only *evidence* archives: a closed marker, a passed deadline, or ghosting. TTL
  ranks.
* **Status and urgency are separate axes.** A listing posted two hours ago with a
  deadline in 48 hours is both hot and urgent. One enum cannot carry both, and
  collapsing them silently dropped fresh listings out of the "posted today" count.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterable, Sequence

#: Per-category clocks. ``ttl`` ranks and drives "stale"; it never archives.
CLOCKS: dict[str, dict[str, float]] = {
    "jobs":       {"half_life": 2.0,  "ttl": 21,  "ttl_undated": 14},
    "hardware":   {"half_life": 4.0,  "ttl": 45,  "ttl_undated": 21},
    "programs":   {"half_life": 21.0, "ttl": 90,  "ttl_undated": 90},
    "research":   {"half_life": 21.0, "ttl": 120, "ttl_undated": 120},
    "leadership": {"half_life": 14.0, "ttl": 60,  "ttl_undated": 60},
    "ambassador": {"half_life": 14.0, "ttl": 60,  "ttl_undated": 60},
}
DEFAULT_CLOCK: dict[str, float] = {"half_life": 7.0, "ttl": 45, "ttl_undated": 30}

#: How near a deadline has to be before urgency starts to bite, in days.
URGENCY_WINDOW: float = 21.0

#: Continuous presence past this multiple of TTL marks a listing stale.
STALE_AT: float = 3.0

DEFAULT_WEIGHTS: dict[str, float] = {
    "recency": 0.30, "match": 0.40, "type": 0.20, "signals": 0.10,
}


def _iso(value: str | None) -> datetime | None:
    """Parse an ISO string to an aware datetime, or None."""
    if not value:
        return None
    try:
        stamp = datetime.fromisoformat(value)
    except (ValueError, TypeError):
        return None
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)


def clock_for(categories: Sequence[str], dated: bool) -> tuple[float, float]:
    """Return ``(half_life, ttl)`` for a listing in one or more categories.

    Takes the **maximum** of every matching category, so a listing that is both a
    ``jobs`` and a ``hardware`` match is never killed early by the shorter clock.
    Category order must never decide this -- it silently picked a 2x half-life and
    a 2.1x TTL depending on JSON key order.
    """
    if not categories:
        base = DEFAULT_CLOCK
        return base["half_life"], (base["ttl"] if dated else base["ttl_undated"])
    clocks = [CLOCKS.get(c, DEFAULT_CLOCK) for c in categories]
    half_life = max(c["half_life"] for c in clocks)
    ttl = max(c["ttl"] if dated else c["ttl_undated"] for c in clocks)
    return half_life, ttl


@dataclass(slots=True)
class Ranked:
    """Everything the feed needs about one card's position."""

    age_days: float = 0.0
    effective_posted_at: str | None = None
    dated: bool = False
    half_life: float = 7.0
    ttl_days: float = 45.0
    effective_ttl: float = 45.0
    days_left: float | None = None
    urgency: float = 0.0
    status: str = "undated"
    archived: bool = False
    expiry_reason: str | None = None
    tier: int = 3
    recency: float = 0.0
    match: float = 0.0
    type_score: float = 0.5
    signals: float = 0.5
    interest_pct: int = 0
    parts: dict[str, float] = field(default_factory=dict)


def rank(
    entry: Any,
    now: datetime | None = None,
    weights: dict[str, float] | None = None,
    n_positive: int = 0,
    type_active: bool = False,
    expected_runs: int = 0,
) -> Ranked:
    """Compute freshness, status, tier and match score for one ledger entry.

    Args:
        entry: A :class:`store.LedgerEntry`.
        now: Reference time.
        weights: User weights; normalized internally.
        n_positive: Saves so far, for the Your Type ramp.
        type_active: Whether the model passed its activation gate.
        expected_runs: Refreshes since this entry was first seen, for staleness.

    Returns:
        A :class:`Ranked`.
    """
    now = now or datetime.now(timezone.utc)
    card = entry.opportunity or {}
    out = Ranked()

    # --- effective date --------------------------------------------------
    posted = _iso(card.get("posted_at"))
    out.dated = card.get("date_source") == "source" and posted is not None
    effective = posted if out.dated else _iso(entry.first_seen)
    out.effective_posted_at = effective.isoformat() if effective else None
    # Clamped: a board in UTC+13 otherwise yields a negative age and a >100% match.
    out.age_days = max(0.0, (now - effective).total_seconds() / 86400) if effective else 0.0

    categories = card.get("categories") or []
    out.half_life, base_ttl = clock_for(categories, out.dated)

    # --- ttl composition, once, in a fixed order -------------------------
    deadline = _iso(card.get("deadline"))
    if deadline and effective:
        base_ttl = max(0.5, (deadline - effective).total_seconds() / 86400)
    elif card.get("req_bulk"):
        base_ttl *= min(2.0, 1.0 + float(card["req_bulk"]) / 40.0)
    out.ttl_days = base_ttl

    if deadline:
        out.days_left = (deadline - now).total_seconds() / 86400
        out.urgency = max(0.0, min(1.0, 1 - out.days_left / URGENCY_WINDOW))
    else:
        out.days_left = out.ttl_days - out.age_days

    # --- staleness: continuous presence beats a TTL guess ----------------
    out.effective_ttl = out.ttl_days
    # The extension is earned, not assumed. Without run history there is no
    # evidence of continuous presence, and defaulting to "present" would grant a
    # 3x lifespan to a listing seen exactly once.
    if expected_runs >= 2 and entry.seen_count / expected_runs >= 0.8:
        out.effective_ttl = out.ttl_days * STALE_AT

    # --- status ladder: ordered, exhaustive, first match -----------------
    if card.get("closed_marker"):
        out.status, out.archived, out.expiry_reason = "expired", True, "closed-marker"
    elif deadline and out.days_left is not None and out.days_left < 0:
        out.status, out.archived, out.expiry_reason = "expired", True, "deadline-passed"
    elif entry.ghosted_at:
        out.status, out.archived, out.expiry_reason = "ghosted", True, "ghosted"
    elif out.dated and out.age_days < 1:
        out.status = "hot"
    elif out.dated and out.age_days <= out.half_life:
        out.status = "fresh"
    elif out.dated and out.age_days < out.effective_ttl:
        out.status = "warm"
    elif out.dated:
        out.status = "stale"
    else:
        out.status = "undated"

    # --- tiers: first match, catch-all last -------------------------------
    if out.archived:
        out.tier = 4
    elif card.get("origin") == "manual":
        out.tier = 0  # the coffee lane sits above everything
    elif out.status in ("hot", "fresh") or out.urgency > 0:
        out.tier = 1
    elif out.dated:
        out.tier = 2
    else:
        out.tier = 3

    # --- score ------------------------------------------------------------
    out.recency = math.exp(-out.age_days / out.half_life) if out.dated else 0.0
    time_score = max(out.recency, out.urgency)
    out.match = float(card.get("match_score", 0.0) or 0.0)
    out.signals = float(card.get("signal_score", 0.5) or 0.5)
    for penalty in (card.get("penalties") or {}).values():
        out.signals *= float(penalty)
    out.type_score = float(card.get("type_score", 0.5) or 0.5)

    resolved = _weights(weights, n_positive, type_active)
    out.parts = {
        "recency": resolved["recency"] * time_score,
        "match": resolved["match"] * out.match,
        "type": resolved["type"] * out.type_score,
        "signals": resolved["signals"] * out.signals,
    }
    out.interest_pct = max(0, min(100, round(100 * sum(out.parts.values()))))
    return out


def _weights(weights: dict[str, float] | None, n_positive: int,
             type_active: bool) -> dict[str, float]:
    """Resolve user weights, applying the Your Type gate and ramp.

    The ramp starts at half strength the moment the model activates, rather than at
    zero: gating at 10 saves and then ramping from zero to full over 25 would mean
    the model barely contributes until a decision count the user will not reach.

    Withheld weight is redistributed **proportionally across the other non-zero
    weights**, never into recency specifically -- a user who sets recency to 0 has
    said something, and quietly overriding it would be wrong.
    """
    resolved = dict(DEFAULT_WEIGHTS)
    resolved.update({k: float(v) for k, v in (weights or {}).items() if k in resolved})
    resolved = {k: max(0.0, v) for k, v in resolved.items()}

    others = {k: v for k, v in resolved.items() if k != "type"}
    if sum(others.values()) <= 0:
        # `type` is gated and cannot be the only ranking signal.
        resolved = dict(DEFAULT_WEIGHTS)
        others = {k: v for k, v in resolved.items() if k != "type"}

    gate = 1.0 if type_active else 0.0
    ramp = max(0.5, min(1.0, 0.5 + (n_positive - 10) / 30)) if type_active else 0.0
    effective_type = resolved["type"] * gate * ramp
    withheld = resolved["type"] - effective_type

    pool = sum(others.values())
    final = {k: v + (withheld * v / pool if pool else 0.0) for k, v in others.items()}
    final["type"] = effective_type

    total = sum(final.values()) or 1.0
    return {k: v / total for k, v in final.items()}


# --- Deck composition ------------------------------------------------------

def compose_deck(
    ranked: list[tuple[str, Any, Ranked]],
    size: int = 40,
    type_active: bool = False,
) -> list[str]:
    """Order the deck 7 exploit / 2 boundary / 1 blind per ten slots.

    Exploration slots exist because exposure, not the model, is the real censor: a
    card that never reaches the visible top of the deck can never become a training
    example. The blind lane draws from the **least-shown** cards first, which bounds
    the worst-case wait instead of promising a per-card guarantee that becomes
    unsatisfiable in week two.

    Args:
        ranked: ``(id, entry, Ranked)`` for every undecided, unarchived card.
        size: Deck length.
        type_active: Whether Your Type is live, which changes the boundary lane.

    Returns:
        Ordered card ids.
    """
    pool = [r for r in ranked if not r[2].archived]
    if not pool:
        return []

    pool.sort(key=lambda r: (r[2].tier, -r[2].interest_pct))
    chosen: list[str] = []
    taken: set[str] = set()

    exploit = [r for r in pool]
    # Least-shown first, so nothing sits below the fold forever.
    unseen = sorted(pool, key=lambda r: (r[1].shown_count, r[2].tier))
    if type_active:
        median = sorted(r[2].type_score for r in pool)[len(pool) // 2]
        boundary = sorted(pool, key=lambda r: abs(r[2].type_score - median))
    else:
        # No model yet: sample from just below the fold instead.
        boundary = pool[size:size * 3] or pool

    cursors = {"exploit": 0, "boundary": 0, "blind": 0}

    def take(bucket: list, name: str) -> str | None:
        while cursors[name] < len(bucket):
            key, _entry, _r = bucket[cursors[name]]
            cursors[name] += 1
            if key not in taken:
                taken.add(key)
                return key
        return None

    while len(chosen) < size:
        before = len(chosen)
        for _ in range(7):
            if (key := take(exploit, "exploit")):
                chosen.append(key)
        for _ in range(2):
            if (key := take(boundary, "boundary")):
                chosen.append(key)
        if (key := take(unseen, "blind")):
            chosen.append(key)
        if len(chosen) == before:
            break
    return chosen[:size]


def lane_for(card_id: str, chosen: list[str], type_active: bool) -> str | None:
    """Return the exploration lane a chosen card came from, for UI labelling.

    Unlabelled exploration is just a worse recommendation, so the UI has to be able
    to say "outside your type" or "picked at random".
    """
    try:
        position = chosen.index(card_id)
    except ValueError:
        return None
    within = position % 10
    if within < 7:
        return None
    if within < 9:
        return "boundary" if type_active else "deep"
    return "blind"


# --- Self-check ------------------------------------------------------------

if __name__ == "__main__":
    from datetime import timedelta

    class Entry:
        def __init__(self, card, first_seen, seen_count=1, ghosted_at=None, shown_count=0):
            self.opportunity, self.first_seen = card, first_seen
            self.seen_count, self.ghosted_at, self.shown_count = seen_count, ghosted_at, shown_count

    NOW = datetime(2026, 8, 21, 12, 0, tzinfo=timezone.utc)

    def card(days_old=None, categories=("jobs",), deadline=None, **extra):
        posted = (NOW - timedelta(days=days_old)).isoformat() if days_old is not None else None
        base = {"categories": list(categories), "posted_at": posted,
                "date_source": "source" if posted else "first_seen",
                "deadline": deadline, "closed_marker": False}
        base.update(extra)
        return base

    checks: list[tuple[str, bool]] = []

    def check(t, c):
        checks.append((t, c))

    e = Entry(card(0.2), NOW.isoformat())
    check("a listing posted hours ago is hot, tier 1", rank(e, NOW).status == "hot"
          and rank(e, NOW).tier == 1)
    check("day 3 of a jobs listing is warm, still in the deck",
          rank(Entry(card(3), NOW.isoformat()), NOW).status == "warm")
    check("day 6 does NOT archive (age never archives)",
          rank(Entry(card(6), NOW.isoformat()), NOW).archived is False)
    check("day 60 is stale, still not archived",
          rank(Entry(card(60), NOW.isoformat()), NOW).status == "stale"
          and rank(Entry(card(60), NOW.isoformat()), NOW).archived is False)

    check("a closed marker archives",
          rank(Entry(card(1, closed_marker=True), NOW.isoformat()), NOW).archived)
    check("ghosting archives",
          rank(Entry(card(1), NOW.isoformat(), ghosted_at=NOW.isoformat()), NOW).tier == 4)

    soon = (NOW + timedelta(days=3)).isoformat()
    r = rank(Entry(card(200, ("programs",), deadline=soon), NOW.isoformat()), NOW)
    check("a deadline in 3 days promotes an ancient listing to tier 1", r.tier == 1)
    check("urgency dominates a dead recency score", r.urgency > 0.8)
    r2 = rank(Entry(card(60, ("programs",), deadline=(NOW + timedelta(days=80)).isoformat()),
                    NOW.isoformat()), NOW)
    check("a near deadline outranks a far one",
          r.interest_pct > r2.interest_pct)

    undated = rank(Entry(card(None), NOW.isoformat()), NOW)
    check("undated is tier 3 with zero recency",
          undated.tier == 3 and undated.recency == 0.0)
    check("undated has a status", undated.status == "undated")

    both = rank(Entry(card(3, ("jobs", "hardware")), NOW.isoformat()), NOW)
    check("a multi-category listing takes the longer clock", both.half_life == 4.0)

    future = rank(Entry(card(-0.5), NOW.isoformat()), NOW)
    check("a future date clamps to zero age, never >100%",
          future.age_days == 0.0 and future.interest_pct <= 100)

    w = _weights({"recency": 0.3, "match": 0.4, "type": 0.2, "signals": 0.1}, 0, False)
    check("weights sum to 1", abs(sum(w.values()) - 1.0) < 1e-9)
    check("type contributes nothing before activation", w["type"] == 0.0)
    w2 = _weights(None, 20, True)
    check("type contributes once active", w2["type"] > 0)
    w3 = _weights({"recency": 0.0, "match": 1.0, "type": 0.0, "signals": 0.0}, 0, False)
    check("recency 0 stays 0 -- withheld weight never lands there",
          w3["recency"] == 0.0 and abs(w3["match"] - 1.0) < 1e-9)
    check("all-zero weights fall back instead of dividing by zero",
          abs(sum(_weights({"recency": 0, "match": 0, "type": 0, "signals": 0}, 0, False)
                  .values()) - 1.0) < 1e-9)

    pool = [(f"id{i}", Entry(card(i * 0.5), NOW.isoformat(), shown_count=i),
             rank(Entry(card(i * 0.5), NOW.isoformat()), NOW)) for i in range(60)]
    deck = compose_deck(pool, size=20)
    check("the deck fills", len(deck) == 20)
    check("no duplicates in the deck", len(set(deck)) == 20)
    check("every tenth slot is a blind draw",
          lane_for(deck[9], deck, False) == "blind")
    check("the first seven slots are unlabelled exploit picks",
          all(lane_for(deck[i], deck, False) is None for i in range(7)))

    failed = [t for t, ok in checks if not ok]
    for t, ok in checks:
        print(f"  {'ok  ' if ok else 'FAIL'}  {t}")
    print(f"\n{len(checks) - len(failed)}/{len(checks)} passed")
    raise SystemExit(1 if failed else 0)
