"""Canonicalization and identity for scraped opportunities.

Turns whatever a source hands us into the stable, comparable shape the rest of the
app depends on: a canonical URL, two identity keys, a parsed UTC date, structured
location parts, and derived tags.

This module depends on nothing else in the project, by design -- it sits at the
bottom of the dependency graph so ``store``, ``rank`` and ``feed`` can all use it.

Public API:
    canonicalize(url)          -> str
    url_key(url)               -> str
    content_key(company, title, location) -> str
    parse_date(value)          -> (iso_utc | None, precision)
    parse_location(text)       -> LocationParts
    location_matches(parts, preferences) -> Verdict
    extract_tags(title, description) -> list[str]
    has_closed_marker(text)    -> bool
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Final, Iterable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

# --- URL canonicalization --------------------------------------------------

#: Query parameters that only identify the referrer, never the posting.
_DROP_PARAMS: Final[frozenset[str]] = frozenset({
    "gh_src", "lever-origin", "ref", "source", "src", "trk", "mc_cid", "mc_eid",
    "fbclid", "gclid", "msclkid", "utm_campaign", "utm_content", "utm_medium",
    "utm_source", "utm_term", "utm_id", "cx_source", "recruiter",
})

#: Query parameters that *are* the posting's identity on their ATS and must survive.
_KEEP_PARAMS: Final[frozenset[str]] = frozenset({"jid", "jobid", "gh_jid", "id", "req"})


def canonicalize(url: str) -> str:
    """Return a stable, comparable form of ``url``.

    Lowercases scheme and host, strips ``www.``, removes the fragment, drops
    tracking parameters while keeping ATS identity parameters, and removes a
    trailing slash.

    Args:
        url: Any absolute http(s) URL.

    Returns:
        The canonical URL, or the stripped input when it cannot be parsed.
    """
    raw = (url or "").strip()
    if not raw:
        return ""

    try:
        parts = urlsplit(raw)
    except ValueError:
        return raw

    if not parts.scheme or not parts.netloc:
        return raw

    host = parts.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    # Strip a default port; it never distinguishes two postings.
    if host.endswith(":443") or host.endswith(":80"):
        host = host.rsplit(":", 1)[0]

    kept = [
        (k, v) for k, v in parse_qsl(parts.query, keep_blank_values=False)
        if k.lower() in _KEEP_PARAMS
        or (k.lower() not in _DROP_PARAMS and not k.lower().startswith("utm_"))
    ]
    kept.sort()

    path = parts.path.rstrip("/") or "/"
    return urlunsplit((parts.scheme.lower(), host, path, urlencode(kept), ""))


def _digest(text: str) -> str:
    """Return the first 16 hex characters of the SHA-256 of ``text``."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def url_key(url: str) -> str:
    """Identity key derived from the canonical URL."""
    return _digest(canonicalize(url))


#: Trailing requisition codes that differ across boards for the same role,
#: e.g. "Aerostructures Design Engineer II (R4953)".
_REQ_SUFFIX = re.compile(r"[\(\[\-–—]\s*(?:req\.?\s*)?[a-z]?[-#]?\d{3,}\)?\]?\s*$", re.I)

#: Season and year tokens: the same role reposts each cycle with a new one.
_SEASON = re.compile(
    r"\b(?:summer|fall|autumn|winter|spring|20\d\d|'\d\d|fy\d\d)\b", re.I
)

_PUNCT = re.compile(r"[^\w\s]+")
_SPACES = re.compile(r"\s+")


def norm_text(text: str) -> str:
    """Normalize a title, company or location for content-key comparison.

    Lowercases, removes a trailing requisition code, drops season/year tokens and
    punctuation, and collapses whitespace.
    """
    value = (text or "").strip().lower()
    value = _REQ_SUFFIX.sub("", value)
    value = _SEASON.sub(" ", value)
    value = _PUNCT.sub(" ", value)
    return _SPACES.sub(" ", value).strip()


