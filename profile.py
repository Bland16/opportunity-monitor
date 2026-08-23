"""Your profile as a portable file.

Everything that describes *you* rather than the listings: skills, location
preferences, ranking weights, excluded companies, resume variant labels. It lives
inside ``config.json`` alongside the search configuration, so this exists to lift
it out as its own document -- to move between machines, to keep a copy before
experimenting, or to read what you have actually told the app.

It is deliberately separate from :mod:`backup`. A backup bundle is the whole store
including every listing and swipe, and is large. A profile is small, hand-editable,
and the part you would actually want to carry forward into next year's search.

    python monitor.py profile export
    python monitor.py profile import myprofile.json
    python monitor.py profile show
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

import normalize
import store

PROFILE_VERSION: int = 1

#: The keys that describe you. Anything else in `profile` is machine state and is
#: deliberately not exported -- carrying a stale deck size or a cached gate between
#: machines causes confusion rather than continuity.
PROFILE_KEYS: tuple[str, ...] = (
    "levels", "kinds", "terms", "terms_unknown", "grad_date", "timezone",
    "locations", "location_presets",
    "remote_ok", "work_auth", "clearance", "sponsorship_needed",
    "weights", "skills", "coursework", "projects", "experience",
    "excluded_companies", "avoid_weapons_roles", "resumes",
    "exfling_days", "rejection_goal",
)


def _config_path() -> Path:
    return store.HOME / "config.json"


def export(out: Path | str | None = None) -> Path:
    """Write the profile to its own file.

    Args:
        out: Destination. Defaults to ``<store>/profile.json``.

    Returns:
        The path written.
    """
    config = store.read_json(_config_path(), {})
    profile = config.get("profile", {})
    payload = {
        "profile_version": PROFILE_VERSION,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "profile": {k: profile[k] for k in PROFILE_KEYS if k in profile},
        "categories": {
            name: {k: cat.get(k) for k in ("enabled", "keywords", "exclude_keywords",
                                           "companies", "half_life_days", "ttl_days")
                   if k in cat}
            for name, cat in config.get("categories", {}).items()
        },
        "category_precedence": config.get("category_precedence", []),
    }
    out = Path(out or (store.HOME / "profile.json"))
    out.parent.mkdir(parents=True, exist_ok=True)
    store.write_json(out, payload)
    return out


def load(path: Path | str, merge: bool = True) -> dict[str, int]:
    """Read a profile file back into the config.

    Args:
        path: Profile file to read.
        merge: Update the existing profile key by key. When False, the profile and
            categories are replaced outright.

    Returns:
        Counts of what changed.

    Raises:
        store.StoreError: If the file is not a profile of a version we read.
    """
    raw = store.read_json(Path(path), None)
    if not isinstance(raw, dict) or "profile" not in raw:
        raise store.StoreError(f"{path} does not look like a profile export.")
    if raw.get("profile_version") != PROFILE_VERSION:
        raise store.StoreError(
            f"{path} is profile version {raw.get('profile_version')!r}; "
            f"this build reads {PROFILE_VERSION}."
        )

    with store.exclusive():
        config = store.read_json(_config_path(), {})
        # Keep a copy before overwriting; a profile is small and easy to clobber.
        export(store.HOME / "profile.previous.json")

        incoming = raw.get("profile", {})
        if merge:
            config.setdefault("profile", {}).update(incoming)
        else:
            config["profile"] = dict(incoming)

        if raw.get("categories"):
            if merge:
                for name, cat in raw["categories"].items():
                    config.setdefault("categories", {}).setdefault(name, {}).update(cat)
            else:
                config["categories"] = raw["categories"]
        if raw.get("category_precedence"):
            config["category_precedence"] = raw["category_precedence"]

        store.write_json(_config_path(), config)

    return {"profile_keys": len(incoming),
            "categories": len(raw.get("categories", {}))}


def describe() -> list[str]:
    """Render the profile as readable lines."""
    config = store.read_json(_config_path(), {})
    profile = config.get("profile", {})
    lines: list[str] = []

    def row(label: str, value: Any) -> None:
        if value in (None, "", [], {}):
            return
        if isinstance(value, list):
            value = ", ".join(str(v) for v in value) if value else "-"
        elif isinstance(value, dict):
            value = " · ".join(f"{k} {v}" for k, v in value.items())
        lines.append(f"  {label:22s} {value}")

    row("levels", profile.get("levels"))
    row("kinds", profile.get("kinds") or "any")
    row("terms", profile.get("terms") or "any")
    if profile.get("terms"):
        row("unstated terms", profile.get("terms_unknown", "keep"))
    row("locations", profile.get("locations"))
    row("remote ok", profile.get("remote_ok"))
    row("work auth", profile.get("work_auth"))
    row("clearance", profile.get("clearance"))
    row("weights", profile.get("weights"))
    row("exfling days", profile.get("exfling_days"))

    skills = profile.get("skills") or []
    if skills:
        lines.append(f"  {'skills':22s} {len(skills)}")
        for skill in skills[:8]:
            if isinstance(skill, dict):
                lines.append(f"    - {skill.get('name')} ({skill.get('strength', '?')})")
            else:
                lines.append(f"    - {skill}")

    excluded = profile.get("excluded_companies") or {}
    if excluded:
        lines.append(f"  {'excluded companies':22s} {len(excluded)}")
        for name, reason in list(excluded.items())[:6]:
            lines.append(f"    - {name}: {reason}")
        if len(excluded) > 6:
            lines.append(f"    ... and {len(excluded) - 6} more")

    presets = profile.get("location_presets") or {}
    if presets:
        active = profile.get("locations") or []
        lines.append(f"  {'location presets':22s}")
        for name, places in presets.items():
            mark = " *" if places == active else "  "
            lines.append(f"   {mark} {name:14s} {', '.join(places) or 'anywhere'}")

    categories = config.get("categories", {})
    if categories:
        lines.append(f"  {'categories':22s}")
        for name, cat in categories.items():
            state = "on " if cat.get("enabled", True) else "off"
            lines.append(f"      {state} {name:12s} {len(cat.get('keywords', []))} keywords")
    return lines


def set_kinds(kinds: Sequence[str]) -> list[str]:
    """Set which kinds of listing the deck shows, matched on the title.

    Args:
        kinds: Any of :data:`normalize.KINDS`. An empty list turns the gate off.

    Returns:
        The kinds as stored.

    Raises:
        store.StoreError: If a kind is not one this build recognises.
    """
    wanted: list[str] = []
    for raw in kinds:
        kind = str(raw).strip().lower()
        if kind not in normalize.KINDS:
            raise store.StoreError(
                f"{raw!r} is not a kind. Available: {', '.join(normalize.KINDS)}."
            )
        if kind not in wanted:
            wanted.append(kind)

    with store.exclusive():
        config = store.read_json(_config_path(), {})
        config.setdefault("profile", {})["kinds"] = wanted
        store.write_json(_config_path(), config)
        return wanted


def set_terms(terms: Sequence[str], unknown: str | None = None) -> dict[str, Any]:
    """Set which terms the deck is hunting.

    Args:
        terms: Terms written however you say them -- ``["Summer 2027"]`` and
            ``["summer-2027"]`` are the same thing. A listing that offers several
            terms qualifies if any one of them is on this list. An empty list turns
            the gate off and shows every cycle again.
        unknown: ``"keep"`` or ``"exclude"``, for listings that name no term at
            all. Defaults to ``"keep"`` and should usually stay there: roughly
            three listings in four name no season, and silence is not evidence of
            the wrong cycle. ``"exclude"`` narrows the deck to listings that
            positively say so, at the cost of the real ones whose board left the
            season to the JD body. None leaves the current setting alone.

    Returns:
        ``{"terms": [...], "terms_unknown": "..."}`` as stored.

    Raises:
        store.StoreError: If a term does not name exactly one season and year.
            A typo must be loud: a filter that matches nothing looks exactly like
            a pipeline that found nothing.
    """
    canonical: list[str] = []
    for raw in terms:
        token = normalize.canonical_term(str(raw))
        if token is None:
            raise store.StoreError(
                f"{raw!r} does not name one term. Write a season and a year, "
                f'like "Summer 2027".'
            )
        if token not in canonical:
            canonical.append(token)

    if unknown is not None and unknown not in ("keep", "exclude"):
        raise store.StoreError(
            f"{unknown!r} is not a policy for unstated terms. Use 'keep' or 'exclude'."
        )

    with store.exclusive():
        config = store.read_json(_config_path(), {})
        profile = config.setdefault("profile", {})
        profile["terms"] = canonical
        if unknown is not None:
            profile["terms_unknown"] = unknown
        profile.setdefault("terms_unknown", "keep")
        store.write_json(_config_path(), config)
        return {"terms": profile["terms"], "terms_unknown": profile["terms_unknown"]}


def set_locations(preset: str) -> list[str]:
    """Switch the active location set to a named preset.

    Returns:
        The new active locations.

    Raises:
        store.StoreError: If the preset does not exist.
    """
    with store.exclusive():
        config = store.read_json(_config_path(), {})
        presets = config.get("profile", {}).get("location_presets", {})
        if preset not in presets:
            raise store.StoreError(
                f"No preset {preset!r}. Available: {', '.join(presets) or 'none'}"
            )
        config["profile"]["locations"] = list(presets[preset])
        store.write_json(_config_path(), config)
        return config["profile"]["locations"]
