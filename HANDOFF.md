# Handoff

Where the project is, how to run it, and why the non-obvious decisions were made
the way they were. Read `SPEC.md` for the full design; this is the working
document.

---

## What it is

A job hunter's tool that scrapes real listings, remembers them between runs, ranks
them by recency and fit, and serves them as a swipe deck. Built around one premise:
**recency is the most important trait**, because a posting that's four days old has
usually already been filled.

Three companion documents: `SPEC.md` (backend, 24 sections), `FRONTEND_SPEC.md`
(screens and interaction), `ART_SPEC.md` (sprites and palette).

---

## Running it

```bash
python monitor.py refresh          # fetch, reconcile, rebuild the feed  (~45s)
python monitor.py deck -n 20       # the deck, in the terminal
python monitor.py app              # rebuild the UI and open it
python monitor.py stats            # what's in the store

python monitor.py match <id>       # save        (8 chars of the id is enough)
python monitor.py pass <id>
python monitor.py applied <id>
python monitor.py undo <id>

python monitor.py profile          # show skills, locations, weights, exclusions
python monitor.py profile export   # -> data/profile.json, small and hand-editable
python monitor.py profile import f.json
python monitor.py locations        # list presets
python monitor.py locations international

python monitor.py terms                            # what cycle is the deck hunting
python monitor.py terms "Summer 2027"              # hunt one cycle
python monitor.py terms --unknown exclude          # and only listings that say so
python monitor.py terms --any                      # every cycle again

python monitor.py kinds                            # what kinds the deck shows
python monitor.py kinds internship program         # only these, matched on the title
python monitor.py kinds --any                      # every kind again

python monitor.py export           # full backup bundle (ledger + decisions + config)
python monitor.py import b.json    # merge (safe) · --replace to overwrite
python monitor.py paste            # merge exported JSONL from the UI, via stdin

python monitor.py check-links      # do saved postings still resolve?
python monitor.py publish          # redacted feed for a public host

python verify_slugs.py ashby:someslug=Company Name
python tools/dedupe_ledger.py --home data [--apply]
python salary.py --text "…job description…"
python salary.py --harvest
```

Every core module also runs standalone as its own test suite:

```
normalize.py 62/62 · store.py 17/17 · filter.py 23/23 · pipeline.py 13/13
rank.py 22/22 · feed.py 30/30 · sources.py 10/10          177 checks
```

---

## Architecture

```
monitor.py        CLI, the only entry point you need
  normalize.py    canonical URLs, identity keys, dates, locations, tags,
                  terms (the season a listing is for), kinds             (no deps)
  store.py        exclusive lock, atomic writes, ledger, decision journal
  filter.py       category labelling, level/location logic, exclusions
  pipeline.py     fetch → normalize → label → dedupe → reconcile → ghost
  rank.py         status ladder, deadline urgency, tiers, match score
  feed.py         feed assembly + whitelist-projection publishing
  sources.py      SimplifyJobs feeds + company ATS boards
  scraper.py      the original ATS scrapers, corrected
  profile.py      profile as a portable file
  backup.py       whole-store bundles
  linkcheck.py    do the apply URLs still resolve
  salary.py       read a stated pay range, or estimate from comparables
  verify_slugs.py probe a board and confirm it is the company you meant
```

`normalize` depends on nothing. Nothing below `store` knows about the UI.

---

## The rules that are easy to break by accident

Each of these exists because breaking it caused a specific, measured failure.

**Age never archives anything.** Applied to 4,171 real hardware postings, an
age-based TTL removed **85% of currently-open listings**, including live Fall
internships 50–70 days old. Only evidence archives: a closed marker, a passed
deadline, or two consecutive misses from a **healthy** source. TTL ranks; it does
not kill.

**Scrapers must not filter.** Ghosting compares *source presence* between runs. If
a scraper drops rows that stopped matching your keywords, editing one keyword makes
thirty live listings vanish and get archived as filled two runs later. Filtering
lives in `filter.py`, after the fetch, always.

**A source unit's outcome is not its error list.** `ResponseError` used to swallow
404, 429 and 5xx alike, so a rate-limited run returned an empty list *and* an empty
error list — indistinguishable from a clean run, and enough to mass-archive the
deck. `outcomes` distinguishes `ok` / `missing` / `failed`, and only `ok` units can
ghost anything.

