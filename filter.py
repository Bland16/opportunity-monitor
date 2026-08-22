"""Relevance filtering, applied *after* fetching.

Scrapers return everything their board has. This module decides which categories a
listing belongs to, and whether anything about it is a hard disqualifier.

The separation is load-bearing, not tidiness. Ghosting compares source presence
between runs; if a scraper dropped rows that stopped matching your keywords, editing
one keyword would make thirty live listings vanish from the result set and be
archived as "filled" two runs later. Presence must reflect the board, not the filter.

Three rules govern every decision here:

* **Label, never drop, before dedupe.** A listing that matches ``hardware`` but not
  ``jobs`` must survive the ``jobs`` pass, or the cross-category union is lost.
* **Unknown is never a hard drop.** Missing level or location earns a ranking
  penalty; only positive evidence of mismatch removes a card.
* **Every filter change is fingerprinted**, so a run that follows an edit can be
  marked baseline-only and skip the ghost check.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any, Final, Iterable, Sequence

import normalize

# --- Level detection -------------------------------------------------------

_LEVEL_PATTERNS: Final[tuple[tuple[str, tuple[str, ...]], ...]] = (
    ("internship", ("intern", "internship", "co-op", "co op", "coop", "summer analyst",
                    "industrial placement", "placement student")),
    ("new-grad", ("new grad", "new-grad", "university graduate", "university grad",
                  "entry level", "entry-level", "early career", "graduate program",
                  "campus hire", "rotational program")),
    ("senior", ("senior ", "sr. ", "sr ", "staff ", "principal ", "lead ", "distinguished",
                "director", "head of", "vp ", "vice president", "manager", "architect",
                "fellow ", "chief ")),
)


def detect_level(title: str, description: str = "") -> str | None:
    """Infer a seniority level from a listing.

    Title evidence outranks description evidence: a junior posting often mentions
    reporting to a senior engineer, and matching on that would drop it.

    Returns:
        ``"internship"``, ``"new-grad"``, ``"senior"``, or ``None`` when the listing
        does not say. **None is the common case** and must never be treated as a
        mismatch -- most titles carry no level token at all.
    """
    low_title = f" {(title or '').lower()} "
    for level, needles in _LEVEL_PATTERNS:
        if any(n in low_title for n in needles):
            return level

    low_desc = (description or "").lower()
    for level, needles in _LEVEL_PATTERNS:
        if level == "senior":
            continue  # too easy to trip on "works with senior engineers"
        if any(n in low_desc for n in needles):
            return level
    return None


# --- Keyword matching ------------------------------------------------------

def _has_term(haystack: str, term: str) -> bool:
    """Whether ``term`` appears in ``haystack`` at word boundaries.

    Substring matching would make an "ai" keyword match "chair" and a "go" keyword
    match "algorithm".
    """
    term = term.strip().lower()
    if not term:
        return False
    pattern = r"\b" + r"\W+".join(re.escape(part) for part in term.split()) + r"\b"
    return re.search(pattern, haystack, re.I) is not None


@dataclass(slots=True)
class MatchResult:
    """Why a listing did or did not match a category."""

    matched: bool = False
    in_title: bool = False
    terms: list[str] = field(default_factory=list)
    excluded_by: str | None = None


def match_category(
    title: str,
    description: str,
    keywords: Sequence[str],
    exclude_keywords: Sequence[str] = (),
) -> MatchResult:
    """Test one listing against one category's keyword configuration.

    Args:
        title: Listing title.
        description: Listing description, possibly empty.
        keywords: Terms that qualify a listing. Empty matches everything, which is
            how a browse-everything category behaves.
        exclude_keywords: Terms that disqualify it. Checked against the **title
            only** -- a description mentioning "senior engineers" should not
            disqualify a junior role.

    Returns:
        A :class:`MatchResult`.
    """
    title = title or ""
    body = f"{title} {description or ''}"

    for term in exclude_keywords:
        if _has_term(title, term):
            return MatchResult(matched=False, excluded_by=term)

    if not keywords:
        return MatchResult(matched=True, in_title=False)

    hits = [term for term in keywords if _has_term(body, term)]
    if not hits:
        return MatchResult(matched=False)
    return MatchResult(
        matched=True,
        in_title=any(_has_term(title, term) for term in hits),
        terms=hits,
    )


# --- Labelling -------------------------------------------------------------

@dataclass(slots=True)
class Labelled:
    """A listing with every category it belongs to, plus penalties and blockers."""

    categories: list[str] = field(default_factory=list)
    primary: str | None = None
    title_match: dict[str, bool] = field(default_factory=dict)
    penalties: dict[str, float] = field(default_factory=dict)
    blockers: list[str] = field(default_factory=list)
    dropped_reason: str | None = None

    @property
    def keep(self) -> bool:
        """Whether this listing enters the ledger at all."""
        return bool(self.categories) and self.dropped_reason is None


def label(
    title: str,
    description: str,
    location: str,
    categories: dict[str, dict],
    profile: dict[str, Any] | None = None,
    precedence: Sequence[str] = (),
) -> Labelled:
    """Assign a listing to every category whose filters it satisfies.

    Args:
        title: Listing title.
        description: Listing description.
        location: Raw location string from the source.
        categories: ``{name: {"enabled", "keywords", "exclude_keywords"}}``.
        profile: ``{"levels", "locations", "remote_ok"}``.
        precedence: Explicit ordering used to pick ``primary``. Dict order must
            never decide this -- it silently chose the TTL and half-life.

    Returns:
        A :class:`Labelled`.
    """
    profile = profile or {}
    out = Labelled()

    for name, config in categories.items():
        if not config.get("enabled", True):
            continue
        result = match_category(
            title, description,
            config.get("keywords", []) or [],
            config.get("exclude_keywords", []) or [],
        )
        if result.matched:
            out.categories.append(name)
            out.title_match[name] = result.in_title

    out.categories.sort()
    if out.categories:
        ordered = [c for c in precedence if c in out.categories] or out.categories
        titled = [c for c in ordered if out.title_match.get(c)]
        out.primary = (titled or ordered)[0]

    # --- level: three-valued -------------------------------------------------
    wanted = [str(v).lower() for v in profile.get("levels", []) if v]
    level = detect_level(title, description)
    if wanted:
        if level is None:
            out.penalties["level_unknown"] = 0.5
        elif level not in wanted:
            # Positive evidence of mismatch. "Senior Robotics Engineer" is not a
            # judgement call.
            out.dropped_reason = f"level {level!r} is not in {wanted}"

    # --- location: three-valued ---------------------------------------------
    parsed = normalize.parse_location(location)
    verdict = normalize.location_matches(
        parsed, profile.get("locations"), bool(profile.get("remote_ok", True))
    )
    if verdict.unknown:
        out.penalties["location_unknown"] = 0.5
    elif verdict.drop:
        out.dropped_reason = verdict.reason

    # --- hard blockers: shelved, never deleted ------------------------------
    out.blockers = detect_blockers(f"{title} {description}", profile)

    return out


# --- Blockers --------------------------------------------------------------

_CITIZEN = re.compile(
    r"\b(u\.?s\.?\s*(citizen|person)|united states citizen|citizenship (is )?required)\b", re.I)
_CLEARANCE = re.compile(
    r"\b(security clearance|ts/sci|top secret|secret clearance|dod clearance|"
    r"doe (security )?clearance|polygraph)\b", re.I)
_ITAR = re.compile(r"\b(itar|export[- ]control(led)?|ear99)\b", re.I)
_NO_SPONSOR = re.compile(
    r"\b(no(t able to)? (provide |offer )?sponsor\w*|without sponsorship|"
    r"unable to sponsor|does not sponsor|no visa sponsorship)\b", re.I)


def detect_blockers(text: str, profile: dict[str, Any]) -> list[str]:
    """Find requirements the user cannot satisfy.

    These **shelve** a listing (fit 0, tier 3, filed under Blocked) rather than
    deleting it. Detection is a regex over prose, so a false positive would
    otherwise silently erase an entire employer -- and the ones most likely to trip
    it are Anduril, Shield AI, Lincoln Lab and JPL, which is to say the best
    hardware employers in the corpus.

    Returns:
        Human-readable blocker descriptions, empty when nothing blocks.
    """
    found: list[str] = []
    text = text or ""

    auth = str(profile.get("work_auth", "")).lower()
    clearance = str(profile.get("clearance", "")).lower()
    needs_sponsor = bool(profile.get("sponsorship_needed", False))

    if auth and auth not in ("us-citizen", "us-person"):
        if _CITIZEN.search(text):
            found.append("requires US citizenship")
        if _ITAR.search(text):
            found.append("ITAR / export-controlled")
    if clearance == "ineligible" and _CLEARANCE.search(text):
        found.append("requires a security clearance")
    if needs_sponsor and _NO_SPONSOR.search(text):
        found.append("states no visa sponsorship")
    return found


# --- Fingerprints ----------------------------------------------------------

def category_fingerprint(config: dict) -> str:
    """Stable hash of one category's filter configuration."""
    payload = {
        "enabled": bool(config.get("enabled", True)),
        "keywords": sorted(str(k).lower() for k in config.get("keywords", []) or []),
        "exclude": sorted(str(k).lower() for k in config.get("exclude_keywords", []) or []),
        "companies": sorted(
            (c if isinstance(c, str) else c.get("slug", "")).lower()
            for c in config.get("companies", []) or []
        ),
    }
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def unit_fingerprint(category_fingerprints: Iterable[str]) -> str:
    """Roll category fingerprints up to a source unit.

    A unit is gated by every category that routes to it -- one curated GitHub repo
    serves programs, leadership and ambassador at once, and gating on a single
    category's fingerprint leaves that shared case undefined.
    """
    joined = "|".join(sorted(category_fingerprints))
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()[:16]


