"""Local persistence: the ledger, the decision journal, and source presence.

Everything here is a plain file under ``~/.job_monitor``. Three rules hold
throughout:

* **One exclusive lock.** ``ThreadingHTTPServer`` plus read-modify-write JSON loses
  writes silently, and on Windows ``os.replace`` over a path with an open read
  handle raises a sharing violation. Every mutation takes the lock.
* **Atomic writes.** Write ``*.tmp`` beside the target, then ``os.replace``.
* **The ledger stores facts only.** ``status``, ``tier``, ``interest_pct`` and the
  rest are computed at feed-build time. That is what makes the feed purely derived
  and therefore rebuildable after any crash.

Decisions are an append-only journal (``decisions.jsonl``) compacted under the lock,
so two concurrent swipes cannot lose each other.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Final, Iterator

# --- Locations -------------------------------------------------------------

#: Where the store lives. Override with the OPPORTUNITY_HOME environment variable
#: or by calling :func:`configure` -- keeping it in the project folder makes the
#: data easy to find and back up, and .gitignore keeps it out of the repo.
DEFAULT_HOME: Path = Path.home() / ".job_monitor"

HOME: Path = Path(os.environ.get("OPPORTUNITY_HOME") or DEFAULT_HOME)
LEDGER: Path = HOME / "ledger.json"
DECISIONS_LOG: Path = HOME / "decisions.jsonl"
DECISIONS: Path = HOME / "decisions.json"
PRESENCE: Path = HOME / "presence.json"
RUNS: Path = HOME / "runs.json"
DESCRIPTIONS: Path = HOME / "descriptions"
LOCK: Path = HOME / ".lock"


def configure(home: Path | str) -> None:
    """Point every store path at ``home``.

    Args:
        home: Directory to hold the store. Created on first write.
    """
    global HOME, LEDGER, DECISIONS_LOG, DECISIONS, PRESENCE, RUNS, DESCRIPTIONS, LOCK
    HOME = Path(home)
    LEDGER = HOME / "ledger.json"
    DECISIONS_LOG = HOME / "decisions.jsonl"
    DECISIONS = HOME / "decisions.json"
    PRESENCE = HOME / "presence.json"
    RUNS = HOME / "runs.json"
    DESCRIPTIONS = HOME / "descriptions"
    LOCK = HOME / ".lock"

SCHEMA_VERSION: Final[int] = 1

#: Verdicts, strongest first. Used to resolve a cross-device merge conflict, where
#: clock skew makes `decided_at` unreliable but intent is unambiguous.
VERDICT_RANK: Final[dict[str, int]] = {"applied": 3, "saved": 2, "passed": 1}


class StoreError(Exception):
    """Raised when the store cannot be read, written, or locked."""


class LockBusy(StoreError):
    """Raised when the exclusive lock is already held (HTTP 409)."""


def now_iso() -> str:
    """Current time as an ISO-8601 UTC string."""
    return datetime.now(timezone.utc).isoformat()


# --- Locking ---------------------------------------------------------------

@contextmanager
def exclusive(timeout: float = 10.0) -> Iterator[None]:
    """Hold the store's exclusive lock for the duration of the block.

    Args:
        timeout: Seconds to wait before giving up. A refresh holds the lock for its
            whole pipeline, so a UI write during a refresh should fail fast and
            surface as 409 rather than blocking the request thread.

    Raises:
        LockBusy: If the lock is not acquired within ``timeout``.
    """
    HOME.mkdir(parents=True, exist_ok=True)
    handle = open(LOCK, "a+b")
    deadline = time.monotonic() + timeout
    acquired = False

    try:
        while True:
            try:
                if sys.platform == "win32":
                    import msvcrt

                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise LockBusy(
                        "The store is locked by another operation (a refresh is "
                        "probably running). Try again in a moment."
                    ) from None
                time.sleep(0.05)
        yield
    finally:
        if acquired:
            try:
                if sys.platform == "win32":
                    import msvcrt

                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        handle.close()


# --- Atomic JSON -----------------------------------------------------------

def read_json(path: Path, default: Any = None) -> Any:
    """Read a JSON file, returning ``default`` when it does not exist.

    Recovers one specific mistake rather than failing on it: JSONL pasted into a
    ``.json`` file. ``decisions.json`` and ``decisions.jsonl`` differ by one
    character and hold incompatible formats, so pasting an export into the wrong
    one is an easy and expensive error -- it takes down every read of the store.

    Raises:
        StoreError: When the file exists and is neither JSON nor recoverable JSONL.
    """
    if not path.exists():
        return {} if default is None else default
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise StoreError(f"Could not read {path}: {exc}") from exc

    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        recovered = _recover_jsonl(text)
        if recovered is not None:
            sidecar = path.with_suffix(".jsonl")
            path.replace(sidecar) if not sidecar.exists() else None
            return {"version": SCHEMA_VERSION, "recovered_from_jsonl": True,
                    "decisions": recovered}
        raise StoreError(f"{path} is not valid JSON: {exc}") from exc


def _recover_jsonl(text: str) -> dict[str, dict] | None:
    """Parse line-delimited JSON records, or return None if that is not what it is.

    Every non-blank line has to parse and carry an ``id``; anything looser would
    silently accept a genuinely corrupt file and quietly lose data.
    """
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if len(lines) < 2:
        return None
    out: dict[str, dict] = {}
    for line in lines:
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            return None
        if not isinstance(record, dict) or "id" not in record:
            return None
        out[record["id"]] = _merge(out.get(record["id"]), record)
    return out


def write_json(path: Path, payload: Any) -> None:
    """Write JSON atomically: temp file in the same directory, then replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=path.parent, prefix=path.name + ".", suffix=".tmp",
        delete=False,
    )
    try:
        with handle:
            json.dump(payload, handle, indent=2, ensure_ascii=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(handle.name, path)
    except OSError as exc:
        try:
            os.unlink(handle.name)
        except OSError:
            pass
        raise StoreError(f"Could not write {path}: {exc}") from exc


# --- Ledger ----------------------------------------------------------------

#: Fields the ledger refuses to store, because they are computed at feed-build time.
#: Persisting them would break the "feed is purely derived" invariant and let a
#: stale status survive a crash.
COMPUTED_FIELDS: Final[frozenset[str]] = frozenset({
    "status", "tier", "interest_pct", "fit_pct", "fit_reasons", "score_parts",
    "age_days", "days_left", "urgency", "expiry_reason",
})


@dataclass(slots=True)
class LedgerEntry:
    """One tracked opportunity: the card body plus its observation history."""

    opportunity: dict = field(default_factory=dict)
    first_seen: str = ""
    last_seen: str = ""
    last_checked_at: str = ""
    seen_count: int = 0
    shown_count: int = 0
    miss_streak: int = 0
    ghosted_at: str | None = None
    rebound_count: int = 0
    last_rebound_at: str | None = None
    backfilled: bool = False
    still_live: bool | None = True
    still_live_checked_at: str = ""
    cycle: str = ""

    def to_dict(self) -> dict:
        return {
            "opportunity": self.opportunity,
            "first_seen": self.first_seen, "last_seen": self.last_seen,
            "last_checked_at": self.last_checked_at,
            "seen_count": self.seen_count, "shown_count": self.shown_count,
            "miss_streak": self.miss_streak, "ghosted_at": self.ghosted_at,
            "rebound_count": self.rebound_count, "last_rebound_at": self.last_rebound_at,
            "backfilled": self.backfilled,
            "still_live": self.still_live,
            "still_live_checked_at": self.still_live_checked_at,
            "cycle": self.cycle,
        }

    @classmethod
    def from_dict(cls, raw: dict) -> "LedgerEntry":
        return cls(**{k: raw.get(k, getattr(cls, k, None)) for k in cls.__slots__})


def cycle_for(when: datetime | None = None) -> str:
    """Return the search cycle a date belongs to.

    A cycle runs August through July, so a fall recruiting season and the summer it
    feeds share one label. Without this, next August's counts silently mix with this
    year's.
    """
    stamp = when or datetime.now(timezone.utc)
    start = stamp.year if stamp.month >= 8 else stamp.year - 1
    return f"{start}-{str(start + 1)[2:]}"


def load_ledger() -> dict[str, LedgerEntry]:
    """Load every ledger entry, keyed by opportunity id."""
    raw = read_json(LEDGER, {})
    entries = raw.get("entries", {}) if isinstance(raw, dict) else {}
    return {key: LedgerEntry.from_dict(value) for key, value in entries.items()}


def save_ledger(entries: dict[str, LedgerEntry]) -> None:
    """Persist the ledger, stripping any computed field that leaked in."""
    payload = {"version": SCHEMA_VERSION, "written_at": now_iso(), "entries": {}}
    for key, entry in entries.items():
        record = entry.to_dict()
        record["opportunity"] = {
            k: v for k, v in record["opportunity"].items() if k not in COMPUTED_FIELDS
        }
        payload["entries"][key] = record
    write_json(LEDGER, payload)


# --- Decisions -------------------------------------------------------------

def append_decision(record: dict) -> None:
    """Append one decision to the journal.

    O_APPEND on a line-delimited file, so two concurrent swipes cannot overwrite
    each other even before compaction. Undo appends ``{"verdict": null,
    "undone": true}`` rather than deleting -- a delete can never win a merge against
    an existing verdict, which is what made undo unsyncable in static mode.
    """
    HOME.mkdir(parents=True, exist_ok=True)
    record.setdefault("decided_at", now_iso())
    line = json.dumps(record, ensure_ascii=False) + "\n"
    with open(DECISIONS_LOG, "a", encoding="utf-8") as handle:
        handle.write(line)
        handle.flush()
        os.fsync(handle.fileno())


def _merge(current: dict | None, incoming: dict) -> dict:
    """Resolve two records for the same id.

    Within a device ``decided_at`` is monotonic and wins. Across devices, clock skew
    makes sub-session ordering unreliable, so verdict precedence breaks ties inside a
    five-minute window.
    """
    if current is None:
        return incoming

    a, b = current.get("decided_at", ""), incoming.get("decided_at", "")

    # An undo is an explicit retraction, not a competing verdict. Verdict
    # precedence exists to resolve *cross-device* conflicts; letting it run here
    # would make `passed` (rank 1) beat an undo (rank 0) and silently discard it.
    if incoming.get("undone") and b >= a:
        return incoming
    if current.get("undone") and a > b:
        return current

    try:
        gap = abs(datetime.fromisoformat(a).timestamp() - datetime.fromisoformat(b).timestamp())
    except (ValueError, TypeError):
        gap = 1e9
    if gap < 300:
        rank_a = VERDICT_RANK.get(current.get("verdict") or "", 0)
        rank_b = VERDICT_RANK.get(incoming.get("verdict") or "", 0)
        if rank_a != rank_b:
            return current if rank_a > rank_b else incoming
    return incoming if b >= a else current


def compact_decisions() -> dict[str, dict]:
    """Fold the journal into a by-id map and rewrite both files.

    Must be called under :func:`exclusive`.

    Returns:
        The compacted map. Undone decisions are dropped from it, so the card
        re-enters the deck with no refresh.
    """
    merged: dict[str, dict] = read_json(DECISIONS, {}).get("decisions", {})

    if DECISIONS_LOG.exists():
        for line in DECISIONS_LOG.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue  # a torn final line; the next append fixes it
            key = record.get("id")
            if key:
                merged[key] = _merge(merged.get(key), record)

    live = {k: v for k, v in merged.items() if v.get("verdict") and not v.get("undone")}
    write_json(DECISIONS, {"version": SCHEMA_VERSION, "compacted_at": now_iso(),
                           "decisions": live})
    if DECISIONS_LOG.exists():
        DECISIONS_LOG.unlink()
    return live


def load_decisions() -> dict[str, dict]:
    """Read decisions without compacting, folding in any pending journal lines."""
    merged: dict[str, dict] = dict(read_json(DECISIONS, {}).get("decisions", {}))
    if DECISIONS_LOG.exists():
        for line in DECISIONS_LOG.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            key = record.get("id")
            if key:
                merged[key] = _merge(merged.get(key), record)
    return {k: v for k, v in merged.items() if v.get("verdict") and not v.get("undone")}


# --- Presence --------------------------------------------------------------

def load_presence() -> dict[str, dict]:
    """Per-source-unit record of which ids the board returned, unfiltered."""
    return read_json(PRESENCE, {}).get("units", {})


def save_presence(units: dict[str, dict]) -> None:
    """Persist presence sets.

    These hold bare 16-character keys, never card bodies -- a filtered-out listing
    costs one key and nothing else, which is what keeps ~20k ids per run to a few
    hundred KB instead of a few hundred MB.
    """
    write_json(PRESENCE, {"version": SCHEMA_VERSION, "written_at": now_iso(),
                          "units": units})


def load_runs() -> dict[str, dict]:
    """Per-source-unit run journal, used to compute expected_runs."""
    return read_json(RUNS, {}).get("units", {})


def save_runs(units: dict[str, dict]) -> None:
    """Persist the run journal."""
    write_json(RUNS, {"version": SCHEMA_VERSION, "written_at": now_iso(), "units": units})


def record_run(units: dict[str, dict], unit: str, outcome: str) -> None:
    """Note that ``unit`` was fetched, and how it went."""
    entry = units.setdefault(unit, {"count": 0, "first_run_at": now_iso(),
                                    "last_run_at": "", "last_outcome": ""})
    entry["count"] += 1
    entry["last_run_at"] = now_iso()
    entry["last_outcome"] = outcome


# --- Full description text -------------------------------------------------

def write_description(opportunity_id: str, text: str) -> None:
    """Store a listing's full text, gzipped, one file per card.

    Kept off the ledger deliberately: 5 KB of prose on every tracked id would push
    a file that is read whole, mutated and replaced under lock on every refresh into
    the tens of megabytes.
    """
    import gzip

    DESCRIPTIONS.mkdir(parents=True, exist_ok=True)
    path = DESCRIPTIONS / f"{opportunity_id}.txt.gz"
    with gzip.open(path, "wt", encoding="utf-8") as handle:
        handle.write(text or "")


def read_description(opportunity_id: str) -> str | None:
    """Read a stored full description, or None when it was swept."""
    import gzip

    path = DESCRIPTIONS / f"{opportunity_id}.txt.gz"
    if not path.exists():
        return None
    try:
        with gzip.open(path, "rt", encoding="utf-8") as handle:
            return handle.read()
    except OSError:
        return None


def sweep_descriptions(keep: set[str]) -> int:
    """Delete stored descriptions not in ``keep``.

    Retention is: anything saved or applied to, plus anything young. Everything else
    goes, because the reason to keep full text is interview prep for a posting that
    will be taken down.

    Returns:
        How many files were removed.
    """
    if not DESCRIPTIONS.exists():
        return 0
    removed = 0
    for path in DESCRIPTIONS.glob("*.txt.gz"):
        if path.name[: -len(".txt.gz")] not in keep:
            try:
                path.unlink()
                removed += 1
            except OSError:
                pass
    return removed


# --- Self-check ------------------------------------------------------------

if __name__ == "__main__":
    import shutil

    # Rebind the module-level paths at the top level; no `global` needed here,
    # and the functions above resolve them at call time.
    sandbox = Path(tempfile.mkdtemp(prefix="jobmon-selftest-"))
    HOME = sandbox
    LEDGER = sandbox / "ledger.json"
    DECISIONS_LOG = sandbox / "decisions.jsonl"
    DECISIONS = sandbox / "decisions.json"
    PRESENCE = sandbox / "presence.json"
    RUNS = sandbox / "runs.json"
    DESCRIPTIONS = sandbox / "descriptions"
    LOCK = sandbox / ".lock"

    checks: list[tuple[str, bool]] = []

    def check(label: str, condition: bool) -> None:
        checks.append((label, condition))

    with exclusive():
        check("lock acquires", True)
        try:
            with exclusive(timeout=0.2):
                check("re-entrant lock should have failed", False)
        except LockBusy:
            check("second holder gets LockBusy", True)

    entry = LedgerEntry(
        opportunity={"id": "abc", "title": "Mechatronics Intern",
                     "status": "hot", "interest_pct": 87},
        first_seen=now_iso(), last_seen=now_iso(), seen_count=1,
        cycle=cycle_for(),
    )
    save_ledger({"abc": entry})
    reloaded = load_ledger()
    check("ledger round-trips", "abc" in reloaded)
    check("computed fields are stripped from the ledger",
          "status" not in reloaded["abc"].opportunity
          and "interest_pct" not in reloaded["abc"].opportunity)
    check("real fields survive", reloaded["abc"].opportunity["title"] == "Mechatronics Intern")

    append_decision({"id": "abc", "verdict": "saved", "decided_at": "2026-08-21T10:00:00+00:00"})
    append_decision({"id": "def", "verdict": "passed", "decided_at": "2026-08-21T10:01:00+00:00"})
    append_decision({"id": "abc", "verdict": "applied", "decided_at": "2026-08-21T10:02:00+00:00"})
    live = load_decisions()
    check("later verdict wins on the same device", live["abc"]["verdict"] == "applied")
    check("both ids present", set(live) == {"abc", "def"})

    append_decision({"id": "def", "verdict": None, "undone": True,
                     "decided_at": "2026-08-21T10:03:00+00:00"})
    check("undo removes the decision without a refresh", "def" not in load_decisions())

    with exclusive():
        compacted = compact_decisions()
    check("compaction preserves state", compacted["abc"]["verdict"] == "applied")
    check("journal is consumed", not DECISIONS_LOG.exists())

    near_a = {"id": "x", "verdict": "applied", "decided_at": "2026-08-21T10:00:00+00:00"}
    near_b = {"id": "x", "verdict": "passed", "decided_at": "2026-08-21T10:00:30+00:00"}
    check("inside 5 min, verdict precedence wins over clock skew",
          _merge(near_a, near_b)["verdict"] == "applied")
    far_b = {"id": "x", "verdict": "passed", "decided_at": "2026-08-25T10:00:00+00:00"}
    check("outside 5 min, the later decision wins",
          _merge(near_a, far_b)["verdict"] == "passed")

    write_description("abc", "Full posting text that the board will delete in a month.")
    check("description round-trips", (read_description("abc") or "").startswith("Full posting"))
    write_description("zzz", "junk")
    check("sweep keeps what is retained and drops the rest",
          sweep_descriptions({"abc"}) == 1 and read_description("abc") is not None)

    units: dict[str, dict] = {}
    record_run(units, "greenhouse:andurilindustries", "ok")
    record_run(units, "greenhouse:andurilindustries", "failed")
    save_runs(units)
    check("run journal counts and records the last outcome",
          load_runs()["greenhouse:andurilindustries"]["count"] == 2
          and load_runs()["greenhouse:andurilindustries"]["last_outcome"] == "failed")

    save_presence({"greenhouse:andurilindustries": {"ids": ["a1", "b2"], "run_count": 2}})
    check("presence stores bare keys",
          load_presence()["greenhouse:andurilindustries"]["ids"] == ["a1", "b2"])

    check("cycle spans Aug-Jul",
          cycle_for(datetime(2026, 9, 1, tzinfo=timezone.utc)) == "2026-27"
          and cycle_for(datetime(2027, 3, 1, tzinfo=timezone.utc)) == "2026-27")

    shutil.rmtree(sandbox, ignore_errors=True)

    failed = [label for label, ok in checks if not ok]
    for label, ok in checks:
        print(f"  {'ok  ' if ok else 'FAIL'}  {label}")
    print(f"\n{len(checks) - len(failed)}/{len(checks)} passed")
    raise SystemExit(1 if failed else 0)
