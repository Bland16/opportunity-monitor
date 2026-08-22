"""Additional sources beyond the per-company ATS boards in :mod:`scraper`.

First and most valuable: the SimplifyJobs listing feeds. They carry a real epoch
``date_posted`` on 100% of active rows, are regenerated roughly every 30 minutes,
and serve an ETag -- so after the first fetch most polls cost one conditional
request and nothing else.

Live counts at time of writing:

===================  =======  =======  ==========
Feed                    rows   active   Hardware
===================  =======  =======  ==========
Summer internships    14,521    1,939        251
New-grad positions    18,809    3,170        802
===================  =======  =======  ==========
"""

from __future__ import annotations

import gzip
import json
from dataclasses import dataclass, field
from typing import Any, Final, Iterable

import scraper

SIMPLIFY_FEEDS: Final[dict[str, str]] = {
    "simplify:internships":
        "https://raw.githubusercontent.com/SimplifyJobs/Summer2027-Internships"
        "/dev/.github/scripts/listings.json",
    "simplify:newgrad":
        "https://raw.githubusercontent.com/SimplifyJobs/New-Grad-Positions"
        "/dev/.github/scripts/listings.json",
}

#: Feed categories mapped to our own tags. Simplify uses several spellings for the
#: same thing, which is why this is a mapping and not a passthrough.
_CATEGORY_TAGS: Final[dict[str, str]] = {
    "hardware": "hardware",
    "hardware engineering": "hardware",
    "software": "swe",
    "software engineering": "swe",
    "ai/ml/data": "ml",
    "data science, ai & machine learning": "ml",
    "quant": "quant",
    "product": "product",
}


@dataclass(slots=True)
class Listing:
    """A source-agnostic listing, shaped for :func:`pipeline.to_card`."""

    title: str
    url: str
    source: str
    company: str = ""
    location: str = ""
    date_posted: Any = None
    description: str = ""
    last_modified: Any = None
    tags: list[str] = field(default_factory=list)


class SimplifyScraper(scraper.ScraperBase):
    """Reads one SimplifyJobs listings feed.

    Conditional requests are the point: the feed is ~11 MB of JSON that changes
    every half hour, so without ``If-None-Match`` a daily refresh would move a
    quarter of a gigabyte a month for nothing.

    Attributes:
        feed: Key into :data:`SIMPLIFY_FEEDS`.
        etag: Last seen ETag; sent back as ``If-None-Match``.
    """

    source_name = "simplify"

    def __init__(self, feed: str, etag: str | None = None,
                 timeout: float = 60.0) -> None:
        """Initialize.

        Args:
            feed: One of :data:`SIMPLIFY_FEEDS`' keys.
            etag: ETag from a previous fetch, to make this request conditional.
            timeout: Network timeout. Generous -- the payload is large.
        """
        super().__init__(timeout)
        if feed not in SIMPLIFY_FEEDS:
            raise ValueError(f"Unknown Simplify feed {feed!r}.")
        self.feed = feed
        self.etag = etag
        self.not_modified = False
        self._session.headers.update({"Accept-Encoding": "gzip"})

    def fetch(self, search_terms: list[str] | None = None) -> list[Listing]:
        """Return every active, visible listing in the feed, unfiltered.

        ``search_terms`` is accepted and ignored; filtering happens in
        :mod:`filter` so that ghosting compares source presence, not relevance.

        Returns:
            One :class:`Listing` per active row. Empty when the feed was unchanged
            since ``etag`` -- callers must check :attr:`not_modified` before
            concluding anything from an empty list.
        """
        self.errors = []
        self.outcomes = {}
        self.not_modified = False
        unit = self.feed

        headers = {"If-None-Match": self.etag} if self.etag else {}
        try:
            response = self._session.get(
                SIMPLIFY_FEEDS[self.feed], headers=headers, timeout=self.timeout
            )
        except Exception as exc:  # noqa: BLE001 - uniform failure reporting
            self.outcomes[unit] = scraper.OUTCOME_FAILED
            self.errors.append(f"{unit}: {exc}")
            return []

        if response.status_code == 304:
            # Unchanged. Crucially this is NOT "the board is empty" -- reporting it
            # as ok with zero rows would let the ghost check archive the entire feed.
            self.not_modified = True
            self.outcomes[unit] = scraper.OUTCOME_MISSING
            return []

        if not response.ok:
            self.outcomes[unit] = scraper.OUTCOME_FAILED
            self.errors.append(f"{unit}: HTTP {response.status_code}")
            return []

        self.etag = response.headers.get("ETag") or self.etag

        try:
            payload = response.json()
        except ValueError:
            try:
                payload = json.loads(gzip.decompress(response.content))
            except Exception as exc:  # noqa: BLE001
                self.outcomes[unit] = scraper.OUTCOME_FAILED
                self.errors.append(f"{unit}: could not parse feed ({exc})")
                return []

        if not isinstance(payload, list):
            self.outcomes[unit] = scraper.OUTCOME_FAILED
            self.errors.append(f"{unit}: feed was not a list")
            return []

        self.outcomes[unit] = scraper.OUTCOME_OK
        return [item for item in map(self._to_listing, payload) if item is not None]

    def _to_listing(self, row: object) -> Listing | None:
        """Map one feed row, or None when it should not enter the ledger."""
        if not isinstance(row, dict):
            return None
        if not row.get("active") or row.get("is_visible") is False:
            return None

        url = str(row.get("url") or "").strip()
        title = str(row.get("title") or "").strip()
        if not url or not title:
            return None

        locations = row.get("locations") or []
        if isinstance(locations, str):
            locations = [locations]
        # Joined with ";" so normalize.parse_location yields one entry per office
        # and any of them may satisfy a location preference.
        location = "; ".join(str(x) for x in locations if x)

        company = str(row.get("company_name") or "").strip()
        category = str(row.get("category") or "").strip()
        sponsorship = str(row.get("sponsorship") or "").strip()
        degrees = ", ".join(str(d) for d in (row.get("degrees") or []))
        terms = ", ".join(str(t) for t in (row.get("terms") or []))

        # The feed carries no prose. Assembling the structured fields into a
        # description is what lets tag extraction and blocker detection see
        # "U.S. Citizenship is Required" at all.
        bits = [f"{company} — {location}".strip(" —")]
        if category:
            bits.append(f"Category: {category}.")
        if terms:
            bits.append(f"Term: {terms}.")
        if degrees:
            bits.append(f"Degrees: {degrees}.")
        if sponsorship:
            bits.append(f"Sponsorship: {sponsorship}.")

        tags = []
        mapped = _CATEGORY_TAGS.get(category.lower())
        if mapped:
            tags.append(mapped)

        return Listing(
            title=title, url=url, source=self.feed, company=company, location=location,
            date_posted=row.get("date_posted"),
            last_modified=row.get("date_updated"),
            description=" ".join(bits),
            tags=tags,
        )