def canonical_location(location: str) -> str:
    """Reduce a location string to a stable ``city|region`` form.

    Raw text cannot be compared across sources: the same H3X posting reads
    "Louisville, CO" on one board and "Louisville, Colorado" on another, and using
    either verbatim in an identity key makes one role look like two.
    """
    parts = parse_location(location)
    if not parts:
        return ""
    first = parts[0]
    if not first.known:
        return ""
    bits = [first.city or "", first.region or first.country or ""]
    return "|".join(b for b in bits if b).lower()


def content_key(company: str, title: str, location: str = "") -> str:
    """Identity key derived from the listing's content.

    Catches the same role posted on two different ATSes -- Shield AI runs both a
    Lever and an Ashby board with different hosts and opaque ids, so URL
    canonicalization alone cannot merge them.
    """
    return _digest(
        f"{norm_text(company)}|{norm_text(title)}|{canonical_location(location)}"
    )


# --- Dates -----------------------------------------------------------------

_MONTHS: Final[dict[str, int]] = {
    name: num
    for num, names in enumerate(
        (("january", "jan"), ("february", "feb"), ("march", "mar"), ("april", "apr"),
         ("may",), ("june", "jun"), ("july", "jul"), ("august", "aug"),
         ("september", "sep", "sept"), ("october", "oct"), ("november", "nov"),
         ("december", "dec")),
        start=1,
    )
    for name in names
}

_ISO = re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})(?:[T ](\d{2}):(\d{2})(?::(\d{2}))?)?")
_US = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{2,4})$")
_MDY = re.compile(r"^([A-Za-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})$")
_DMY = re.compile(r"^(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]{3,9})\.?,?\s+(\d{4})$")
_RELATIVE = re.compile(r"posted\s+(\d+)\+?\s*(minute|hour|day|week|month)s?\s+ago", re.I)


def parse_date(value: object, now: datetime | None = None) -> tuple[str | None, str]:
    """Parse a source's date field into ISO-8601 UTC.

    Handles ISO strings, epoch seconds and milliseconds, US and month-name dates,
    and Workday's relative ``"Posted 29 Days Ago"`` form.

    Args:
        value: Whatever the source provided.
        now: Reference time for relative dates. Defaults to now, UTC.

    Returns:
        ``(iso_or_none, precision)`` where precision is ``"second"``, ``"day"`` or
        ``"unknown"``. A date-only value resolves to **local noon** rather than UTC
        midnight, which halves the systematic error when the true time is unknown.
    """
    if value is None or value == "":
        return None, "unknown"

    # Epoch, as int or numeric string. Milliseconds if it is implausibly large.
    if isinstance(value, (int, float)) or (isinstance(value, str) and value.strip().lstrip("-").isdigit()):
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None, "unknown"
        if abs(number) > 1e11:
            number /= 1000.0
        try:
            return datetime.fromtimestamp(number, timezone.utc).isoformat(), "second"
        except (OverflowError, OSError, ValueError):
            return None, "unknown"

    text = str(value).strip()

    match = _ISO.match(text)
    if match:
        year, month, day = int(match[1]), int(match[2]), int(match[3])
        if match[4] is not None:
            stamped = _safe(year, month, day, int(match[4]), int(match[5]), int(match[6] or 0))
            return (stamped.isoformat(), "second") if stamped else (None, "unknown")
        stamped = _safe(year, month, day, 12)
        return (stamped.isoformat(), "day") if stamped else (None, "unknown")

    match = _US.match(text)
    if match:
        year = int(match[3])
        year += 2000 if year < 100 else 0
        stamped = _safe(year, int(match[1]), int(match[2]), 12)
        return (stamped.isoformat(), "day") if stamped else (None, "unknown")

    match = _MDY.match(text)
    if match and (month := _MONTHS.get(match[1].lower())):
        stamped = _safe(int(match[3]), month, int(match[2]), 12)
        return (stamped.isoformat(), "day") if stamped else (None, "unknown")

    match = _DMY.match(text)
    if match and (month := _MONTHS.get(match[2].lower())):
        stamped = _safe(int(match[3]), month, int(match[1]), 12)
        return (stamped.isoformat(), "day") if stamped else (None, "unknown")

    match = _RELATIVE.search(text)
    if match:
        amount, unit = int(match[1]), match[2].lower()
        hours = {"minute": 1 / 60, "hour": 1, "day": 24, "week": 168, "month": 730}[unit]
        reference = now or datetime.now(timezone.utc)
        stamped = reference.timestamp() - amount * hours * 3600
        # Workday only ever states whole days, so precision is a day at best.
        return datetime.fromtimestamp(stamped, timezone.utc).isoformat(), "day"

    return None, "unknown"


