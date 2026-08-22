"""Export and import the whole store as a single JSON bundle.

One file holds everything: the ledger, your decisions, your config, and the source
bookkeeping. It is plain readable JSON, so a bundle is also the migration format
between machines and the recovery path when something goes wrong.

Two rules make importing safe:

* **An import always writes a pre-import bundle first**, so any import is undoable.
* **Merge is the default.** Replace exists, but it must be asked for by name --
  a mistyped path should never be able to delete a season of swipes.

Usage::

    python backup.py export                     # -> data/backups/<timestamp>.json
    python backup.py export --out mine.json
    python backup.py import mine.json           # merge (safe)
    python backup.py import mine.json --replace # overwrite
    python backup.py list
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import store

BUNDLE_VERSION: int = 1


def _default_dir() -> Path:
    """Where bundles go unless told otherwise."""
    return store.HOME / "backups"


def export_bundle(out: Path | None = None) -> Path:
    """Write every store file into one JSON bundle.

    Args:
        out: Destination path. Defaults to ``<store>/backups/<timestamp>.json``.

    Returns:
        The path written.
    """
    with store.exclusive():
        # Fold any pending journal lines in first, so a bundle is never missing
        # the last few swipes.
        decisions = store.load_decisions()
        bundle: dict[str, Any] = {
            "bundle_version": BUNDLE_VERSION,
            "exported_at": store.now_iso(),
            "source_home": str(store.HOME),
            "ledger": {k: v.to_dict() for k, v in store.load_ledger().items()},
            "decisions": decisions,
            "presence": store.load_presence(),
            "runs": store.load_runs(),
            "config": _read_config(),
            "counts": {},
        }

    bundle["counts"] = {
        "ledger": len(bundle["ledger"]),
        "decisions": len(bundle["decisions"]),
        "saved": sum(1 for d in decisions.values() if d.get("verdict") == "saved"),
        "applied": sum(1 for d in decisions.values() if d.get("verdict") == "applied"),
        "passed": sum(1 for d in decisions.values() if d.get("verdict") == "passed"),
        "source_units": len(bundle["presence"]),
    }

    if out is None:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        out = _default_dir() / f"{stamp}.json"
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    store.write_json(out, bundle)
    return out


def _read_config() -> dict:
    """Read the saved config, tolerating its absence."""
    path = store.HOME / "config.json"
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return {}
    return {}


def import_bundle(path: Path | str, replace: bool = False) -> dict[str, int]:
    """Load a bundle back into the store.

    Args:
        path: Bundle to read.
        replace: Overwrite the store instead of merging into it.

    Returns:
        Counts describing what changed.

    Raises:
        store.StoreError: If the bundle is unreadable or the wrong version.
    """
    path = Path(path)
    raw = store.read_json(path, None)
    if not isinstance(raw, dict) or "ledger" not in raw:
        raise store.StoreError(f"{path} does not look like an export bundle.")
    version = raw.get("bundle_version")
    if version != BUNDLE_VERSION:
        raise store.StoreError(
            f"{path} is bundle version {version!r}; this build reads {BUNDLE_VERSION}."
        )

    # Always leave a way back, even from a --replace.
    safety = export_bundle(_default_dir() / f"pre-import-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}.json")

    incoming_ledger = {
        key: store.LedgerEntry.from_dict(value)
        for key, value in (raw.get("ledger") or {}).items()
    }
    incoming_decisions: dict[str, dict] = raw.get("decisions") or {}

    with store.exclusive():
        if replace:
            ledger = incoming_ledger
            decisions = incoming_decisions
            presence = raw.get("presence") or {}
            runs = raw.get("runs") or {}
            added = len(ledger)
            updated = 0
        else:
            ledger = store.load_ledger()
            added = updated = 0
            for key, entry in incoming_ledger.items():
                existing = ledger.get(key)
                if existing is None:
                    ledger[key] = entry
                    added += 1
                    continue
                updated += 1
                # The earliest sighting is the true one, and observation counts add.
                if entry.first_seen and (not existing.first_seen
                                         or entry.first_seen < existing.first_seen):
                    existing.first_seen = entry.first_seen
                if entry.last_seen > existing.last_seen:
                    existing.last_seen = entry.last_seen
                    existing.opportunity = entry.opportunity or existing.opportunity
                existing.seen_count = max(existing.seen_count, entry.seen_count)
                existing.shown_count = max(existing.shown_count, entry.shown_count)
                existing.rebound_count = max(existing.rebound_count, entry.rebound_count)
                existing.backfilled = existing.backfilled and entry.backfilled

            decisions = store.load_decisions()
            for key, record in incoming_decisions.items():
                # Reuse the same conflict rule the journal uses, so importing a
                # bundle from another device behaves exactly like syncing one.
                decisions[key] = store._merge(decisions.get(key), record)

            presence = {**store.load_presence(), **(raw.get("presence") or {})}
            runs = {**store.load_runs(), **(raw.get("runs") or {})}

        store.save_ledger(ledger)
        store.write_json(store.DECISIONS, {
            "version": store.SCHEMA_VERSION, "compacted_at": store.now_iso(),
            "decisions": decisions,
        })
        if store.DECISIONS_LOG.exists():
            store.DECISIONS_LOG.unlink()
        store.save_presence(presence)
        store.save_runs(runs)

        config = raw.get("config")
        if config and (replace or not (store.HOME / "config.json").exists()):
            store.write_json(store.HOME / "config.json", config)

    return {
        "mode": 1 if replace else 0,
        "ledger_added": added,
        "ledger_updated": updated,
        "decisions": len(decisions),
        "safety_bundle": str(safety),
    }


def list_bundles(directory: Path | None = None) -> list[tuple[Path, dict]]:
    """Return every bundle in ``directory`` with its summary counts, newest first."""
    directory = Path(directory or _default_dir())
    if not directory.exists():
        return []
    out: list[tuple[Path, dict]] = []
    for path in sorted(directory.glob("*.json"), reverse=True):
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        out.append((path, raw.get("counts", {})))
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", help="store directory (default: OPPORTUNITY_HOME or ~/.job_monitor)")
    sub = parser.add_subparsers(dest="command", required=True)

    ex = sub.add_parser("export", help="write a bundle")
    ex.add_argument("--out", help="destination path")

    im = sub.add_parser("import", help="read a bundle back")
    im.add_argument("path")
    im.add_argument("--replace", action="store_true",
                    help="overwrite the store instead of merging (a pre-import bundle "
                         "is written either way)")

    sub.add_parser("list", help="list bundles")

    args = parser.parse_args(argv)
    if args.home:
        store.configure(args.home)

    if args.command == "export":
        path = export_bundle(Path(args.out) if args.out else None)
        counts = json.loads(path.read_text(encoding="utf-8"))["counts"]
        size = path.stat().st_size / 1024
        print(f"Exported to {path}  ({size:.0f} KB)")
        for key, value in counts.items():
            print(f"  {key:14s} {value}")
        return 0

    if args.command == "import":
        result = import_bundle(args.path, replace=args.replace)
        mode = "replaced" if result["mode"] else "merged"
        print(f"Import {mode}.")
        print(f"  ledger added    {result['ledger_added']}")
        print(f"  ledger updated  {result['ledger_updated']}")
        print(f"  decisions now   {result['decisions']}")
        print(f"  undo with       python backup.py import "
              f"\"{result['safety_bundle']}\" --replace")
        return 0

    bundles = list_bundles()
    if not bundles:
        print(f"No bundles in {_default_dir()}")
        return 0
    print(f"{len(bundles)} bundle(s) in {_default_dir()}\n")
    for path, counts in bundles:
        summary = " · ".join(f"{k} {v}" for k, v in counts.items() if k != "mode")
        print(f"  {path.name:32s} {summary}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
