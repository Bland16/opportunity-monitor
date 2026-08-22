"""Pull a pay range out of a job description, or estimate one from comparables.

Two modes, and the difference between them is never blurred:

* **Stated.** Pay-transparency laws mean a minority of postings publish a range
  outright. Measured across seven Greenhouse boards: 10% overall, but from 1 of 366
  (Waymo) to 15 of 16 (Carbon). When it is there, this reads it exactly.
* **Estimated.** When it is not there, the estimate comes from *other postings that
  did state one* -- same title family, same level, same metro. It is always labelled
  an estimate, always shows how many comparables it rests on, and refuses to answer
  below five.

There is no model and no external service here. The corpus is built from listings
the app already fetches, so it gets better as you use it.

    python salary.py --text "…paste a description…"
    python salary.py --file jd.txt
    python salary.py --harvest      # build the comparables corpus
"""

from __future__ import annotations

import argparse
import html as html_module
import json
import re
import statistics
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final, Iterable, Sequence

import normalize
import store

CORPUS: Final[str] = "salary_corpus.json"

#: Hours per year used to convert between hourly and annual. 40h x 52w.
HOURS_PER_YEAR: Final[int] = 2080

_MONEY = r"\$\s?(\d[\d,]*(?:\.\d+)?)\s*([kK])?"
_SEP = r"\s*(?:-|–|—|to|and)\s*"

#: A stated range, e.g. "$182,208 - $236,580/yr" or "$120K–$160K".
RANGE_RE: Final[re.Pattern] = re.compile(_MONEY + _SEP + _MONEY, re.I)

#: A lone figure, used only when no range is present.
SINGLE_RE: Final[re.Pattern] = re.compile(_MONEY)

_PERIOD_RE: Final[re.Pattern] = re.compile(
    r"(?:/|\bper\s+|\ban?\s+)?\b(hour|hr|hourly|year|yr|annual(?:ly)?|month|mo|monthly|week|wk)\b",
    re.I,
)

#: Wording that means the number nearby is not pay. A period token alone cannot be
#: trusted -- "our customers save $10,000 to $50,000 per year" is shaped exactly like
#: a salary band, so the subject of the sentence has to be ruled out explicitly.
_NOT_PAY: Final[re.Pattern] = re.compile(
    r"\b(?:revenue|raised|funding|valuation|arr|budget[s]?|market cap|tuition|"
    r"scholarship award|grant of|bonus pool|donat\w*|sav(?:e|es|ed|ing|ings)|"
    r"customer[s]?|client[s]?|cost[s]?|discount\w*|contract value|deal size|"
    r"quota|pipeline|transact\w*|process(?:es|ed|ing)?|portfolio|asset[s]? under)\b",
    re.I)

#: Wording that means the number nearby IS pay. Used both to admit a match and
#: to rank competing matches within one posting.
_IS_PAY: Final[re.Pattern] = re.compile(
    r"(?:salary|compensation|pay|base|rate|wage|stipend|hourly|per hour|"
    r"annualized|remuneration|earnings|hiring range|target range|offer range|"
    r"total rewards|pay range|salary range|compensation range)", re.I)


@dataclass(slots=True)
class Pay:
    """A pay range, normalized to both hourly and annual."""

    low: float
    high: float
    period: str                 # "hour" | "year" | "month" | "week"
    stated: bool = True
    hourly: tuple[float, float] = (0.0, 0.0)
    annual: tuple[float, float] = (0.0, 0.0)
    context: str = ""
    n_comparables: int = 0
    note: str = ""

    def __post_init__(self) -> None:
        factor = {"hour": HOURS_PER_YEAR, "year": 1, "month": 12, "week": 52}[self.period]
        self.annual = (round(self.low * factor), round(self.high * factor))
        self.hourly = (round(self.annual[0] / HOURS_PER_YEAR, 2),
                       round(self.annual[1] / HOURS_PER_YEAR, 2))

    def line(self) -> str:
        """One-line summary suited to a card or a terminal."""
        if self.period == "hour":
            head = f"${self.low:,.0f}–${self.high:,.0f}/hr"
            tail = f"  (~${self.annual[0]:,.0f}–${self.annual[1]:,.0f}/yr full-time)"
        else:
            head = f"${self.annual[0]:,.0f}–${self.annual[1]:,.0f}/yr"
            tail = f"  (~${self.hourly[0]:,.0f}–${self.hourly[1]:,.0f}/hr)"
        mark = "stated" if self.stated else f"estimated from {self.n_comparables} comparables"
        return f"{head}{tail}  [{mark}]"