def units_for(categories: dict[str, dict], routing: dict[str, Sequence[str]]) -> dict[str, str]:
    """Compute each source unit's rolled-up fingerprint.

    Args:
        categories: The full category config.
        routing: ``{unit: [category names that fetch it]}``.

    Returns:
        ``{unit: fingerprint}``.
    """
    per_category = {name: category_fingerprint(cfg) for name, cfg in categories.items()}
    return {
        unit: unit_fingerprint(per_category[c] for c in names if c in per_category)
        for unit, names in routing.items()
    }


# --- Self-check ------------------------------------------------------------

if __name__ == "__main__":
    checks: list[tuple[str, bool]] = []

    def check(label_text: str, condition: bool) -> None:
        checks.append((label_text, condition))

    CATS = {
        "jobs": {"enabled": True,
                 "keywords": ["software engineer", "backend"],
                 "exclude_keywords": ["senior", "staff", "manager"]},
        "hardware": {"enabled": True,
                     "keywords": ["mechatronics", "embedded", "robotics", "controls"],
                     "exclude_keywords": ["senior", "staff", "manager"]},
        "research": {"enabled": True, "keywords": [], "exclude_keywords": []},
    }
    PROFILE = {"levels": ["internship", "new-grad"], "locations": ["United States"],
               "remote_ok": True, "work_auth": "us-citizen", "clearance": "eligible"}
    ORDER = ["hardware", "jobs", "research", "programs"]

    r = label("Embedded Software Engineer Intern", "Firmware for robots.",
              "Somerville, MA", CATS, PROFILE, ORDER)
    check("a listing can belong to several categories",
          set(r.categories) >= {"jobs", "hardware"})
    check("precedence, not dict order, picks primary", r.primary == "hardware")

    r = label("Senior Robotics Engineer", "Lead the team.", "Austin, TX",
              CATS, PROFILE, ORDER)
    check("excluded by title keyword", "hardware" not in r.categories)

    r = label("Robotics Engineer", "You will work with senior engineers daily.",
              "Austin, TX", CATS, PROFILE, ORDER)
    check("'senior' in the body does NOT exclude", "hardware" in r.categories)

    r = label("Robotics Engineer", "No level stated anywhere.", "Austin, TX",
              CATS, PROFILE, ORDER)
    check("unknown level is a penalty, never a drop",
          r.keep and r.penalties.get("level_unknown") == 0.5)

    r = label("Robotics Engineer Intern", "", "London, UK", CATS, PROFILE, ORDER)
    check("a stated non-US location drops", r.dropped_reason is not None)

    r = label("Robotics Engineer Intern", "", "", CATS, PROFILE, ORDER)
    check("missing location never drops",
          r.keep and r.penalties.get("location_unknown") == 0.5)

    r = label("Robotics Engineer Intern", "", "Remote - US", CATS, PROFILE, ORDER)
    check("remote-US satisfies a United States preference", r.keep)

    check("empty keywords match everything",
          match_category("Anything At All", "", []).matched)

    check("word boundaries: 'go' does not match 'algorithm'",
          match_category("Algorithms Engineer", "", ["go"]).matched is False)
    check("multi-word keywords tolerate punctuation",
          match_category("Software-Engineer, Intern", "", ["software engineer"]).matched)

    blocked = detect_blockers("Must be a U.S. Citizen. ITAR applies.",
                              {"work_auth": "f1-opt", "clearance": "ineligible"})
    check("citizenship and ITAR are detected for a non-US person", len(blocked) == 2)
    check("no blockers for a US citizen",
          detect_blockers("Must be a U.S. Citizen.", PROFILE) == [])
    r = label("Robotics Intern", "Must be a U.S. Citizen.", "Austin, TX", CATS,
              {**PROFILE, "work_auth": "f1-opt"}, ORDER)
    check("a blocker shelves rather than drops", r.keep and r.blockers)

    check("internship detected from title", detect_level("SWE Intern") == "internship")
    check("new-grad detected", detect_level("Software Engineer, University Grad") == "new-grad")
    check("no level is None", detect_level("Software Engineer") is None)

    f1 = category_fingerprint(CATS["hardware"])
    f2 = category_fingerprint({**CATS["hardware"], "keywords": ["mechatronics", "embedded",
                                                               "robotics", "controls"]})
    check("fingerprint is order-insensitive", f1 == f2)
    f3 = category_fingerprint({**CATS["hardware"], "keywords": ["mechatronics"]})
    check("editing a keyword changes the fingerprint", f1 != f3)

    units = units_for(CATS, {"github:LuisaE/opportunities": ["research", "jobs"]})
    check("a shared unit rolls up every category that routes to it",
          units["github:LuisaE/opportunities"] ==
          unit_fingerprint([category_fingerprint(CATS["research"]),
                            category_fingerprint(CATS["jobs"])]))

    failed = [t for t, ok in checks if not ok]
    for t, ok in checks:
        print(f"  {'ok  ' if ok else 'FAIL'}  {t}")
    print(f"\n{len(checks) - len(failed)}/{len(checks)} passed")
    raise SystemExit(1 if failed else 0)