def simplify_fetchers(etags: dict[str, str] | None = None) -> dict[str, Any]:
    """Build pipeline fetchers for both Simplify feeds.

    Args:
        etags: ``{unit: etag}`` from the previous run, so each request is conditional.

    Returns:
        ``{unit: callable}`` suitable for :func:`pipeline.refresh`, plus a
        ``scrapers`` attribute on each callable so the caller can read the new ETag.
    """
    etags = etags or {}
    out: dict[str, Any] = {}

    for unit in SIMPLIFY_FEEDS:
        client = SimplifyScraper(unit, etag=etags.get(unit))

        def make(client=client, unit=unit):
            def run() -> tuple[list[Listing], str]:
                items = client.fetch()
                return items, client.outcomes.get(unit, scraper.OUTCOME_FAILED)
            run.client = client  # type: ignore[attr-defined]
            return run

        out[unit] = make()
    return out


# --- Company boards --------------------------------------------------------

#: Verified hardware, robotics and aerospace boards, pinned to the ATS each company
#: actually uses. Pinning matters twice over: it cuts requests threefold against
#: probing all three, and it removes the wrong-company hazard entirely -- a bare
#: slug guess once resolved to a fintech that happens to share a name with a
#: humanoid-robot company.
#: Weapons-only makers are absent by choice, not oversight -- see
#: filter.DEFAULT_EXCLUDED_COMPANIES. No point spending requests on boards
#: whose every listing gets dropped downstream.
HARDWARE_BOARDS: Final[tuple[tuple[str, str], ...]] = (
    ("ashby", "h3x-technologies"),
    ("greenhouse", "figureai"),
    ("greenhouse", "apptronik"),
    ("greenhouse", "astranis"),
    ("greenhouse", "agilityrobotics"),
    ("greenhouse", "nuro"),
    ("greenhouse", "waymo"),
    ("greenhouse", "relativity"),
    ("greenhouse", "pathrobotics"),
    ("greenhouse", "wing"),
    ("greenhouse", "diligentrobotics"),
    ("greenhouse", "carbonrobotics"),
    ("greenhouse", "carbon"),
    ("greenhouse", "formlabs"),
    ("greenhouse", "locusrobotics"),
    ("greenhouse", "neuralink"),
    ("greenhouse", "tenstorrent"),
    ("greenhouse", "vardaspace"),
    ("ashby", "skydio"),
    ("ashby", "serverobotics"),
    ("ashby", "physicalintelligence"),
    ("ashby", "1x"),
    ("ashby", "cerebras"),
    ("ashby", "windborne-systems"),
    ("lever", "zoox"),
    ("lever", "velo3d"),
    ("lever", "dexterity"),
    ("lever", "brightmachines"),
)