**Unknown is never a hard drop.** Missing level or location earns a ranking penalty.
Only positive evidence of mismatch removes a card. Most titles carry no level token,
and curated lists routinely omit location — dropping those would delete the research
lane silently.

**The ledger stores facts only.** `status`, `tier`, `interest_pct`, `fit_pct` are
computed at feed-build time. That is what makes `feed.json` purely derived and
rebuildable after any crash: delete it and the next build reproduces it exactly.

**Decided cards are marked, not dropped.** Dropping them left undo with nothing to
restore, gave the matches list no card bodies, and reported saved listings as dead
after a partial refresh.

**A term is not a cycle, and neither is an age.** `terms` is the season a listing
is *for* ("Summer 2027"); the ledger's `cycle` is the Aug–Jul window we *observed*
it in. They are both correct and they answer different questions, and a Fall 2026
internship posted yesterday is maximally recent and completely useless. Recency
ranks within a cycle; it cannot substitute for one.

**The gates never filter the fetch.** `filter.label` reads a listing's terms and
records them, and that is all it does with them — unlike level and location, a
term never keeps a card out of the ledger. Two reasons. Ghosting compares source
presence between runs and needs the unfiltered set (the same reason scrapers must
not filter). And the target cycle changes every August, so a fetch-time term
filter would spend this August deleting listings on last August's setting. The
scrapers collect everything; `feed.build` decides what the deck draws from, on a
structure that is rebuilt from scratch every time. Turning a gate off brings the
cards straight back.

**Silence is not evidence of the wrong cycle.** Three listings in four name no
season, so `terms_unknown` defaults to `keep` and those cards stay in the deck.
`exclude` narrows it to listings that positively say so, and costs you the real
ones whose board left the season to the JD body. A listing offering *several*
terms qualifies if any one of them matches.

**The gates never touch your decisions.** Matches and Exflings are shown whatever
cycle or kind they are. Moving the target in August must not make a saved listing
vanish, which is the same reason decided cards are marked rather than dropped.

**A stated term older than the posting is stale metadata, not a job in the past.**
Boards copy a requisition forward and leave last year on it. A term already over
when the listing went up is rolled to the next occurrence, and a bare season with
no year ("Embedded Controls Intern (Spring)") is placed at the next one that had
not started yet. Rolling keys on the term's **end**, not its start, so a genuinely
late posting for a term already under way keeps the year it claims. Bare seasons
are read from the term field and the **title** only — inferring from a description
body put a Spring 2027 term on a listing titled "Software Engineer 1".

**Publishing is a whitelist projection.** Not a blacklist redaction. A blacklist
over key names happily ships `interest_pct` — which is decision-derived and shares
no name with anything in `decisions.jsonl` — along with your company watchlist and
your citizenship status.

---

## Sources

**SimplifyJobs** (`simplify:internships`, `simplify:newgrad`) — the best recency
source available. Real epoch `date_posted` on 100% of active rows, regenerated every
~30 minutes, and serves an ETag so most polls are a conditional request and nothing
else. ~5,100 active listings between the two feeds.

**Company ATS boards** — Greenhouse, Lever, Ashby, pinned per company in
`sources.HARDWARE_BOARDS`. Curated feeds are *partial*: SimplifyJobs carried 1 of
H3X's 6 open internships. Boards are the completeness layer.

Adding a company: verify first, then add one line.

```bash
python verify_slugs.py ashby:someslug=Their Real Name
```

Verification asserts on the returned **company name**, not on "200 with a non-empty
list" — `greenhouse:figure` returns a healthy board belonging to Figure *Lending*, a
fintech, while the humanoid-robot company is `figureai`. A wrong slug is a silent
empty result; a wrong *company* is worse.

Not yet built, in rough value order: Getro VC boards (Eclipse, Lux, DCVC — hardware-
native, and their `job.url` points at the underlying ATS so it doubles as slug
discovery), Workday (largest single platform by volume, needs the `http_post` that
already exists), Zintellect (the only reliable source of government robotics
research), NSF ETAP, HN "Who is Hiring".