def _clean(text: str) -> str:
    """Strip markup and collapse whitespace."""
    return " ".join(html_module.unescape(re.sub(r"<[^>]+>", " ", text or "")).split())


def _period_near(text: str, end: int) -> str | None:
    """Find a stated period within a short window after a money match."""
    window = text[end:end + 24]
    match = _PERIOD_RE.search(window)
    if not match:
        return None
    token = match.group(1).lower()
    if token.startswith(("hour", "hr")):
        return "hour"
    if token.startswith(("year", "yr", "annual")):
        return "year"
    if token.startswith(("month", "mo")):
        return "month"
    if token.startswith(("week", "wk")):
        return "week"
    return None


def _infer_period(low: float, high: float) -> str:
    """Guess the period from magnitude when the posting does not say.

    Ranges are wide because internships pay hourly in the tens while full-time roles
    pay annually in the hundreds of thousands; nothing sits ambiguously between.
    """
    midpoint = (low + high) / 2
    if midpoint < 250:
        return "hour"
    if midpoint < 12_000:
        return "month"
    return "year"


def _scale(value: float, has_k: bool) -> float:
    """Apply a trailing K, e.g. ``$120K`` -> 120000."""
    return value * 1000 if has_k else value


def extract(text: str) -> Pay | None:
    """Read a stated pay range out of a description.

    Args:
        text: Raw description, HTML or plain.

    Returns:
        A :class:`Pay` when the posting states a range or a single figure with pay
        wording nearby, otherwise None.
    """
    clean = _clean(text)
    if not clean:
        return None

    best: Pay | None = None
    best_score = -1.0

    for match in RANGE_RE.finditer(clean):
        low = _scale(float(match.group(1).replace(",", "")), bool(match.group(2)))
        high = _scale(float(match.group(3).replace(",", "")), bool(match.group(4)))
        if high < low:
            low, high = high, low
        if low <= 0 or high <= 0 or high / max(low, 1) > 12:
            continue  # a 12x spread is not a pay band

        start = max(0, match.start() - 120)
        context = clean[start:match.end() + 60]
        if _NOT_PAY.search(context):
            continue

        stated_period = _period_near(clean, match.end())
        # A period token alone is not enough: "customers save $10k to $50k per year"
        # reads exactly like a salary band without it. Require pay wording, or a
        # period plus no competing subject.
        if not _IS_PAY.search(context) and not stated_period:
            continue

        period = stated_period or _infer_period(low, high)
        score = 2.0 if _IS_PAY.search(context) else 1.0
        score += 0.5 if stated_period else 0.0
        if score > best_score:
            best_score = score
            best = Pay(low, high, period, stated=True,
                       context=" ".join(context.split())[-160:])

    if best:
        return best

    # No range. A lone figure only counts with explicit pay wording beside it.
    for match in SINGLE_RE.finditer(clean):
        start = max(0, match.start() - 90)
        context = clean[start:match.end() + 40]
        if not _IS_PAY.search(context) or _NOT_PAY.search(context):
            continue
        value = _scale(float(match.group(1).replace(",", "")), bool(match.group(2)))
        if value <= 0:
            continue
        period = _period_near(clean, match.end()) or _infer_period(value, value)
        return Pay(value, value, period, stated=True,
                   context=" ".join(context.split())[-160:],
                   note="a single figure, not a range")
    return None


# --- Comparables -----------------------------------------------------------

_TITLE_STOP: Final[frozenset[str]] = frozenset({
    "intern", "internship", "co", "op", "coop", "summer", "fall", "winter", "spring",
    "i", "ii", "iii", "iv", "1", "2", "3", "new", "grad", "graduate", "university",
    "entry", "level", "early", "career", "the", "of", "and", "a", "an", "for",
})