#: Display names for the boards above. Ashby and Lever return no company field, so
#: without this every card from them shows a raw slug -- and a slug also normalizes
#: differently from the real name, which quietly splits the identity of a role that
#: appears on both a company board and a curated feed.
BOARD_NAMES: Final[dict[str, str]] = {
    "h3x-technologies": "H3X Technologies",
    "andurilindustries": "Anduril Industries",
    "figureai": "Figure",
    "apptronik": "Apptronik",
    "astranis": "Astranis",
    "agilityrobotics": "Agility Robotics",
    "nuro": "Nuro",
    "waymo": "Waymo",
    "relativity": "Relativity Space",
    "pathrobotics": "Path Robotics",
    "wing": "Wing",
    "diligentrobotics": "Diligent Robotics",
    "carbonrobotics": "Carbon Robotics",
    "carbon": "Carbon",
    "formlabs": "Formlabs",
    "locusrobotics": "Locus Robotics",
    "neuralink": "Neuralink",
    "tenstorrent": "Tenstorrent",
    "vardaspace": "Varda Space Industries",
    "saronic": "Saronic",
    "skydio": "Skydio",
    "serverobotics": "Serve Robotics",
    "physicalintelligence": "Physical Intelligence",
    "1x": "1X",
    "cerebras": "Cerebras",
    "windborne-systems": "WindBorne Systems",
    "zoox": "Zoox",
    "shieldai": "Shield AI",
    "hermeus": "Hermeus",
    "velo3d": "Velo3D",
    "dexterity": "Dexterity",
    "brightmachines": "Bright Machines",
}


def display_name(slug: str) -> str:
    """Human-readable company name for a board slug."""
    return BOARD_NAMES.get(slug) or slug.replace("-", " ").title()


_ATS_CLASSES = {
    "greenhouse": scraper.GreenhouseScraper,
    "lever": scraper.LeverScraper,
    "ashby": scraper.AshbyScraper,
}


def board_fetchers(
    boards: Iterable[tuple[str, str]] | None = None,
    timeout: float = 20.0,
) -> dict[str, Any]:
    """Build pipeline fetchers for company ATS boards.

    Each board is one source unit, so a board that fails cannot make the ghost
    check draw conclusions about any other.

    Args:
        boards: ``(ats, slug)`` pairs. Defaults to :data:`HARDWARE_BOARDS`.
        timeout: Per-request timeout.

    Returns:
        ``{unit: callable}`` for :func:`pipeline.refresh`.
    """
    out: dict[str, Any] = {}
    for ats, slug in (boards if boards is not None else HARDWARE_BOARDS):
        cls = _ATS_CLASSES.get(ats)
        if cls is None:
            continue
        unit = f"{ats}:{slug}"

        def make(cls=cls, slug=slug, unit=unit):
            def run() -> tuple[list[Any], str]:
                client = cls([slug], timeout=timeout)
                try:
                    items = client.fetch()
                    name = display_name(slug)
                    for item in items:
                        # Stamp the real name over the slug the board echoed back.
                        item.company = name
                        body = item.description or ""
                        if body.startswith(slug):
                            item.description = name + body[len(slug):]
                    outcome = client.outcomes.get(unit, scraper.OUTCOME_FAILED)
                    return items, outcome
                finally:
                    client.close()
            return run

        out[unit] = make()
    return out


# --- Self-check (hits the network) -----------------------------------------

if __name__ == "__main__":
    checks: list[tuple[str, bool]] = []

    def check(label: str, condition: bool) -> None:
        checks.append((label, condition))

    client = SimplifyScraper("simplify:internships")
    rows = client.fetch()
    check("internships feed returns listings", len(rows) > 100)
    check("outcome is ok", client.outcomes.get("simplify:internships") == "ok")
    check("an ETag came back", bool(client.etag))
    check("every listing has a url and title",
          all(r.url and r.title for r in rows))
    dated = [r for r in rows if r.date_posted]
    check("100% of active rows carry a posting date", len(dated) == len(rows))

    import normalize
    parsed = [normalize.parse_date(r.date_posted)[0] for r in rows[:200]]
    check("dates parse to ISO", all(p and p.startswith("20") for p in parsed))

    hardware = [r for r in rows if "hardware" in r.tags]
    check("the Hardware category survives as a tag", len(hardware) > 50)

    citizenship = [r for r in rows if "citizenship" in r.description.lower()]
    check("sponsorship text reaches the description", len(citizenship) > 0)

    ma = [r for r in rows if ", MA" in r.location]
    check("Massachusetts listings are present", len(ma) > 0)

    # Second fetch with the ETag must be a 304, not an empty ok.
    again = SimplifyScraper("simplify:internships", etag=client.etag)
    again.fetch()
    check("a conditional re-fetch reports 304, not an empty board",
          again.not_modified and again.outcomes["simplify:internships"] != "ok")

    print(f"\n  {len(rows)} active internships, {len(hardware)} tagged hardware, "
          f"{len(ma)} in MA\n")
    client.close()
    again.close()

    failed = [t for t, ok in checks if not ok]
    for t, ok in checks:
        print(f"  {'ok  ' if ok else 'FAIL'}  {t}")
    print(f"\n{len(checks) - len(failed)}/{len(checks)} passed")
    raise SystemExit(1 if failed else 0)
