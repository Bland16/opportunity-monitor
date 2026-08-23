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


def _rebuild_feed() -> dict:
    """Rebuild the feed at the configured deck size.

    Several commands rebuild after mutating a decision. Calling build() bare uses
    the default deck size and silently shrinks the deck, so they all go through here.
    """
    config = load_config()
    return feed_builder.build(config, deck_size=config["profile"].get("deck_size", 120))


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
    _rebuild_feed()
    return 0


def cmd_undo(args: argparse.Namespace) -> int:
    store.append_decision({"id": args.id, "verdict": None, "undone": True})
    print(f"undone: {args.id}")
    _rebuild_feed()
    return 0


def cmd_paste(args: argparse.Namespace) -> int:
    """Merge exported JSONL from a file, a pipe, or a prompt.

    Three input paths because the obvious one is the least reliable: on Windows,
    ending stdin needs Ctrl-Z on its own line at the start of the line, and a
    pasted block usually does not end with a newline, so it lands mid-line and
    nothing happens.

        Get-Clipboard | python monitor.py paste
        python monitor.py paste --file swipes.jsonl
    """
    if args.file:
        raw = Path(args.file).read_text(encoding='utf-8')
        where = args.file
    elif not sys.stdin.isatty():
        raw = sys.stdin.read()
        where = 'the pipe'
    else:
        print('No input. Use one of:')
        print('    Get-Clipboard | python monitor.py paste')
        print('    python monitor.py paste --file swipes.jsonl')
        return 2

    added = skipped = 0
    for line in raw.splitlines():
        line = line.strip().rstrip(',')
        if not line or line in ('[', ']'):
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            skipped += 1
            continue
        if not isinstance(record, dict) or not record.get('id'):
            skipped += 1
            continue
        record.setdefault('source', 'paste')
        store.append_decision(record)
        added += 1

    if not added:
        print('Nothing readable in ' + where + '. Expected one JSON object per line.')
        return 1

    with store.exclusive():
        live = store.compact_decisions()
    counts = {v: sum(1 for d in live.values() if d.get('verdict') == v)
              for v in ('applied', 'saved', 'passed')}
    print('Read ' + str(added) + ' records from ' + where +
          ((', skipped ' + str(skipped) + ' unreadable line(s)') if skipped else '') + '.')
    print('Store now holds ' + str(len(live)) + ' decisions: ' + str(counts))
    _rebuild_feed()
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


def cmd_check_links(args: argparse.Namespace) -> int:
    """Test whether saved postings still resolve."""
    import linkcheck

    print("Checking links...")
    result = linkcheck.run(include_pool=args.all)
    print(f"  checked {result['checked']}, {result['dead']} dead")
    if result["dead"]:
        ledger = store.load_ledger()
        for key, entry in ledger.items():
            card = entry.opportunity or {}
            if card.get("link_ok") is False:
                print(f"    DEAD  {card.get('company','?')[:26]:26s} "
                      f"{card.get('title','?')[:40]}")
        print("")
        print("  Dead links are marked on the card, not removed. "
              "A 404 today can be a repost tomorrow.")
    _rebuild_feed()
    return 0


def cmd_profile(args: argparse.Namespace) -> int:
    """Export, import or show the profile."""
    import profile as profile_mod

    if args.action == "export":
        path = profile_mod.export(args.path)
        print(f"Profile written to {path}")
        print("  Small and hand-editable: skills, locations, weights, exclusions,")
        print("  and your category keywords. Not the ledger - that is `export`.")
        return 0

    if args.action == "import":
        if not args.path:
            print("Give a file: python monitor.py profile import myprofile.json")
            return 2
        result = profile_mod.load(args.path, merge=not args.replace)
        mode = "replaced" if args.replace else "merged"
        print(f"Profile {mode}: {result['profile_keys']} keys, "
              f"{result['categories']} categories.")
        print("  Previous profile saved beside it as profile.previous.json")
        _rebuild_feed()
        return 0

    for line in profile_mod.describe():
        print(line)
    return 0


def cmd_locations(args: argparse.Namespace) -> int:
    """Show or switch the active location preset."""
    import profile as profile_mod

    if not args.preset:
        config = store.read_json(store.HOME / "config.json", {})
        active = config.get("profile", {}).get("locations", [])
        presets = config.get("profile", {}).get("location_presets", {})
        print(f"Active: {', '.join(active) or 'anywhere'}\n")
        for name, places in presets.items():
            mark = "*" if places == active else " "
            print(f"  {mark} {name:14s} {', '.join(places) or 'anywhere'}")
        print("\n  python monitor.py locations <preset>")
        return 0

    places = profile_mod.set_locations(args.preset)
    print(f"Locations set to: {', '.join(places) or 'anywhere'}")
    print("  Run `python monitor.py refresh` to pull listings for the new set.")
    return 0


def _held_back() -> int:
    """How many listings the last build's gates kept out of the deck."""
    stats = (store.read_json(store.HOME / "feed.json", {}) or {}).get("stats") or {}
    return int(stats.get("held_back") or 0)