def title_family(title: str) -> frozenset[str]:
    """Reduce a title to its distinguishing words.

    "Embedded Software Engineer Intern I" and "Embedded Software Engineer, New Grad"
    should compare against each other; the level is handled separately.
    """
    words = re.split(r"[^a-z0-9]+", (title or "").lower())
    return frozenset(w for w in words if w and w not in _TITLE_STOP)


def _similar(a: frozenset[str], b: frozenset[str]) -> float:
    """Jaccard overlap of two title families."""
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


@dataclass(slots=True)
class Comparable:
    """One posting that stated its pay, kept for estimating others."""

    title: str
    company: str
    location: str
    level: str | None
    annual_low: float
    annual_high: float
    source: str = ""


def load_corpus() -> list[Comparable]:
    """Read the comparables corpus, or an empty list."""
    raw = store.read_json(store.HOME / CORPUS, {})
    return [Comparable(**row) for row in raw.get("rows", [])]


def save_corpus(rows: Sequence[Comparable]) -> None:
    """Persist the comparables corpus."""
    # dataclasses with slots have no __dict__, so build the mapping explicitly.
    fields = ("title", "company", "location", "level", "annual_low", "annual_high", "source")
    store.write_json(store.HOME / CORPUS, {
        "version": 1, "written_at": store.now_iso(),
        "rows": [{f: getattr(row, f) for f in fields} for row in rows],
    })


def estimate(
    title: str,
    location: str = "",
    level: str | None = None,
    corpus: Sequence[Comparable] | None = None,
    minimum: int = 5,
) -> Pay | None:
    """Estimate pay from postings that stated theirs.

    Args:
        title: The role title.
        location: Raw location string; a metro match tightens the estimate.
        level: ``"internship"`` / ``"new-grad"`` / ``"senior"`` when known.
        corpus: Comparables. Loaded from disk when omitted.
        minimum: Refuse to answer below this many comparables. Five is already
            generous for a spread this wide; below it the median is noise.

    Returns:
        A :class:`Pay` marked ``stated=False``, or None when there is not enough
        evidence. **None is a real answer** -- an estimate from two postings would
        look identical to one from two hundred, and that is worse than silence.
    """
    rows = list(corpus if corpus is not None else load_corpus())
    if not rows:
        return None

    family = title_family(title)
    wanted_parts = normalize.parse_location(location)
    wanted_metro = {p.city for p in wanted_parts if p.city}
    wanted_region = {p.region for p in wanted_parts if p.region}

    scored: list[tuple[float, Comparable]] = []
    for row in rows:
        overlap = _similar(family, title_family(row.title))
        if overlap < 0.34:
            continue
        if level and row.level and row.level != level:
            continue
        score = overlap
        row_parts = normalize.parse_location(row.location)
        if wanted_metro & {p.city for p in row_parts if p.city}:
            score += 0.4
        elif wanted_region & {p.region for p in row_parts if p.region}:
            score += 0.2
        scored.append((score, row))

    if len(scored) < minimum:
        return None

    scored.sort(key=lambda pair: -pair[0])
    top = [row for _score, row in scored[:40]]
    lows = sorted(r.annual_low for r in top)
    highs = sorted(r.annual_high for r in top)

    # Quartiles, not min/max: one outlier posting should not set the band.
    def quartile(values: list[float], q: float) -> float:
        index = max(0, min(len(values) - 1, int(round(q * (len(values) - 1)))))
        return values[index]

    low = quartile(lows, 0.25)
    high = quartile(highs, 0.75)
    if high <= low:
        high = low * 1.15

    period = "hour" if statistics.median(lows) < 60_000 and (level == "internship") else "year"
    if period == "hour":
        pay = Pay(low / HOURS_PER_YEAR, high / HOURS_PER_YEAR, "hour", stated=False)
    else:
        pay = Pay(low, high, "year", stated=False)
    pay.n_comparables = len(scored)
    pay.note = f"middle 50% of {len(top)} similar postings that published a range"
    return pay


def read_pay(text: str, title: str = "", location: str = "",
             level: str | None = None) -> Pay | None:
    """Stated range if the posting has one, otherwise an estimate, otherwise None."""
    return extract(text) or estimate(title, location, level)