def _safe(year: int, month: int, day: int, hour: int = 0, minute: int = 0,
          second: int = 0) -> datetime | None:
    """Build a UTC datetime, or None when the parts are not a real date."""
    try:
        return datetime(year, month, day, hour, minute, second, tzinfo=timezone.utc)
    except ValueError:
        return None


# --- Locations -------------------------------------------------------------

_US_STATES: Final[dict[str, str]] = {
    "al": "AL", "ak": "AK", "az": "AZ", "ar": "AR", "ca": "CA", "co": "CO", "ct": "CT",
    "de": "DE", "fl": "FL", "ga": "GA", "hi": "HI", "id": "ID", "il": "IL", "in": "IN",
    "ia": "IA", "ks": "KS", "ky": "KY", "la": "LA", "me": "ME", "md": "MD", "ma": "MA",
    "mi": "MI", "mn": "MN", "ms": "MS", "mo": "MO", "mt": "MT", "ne": "NE", "nv": "NV",
    "nh": "NH", "nj": "NJ", "nm": "NM", "ny": "NY", "nc": "NC", "nd": "ND", "oh": "OH",
    "ok": "OK", "or": "OR", "pa": "PA", "ri": "RI", "sc": "SC", "sd": "SD", "tn": "TN",
    "tx": "TX", "ut": "UT", "vt": "VT", "va": "VA", "wa": "WA", "wv": "WV", "wi": "WI",
    "wy": "WY", "dc": "DC",
}
_US_STATE_NAMES: Final[dict[str, str]] = {
    "alabama": "AL", "alaska": "AK", "arizona": "AZ", "arkansas": "AR", "california": "CA",
    "colorado": "CO", "connecticut": "CT", "delaware": "DE", "florida": "FL", "georgia": "GA",
    "hawaii": "HI", "idaho": "ID", "illinois": "IL", "indiana": "IN", "iowa": "IA",
    "kansas": "KS", "kentucky": "KY", "louisiana": "LA", "maine": "ME", "maryland": "MD",
    "massachusetts": "MA", "michigan": "MI", "minnesota": "MN", "mississippi": "MS",
    "missouri": "MO", "montana": "MT", "nebraska": "NE", "nevada": "NV",
    "new hampshire": "NH", "new jersey": "NJ", "new mexico": "NM", "new york": "NY",
    "north carolina": "NC", "north dakota": "ND", "ohio": "OH", "oklahoma": "OK",
    "oregon": "OR", "pennsylvania": "PA", "rhode island": "RI", "south carolina": "SC",
    "south dakota": "SD", "tennessee": "TN", "texas": "TX", "utah": "UT", "vermont": "VT",
    "virginia": "VA", "washington": "WA", "west virginia": "WV", "wisconsin": "WI",
    "wyoming": "WY", "district of columbia": "DC",
}
_COUNTRIES: Final[dict[str, str]] = {
    "usa": "US", "us": "US", "u s": "US", "united states": "US",
    "united states of america": "US", "america": "US",
    "canada": "CA", "uk": "GB", "united kingdom": "GB", "england": "GB",
    "germany": "DE", "france": "FR", "ireland": "IE", "india": "IN",
    "netherlands": "NL", "israel": "IL", "australia": "AU", "japan": "JP",
    "singapore": "SG", "switzerland": "CH", "sweden": "SE", "poland": "PL",
    "taiwan": "TW", "republic of china": "TW", "roc": "TW",
    "south korea": "KR", "korea": "KR", "republic of korea": "KR",
    "hong kong": "HK", "new zealand": "NZ", "spain": "ES", "portugal": "PT",
    "italy": "IT", "denmark": "DK", "norway": "NO", "finland": "FI",
    "belgium": "BE", "austria": "AT", "czechia": "CZ", "czech republic": "CZ",
    "mexico": "MX", "brazil": "BR", "chile": "CL", "uae": "AE",
    "united arab emirates": "AE", "israel": "IL", "china": "CN",
}

