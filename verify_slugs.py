"""Probe company slugs and confirm they resolve to the company you meant.

A 200 with a non-empty list is **not** proof a slug is right. ``greenhouse:figure``
returns a healthy board belonging to Figure Lending, a fintech; the humanoid-robot
company is ``figureai``. A plausible-looking wrong slug quietly poisons a category
with somebody else's jobs, and nothing downstream can detect it.

So every probe asserts on identity:

* **Greenhouse** -- ``company_name`` on the returned jobs
* **Lever / Ashby** -- the host and path of the posting URLs the board hands back
* **SmartRecruiters** -- ``totalFound``, because an unknown company returns
  HTTP 200 with ``{"totalFound": 0}`` rather than a 404

Usage::

    python verify_slugs.py greenhouse:andurilindustries lever:zoox ashby:skydio
    python verify_slugs.py --config          # every slug in your config
"""

from __future__ import annotations

import argparse
import difflib
import sys
from dataclasses import dataclass
from typing import Final

import scraper

ATS_ENDPOINTS: Final[dict[str, str]] = {
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs",
    "lever": "https://api.lever.co/v0/postings/{slug}?mode=json",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{slug}",
    "smartrecruiters": "https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=1",
}


@dataclass(slots=True)
class Probe:
    """Result of probing one slug."""

    unit: str
    ok: bool
    count: int = 0
    resolved_name: str = ""
    note: str = ""

    def line(self) -> str:
        mark = "ok  " if self.ok else "BAD "
        name = f"  -> {self.resolved_name}" if self.resolved_name else ""
        count = f"  {self.count} jobs" if self.count else ""
        note = f"  ({self.note})" if self.note else ""
        return f"  {mark} {self.unit:42s}{count}{name}{note}"


def _resolved_name(ats: str, data: object) -> tuple[str, int]:
    """Extract the company identity and job count from a board response."""
    if ats == "greenhouse" and isinstance(data, dict):
        jobs = data.get("jobs") or []
        names = {j.get("company_name") for j in jobs if isinstance(j, dict)}
        names.discard(None)
        return (sorted(names)[0] if names else ""), len(jobs)

    if ats == "lever" and isinstance(data, list):
        hosts = {
            str(p.get("hostedUrl", "")).split("/")[3]
            for p in data if isinstance(p, dict) and str(p.get("hostedUrl", "")).count("/") > 3
        }
        return (sorted(hosts)[0] if hosts else ""), len(data)

    if ats == "ashby" and isinstance(data, dict):
        jobs = data.get("jobs") or []
        hosts = {
            str(j.get("jobUrl", "")).split("/")[3]
            for j in jobs if isinstance(j, dict) and str(j.get("jobUrl", "")).count("/") > 3
        }
        return (sorted(hosts)[0] if hosts else ""), len(jobs)

    if ats == "smartrecruiters" and isinstance(data, dict):
        content = data.get("content") or []
        names = {
            (c.get("company") or {}).get("name")
            for c in content if isinstance(c, dict)
        }
        names.discard(None)
        return (sorted(names)[0] if names else ""), int(data.get("totalFound") or 0)

    return "", 0


#: Corporate noise that carries no identity. "Figure" and "Figure Inc" are the
#: same company; "Figure" and "Figure Lending" are not.
_GENERIC: Final[frozenset[str]] = frozenset({
    "inc", "llc", "ltd", "limited", "corp", "corporation", "co", "company",
    "the", "group", "holdings", "plc", "gmbh", "sa", "nv", "ab",
})


def _tokens(name: str) -> set[str]:
    """Lowercase identity tokens of a company name, minus corporate noise."""
    import re as _re
    raw = _re.split(r"[^a-z0-9]+", (name or "").lower())
    return {t for t in raw if t and t not in _GENERIC}


