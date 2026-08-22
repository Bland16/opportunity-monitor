"""Collapse ledger entries that share a content key.

Identity rules improve over time -- canonical locations, display names, season
stripping -- but entries written under the old rules keep their old keys. This
re-derives every content key with the current rules and merges the duplicates it
finds, so a fix to `normalize` reaches records that predate it.

The surviving entry is the most recently seen. Its aliases absorb the loser's
keys, its counters take the maximum, and any decision on the loser moves across
using the same verdict-precedence rule the decision journal uses -- so an
`applied` can never be downgraded by a merge.

    python tools/dedupe_ledger.py --home data [--apply]
"""

from __future__ import annotations

import argparse
import sys
from collections import defaultdict
from pathlib import Path

# The project modules live one level up from tools/.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import normalize
import store


def find_duplicates(ledger: dict) -> dict[str, list[str]]:
    """Group ledger ids by freshly-derived content key, keeping only collisions."""
    groups: dict[str, list[str]] = defaultdict(list)
    for key, entry in ledger.items():
        card = entry.opportunity or {}
        content = normalize.content_key(
            card.get("company", ""), card.get("title", ""), card.get("location", "")
        )
        groups[content].append(key)
    return {c: ids for c, ids in groups.items() if len(ids) > 1}


def merge(ledger: dict, decisions: dict, ids: list[str]) -> tuple[str, list[str]]:
    """Merge ``ids`` into the most recently seen entry.

    Returns:
        ``(survivor_id, removed_ids)``.
    """
    ids = sorted(ids, key=lambda k: ledger[k].last_seen or "", reverse=True)
    keep, drop = ids[0], ids[1:]
    survivor = ledger[keep]

    for other in drop:
        loser = ledger[other]
        # The earliest sighting is the true one.
        if loser.first_seen and (not survivor.first_seen
                                 or loser.first_seen < survivor.first_seen):
            survivor.first_seen = loser.first_seen
        survivor.seen_count = max(survivor.seen_count, loser.seen_count)
        survivor.shown_count = max(survivor.shown_count, loser.shown_count)
        survivor.rebound_count = max(survivor.rebound_count, loser.rebound_count)
        survivor.backfilled = survivor.backfilled and loser.backfilled

        card, other_card = survivor.opportunity, loser.opportunity or {}
        card["sources"] = sorted(set(card.get("sources", []))
                                 | set(other_card.get("sources", [])))
        card["categories"] = sorted(set(card.get("categories", []))
                                    | set(other_card.get("categories", [])))
        card["aliases"] = sorted(set(card.get("aliases", [])) | {other})
        # Prefer a real posting date, and the earlier of two.
        if other_card.get("posted_at") and (
            not card.get("posted_at") or other_card["posted_at"] < card["posted_at"]
        ):
            card["posted_at"] = other_card["posted_at"]
            card["date_source"] = "source"

        # Carry the decision across, strongest verdict winning.
        if other in decisions:
            incoming = dict(decisions[other])
            incoming["id"] = keep
            decisions[keep] = store._merge(decisions.get(keep), incoming)
            del decisions[other]

    return keep, drop


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", default="data")
    parser.add_argument("--apply", action="store_true",
                        help="write the changes (default is a dry run)")
    args = parser.parse_args(argv)
    store.configure(args.home)

    with store.exclusive():
        ledger = store.load_ledger()
        decisions = store.load_decisions()
        duplicates = find_duplicates(ledger)

        if not duplicates:
            print("No duplicates found.")
            return 0

        removed_total = 0
        for _content, ids in duplicates.items():
            keep, drop = merge(ledger, decisions, ids)
            kept_card = ledger[keep].opportunity
            print(f"  {kept_card.get('company', '?')[:26]:26s} "
                  f"{kept_card.get('title', '?')[:44]}")
            print(f"    keep {keep[:8]}  ({', '.join(kept_card.get('sources', []))})")
            for other in drop:
                gone = ledger[other].opportunity or {}
                print(f"    drop {other[:8]}  ({', '.join(gone.get('sources', []))})")
                if args.apply:
                    del ledger[other]
                removed_total += 1

        if not args.apply:
            print(f"\nDry run: {removed_total} entr{'y' if removed_total == 1 else 'ies'} "
                  f"would be removed. Re-run with --apply.")
            return 0

        store.save_ledger(ledger)
        store.write_json(store.DECISIONS, {
            "version": store.SCHEMA_VERSION, "compacted_at": store.now_iso(),
            "decisions": decisions,
        })
        if store.DECISIONS_LOG.exists():
            store.DECISIONS_LOG.unlink()

    print(f"\nMerged. {removed_total} entries removed; ledger now {len(ledger)}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