#: Cities that identify their country without naming it. Postings routinely say
#: "Hsinchu" or "Eindhoven" with no country attached, and a country-only
#: preference would miss every one of them.
_CITY_COUNTRY: Final[dict[str, str]] = {
    "taipei": "TW", "hsinchu": "TW", "taichung": "TW", "tainan": "TW",
    "kaohsiung": "TW", "singapore": "SG", "amsterdam": "NL", "eindhoven": "NL",
    "veldhoven": "NL", "delft": "NL", "rotterdam": "NL", "utrecht": "NL",
    "berlin": "DE", "munich": "DE", "muenchen": "DE", "hamburg": "DE",
    "stuttgart": "DE", "dresden": "DE", "toronto": "CA", "vancouver": "CA",
    "montreal": "CA", "waterloo": "CA", "ottawa": "CA", "calgary": "CA",
    "tokyo": "JP", "osaka": "JP", "kyoto": "JP", "seoul": "KR",
    "zurich": "CH", "lausanne": "CH", "tel aviv": "IL", "haifa": "IL",
    "jerusalem": "IL", "shenzhen": "CN", "shanghai": "CN", "beijing": "CN",
    "london": "GB", "cambridge uk": "GB", "dublin": "IE",
}
_CA_PROVINCES: Final[frozenset[str]] = frozenset(
    {"on", "qc", "bc", "ab", "mb", "sk", "ns", "nb", "nl", "pe", "ontario",
     "quebec", "british columbia", "alberta"}
)

_REMOTE = re.compile(r"\b(remote|work from home|wfh|distributed|anywhere)\b", re.I)
_HYBRID = re.compile(r"\bhybrid\b", re.I)

#: Metro aliases, so a "Boston" preference reaches the companies that matter here.
#: User-editable; ships in locations.json once the config layer lands.
METRO_ALIASES: Final[dict[str, frozenset[str]]] = {
    "boston": frozenset({
        "boston", "cambridge", "somerville", "waltham", "lexington", "wilmington",
        "andover", "burlington", "watertown", "medford", "quincy", "newton",
        "billerica", "woburn", "chelmsford", "bedford", "needham",
    }),
    "nyc": frozenset({"new york", "nyc", "brooklyn", "manhattan", "queens", "jersey city",
                      "hoboken", "long island city"}),
    "sf": frozenset({"san francisco", "sf", "oakland", "berkeley", "south san francisco"}),
    "bay area": frozenset({"san francisco", "palo alto", "mountain view", "sunnyvale",
                           "san jose", "santa clara", "menlo park", "redwood city",
                           "fremont", "foster city", "burlingame", "oakland", "berkeley"}),
    "la": frozenset({"los angeles", "la", "pasadena", "el segundo", "torrance", "irvine",
                     "costa mesa", "long beach", "santa monica", "burbank"}),
    "seattle": frozenset({"seattle", "bellevue", "redmond", "kirkland", "everett"}),
    "austin": frozenset({"austin", "round rock", "cedar park", "georgetown"}),
}


@dataclass(slots=True)
class LocationParts:
    """Structured form of a listing's location string."""

    city: str | None = None
    region: str | None = None
    country: str | None = None
    remote: bool = False
    hybrid: bool = False
    raw: str = ""

    @property
    def known(self) -> bool:
        """Whether anything at all could be resolved."""
        return bool(self.city or self.region or self.country or self.remote)


def _split_entries(text: str) -> list[str]:
    """Split a multi-location string into its individual entries."""
    return [part for part in re.split(r"\s*(?:;|\||\bor\b|/)\s*", text) if part.strip()]