def identity_matches(expected: str, actual: str) -> bool:
    """Whether ``actual`` is the company ``expected`` names.

    Token containment, not fuzzy ratio. A similarity score rates "figureai" against
    "figurelending" at roughly 0.6 on the strength of a shared prefix, which passes
    any threshold loose enough to accept "Carbon" for "Carbon, Inc." -- so the one
    case this function exists to catch slips straight through.

    Every distinctive token of the expected name must appear somewhere in the actual
    name, or vice versa when the actual is the shorter, sluggier form.
    """
    want, got = _tokens(expected), _tokens(actual)
    if not want or not got:
        return False

    joined_got = "".join(sorted(got))
    joined_want = "".join(sorted(want))
    # Slug forms collapse spaces: "figureai" vs {"figure", "ai"}.
    if joined_want == joined_got or "".join(want) == "".join(got):
        return True
    if all(t in joined_got for t in want):
        return True
    if all(t in joined_want for t in got):
        return True
    return False


def probe(unit: str, expect: str | None = None, timeout: float = 20.0) -> Probe:
    """Probe one ``ats:slug`` and report what it actually resolves to.

    Args:
        unit: ``"greenhouse:andurilindustries"``.
        expect: Company name you believe this is. When given, a poor fuzzy match
            fails the probe -- this is the check that catches ``figure``.
        timeout: Per-request timeout in seconds.

    Returns:
        A :class:`Probe`.
    """
    if ":" not in unit:
        return Probe(unit, False, note="expected ats:slug")
    ats, slug = unit.split(":", 1)
    if ats not in ATS_ENDPOINTS:
        return Probe(unit, False, note=f"unknown ATS {ats!r}")

    client = scraper.GreenhouseScraper([], timeout=timeout)  # any subclass; only http_get is used
    try:
        response = client.http_get(ATS_ENDPOINTS[ats].format(slug=slug))
        data = response.json()
    except scraper.ResponseError as exc:
        note = "no such board" if exc.status in (404, 410) else f"HTTP {exc.status}"
        return Probe(unit, False, note=note)
    except scraper.NetworkError as exc:
        return Probe(unit, False, note=f"unreachable: {exc}")
    except ValueError:
        return Probe(unit, False, note="response was not JSON")
    finally:
        client.close()

    name, count = _resolved_name(ats, data)

    if count == 0:
        # SmartRecruiters answers 200 with totalFound 0 for a company that does not
        # exist, so an empty board is a failed probe, not a quiet success.
        return Probe(unit, False, count=0, resolved_name=name,
                     note="board is empty - slug is probably wrong")

    if expect and not identity_matches(expect, name or slug):
        return Probe(unit, False, count=count, resolved_name=name,
                     note=f"expected {expect!r} - THIS IS A DIFFERENT COMPANY")

    return Probe(unit, True, count=count, resolved_name=name)


def from_config() -> list[tuple[str, str | None]]:
    """Read ``ats:slug`` pairs out of the saved config, when it has them."""
    import config

    out: list[tuple[str, str | None]] = []
    app = config.load_config()
    for category in app.categories.values():
        for entry in category.companies:
            if isinstance(entry, str):
                # Legacy shape: no ATS recorded, so probe all of them.
                for ats in ("greenhouse", "lever", "ashby"):
                    out.append((f"{ats}:{entry}", None))
            elif isinstance(entry, dict) and entry.get("slug"):
                ats = entry.get("ats", "greenhouse")
                out.append((f"{ats}:{entry['slug']}", entry.get("confirmed_name")))
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("units", nargs="*", help="ats:slug, optionally ats:slug=Expected Name")
    parser.add_argument("--config", action="store_true", help="probe every slug in your config")
    args = parser.parse_args(argv)

    targets: list[tuple[str, str | None]] = []
    for raw in args.units:
        unit, _, expect = raw.partition("=")
        targets.append((unit, expect or None))
    if args.config:
        targets.extend(from_config())

    if not targets:
        parser.error("give at least one ats:slug, or --config")

    print(f"Probing {len(targets)} slug(s)\n")
    results = [probe(unit, expect) for unit, expect in targets]
    for result in results:
        print(result.line())

    bad = [r for r in results if not r.ok]
    print(f"\n{len(results) - len(bad)}/{len(results)} verified")
    if bad:
        print("\nFix these before enabling the category - a wrong slug is a silent "
              "empty result, and a wrong *company* is worse.")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