---

## Data and privacy

```
data/
  config.json     search config + your profile
  ledger.json     every listing ever seen, with its observation history
  decisions.jsonl append-only swipe journal, compacted into decisions.json
  presence.json   what each source returned, unfiltered — drives ghosting
  runs.json       per-source run journal
  feed.json       the built deck (derived; safe to delete)
  profile.json    exported profile
  backups/        bundles from `monitor.py export`
```

**`data/` is gitignored wholesale**, not file by file. So is `proto/app.html`,
because it inlines the feed and the feed carries your verdicts. This repo publishes
to GitHub Pages; that combination is how an application history becomes public.

`monitor.py publish` writes only whitelisted card fields, orders the deck by
`posted_at` rather than by score, and reduces `sources` to an aggregate count.

---

## Values filters

Two mechanisms, deliberately separate, both in `data/config.json`:

**`excluded_companies`** — company level, with a reason on each entry. Weapons-only
makers and surveillance companies. Their boards are also dropped from the fetch plan,
since there's no point spending requests on listings that get discarded downstream.

**`avoid_weapons_roles`** — role level. At a diversified company, only the weapons
roles go: RTX's "Software Engineer 2 — Effectors" is excluded while RTX's other 28
roles stay.

The distinction matters because a term filter is **weakest exactly where a company
is most concentrated** — a pure-play maker's postings are the least likely to name
the program in the title.

Cost of the current settings: about 19% of what the scrapers find.

---

## Built vs not

**Working.** Refresh pipeline · identity and dedupe · ghost detection · ranking and
the deck · matches as conversation threads · Exflings · decisions with undo ·
export/import both directions · profile as a portable file · location presets
including international · link health · slug verification · salary extraction ·
values filters · backups · **term extraction, and the term and kind deck gates**.

**Term coverage, measured on 1,330 real ledger rows.** 277 carry Simplify's
explicit `Term:` field, 13 state it in the title, and 9 more are recovered by
rolling a stale term forward once the posting date is known. 7 bare seasons in
titles are placed by date. 1,024 state nothing at all — but that group is almost
entirely full-time and new-grad postings, which have no season by nature; among
the 336 internships, 290 state a term. Nothing is read out of a description body
except a full season-and-year pair, so no listing is mislabelled by prose about a
previous cohort.

**What the gates cost, on the same 1,330 rows.** `kinds internship program` plus
`terms "Summer 2027"` at the default `--unknown keep` gives a 53-card deck: 30
positively Summer 2027 (2 of them offering several terms), 23 naming no term.
Nothing with a stated wrong cycle survives. 897 listings are held out of the deck
and every one of them is still in the ledger.

**Designed, not built.** `SPEC.md` §23 first — `Company` and `Person` entities and
future-tense events (`scheduled_at`). §23.4's `cycle` is half done: the ledger
stamps the Aug–Jul window a listing was observed in, and `terms` now records the
cycle it is *for*, but nothing time-slices on either yet — the 100 Nos count, the
expiry curve, recurrence detection and the reapply badge all still need it. The
remaining three are nearly free now and painful migrations later. Then §24's backlog: seasonal recurrence
detection, the reapply badge, resume content hashing, the 24h interview debrief, the
Owes ledger.

**Not started.** Your Type (the Rocchio preference model), fit scoring from a skills
profile, the Ex Collection's real data, applications with a full interview funnel,
the follow-up drafting engine, 100 Nos scoring.

**Legacy, superseded but left in place.** `ui.py`, `webui.py`, `index.html`,
`autogen.py` are the original CLI and web UI. `monitor.py` replaces them. They still
run; nothing depends on them.

---

## Picking it back up

1. `python monitor.py refresh` — see what's new
2. `python monitor.py app` — swipe
3. When something changes in `normalize`, run `python tools/dedupe_ledger.py --home data`
   so entries written under the old identity rules get the benefit

The single highest-value thing left is **§23's four structural additions**. Every
item in the backlog is cheap once they exist and expensive as a bolt-on, and `cycle`
in particular cannot be retrofitted cleanly — next August the deck fills with dead
2026 rows and no count means anything.