def parse_location(text: str) -> list[LocationParts]:
    """Parse a location string into one or more structured entries.

    Multi-location postings ("Boston, MA; New York, NY") yield one entry each, and
    any of them matching is enough.

    Args:
        text: The source's location string, possibly empty.

    Returns:
        A list with at least one entry; an unparseable input yields a single entry
        with ``known == False``.
    """
    raw = (text or "").strip()
    if not raw:
        return [LocationParts(raw="")]

    out: list[LocationParts] = []
    for entry in _split_entries(raw) or [raw]:
        parts = LocationParts(raw=entry.strip())
        parts.remote = bool(_REMOTE.search(entry))
        parts.hybrid = bool(_HYBRID.search(entry))

        # "Remote - US" / "Remote (United States)" -- the trailing token is a country.
        cleaned = _REMOTE.sub(" ", entry)
        cleaned = _HYBRID.sub(" ", cleaned)
        segments = [s.strip(" -()–—") for s in cleaned.split(",")]
        segments = [s for s in segments if s]

        for index, segment in enumerate(segments):
            key = _SPACES.sub(" ", _PUNCT.sub(" ", segment.lower())).strip()
            if not key:
                continue
            if key in _COUNTRIES:
                parts.country = _COUNTRIES[key]
            elif key in _US_STATE_NAMES:
                parts.region, parts.country = _US_STATE_NAMES[key], "US"
            elif len(key) == 2 and key in _US_STATES:
                parts.region, parts.country = _US_STATES[key], "US"
            elif key in _CA_PROVINCES:
                parts.region, parts.country = key.upper()[:2], "CA"
            elif index == 0:
                parts.city = key
            elif parts.city is None:
                parts.city = key

        # A bare city can still name its country: "Hsinchu" is unambiguous even
        # though the posting never says Taiwan.
        if parts.country is None and parts.city in _CITY_COUNTRY:
            parts.country = _CITY_COUNTRY[parts.city]

        out.append(parts)
    return out or [LocationParts(raw=raw)]


DEFAULT_LOCATIONS: Final[tuple[str, ...]] = ("United States",)


@dataclass(slots=True)
class LocationVerdict:
    """Outcome of testing a listing's location against the user's preferences."""

    matched: bool = False
    unknown: bool = False
    reason: str = ""

    @property
    def drop(self) -> bool:
        """Whether this is positive evidence of mismatch.

        Unknown never drops -- curated lists and REU pages routinely omit location,
        and dropping them would silently delete most of the research lane.
        """
        return not self.matched and not self.unknown


def location_matches(
    entries: Iterable[LocationParts],
    preferences: Iterable[str] | None = None,
    remote_ok: bool = True,
) -> LocationVerdict:
    """Test parsed location entries against the user's location preferences.

    Args:
        entries: Output of :func:`parse_location`.
        preferences: Free-text preferences such as ``["United States", "Boston"]``.
            Empty or None falls back to :data:`DEFAULT_LOCATIONS`.
        remote_ok: Whether a remote listing satisfies a preference on its own.

    Returns:
        A :class:`LocationVerdict`.
    """
    prefs = [p.strip().lower() for p in (preferences or DEFAULT_LOCATIONS) if p and p.strip()]
    if not prefs:
        prefs = [p.lower() for p in DEFAULT_LOCATIONS]

    entries = list(entries)
    if not any(e.known for e in entries):
        return LocationVerdict(unknown=True, reason="location not stated")

    for entry in entries:
        for pref in prefs:
            if pref in ("remote", "anywhere"):
                if entry.remote and remote_ok:
                    return LocationVerdict(True, reason="remote")
                continue

            if pref in _COUNTRIES and entry.country == _COUNTRIES[pref]:
                return LocationVerdict(True, reason=f"country {entry.country}")

            if pref in _US_STATE_NAMES and entry.region == _US_STATE_NAMES[pref]:
                return LocationVerdict(True, reason=f"region {entry.region}")
            if len(pref) == 2 and pref in _US_STATES and entry.region == _US_STATES[pref]:
                return LocationVerdict(True, reason=f"region {entry.region}")

            metro = METRO_ALIASES.get(pref)
            if metro and entry.city and entry.city in metro:
                return LocationVerdict(True, reason=f"{pref} metro")
            if entry.city and pref == entry.city:
                return LocationVerdict(True, reason="city")

        # A US-remote listing satisfies a "United States" preference.
        if entry.remote and remote_ok and entry.country is None:
            if any(p in _COUNTRIES for p in prefs):
                return LocationVerdict(True, reason="remote, country unstated")

    return LocationVerdict(False, reason=f"no preference matches {entries[0].raw!r}")