# --- Harvesting ------------------------------------------------------------

def harvest(slugs: Iterable[str], limit_per_board: int = 400) -> int:
    """Build the comparables corpus from company boards that publish content.

    Args:
        slugs: ``ats:slug`` units to read.
        limit_per_board: Cap per board, to keep a harvest polite.

    Returns:
        How many comparables were added.
    """
    import filter as filters
    import scraper

    rows = {(_row.company, _row.title, _row.location): _row for _row in load_corpus()}
    client = scraper.GreenhouseScraper([], timeout=30.0)
    added = 0

    try:
        for unit in slugs:
            ats, _, slug = unit.partition(":")
            if ats == "greenhouse":
                url = f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true"
            elif ats == "lever":
                url = f"https://api.lever.co/v0/postings/{slug}?mode=json"
            else:
                continue

            try:
                payload = client.http_get(url).json()
            except Exception:  # noqa: BLE001 - a dead board must not end the harvest
                continue

            jobs = payload.get("jobs", []) if isinstance(payload, dict) else payload
            for job in jobs[:limit_per_board]:
                if not isinstance(job, dict):
                    continue
                title = job.get("title") or job.get("text") or ""
                body = job.get("content") or job.get("descriptionPlain") or ""
                location = ""
                if isinstance(job.get("location"), dict):
                    location = job["location"].get("name", "")
                elif isinstance(job.get("categories"), dict):
                    location = job["categories"].get("location", "")

                pay = extract(body)
                if not pay or not pay.stated:
                    continue
                key = (slug, title, location)
                if key in rows:
                    continue
                rows[key] = Comparable(
                    title=title, company=slug, location=location,
                    level=filters.detect_level(title, body),
                    annual_low=float(pay.annual[0]), annual_high=float(pay.annual[1]),
                    source=unit,
                )
                added += 1
    finally:
        client.close()

    save_corpus(list(rows.values()))
    return added


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--home", default="data")
    parser.add_argument("--text", help="description text")
    parser.add_argument("--file", help="file holding a description")
    parser.add_argument("--title", default="", help="role title, for comparables")
    parser.add_argument("--location", default="", help="location, for comparables")
    parser.add_argument("--level", choices=["internship", "new-grad", "senior"])
    parser.add_argument("--harvest", nargs="*", metavar="ats:slug",
                        help="build the comparables corpus")
    args = parser.parse_args(argv)
    store.configure(args.home)

    if args.harvest is not None:
        targets = args.harvest or [
            f"greenhouse:{s}" for s in
            ("stripe", "figureai", "apptronik", "nuro", "waymo", "carbon", "formlabs",
             "andurilindustries", "astranis", "relativity", "agilityrobotics", "wing",
             "pathrobotics", "locusrobotics", "diligentrobotics", "carbonrobotics")
        ] + ["lever:zoox", "lever:shieldai", "lever:hermeus"]
        added = harvest(targets)
        corpus = load_corpus()
        print(f"Harvested {added} new comparables; corpus now {len(corpus)}.")
        if corpus:
            interns = [c for c in corpus if c.level == "internship"]
            print(f"  {len(interns)} internships, {len(corpus) - len(interns)} other")
        return 0

    text = args.text or ""
    if args.file:
        text = Path(args.file).read_text(encoding="utf-8")
    if not text:
        parser.error("give --text or --file, or use --harvest")

    pay = extract(text)
    if pay:
        print("\n  " + pay.line())
        if pay.note:
            print(f"  {pay.note}")
        print(f"\n  found in: ...{pay.context}...\n")
        return 0

    print("\n  This posting does not state a range.")
    guess = estimate(args.title or "", args.location, args.level)
    if guess:
        print("  " + guess.line())
        print(f"  {guess.note}\n")
    else:
        corpus = load_corpus()
        if not corpus:
            print("  No comparables yet. Build some:  python salary.py --harvest\n")
        else:
            print(f"  Not enough comparables to estimate ({len(corpus)} in the corpus,"
                  f" none close enough to this title).")
            print("  Pass --title and --location for a better match.\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
