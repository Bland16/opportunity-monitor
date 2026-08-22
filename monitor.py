"""Command line entry point.

    python monitor.py refresh          # fetch, reconcile, rebuild the feed
    python monitor.py deck             # print the top of the deck
    python monitor.py match <id>       # save
    python monitor.py pass <id>
    python monitor.py applied <id>
    python monitor.py undo <id>
    python monitor.py stats
    python monitor.py app              # rebuild the UI and open it
    python monitor.py publish          # redacted feed for a public host

The store lives in ``./data`` by default so it is easy to find and back up. Override
with ``--home`` or ``OPPORTUNITY_HOME``.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import webbrowser
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import backup
import feed as feed_builder
import pipeline
import sources
import store

DEFAULT_HOME = Path("data").resolve()

DEFAULT_CONFIG: dict[str, Any] = {
    "version": 3,
    "profile": {
        "levels": ["internship", "new-grad"],
        "locations": ["United States"],
        "remote_ok": True,
        "work_auth": "us-citizen",
        "clearance": "eligible",
        "sponsorship_needed": False,
        "weights": {"recency": 0.30, "match": 0.40, "type": 0.20, "signals": 0.10},
        "deck_size": 120,
    },
    "category_precedence": ["hardware", "jobs", "research", "programs"],
    "categories": {
        "hardware": {
            "enabled": True,
            "companies": [],
            "keywords": ["mechatronics", "robotics", "robotic", "embedded", "firmware", "hardware engineer", "hardware engineering", "electrical engineer", "electrical engineering", "electronics", "power electronics", "electromagnetics", "electromagnetic", "pcb", "controls", "control systems", "motion control", "motor", "actuator", "mechanical engineer", "mechanical engineering", "mechanical design", "design engineer", "manufacturing engineer", "manufacturing engineering", "test engineer", "test engineering", "systems engineer", "validation", "avionics", "propulsion", "thermal", "rf engineer", "fpga", "asic", "signal integrity", "instrumentation", "cad", "solidworks"],
            "exclude_keywords": ["senior", "staff", "principal", "manager", "director"],
        },
        "jobs": {
            "enabled": True,
            "companies": [],
            "keywords": ["software engineer", "software engineering", "backend",
                         "systems engineer", "full stack"],
            "exclude_keywords": ["senior", "staff", "principal", "manager", "director"],
        },
    },
}


def load_config() -> dict:
    """Read the config, seeding a default one on first run."""
    path = store.HOME / "config.json"
    if not path.exists():
        store.write_json(path, DEFAULT_CONFIG)
        print(f"Seeded a starter config at {path}\n"
              f"Edit the keywords and locations, then refresh again.\n")
        return DEFAULT_CONFIG
    return store.read_json(path, DEFAULT_CONFIG)


def cmd_refresh(args: argparse.Namespace) -> int:
    config = load_config()
    etags = store.read_json(store.HOME / "etags.json", {})
    fetchers = sources.simplify_fetchers(etags)
    # Curated feeds are partial by design: SimplifyJobs carried 1 of H3X's 6 open
    # internships. Company boards are the completeness layer.
    if not args.feeds_only:
        fetchers.update(sources.board_fetchers())
    routing = {unit: list(config["categories"]) for unit in fetchers}

    started = datetime.now(timezone.utc)
    report = pipeline.refresh(config, fetchers, routing)

    # Persist ETags so tomorrow's poll is conditional and mostly free.
    new_etags = dict(etags)
    for unit, run in fetchers.items():
        client = getattr(run, "client", None)
        if client is not None and getattr(client, "etag", None):
            new_etags[unit] = client.etag
    store.write_json(store.HOME / "etags.json", new_etags)

    print(f"Refresh · {(datetime.now(timezone.utc) - started).total_seconds():.1f}s")
    for line in report.lines():
        print(line)

    built = feed_builder.build(config, deck_size=config["profile"].get("deck_size", 120))
    stats = built["stats"]
    print(f"\nFeed · {stats['deck']} in the deck, {stats['hot']} posted in the last 24h, "
          f"{stats['pool']} undecided in the pool")
    return 0


def cmd_deck(args: argparse.Namespace) -> int:
    data = store.read_json(store.HOME / "feed.json", None)
    if not data:
        print("No feed yet. Run: python monitor.py refresh")
        return 1
    cards = data["deck"][: args.n]
    print(f"{len(cards)} of {data['stats']['deck']} · generated {data['generated_at'][:16]}\n")
    for card in cards:
        age = ("undated" if card["age_days"] is None
               else f"{card['age_days'] * 24:.0f}h" if card["age_days"] < 1
               else f"{card['age_days']:.0f}d")
        lane = f"  [{card['lane']}]" if card.get("lane") else ""
        print(f"  {card['id'][:8]}  {age:>7}  {card['interest_pct']:3d}%  "
              f"{card['company'][:24]:24s}  {card['title'][:44]:44s}{lane}")
        if args.verbose:
            print(f"            {card['location'][:70]}")
            print(f"            {card['apply_url'][:100]}")
    return 0


def cmd_decide(args: argparse.Namespace) -> int:
    verdicts = {"match": "saved", "pass": "passed", "applied": "applied"}
    verdict = verdicts[args.command]
    data = store.read_json(store.HOME / "feed.json", {})
    known = {c["id"]: c for c in data.get("deck", [])}
    full = next((k for k in known if k.startswith(args.id)), args.id)
    store.append_decision({"id": full, "verdict": verdict, "source": "cli"})
    card = known.get(full)
    label = f"{card['company']} — {card['title']}" if card else full
    print(f"{verdict}: {label}")
    feed_builder.build(load_config())
    return 0


def cmd_undo(args: argparse.Namespace) -> int:
    store.append_decision({"id": args.id, "verdict": None, "undone": True})
    print(f"undone: {args.id}")
    feed_builder.build(load_config())
    return 0


def cmd_paste(args: argparse.Namespace) -> int:
    """Read JSONL from stdin and merge it into the decision journal.

    Exists because `decisions.json` and `decisions.jsonl` are one letter apart and
    hold incompatible formats. Pasting into the wrong one took the whole store
    down once; this removes the choice.
    """
    print("Paste your exported JSONL, then press Ctrl-Z + Enter (Windows) "
          "or Ctrl-D (mac/Linux):\n")
    raw = sys.stdin.read()
    added = 0
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            print(f"  skipped an unreadable line: {line[:60]}")
            continue
        if not record.get("id"):
            continue
        record.setdefault("source", "paste")
        store.append_decision(record)
        added += 1
    with store.exclusive():
        live = store.compact_decisions()
    counts = {v: sum(1 for d in live.values() if d.get("verdict") == v)
              for v in ("applied", "saved", "passed")}
    print(f"\nMerged {added} records. Store now holds {len(live)} decisions: {counts}")
    feed_builder.build(load_config())
    return 0


def cmd_stats(args: argparse.Namespace) -> int:
    data = store.read_json(store.HOME / "feed.json", None)
    if not data:
        print("No feed yet. Run: python monitor.py refresh")
        return 1
    stats = data["stats"]
    print(f"Store   {store.HOME}")
    print(f"Feed    generated {data['generated_at'][:19]}")
    print(f"        last refresh {data.get('last_refresh_at', '?')[:19]}\n")
    for key in ("ledger", "pool", "deck", "hot", "matches", "exflings",
                "decided", "applied", "passed", "archived"):
        print(f"  {key:10s} {stats.get(key, 0)}")
    print("\n  by category")
    for name, count in stats.get("by_category", {}).items():
        print(f"    {name:12s} {count}")
    print("\n  sources")
    for unit, info in data.get("sources", {}).items():
        mark = "ok " if info["ok"] else "BAD"
        print(f"    {mark} {unit:26s} {info['n']:5d} listings")
    return 0


def cmd_app(args: argparse.Namespace) -> int:
    """Rebuild the single-file UI against the real feed and open it."""
    out = Path("proto/app.html").resolve()
    result = subprocess.run(
        [sys.executable, "tools/build_prototype.py", "-o", str(out),
         "--feed", str(store.HOME / "feed.json")],
        capture_output=True, text=True,
    )
    print(result.stdout.strip() or result.stderr.strip())
    if result.returncode != 0:
        return result.returncode
    if not args.no_open:
        webbrowser.open(out.as_uri())
    print(f"  {out}")
    return 0


def cmd_publish(args: argparse.Namespace) -> int:
    result = feed_builder.publish(args.dest)
    print(f"Published {result['cards']} cards to {args.dest}/feed.json")
    print("  Whitelist projection: no decisions, no matches, no profile, no ranking.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--home", help="store directory (default: ./data)")
    sub = parser.add_subparsers(dest="command", required=True)

    ref = sub.add_parser("refresh", help="fetch, reconcile, rebuild the feed")
    ref.add_argument("--feeds-only", action="store_true",
                     help="skip company boards (faster)")

    deck = sub.add_parser("deck", help="print the top of the deck")
    deck.add_argument("-n", type=int, default=15)
    deck.add_argument("-v", "--verbose", action="store_true")

    for name in ("match", "pass", "applied"):
        p = sub.add_parser(name, help=f"record a {name}")
        p.add_argument("id")
    undo = sub.add_parser("undo", help="retract a decision")
    undo.add_argument("id")

    sub.add_parser("stats", help="what is in the store")
    sub.add_parser("paste", help="merge exported JSONL from stdin")

    app = sub.add_parser("app", help="rebuild the UI against real data and open it")
    app.add_argument("--no-open", action="store_true")

    pub = sub.add_parser("publish", help="write a redacted feed")
    pub.add_argument("--dest", default="docs")

    ex = sub.add_parser("export", help="write a backup bundle")
    ex.add_argument("--out")
    im = sub.add_parser("import", help="read a backup bundle")
    im.add_argument("path")
    im.add_argument("--replace", action="store_true")

    args = parser.parse_args(argv)
    store.configure(args.home or DEFAULT_HOME)

    handlers = {
        "refresh": cmd_refresh, "deck": cmd_deck, "stats": cmd_stats,
        "match": cmd_decide, "pass": cmd_decide, "applied": cmd_decide,
        "undo": cmd_undo, "app": cmd_app, "publish": cmd_publish,
        "paste": cmd_paste,
        "export": lambda a: (print(f"Exported to {backup.export_bundle(a.out)}"), 0)[1],
        "import": lambda a: (print(backup.import_bundle(a.path, a.replace)), 0)[1],
    }
    try:
        return handlers[args.command](args)
    except store.LockBusy as exc:
        print(f"Busy: {exc}")
        return 9


if __name__ == "__main__":
    raise SystemExit(main())