# --- Tags ------------------------------------------------------------------

_TAG_RULES: Final[tuple[tuple[str, tuple[str, ...]], ...]] = (
    ("mechatronics", ("mechatronic", "motion control", "servo", "actuator")),
    ("robotics", ("robot", "ros2", "ros ", "slam", "manipulation", "autonomy", "kinematic")),
    ("embedded", ("embedded", "firmware", "rtos", "freertos", "stm32", "microcontroller",
                  "bare metal", "arm cortex", "device driver")),
    ("pcb", ("pcb", "altium", "kicad", "schematic", "board bring-up", "layout")),
    ("controls", ("controls", "control system", "pid", "state estimation", "kalman")),
    ("mechanical", ("mechanical", "solidworks", "cad", "gd&t", "tolerance", "fea", "onshape")),
    ("electrical", ("electrical", "analog", "power electronics", "circuit", "signal integrity")),
    ("swe", ("software engineer", "backend", "frontend", "full stack", "distributed systems")),
    ("ml", ("machine learning", "deep learning", "pytorch", "tensorflow", "computer vision")),
    ("internship", ("intern", "internship", "co-op", "coop", "summer 20")),
    ("new-grad", ("new grad", "new-grad", "university grad", "entry level", "early career")),
    ("research", ("reu", "research experience", "undergraduate research", "fellowship")),
    ("clearance", ("security clearance", "ts/sci", "secret clearance", "itar", "export control")),
    ("remote", ("remote", "work from home", "distributed team")),
)


def extract_tags(title: str, description: str = "") -> list[str]:
    """Derive tags from a listing's title and description.

    Title matches count the same as description matches; the ranking layer weights
    title hits separately.
    """
    haystack = f"{title or ''} {description or ''}".lower()
    return [tag for tag, needles in _TAG_RULES if any(n in haystack for n in needles)]


# --- Closed markers --------------------------------------------------------

#: Multi-word markers are unambiguous and skip the proximity test.
_CLOSED_PHRASES: Final[tuple[str, ...]] = (
    "applications closed", "application closed", "no longer accepting",
    "no longer available", "deadline passed", "position filled", "role filled",
    "closed for applications", "posting closed", "we are no longer",
)

#: Bare words that are ambiguous on their own -- "closed-loop control" is a job,
#: not a dead listing. Require a word boundary, no hyphen, and application wording
#: nearby.
_CLOSED_BARE = re.compile(r"\b(closed|expired|filled)\b(?!-)", re.I)
_APP_CONTEXT = re.compile(
    r"\b(application|applications|apply|applying|posting|position|role|req|requisition)\b",
    re.I,
)

#: How near the application wording must be, in characters.
_PROXIMITY: Final[int] = 60


def has_closed_marker(text: str) -> bool:
    """Whether ``text`` says the listing is closed.

    Deliberately conservative. The bare word "closed" appears in
    "closed-loop control systems engineer" -- exactly the roles this app exists to
    surface -- so a bare marker only counts when application wording sits within
    :data:`_PROXIMITY` characters of it.

    Args:
        text: Combined title and description.

    Returns:
        True when the listing looks closed.
    """
    if not text:
        return False

    lowered = text.lower()
    if any(phrase in lowered for phrase in _CLOSED_PHRASES):
        return True

    for match in _CLOSED_BARE.finditer(text):
        start = max(0, match.start() - _PROXIMITY)
        end = min(len(text), match.end() + _PROXIMITY)
        if _APP_CONTEXT.search(text[start:end]):
            return True
    return False