def cmd_terms(args: argparse.Namespace) -> int:
    """Show or set which terms the deck is hunting."""
    import profile as profile_mod

    config = store.read_json(store.HOME / "config.json", {})
    profile = config.get("profile", {})

    if not args.term and not args.unknown and not args.any:
        active = profile.get("terms") or []
        print(f"Hunting: {', '.join(active) if active else 'every term'}")
        if active:
            policy = profile.get("terms_unknown", "keep")
            print("  A listing offering several terms counts if any of them match.")
            print("  Listings that name no term at all: "
                  + ("shown, since most listings never name one."
                     if policy == "keep" else "held back."))
        held = _held_back()
        if held:
            print(f"  {held} listings held back from the deck, still in the ledger.")
        print('\n  python monitor.py terms "Summer 2027"')
        print("  python monitor.py terms --unknown exclude    # only ones that say so")
        print("  python monitor.py terms --unknown keep       # back to the default")
        print("  python monitor.py terms --any                # turn the gate off")
        return 0

    if args.any:
        profile_mod.set_terms([], "keep")
        print("Showing every term again.")
    else:
        # A --unknown with no terms is a policy change, not a reset: keep whatever
        # is already being hunted rather than silently clearing the gate.
        wanted = list(args.term) or (profile.get("terms") or [])
        if not wanted:
            print("Nothing is being hunted yet. Name a term first:")
            print('  python monitor.py terms "Summer 2027"')
            return 1
        result = profile_mod.set_terms(wanted, args.unknown)
        print(f"Hunting: {', '.join(result['terms'])}")
        print("  Listings that name no term are "
              + ("held back." if result["terms_unknown"] == "exclude" else "still shown."))

    print("  Run `python monitor.py app` to rebuild the deck.")
    return 0


def cmd_kinds(args: argparse.Namespace) -> int:
    """Show or set which kinds of listing the deck shows."""
    import normalize
    import profile as profile_mod

    config = store.read_json(store.HOME / "config.json", {})

    if not args.kind and not args.any:
        active = config.get("profile", {}).get("kinds") or []
        print(f"Showing: {', '.join(active) if active else 'every kind'}")
        if active:
            print("  Matched on the title only, so a role that does not announce")
            print("  itself in its title is not counted.")
            held = _held_back()
            if held:
                print(f"  {held} listings held back from the deck, still in the ledger.")
        print(f"\n  Available: {', '.join(normalize.KINDS)}")
        print("  python monitor.py kinds internship program")
        print("  python monitor.py kinds --any                # turn the gate off")
        return 0

    kinds = profile_mod.set_kinds([] if args.any else args.kind)
    print(f"Showing: {', '.join(kinds) if kinds else 'every kind'}")
    print("  Run `python monitor.py app` to rebuild the deck.")
    return 0


def cmd_salary(args: argparse.Namespace) -> int:
    """Read a stated pay range out of a description, or estimate one.

    Extraction is exact when the posting publishes a range. Estimation is
    comparables-based and refuses below five matches, because an estimate from
    two postings looks identical to one from two hundred.
    """
    import salary as salary_mod

    if args.harvest:
        units = [ats + ':' + slug for ats, slug in sources.HARDWARE_BOARDS]
        added = salary_mod.harvest(units)
        total = len(salary_mod.load_corpus())
        print('Harvested ' + str(added) + ' new comparables; corpus now ' + str(total) + '.')
        return 0

    text = args.text or ''
    if args.file:
        text = Path(args.file).read_text(encoding='utf-8')
    if not text:
        print('Paste the description, then Ctrl-Z + Enter (Windows) or Ctrl-D:')
        text = sys.stdin.read()

    pay = salary_mod.extract(text)
    if pay:
        print('')
        print('  ' + pay.line())
        if pay.note:
            print('  ' + pay.note)
        print('')
        print('  found in: ...' + pay.context + '...')
        return 0

    print('')
    print('  This posting does not state a range.')
    guess = salary_mod.estimate(args.title or '', args.location or '', args.level)
    if guess:
        print('  ' + guess.line())
        print('  ' + guess.note)
    else:
        n = len(salary_mod.load_corpus())
        print('  No estimate: ' + str(n) + ' comparables, none close enough to this role.')
        print('  Widen the corpus with:  python monitor.py salary --harvest')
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
    pa = sub.add_parser("paste", help="merge exported JSONL")
    pa.add_argument("--file", help="read from a file instead of stdin")
    pr = sub.add_parser("profile", help="export, import or show your profile")
    pr.add_argument("action", nargs="?", default="show",
                    choices=["show", "export", "import"])
    pr.add_argument("path", nargs="?")
    pr.add_argument("--replace", action="store_true")

    sa = sub.add_parser("salary", help="read or estimate a pay range")
    sa.add_argument("--text"); sa.add_argument("--file")
    sa.add_argument("--title", default=""); sa.add_argument("--location", default="")
    sa.add_argument("--level", choices=["internship","new-grad","senior"])
    sa.add_argument("--harvest", action="store_true")

    lo = sub.add_parser("locations", help="show or switch the location preset")
    lo.add_argument("preset", nargs="?")

    tm = sub.add_parser("terms", help="show or set which terms the deck is hunting")
    tm.add_argument("term", nargs="*", help='e.g. "Summer 2027"')
    tm.add_argument("--unknown", choices=["keep", "exclude"],
                    help="what to do with listings that name no term at all")
    tm.add_argument("--any", action="store_true", help="hunt every term again")

    kd = sub.add_parser("kinds", help="show or set which kinds of listing the deck shows")
    kd.add_argument("kind", nargs="*", help="internship and/or program")
    kd.add_argument("--any", action="store_true", help="show every kind again")

    cl = sub.add_parser("check-links", help="test whether saved postings still resolve")
    cl.add_argument("--all", action="store_true", help="also check undecided listings")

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
        "paste": cmd_paste, "check-links": cmd_check_links,
        "profile": cmd_profile, "locations": cmd_locations,
        "terms": cmd_terms, "kinds": cmd_kinds,
        "salary": cmd_salary,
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