def strikethrough_kills_row(row: str, link_text: str | None = None) -> bool:
    """Whether a markdown row's strikethrough means the listing is dead.

    Curated lists cross out dead rows, but they also cross out superseded salaries
    and old deadlines. Only a strikethrough covering the row's title or link counts.

    Args:
        row: The full markdown row.
        link_text: The row's link text, when one was found.

    Returns:
        True when the row itself is struck through.
    """
    if "~~" not in row:
        return False
    struck = re.findall(r"~~(.+?)~~", row, re.S)
    if not struck:
        return False
    if link_text is None:
        # No link parsed: treat a strikethrough over most of the row as fatal.
        return sum(len(s) for s in struck) > len(row) * 0.4
    needle = norm_text(link_text)
    return any(needle and needle in norm_text(s) for s in struck)


# --- Self-check ------------------------------------------------------------

if __name__ == "__main__":
    checks: list[tuple[str, bool]] = []

    def check(label: str, condition: bool) -> None:
        checks.append((label, condition))

    a = canonicalize("https://BOARDS.greenhouse.io/andurilindustries/jobs/4712?utm_source=x&gh_jid=99#top")
    check("canonical strips utm, keeps gh_jid",
          a == "https://boards.greenhouse.io/andurilindustries/jobs/4712?gh_jid=99")
    check("canonical drops www + trailing slash",
          canonicalize("https://www.example.com/jobs/") == "https://example.com/jobs")

    check("content_key merges the same role across two ATSes",
          content_key("Shield AI", "Robotics Engineer Intern (R4953)", "San Diego, CA")
          == content_key("shield ai", "Robotics Engineer Intern", "San Diego, CA"))
    check("content_key ignores season churn",
          content_key("Anduril", "Summer 2026 SWE Intern")
          == content_key("Anduril", "SWE Intern - Summer 2027"))

    check("epoch ms", parse_date(1755000000000)[0].startswith("2025-"))
    check("iso date is day precision", parse_date("2026-08-21")[1] == "day")
    check("iso date resolves to noon", parse_date("2026-08-21")[0].startswith("2026-08-21T12:"))
    check("iso timestamp is second precision",
          parse_date("2026-08-21T09:30:00Z")[1] == "second")
    check("workday relative", parse_date("Posted 29 Days Ago")[0] is not None)
    check("empty date", parse_date("")[0] is None)

    boston = parse_location("Somerville, MA")
    check("state implies country", boston[0].region == "MA" and boston[0].country == "US")
    check("boston metro covers somerville",
          location_matches(boston, ["Boston"]).matched)
    check("united states matches a CA city",
          location_matches(parse_location("Costa Mesa, CA"), ["United States"]).matched)
    check("remote-US matches united states",
          location_matches(parse_location("Remote - US"), ["United States"]).matched)
    check("london is dropped for a US preference",
          location_matches(parse_location("London, UK"), ["United States"]).drop)
    check("unknown location never drops",
          location_matches(parse_location(""), ["United States"]).unknown is True
          and location_matches(parse_location(""), ["United States"]).drop is False)
    check("default is united states",
          location_matches(parse_location("Austin, TX"), None).matched)
    check("multi-location: any entry may match",
          location_matches(parse_location("London, UK; Boston, MA"), ["Boston"]).matched)

    check("closed-loop is NOT expired",
          has_closed_marker("Closed-loop control systems engineer, full time") is False)
    check("closed-form is NOT expired",
          has_closed_marker("Derive a closed-form solution for the manipulator") is False)
    check("applications closed IS expired",
          has_closed_marker("Applications closed for this cycle") is True)
    check("bare closed near application IS expired",
          has_closed_marker("This position is now closed to applications") is True)

    check("tags from a hardware title",
          set(extract_tags("Mechatronics Engineer Intern", "Altium, STM32 firmware"))
          >= {"mechatronics", "embedded", "pcb", "internship"})

    check("strikethrough over the title kills the row",
          strikethrough_kills_row("| ~~[SWE Intern](http://x)~~ | Acme |", "SWE Intern"))
    check("strikethrough over a salary does not",
          strikethrough_kills_row("| [SWE Intern](http://x) | ~~$40/hr~~ $45/hr |", "SWE Intern")
          is False)

    failed = [label for label, ok in checks if not ok]
    for label, ok in checks:
        print(f"  {'ok  ' if ok else 'FAIL'}  {label}")
    print(f"\n{len(checks) - len(failed)}/{len(checks)} passed")
    raise SystemExit(1 if failed else 0)
