# 💘 Opportunity Monitor — Specification

> *"It's not you, it's the fact that this posting is 6 days old and already filled."*

**Status:** consolidated draft. Supersedes `BACKEND_SPEC.md` and `BACKEND_SPEC_ADDENDUM.md`.
Companion documents: `ART_SPEC.md` (visual), `SPRITE_PROMPT.md` (asset generation).

Every claim marked ✅ was verified by live probe or simulation during review. Every
rule marked 🔧 exists because a review found the earlier version broken.

---

## 0. The premise

A dating app for jobs — and the metaphor goes all the way into the data model, because
the dating words describe what's happening better than the job-board words do.

| Word | What it is | Why it's right |
|---|---|---|
| **The Deck** | ranked queue of undecided listings | one at a time, decide, gone |
| **Match** | `verdict: saved` | you liked it |
| **Applied** | `verdict: applied` | you actually sent it |
| **Ghosted** | listing vanished from its source | it stopped replying |
| **Exfling** | saved 5 days, never applied | *you* let it die |
| **Coffee Date** | manually added, real-world find | you met in person |
| **Your Type** | the trained preference model | it learns your type |
| **The Ex Collection** | your rejections, as trophies | 100 Nos is the scoreboard |

If a concept can't be named in this vocabulary, the concept is probably wrong.

---

## 1. Locked decisions

| # | Decision |
|---|---|
| 1 | **Python scrapes → `feed.json` → UI reads it.** No CORS limits, full source access. Same feed works locally and on GitHub Pages. |
| 2 | **Undated listings are hard-deprioritized** below every dated listing — except via §7.2's deadline promotion, the only path out of tier 3 — but still age via `first_seen`. |
| 3 | **`hardware` is a first-class category** — its own boards, mechatronics keyword set, slower clock. |
| 4 | **Decisions on disk**, and they train a local offline model. |
| 5 | 🔧 **Age never archives a listing.** The 5-day clock moves to *matches* (§6.5, Exflings). Evidence archives; age only ranks. |
| 6 | **Workday support approved** — relaxes "GET-only" to "read-only requests, no form submission." |
| 7 | **Resume variants are labels only.** No parsing, no inference about what caused an outcome. |
| 8 | **No Claude API.** Everything local. Fit scoring is lexicon-based. |

---

## 2. Architecture

```
monitor.py      CLI: refresh | deck | match | pass | applied | train | publish | stats
  ├─ config.py    preferences + categories (schema v3)
  ├─ sources/     scrapers; ScraperBase contract preserved
  ├─ normalize.py canonical URL, identity keys, date parsing, tag extraction
  ├─ filter.py    🔧 keyword/exclude matching — OUTSIDE the scrapers (§5.1)
  ├─ store.py     ledger + decisions + applications (lock-guarded)
  ├─ rank.py      freshness → status → tier → match %
  ├─ learn.py     Your Type (Rocchio centroid)
  └─ feed.py      writes feed.json + archive.json
webui.py        thin HTTP layer, localhost only
```

Dependency rule stays acyclic. `sources` and `config` know nothing about `store`/`rank`/`feed`.

**🔧 `ScraperBase` gains `http_post`.** The three highest-value sources — Getro,
Zintellect, Workday — are POST-only, and Workday alone was **1,458 of sampled active
listings, the single largest platform** ✅. The existing error taxonomy transfers unchanged.

---

## 3. Data model

### 3.1 `Opportunity`

```python
@dataclass(slots=True)
class Opportunity:
    # identity (§3.2)
    id: str; url: str; canonical_url: str; url_key: str; content_key: str
    aliases: list[str]

    # the card
    title: str; company: str; location: str; remote: bool | None
    description: str                             # 2 KB truncation — what ships in the feed
    has_full_text: bool                          # 🔧 full text lives in descriptions/{id}.txt.gz
    tags: list[str]
    portrait_index: int                          # ART_SPEC §4.6

    # provenance
    sources: list[str]                           # 🔧 plural — same job, two ATSes
    categories: list[str]                        # 🔧 plural — see §3.4
    primary_category: str
    origin: str                                  # "scraped" | "manual"

    # time
    posted_at: str | None                        # ISO-8601 UTC, parsed
    date_source: str                             # "source" | "first_seen" | "unknown"
    date_precision: str                          # "day" | "second"
    first_seen: str; last_seen: str
    deadline: str | None; close_date: str | None

    # computed
    age_days: float                              # 🔧 clamped >= 0
    days_left: float | None
    status: str                                  # §6.2 ladder
    tier: int
    interest_pct: int                            # 0..100, clamped
    fit_pct: int                                 # 0..100
    fit_reasons: dict
    score_parts: dict[str, float]

    # competition (§4.4)
    applicants: int | None; applicants_source: str | None

    # human layer (§10) — manual entries and referrals
    referral: dict | None
    warmth: str | None                           # referred | contact | tip
    found_at: str | None
    notes: list[dict]                            # append-only [{at, text}] — §10.4
```

🔧 **Computed fields are not ledger fields.** `status`, `tier`, `interest_pct`, `fit_pct`,
`fit_reasons`, and `score_parts` are produced at feed-build time. §3.3's invariant
("`feed.json` is purely derived") requires that the ledger store **facts only**.

🔧 **`description_full` is not a field.** Full text is written to
`descriptions/{id}.txt.gz` at scrape time and **retained** only for cards with
`verdict ∈ {saved, applied}` or a ledger age under 14 days; the rest are swept each
refresh. Storing 5 KB of text on 20k ledger entries would make the store ~100 MB — read
whole, mutated, and `os.replace`d under an exclusive lock on every refresh.

### 3.2 🔧 Two-key identity

URL canonicalization alone **cannot** merge the same job across two ATSes. Proof: Shield
AI is live on **both** Lever (432 jobs) and Ashby (433 jobs) with different hosts and
opaque UUIDs ✅. Config both slugs and you get ~432 duplicate cards and a split swipe history.

```
url_key     = sha256(canonical_url)[:16]
content_key = sha256(norm(company) | norm(title) | norm(location))[:16]
              norm() lowercases, strips punctuation, drops year/season tokens
              and trailing req codes — real titles include
              "Aerostructures Design Engineer II (R4953)"
```

Merge on **either** key matching. Store both plus `aliases[]`, so a later merge
**unions** the swipe history rather than splitting it. Title churn on curated lists
(a maintainer editing "Summer 2026 SWE Intern" → "SWE Intern - Summer 2026") would
otherwise mint a fake-new listing *and* a fake ghost.

Canonicalization drops `utm_*`, `gh_src`, `lever-origin`, `ref`, `source`, `src`, `trk`,
`mc_cid`, `mc_eid`, `fbclid`, `gclid`; **keeps** Ashby `jid`, Workday `jobId`, Greenhouse `gh_jid`.

Accepted loss: two genuinely different roles with identical title, company, and office
collide. Noted, not solved.

### 3.3 🔧 The ledger is the card store, not a sidecar

A metadata-only ledger makes `refresh --category X` impossible — `feed.json` spans all
categories, `id` is irreversible, and you can't even reconstruct the link. So the ledger
holds **complete card bodies**, and:

> **Invariant: `feed.json` is purely derived and rebuildable from `ledger` + `decisions`
> at any time.** This makes every crash self-healing.

```json
ledger[id] = {
  "opportunity": { ...full Opportunity... },
  "first_seen": "...", "last_seen": "...", "last_checked_at": "...",
  "seen_count": 12, "shown_count": 3,
  "miss_streak": 0,                    // 🔧 not a bare ghosted_at — see §5.3
  "ghosted_at": null, "rebound_count": 0, "last_rebound_at": null,
  "backfilled": false,
  "still_live": true, "still_live_checked_at": "..."
}
```

### 3.4 🔧 Categories are plural

`build_scraper` returns `GitHubListScraper` for programs, leadership, ambassador **and
the default case** — so identical rows arrive under three categories every run. "First
writer wins" made `primary_category` depend on **JSON key iteration order**, which then
picked the TTL (90 vs 60 days) and half-life. For jobs/hardware collisions — "Embedded
Software Engineer Intern" matches both — that's a **2.1× TTL swing and a 2× half-life swing** decided by nothing.

```
categories     = sorted(all categories whose filters matched)
half_life      = max(half_life_days[c] for c in categories)   # never kill early
ttl_days       = max(ttl_days[c] for c in categories)
primary        = first c in config.category_precedence (an explicit ordered list,
                 not dict order) matching the TITLE; else precedence over description
```

Dedupe merging must be **commutative** — the result cannot depend on which was seen first.

Also 🔧 `build_scraper`'s `case _` must **raise**, not silently return `GitHubListScraper`.
Today an unknown category returns plausible non-empty results from the wrong source with
`companies` silently ignored — which is exactly how the new `hardware` category would
have shipped broken.

### 3.5 Files (`~/.job_monitor/`)

| File | Purpose |
|---|---|
| `config.json` | preferences + categories (§8) |
| `ledger.json` | the card store (§3.3) |
| `decisions.jsonl` | 🔧 append-only journal, compacted under lock (§5.5) |
| `applications.json` | 🔒 the most sensitive file in the project |
| `feed.json` / `archive.json` | 🔧 split — see §16 |
| `model.joblib`, `model_meta.json`, `suggestions.json` | Your Type |

All writes atomic (`*.tmp` + `os.replace`). 🔧 `config.py` writes non-atomically in **two** places — `:189` (`_ensure_config_file`,
the first-run seed) and `:247` (`save_config`). Both must become `*.tmp` + `os.replace`;
a crash mid-write loses every category.

---

## 4. Sources

### 4.1 🔧 Greenhouse must read `first_published`, not `updated_at`

The single highest-impact bug found. `updated_at` is a **last-modified** field that
Greenhouse bulk-bumps board-wide ✅:

| Board | Jobs | "Fresh" by `updated_at` | Actually fresh |
|---|---|---|---|
| stripe | 574 | **574** | 47 |
| databricks | 810 | **810** | 29 |

Max drift measured: **1,246 days**. `first_published` is on the same endpoint and was
**100% populated across 5,000+ jobs on all 17 boards tested** ✅. Without this fix the
entire recency model is noise.

### 4.2 Date quality per source ✅

| Source | Field | Semantics | Populated |
|---|---|---|---|
| Greenhouse | `first_published` | true first publish | 100% |
| Lever | `createdAt` (ms) | posting creation | 100% |
| Ashby | `publishedAt` | true publish | 100% |
| SmartRecruiters | `releasedDate` | publish date | 100% |
| SimplifyJobs | `date_posted` (epoch) | true posting | 100% |
| Getro | `created_at` (unix) | posting creation | 100% |
| Workday | `postedOn` | *"Posted 29 Days Ago"* — relative | parse to date |
| GitHubListScraper | — | **none** | **0%** |
| ReuScraper | — | **none** | **0%** |

🔧 **Four of six categories are 100% undated**, not "some." The tier-3 rule isn't a minor
deprioritization — it structurally pins most of `programs`/`research`/`leadership`/
`ambassador` below everything else. §7.1 must handle this, not hand-wave it.

### 4.3 Source priority — highest yield first

(Sequencing authority is §21; this is yield ranking.)

| # | Source | Why |
|---|---|---|
| 1 | **SimplifyJobs `listings.json`** (both repos) | Best recency source in the app. 1,921 active internships (387 ≤5d) + 3,133 new-grad (440 ≤5d, **793 Hardware**) ✅. Regenerates every ~30 min; serves an **ETag → real 304**, so most polls cost nothing; gzip 10.8 MB → 1.5 MB. 203 active Massachusetts rows, 49 Hardware. |
| 2 | **Getro VC boards** (Eclipse 348, Lux 103, DCVC 514) | Hardware-native funds. Newest-first, real timestamps. `job.url` points at the underlying ATS — **doubles as an auto-discovery crawler for new company slugs**. POST + `Accept: application/json` (406 without). |
| 3 | **Greenhouse/Lever/Ashby** + verified hardware slugs | §4.1 fix plus §4.5 slugs. |
| 4 | **NSF ETAP + Zintellect** | ETAP replaces the NSF REU search (now behind an AWS WAF challenge, unscrapable ✅). Zintellect (1,113 records, POST) is the **only** source reliably surfacing government robotics/mechatronics — AFRL, ARL, ERDC, and the real DOE SULI/CCI applications. |
| 5 | **HN "Who is Hiring"** via Algolia | Two keyless GETs, every comment timestamped to the second, reaches early-stage robotics startups no curated list has. 31/243 top-level posts matched hardware keywords. |
| — | `zapplyjobs/New-Grad-Hardware-Engineering-Jobs-2027` | 461 pure EE/embedded/robotics rows, freshest found. ⚠️ `GitHubListScraper` takes the **first** markdown link per row, which in these tables is the *company* URL, not the apply link. |

### 4.4 Competition signals — honest scope

**No public ATS exposes applicant counts.** Full field sets of Greenhouse, Lever, Ashby,
and SmartRecruiters were enumerated ✅ — it isn't there, and it isn't tenant-configurable.
LinkedIn shows it but bot-blocks and prohibits it in ToS: out of scope, not building it.

Free proxies: `req_bulk` (same-company same-title clustering — Anduril has 2,242 open reqs,
Bosch 4,784, so this fires constantly), `rebound`, `board_velocity`, `time_on_board`.

🔧 `req_bulk` multiplies **`ttl_days`** (up to 2×), and contributes **nothing** to
`interest_pct`. Scoring it as interest would rank the least-selective bulk postings highest.

`applicants` stays on the model as a permanently-`None` socket.

### 4.5 🔧 Slug verification is mandatory

Of 10 spec'd hardware slugs, **5 were wrong** ✅:

| Spec'd | Reality |
|---|---|
| `anduril` | ✗ → **`andurilindustries`** (Greenhouse, **2,242 jobs**) |
| `carbon3d` | ✗ → **`carbon`** |
| `bostondynamics`, `irobot` | Workday |
| `rivian` | iCIMS |
| `markforged` | 2 non-engineering postings — drop |
| `zoox`, `formlabs`, `shieldai`, `skydio` | ✓ |

**A silent wrong company is worse than a silent 404:** `greenhouse:figure` returns a
healthy board for **Figure Lending, a fintech**. Figure the humanoid-robot company is
`figureai`.

> **Rule:** `monitor.py verify-slugs` asserts on `company_name` (Greenhouse) or the
> returned URL host/path (Lever/Ashby), never merely on "200 with a non-empty list."
> The confirmed name is stored in config so drift is detectable.

Verified additions — *Greenhouse:* `andurilindustries`, `figureai`, `apptronik`, `astranis`,
`agilityrobotics`, `ursamajor`, `nuro`, `waymo`, `relativity`, `pathrobotics`, `wing`,
`diligentrobotics`, `carbonrobotics`, `carbon`, `formlabs`, `locusrobotics`, `spacex`,
`neuralink`, `vardaspace`, `tenstorrent`. *Ashby:* `saronic`, `skydio`, `serverobotics`,
`physicalintelligence`, `1x`, `Etched`, `cerebras`, `base-power`, `windborne-systems`,
`reviserobotics`, `odin-dynamics`, `astro-mechanica`. *Lever:* `shieldai`, `zoox`,
`hermeus`, `velo3d`, `dexterity`, `veo`, `brightmachines`, `ambirobotics`, `field-ai`,
`lumotive`, `kepler`. *SmartRecruiters:* `WesternDigital`, `BoschGroup`, LLNL.

### 4.6 🔧 Per-source quirks that break the current code

- **SmartRecruiters returns HTTP 200 + `totalFound: 0`** for an unknown company ✅ — a
  typo'd slug looks like a healthy empty board. Must be an explicit `missing` outcome.
  Also: `limit` is hard-capped at **100** regardless of request (Bosch = 48 sequential
  pages), and the postings payload carries **no description**.
- **Ashby/Lever expose `descriptionPlain` and remote flags** — currently unused, and
  §15 TF-IDF trains on title alone without them.
- **Greenhouse `application_deadline` is null on 100% of jobs across 17 boards** ✅.
  Read opportunistically; don't build the deadline model on it.
- **Himalayas 403s on urllib's default UA**; Getro 406s without `Accept: application/json`.

### 4.7 🔧 Rate limiting

`grep -E "sleep|throttle|backoff|429|Retry"` over `scraper.py` returns **nothing** ✅ — no
delay, no retry, no 429 handling. Limits aren't currently binding (25 concurrent
Greenhouse requests → all 200 in 1.1s), but `CompanyJobsScraper` tries **all three ATSes
per company** = 3N sequential GETs. At 50 companies that's 150 requests and a **38-minute
worst case**.

> Pin each company to its known ATS in config (`{"slug": "...", "ats": "greenhouse"}`) —
> cuts requests 3× *and* eliminates the wrong-company hazard. Add `ThreadPoolExecutor(8)`,
> a per-host token bucket, `Retry-After` handling, and an 8s timeout. Use `ETag` /
> `If-Modified-Since` above ~50 companies.

---

## 5. The refresh pipeline

```
1. load config
2. build the fetch plan: the SET of source units across all enabled categories,
   deduplicated — 🔧 one unit is fetched ONCE per refresh no matter how many categories
   route to it (today GitHubListScraper's three repos are fetched 4×). Fetch UNFILTERED.
3. normalize: keys, dates, tags, company, location
4. LABEL each item with every category whose filters match; record its url_key in that
   unit's presence set regardless of match (§5.1). 🔧 Labelling, not dropping — dropping
   per-category before dedupe destroys the cross-category union §3.4 depends on.
5. dedupe by url_key OR content_key; UNION sources[] + categories[]
5b. drop items whose merged categories[] is empty; count them for the run report
6. reconcile with ledger (§5.2)
7. ghost check (§5.3) — only for source units that reported ok
8. compute fit, status, tier, scores
9. MARK decided items (🔧 never drop — §5.4)
10. write ledger, then feed + archive (derived, so order is recoverable)
11. run report: N new, N carried, N ghosted, N archived, N decided
```

### 5.1 🔧 Filter AFTER fetching — the blocker that would have eaten your deck

`_CompanyBoardScraper.fetch` applies `_matches()` **inside** the scraper. So ghosting —
"present last run, absent now" — fires on anything that stops matching your filters:

- **Edit a keyword** → 30 listings vanish → 2 runs later they're archived as filled. Re-add
  the keyword and they return flagged as **rebound**, taking a churn penalty for a listing
  that never moved. **You get punished twice for editing your own search.**
- **Add an `exclude_keyword`** → same, since exclusions are hard drops.
- **Disable a category** → same.

Fixes, all required:
1. Scrapers return **everything the board has**. `filter.py` applies keywords afterward.
   Ghosting compares **source presence**, never filtered presence.
   🔧 Presence is a flat `url_key` list per source unit in `presence.json` — **never**
   ledger entries. A filtered-out card contributes one 16-char key and nothing else;
   only cards passing the filter get a ledger entry with a body. At ~20k ids/run
   (Anduril 2,242 + Bosch 4,784 + SimplifyJobs 5,054 + Workday 1,458 + Getro 965 + ~45
   slugs) that is a few hundred KB, not a few hundred MB.
   ```json
   presence[source_unit] = {"run_count": 41, "last_run_at": "...", "last_outcome": "ok",
                            "ids": ["<url_key>", ...], "prev_ids_n": 2231,
                            "filter_fingerprint": "sha256:..."}
   ```
2. Ghost at **source-unit granularity** (`greenhouse:anduril`), never per category.
3. **`filter_fingerprint`** is computed per category as
   `sha256(sorted(keywords)+sorted(excludes)+sorted(companies)+enabled)`, then 🔧 **rolled
   up per source unit** — a unit's fingerprint is the hash of the fingerprints of every
   enabled category routing to it. `github:LuisaE/opportunities` serves programs,
   leadership, *and* ambassador; gating on one category's fingerprint leaves the shared
   case undefined, which is the mass-archive failure this section exists to prevent. If a
   **unit's** rolled-up fingerprint changed, that unit is **baseline-only**: update
   presence, skip its ghost check, log why. Categories never gate ghosting directly.

4. 🔧 **Delete `_UNFILTERED_ROW_CAP`** (`scraper.py:53`, early `return` at `:816`) — do not
   raise it. Today it only fires when keywords are empty; under unfiltered fetching it
   fires **every run**, and it returns from inside the *repo* loop, so repos 2 and 3 of
   `DEFAULT_PROGRAM_REPOS` are never read. A truncated read looks exactly like a real
   board shrink. Any memory cap must be per-repo, must never abort the repo loop, and must
   set `outcomes[unit] = "truncated"`, which the ghost check treats as `failed`.

### 5.2 Reconciliation

New id → `first_seen = now`. Known id → `last_seen = now`, `seen_count += 1`, **original
`first_seen` preserved**. Was ghosted → un-ghost, `rebound_count += 1`. Gained a real
`posted_at` → upgrade `date_source` and clear `backfilled`.

**🔧 Cold start:** entries created while a category's ledger was empty get `backfilled: true`
and enter tier 3. Otherwise a curated-list program open since 2019 looks 0 days old.

### 5.3 🔧 Ghosting — and why the guard didn't work

Ghosting is the best free "it got filled" signal in the system. But the original guard
("only ghost when the scrape fully succeeded") was **unimplementable**, because
`scraper.py:520` does this:

```python
except ResponseError:
    continue        # ← 404, 429, 500, 502, 503 — all silent, none recorded
```

A **429/5xx-degraded** run returns an empty list **and an empty error list** — note
`NetworkError` at `:523` *is* recorded, so timeouts are visible; only non-2xx HTTP
statuses are silent — which is indistinguishable from a clean run. The guard reads `errors`, sees none, and **mass-archives
your entire deck**.

Required:
- Distinguish **404/410** (legitimate "not on this ATS", silent skip) from every other
  non-2xx (record in a per-source `outcomes: {unit: "ok"|"missing"|"failed"}`).
- The ghost check consumes `outcomes`, never `errors`.
- **Never ghost a source that returned zero rows** when it previously returned many —
  treat a >80% single-run drop as a failed scrape, not mass closure.
- Ledger tracks `miss_streak: int`, not a bare `ghosted_at` — a single timestamp cannot
  distinguish "two consecutive misses" from two misses six runs apart. Ghost at
  `miss_streak >= 2`; reset to 0 on any presence.
- Rebound penalty **decays**: `0.15 * rebound_count * exp(-days_since / 14)`.

### 5.4 🔧 Mark, don't drop

Dropping decided ids before writing broke four things at once: `still_live` had no input
(and the snapshot had no `url`), matches got falsely ghosted, **undo was a dead button**
(the card no longer existed in the file the UI reads), and partial refresh reported your
whole saved list as dead.

🔧 The partition must have a home for **every** card, including passed ones — otherwise
undo works for saves and breaks for passes (~90% of decisions), and §14's Ex Collection
has no cards to render, only a scalar count.

```
deck          = undecided ∧ status ∉ {expired, ghosted} ∧ origin != "manual", ranked
coffee_lane   = undecided ∧ origin == "manual"                          §10.2
matches       = verdict ∈ {saved, applied} ∧ not exfling
exflings      = verdict == saved ∧ no applied ∧ save_age > exfling_days
                ∧ origin != "manual"                                    §6.5
ex_collection = applications with a No-counting terminal outcome        §14
archive       = (status ∈ {expired, ghosted} ∧ undecided) ∪ (verdict == passed)
```

Undo = append an undo record (§17); the card re-enters whichever set its status implies,
with **no refresh required**.

🔧 **`still_live` is three-valued and per-card**, derived from this run's `outcomes` at
**source-unit** granularity (§5.3), never per category:

```
origin == "manual"                          → null   (N/A — never set; §10.1)
any source[] reported ok, card present      → true,   checked_at = now
all source[] reported ok, card absent       → false,  checked_at = now
no source[] reported ok this run            → UNCHANGED, checked_at unchanged
```

The UI renders `null` as "—" and a `still_live_checked_at` older than 7 days as *"not
checked since {date}"* — **never as dead**. The previous rule's else-branch marked coffee
dates dead forever and made every partial refresh report the other categories' matches as
dead, which is the bug this section exists to fix.

### 5.5 🔧 Concurrency

`webui.py` uses `ThreadingHTTPServer`. Read-modify-write JSON + `os.replace` makes the
*swap* atomic but not the *update* — and on **Windows, `os.replace` over a path with an
open read handle raises a sharing violation**, which is a real crash on the target platform.

- One exclusive lock (`msvcrt.locking`) around every store read-modify-write. Refresh holds
  it for the whole pipeline and returns **409** if already held.
- `decisions.jsonl` is **append-only** (`O_APPEND`), compacted under lock. Concurrent swipes
  then cannot lose each other; last-by-`decided_at` wins.

---

## 6. Freshness — and where the 5-day clock actually lives

### 6.1 🔧 Age does not archive. Evidence archives.

Applying the original spec's own filters to **4,171 real hardware postings from 16 boards** ✅:

```
after keywords + excludes + level filter :  13   ← every relevant listing that exists
DECK at <=1d :  0      DECK at <=5d :  0      DECK at <=14d :  3
```

It would have archived **85% of currently-open, applicable postings** as "presumed filled" —
including live Fall 2026 firmware and PCB internships at 50–71 days old. The 1–3 day
turnaround is real folklore *about senior SWE roles at hot startups*; internships are
seasonal and stay open for months. Median age of that hardware corpus: **63 days**.

> A listing is archived only on **evidence of death**: an explicit closed marker, a passed
> deadline, or ghosting. TTL is *absence of evidence of life* — it ranks, it doesn't kill.

(Context correction: that 13-listing figure came from 16 *company boards*. With
SimplifyJobs and Getro in the mix there are hundreds of fresh listings daily — the corpus
was starved, not the market.)

### 6.2 🔧 The status ladder — ordered, exhaustive, first-match

The original ladder left gaps where **no status matched at all** — 1 day wide for jobs,
**67 days for programs**, 97 for research — and its conditions overlapped (at `ttl_days=3`
a listing could be `hot` and `cooling` simultaneously). Evaluated top-down:

🔧 **Two axes, not one.** `cooling` is a *deadline* fact; `hot`/`fresh` are *recency*
facts. Collapsing them into one enum meant a listing posted 2 hours ago with a deadline in
48 hours became `cooling` and therefore **not `hot`** — silently dropping out of
`stats.hot` and the "9 roles posted in the last 24h" line.

```
status  (recency axis, first-match, exhaustive)
  expired  if closed-marker or deadline passed
  ghosted  if miss_streak >= 2
  hot      if date_source == "source" and age_days < 1
  fresh    if date_source == "source" and age_days <= half_life
  warm     if date_source == "source" and age_days <  effective_ttl
  stale    if date_source == "source" and age_days >= effective_ttl
  undated  otherwise

urgency (deadline axis, independent; 0 when no deadline)
  urgency = clamp(1 - days_left / urgency_window, 0, 1)      # §7.2
  "cooling" is a UI BADGE for urgency > 0 — never a status
```

🔧 **TTL never archives.** `age_days >= effective_ttl` sets `status = "stale"` and sorts
the card to the bottom of tier 2; it stays in the deck. (`>=`, not `>`, so a card doesn't
linger a full extra day at the boundary.) Archiving requires **evidence**: `expired`
(closed marker or passed deadline) or `ghosted`.

`expiry_reason` precedence: `closed-marker > deadline-passed > ghosted`. **There is no
`ttl` expiry reason.** `deadline < first_seen` archives immediately as `deadline-passed`.

### 6.3 🔧 `"closed"` is a substring, and hardware jargon trips it

`_CLOSED_MARKERS` contains the bare string `"closed"`, matched with `in`. So:

> **"Closed-loop control systems engineer"** → archived on sight as expired.

The one category we're adding is the one whose vocabulary breaks the expiry detector. Also
caught: "closed-form solution", "closed-cell foam", "closed beta".

Required: word-boundary regex with a hyphen lookahead — `\bclosed\b(?!-)` — and the marker
must appear within N characters of application wording (`application`, `apply`, `posting`,
`role`, `position`). Restrict `~~` strikethrough to when it covers the row's **title/link**,
not any substring.

### 6.4 🔧 Continuous presence beats a TTL guess

A listing still on Greenhouse on day 30, scraped and confirmed 30 times, must not sit in
the archive labeled "presumed filled." If `seen_count >= expected_runs * 0.8`:

🔧 The log-with-cap formula was decorative: solving `effective_ttl <= d` gives a first
crossing at exactly `d = 3*ttl`, which is also where the cap binds — so it always
evaluated to "stale at 3× TTL." Stated directly instead:

```
The ledger root stores a run journal:
    runs[source_unit] = {"count": 41, "first_run_at": "...", "last_run_at": "..."}

expected_runs   = runs[unit].count  -  runs[unit].count at the entry's first_seen
continuous_days = (now - first_seen) since the last miss_streak reset
presence_ratio  = seen_count / max(1, expected_runs)

if presence_ratio >= 0.8:  status = "stale" once continuous_days >= 3 * ttl_days
else:                      effective_ttl = ttl_days
Stale sits at the bottom of tier 2, in the deck. Never archived.
```

🔧 **`ttl_days` is computed once, in this order, and is immutable thereafter** — four
sections write it and the composition was undefined:

```
1. base = max(config.ttl_days[c] for c in categories)            §3.4
          or max(ttl_undated_days[c]) when date_source != "source"
2. if deadline: base = (deadline - effective_posted_at).days     §7.2 — OVERRIDES 1
3. base *= req_bulk_multiplier (1.0..2.0)                        §4.4 — skipped if 2 fired
4. ttl_days = base
5. effective_ttl derives from ttl_days; ONLY §6.4 and the stale boundary read
   effective_ttl. Everything else reads ttl_days.
```

Prune TTL-archived entries after `2 * ttl_days` regardless of `last_seen`, or the archive
grows monotonically forever.

### 6.5 💔 Exflings — where the 5-day clock went

The 5-day rule was never wrong; it was pointed at the wrong object. It applies to **you**,
not to the listing.

```
A match with no `applied` verdict after 5 days becomes an EXFLING.
It leaves the match list, enters the Exfling graveyard, and can be
reactivated at any time with one tap.
```

Discovery is unharmed, urgency is preserved, and the pressure lands where it belongs —
on the saved pile you're sitting on. Config: `profile.exfling_days` (default 5).

🔧 **`origin == "manual"` is exempt from the Exfling clock.** A saved coffee date is
governed by §10.2's 30-day nudge instead — an automated process demoting a real-world
connection is exactly what §10.1 says never happens.

§20.2 later retunes this from your own callback data.

### 6.6 Clocks

| Category | Half-life | TTL (ranking only) | TTL undated |
|---|---|---|---|
| `jobs` | 2.0 d | 21 d | 14 d |
| `hardware` | 4.0 d | 45 d | 21 d |
| `programs` | 21 d | deadline, else 90 d | 90 d |
| `research` | 21 d | deadline, else 120 d | 120 d |
| `leadership` / `ambassador` | 14 d | deadline, else 60 d | 60 d |

🔧 `ttl_undated_days` is an explicit field, not a `min()` cap — the original "cap at 14 days"
rule computed `min(5,14)` and `min(14,14)` and was **dead text for both categories it named**.

🔧 **Refresh cadence is part of the contract.** Daily minimum for `jobs`. An empty deck must
read the ledger's `last_refresh_at` and say *"last refresh was N days ago"* rather than
"no jobs found."

### 6.7 🔧 Time handling

`age_days = max(0.0, ...)` — a board in UTC+13 otherwise produces a negative age and a
**105% match**. `interest_pct = clamp(round(100*score), 0, 100)`, asserted.
`profile.timezone` (IANA) governs every day-boundary rule; a deadline of "today" evaluated
in UTC archives a Boston listing **five hours before it closes**. Date-only values parse to
**local noon**, and `date_precision` records what we actually know.

---

## 7. Ranking

### 7.1 Tiers — disjoint by construction

🔧 Assignment is **first-match, in this order** — the previous table left `expired`,
`ghosted`, and undated-`stale` in no tier at all, and put `cooling` in tier 2 when §7.2
promotes every cooling card to tier 1:

```
tier 4          status ∈ {expired, ghosted}              → archived, not in deck
☕ coffee lane   origin == "manual" ∧ undecided            → §10.2 (display cap 5)
tier 1          status ∈ {hot, fresh}  ∨  urgency > 0     → §7.2 deadline promotion
tier 2          date_source == "source"                   → warm + stale + any dated
                                                            card not promoted
tier 3          everything else                           → catch-all, cannot miss
```

Tier 3 is a catch-all by construction, so no status can fall through — which was the
failure mode of the previous table for the *common* case (§4.2: four of six categories
are 100% undated).

### 7.2 🔧 Deadline urgency — the only rule that makes a listing *more* interesting over time

With recency as the only time term, a program closing **in 3 days** (age 200d) scored
`exp(-200/21) ≈ 0` and ranked **760× below** one closing in 80 days. Deadline-driven
categories were unusable.

```
if deadline:  ttl_days   = (deadline - effective_posted_at) / 1 day   # stated explicitly
              urgency    = clamp(1 - days_left / urgency_window, 0, 1)  # window 21d
              time_score = max(recency, urgency)
else:         time_score = recency
```

Any listing with a deadline inside `urgency_window` is **promoted to tier 1 regardless of
`date_source`** — the escape hatch from tier 3.

### 7.3 Score

```
recency = exp(-age_days / half_life)      # 0 for ALL undated listings, uniformly
match   = keyword/preference overlap      # title hits weigh more
type    = within-deck percentile rank of Your Type's score (§15.4)
signals = rebound / location / level adjustments

interest_pct = clamp(round(100 * Σ w_i * s_i), 0, 100)
```

🔧 **Undated recency is 0 for everyone**, not just backfilled entries. Otherwise two
identical curated rows differ by the entire recency term based on *when you installed the app*.

🔧 **Tier-3 ordering must be explicit**, since recency is constant there:
`ORDER BY deadline ASC NULLS LAST, match DESC, type DESC, first_seen DESC`.

🔧 **One weight formula, one gate** (the original had two contradictory ones):

```
gate  = 1 if Your Type is active (§15.3) else 0
ramp  = clamp(0.5 + (n_pos - 10) / 30, 0.5, 1.0)   # 0.5 at §15.3's gate, 1.0 at n_pos=25
w_type_effective = configured_w_type * ramp * gate
withheld mass redistributes PROPORTIONALLY across the user's other non-zero weights
  — never into w_recency specifically. Setting recency=0 must stay 0.
weights normalized once at config load; all-zero weights rejected, and any config whose
weights OTHER THAN `type` sum to zero is rejected — `type` is gated and cannot be the
sole ranking signal.
```

Defaults: `recency .30, match .40, type .20, signals .10`. Match dominates because when the
relevant corpus is small, precision matters more than freshness.

### 7.4 🔧 Hard filters need three-valued logic

"Level mismatch ⇒ dropped" has no rule for **unknown**, and most titles carry no level
token. Treating unknown as mismatch drops most of the corpus; treating it as match makes
the filter useless.

> Unknown is **never** a hard drop — it's a `signals` penalty (0.5×). Hard drops require
> **positive evidence of mismatch** (title explicitly says "Senior"; location explicitly
> elsewhere with `remote: False`). Hard-dropped listings are still recorded in the run's
> presence set before dropping (§5.1).

### 7.5 🔧 Deck composition — 7 / 2 / 1

The in-deck filter bubble is weak (recency dominance is itself an anti-bubble mechanism),
but **exposure** is the real censor: a 40-card deck against a 137-card pool means 71% is
never shown, and a card below rank 40 every time **expires unseen** and can never become a
training example.

```
7  exploit    top of the ranked queue
2  boundary   Your Type ACTIVE:   the two cards whose cosine-to-centroid is nearest
                                  the median cosine of the FULL non-archived pool
              Your Type INACTIVE: two uniform draws from pool ranks
                                  [deck_size, 3*deck_size) — the just-below-the-fold band
1  blind date uniform random from the whole non-archived pool, tier 3 included,
              ignoring score entirely
```

Both are **labeled in the UI** and tagged `exploration: true`, with `sample_weight ×1.5` —
they're the only near-unbiased counterfactuals the dataset will ever contain.

🔧 The lane was originally specified as "uncertainty sampling on `|type_pct - 0.5|`",
which doesn't work: `type_pct` is a *percentile*, so its median is "the middle of the
deck", not uncertainty; it's computed **within the deck** you're trying to select
(circular); and §15.8 forbids the calibrated probability real uncertainty sampling needs.

🔧 **Last call.** Cards are aged by `refreshes_since_first_seen - shown_count`; the
blind-date lane draws from the **highest-aged decile first**, uniformly within it, before
falling back to uniform-over-pool. This bounds the worst-case wait at
`ceil(pool / blind_slots)` refreshes and **degrades gracefully**. A per-card guarantee
does not: at a 137-card pool and a 40-card deck, ~97 cards would qualify for a guaranteed
slot by refresh 4 — unsatisfiable in week two.

The 7/2/1 ratio applies **per deck page**; page 2 continues the same ratio against the
remaining pool, and quotas do not reset per session.

---

## 8. Config schema v3

```json
{
  "version": 3,
  "profile": {
    "levels": ["internship", "new-grad"],
    "grad_date": "2027-05",
    "timezone": "America/New_York",
    "locations": ["United States"],
    "remote_ok": true,
    "work_auth": "us-citizen", "clearance": "eligible", "sponsorship_needed": false,
    "weights": {"recency": 0.30, "match": 0.40, "type": 0.20, "signals": 0.10},
    "deck_page_size": 40,
    "exfling_days": 5,
    "rejection_goal": {"tiers": [100, 250, 500, 1000]},
    "skills": [{"name": "Python", "strength": "strong", "years": 4}],
    "coursework": [], "projects": [], "experience": []
  },
  "category_precedence": ["hardware", "jobs", "research", "programs", "leadership", "ambassador"],
  "categories": {
    "hardware": {
      "enabled": true,
      "companies": [{"slug": "andurilindustries", "ats": "greenhouse", "confirmed_name": "Anduril Industries"}],
      "keywords": ["mechatronics", "robotics engineer", "embedded", "firmware",
                   "hardware engineer", "PCB", "controls", "motion control"],
      "exclude_keywords": ["senior", "staff", "principal", "manager"],
      "half_life_days": 4.0, "ttl_days": 45, "ttl_undated_days": 21
    }
  }
}
```

🔧 **Migration seeds `hardware` with `enabled: false` and no companies**, surfacing the
slug list as a §15.5 suggestion you confirm. Auto-writing unverified slugs would silently
404 and (pre-§5.3) feed false ghosting — an unconfirmed automatic edit causing deck
destruction. Edit-then-confirm holds everywhere.

---

## 9. Profile & fit — the second half of matching

`interest` and `fit` are **never averaged**. High interest + low fit = a reach. Low interest
+ high fit = a safety. High both = a **power match**. They're different questions.

### 9.1 Skills: paste once, confirm, done

Paste your skills section → tokenize against `skills.json` (aliases: Altium/KiCad → `pcb`,
STM32/FreeRTOS → `embedded`, ROS2/MoveIt → `robotics`) → **confirm what was recognized** →
unmatched tokens are *offered* (`add as new / alias of X / ignore`), so the lexicon grows
with you → one pass to set strength (strong 1.0 / working 0.7 / learning 0.35). Re-pasting
merges, preserving strengths already set.

### 9.2 Fit scoring — local, lexicon-based, explainable

Requirement extraction by regex + lexicon: required skills, years (`(\d+)\+?\s*years`),
degree/level, citizenship/clearance/ITAR, sponsorship.

```
fit = Σ(strength_weight of matched skills) / required, minus yoe-gap and level penalties
```

🔧 **Hard blockers are shelved, not deleted.** Clearance required and ineligible;
sponsorship needed but not offered; ITAR without US-person status → `fit_pct = 0`,
`fit_reasons.blockers = [...]`, `tier = 3`, and the card is filed under a **"Blocked"
shelf**. One tap shows the exact sentence that triggered it; one tap dismisses the block
for that company if the regex was wrong. **Nothing in this app deletes a card on a regex
match against a job description** — a false positive would silently erase Anduril, Shield
AI, or JPL, the highest-value hardware employers in the spec. This
matters enormously for the hardware pivot — Anduril, Shield AI, Lincoln Lab, and JPL are
citizenship-gated, and without this the hardware deck fills with roles you cannot take.

Output is always explainable: `{have, missing, stretch, blockers}` → *"you match 4 of 6 —
missing ROS2, Altium."*

### 9.3 The gap report

Once ≥10 saves exist: *"Across the 22 roles you saved, the requirement you're missing most
is **ROS2** (14 of 22)."* Evidence-backed "what should I learn next," from jobs **you** picked.

Reports frequency in your saves — never "learn this and you'll get hired." The mirror
version (gaps in jobs you *passed*) is deliberately not shown; that's the app telling you
to want different things.

### 9.4 Location preference

`profile.locations` is a list, and **it defaults to `["United States"]`** — an empty
list is treated as that default rather than as "anywhere", because an unfiltered
global feed is never what a US-based student wants.

Add as many as you like. A listing passes if it matches **any** entry.

**Matching is hierarchical**, resolved by `normalize.py` at scrape time into a
`location_parts` tuple so the comparison is structural rather than substring:

```
"Costa Mesa, CA"      -> {city: "costa mesa", region: "CA", country: "US", remote: false}
"Somerville, MA"      -> {city: "somerville", region: "MA", country: "US", remote: false}
"Remote - US"         -> {city: null,  region: null, country: "US", remote: true}
"London, UK"          -> {city: "london", region: null, country: "GB", remote: false}
"Boston, MA; NYC"     -> two entries; ANY may match
```

Region is inferred to a country by lookup (two-letter US state codes and full state
names -> `US`; Canadian provinces -> `CA`; otherwise the country is parsed directly).
A bare city with no region stays `country: null` and is treated as unknown.

A preference entry is matched at the **coarsest level it names**:

| Preference | Matches |
|---|---|
| `"United States"` / `"US"` | every listing with `country == "US"`, including US-remote |
| `"MA"` / `"Massachusetts"` | `region == "MA"` |
| `"Boston"` | `city == "boston"`, plus its metro aliases (Cambridge, Somerville, Waltham, Lexington, Wilmington, Andover) |
| `"Remote"` | `remote == true`, regardless of country, when `remote_ok` |

Metro aliases live in `locations.json` beside `skills.json`, user-editable — the
Boston list above is the one that matters for this user, since Formlabs (Somerville),
Boston Dynamics (Waltham), Lincoln Lab (Lexington) and Analog Devices (Wilmington)
would all miss a naive `city == "boston"` test.

**Unknown location is never a hard drop.** Per §7.4's three-valued rule, a listing
whose location will not parse takes a `signals` penalty (0.5x on the location
component) and stays visible. Curated GitHub lists and REU pages frequently omit
location entirely, and dropping them would silently delete most of the research lane.

**Hard drop requires positive evidence of mismatch**: a parsed country that matches no
preference, and `remote == false`. That is the only case where location removes a card.

---

## 10. ☕ Coffee Dates

Manually added opportunities — career fair, conference, a professor's mention, an alum, a
Discord link.

### 10.1 Structurally different

| Scraped | Coffee Date |
|---|---|
| has a source to vanish from → ghosting works | **no source. Ghosting must never fire.** |
| found by keyword | found by a human who thought of *you* |
| converts at the cold rate | referral-backed converts **~10×** better |

`origin: "manual"` is exempt from ghosting **and** TTL archiving entirely. Nothing automated
kills a real-world connection.

### 10.2 Their own lane

🔧 The lane **displays** at most 5 — a *display* cap, not a storage cap.
`ORDER BY referral present DESC, deadline ASC NULLS LAST, warmth DESC, found_at DESC`.

**Overflow coffee dates enter tier 1 of the normal deck with a ☕ badge**, so they get
swiped like anything else. A hard cap would have buried entry 6 through 40 permanently —
the sort is deterministic, so a low-warmth entry with no deadline sorts last *forever* —
which violates §7.5's "nothing dies unseen" and hides the highest-converting items in the
whole system (§10.1, ~10×).

🔧 A coffee date untouched for **30 days** raises a nudge (§12.2): *"You added {name} 30
days ago and haven't decided. Apply · Pass · Snooze 30d."* That is the only pressure ever
applied to a manual entry, it is always a **prompt and never an action**, and no automated
process changes a manual entry's verdict.

`warmth`: `referred` / `contact` / `tip`.

### 10.3 Referral is a detachable object

Optional on **any** opportunity — you find a job on Greenhouse, then learn your roommate's
sister works there. Same object, bolted onto a scraped card.

```json
"referral": {"name": "...", "relationship": "FSAE alum, 2023",
             "role_at_company": "...", "strength": "strong|warm|loose",
             "will_submit": true, "submitted_at": null,
             "follow_up_at": "...", "i_owe_them": "send resume + 2-line blurb",
             "degree": "1st|2nd"}
```

🔧 `degree` (1st vs 2nd) comes from a documented referral-only search: 28 asked → 23
responded → 10 referrals → 8 past screen → 2 offers, tracked by degree.

`follow_up_at` + `i_owe_them` power the follow-up engine. The failure mode of networking
isn't finding contacts — it's dropping them. **A referral you never followed up on is the
most expensive kind of ghosting, and it's the kind you did.**

### 10.4 Notes belong to every opportunity

Append-only log, scraped or manual: `[{at, text}]`. Append-only because the *timeline* is
the information — what you knew in August and in October are different facts, and an
editable blob destroys the more useful one.

---

## 11. Applications & the interview funnel

### 11.1 Event-sourced, not a status enum

You once got **five interviews at one company**, so a single `status` field is wrong.
Applications hold an unbounded ordered event list; status is derived.

```json
{"id": "app_7f3a", "opportunity_id": "...", "resume_id": "hw-v3",
 "applied_at": "...", "channel": "portal|referral|email|career-fair|recruiter-reachout",
 "tailored": true, "effort_minutes": 25,
 "fit_self_assessed": 8,
 "artifacts_required": ["resume", "portfolio_pdf", "github"],
 "promised_response_by": "2026-09-15",
 "posting_age_at_apply_days": 1.4,
 "supplemental": [{"question": "...", "answer": "...", "reused_from": "app_2b1c"}],
 "events": [
   {"stage": "applied", "at": "..."},
   {"stage": "oa", "at": "...", "outcome": "advanced", "duration_min": 90, "topics": ["dsa"]},
   {"stage": "interview", "round": 1, "kind": "recruiter_screen", "at": "...",
    "format": "phone", "outcome": "advanced", "self_rating": 4, "notes": "..."},
   {"stage": "interview", "round": 2, "kind": "technical", "topics": ["embedded","interrupts"],
    "difficulty": 4, "outcome": "advanced"},
   {"stage": "onsite", "round": 3, "blocks": [{"kind": "system_design", "self_rating": 4},
                                              {"kind": "hardware_debug", "self_rating": 2}]},
   {"stage": "offer", "at": "...", "decision_by": "2026-10-15"}
 ]}
```

**Stages:** `applied`, `ack` (`auto: true` — not a signal), `oa`, `interview` (numbered,
unbounded; kinds `recruiter_screen`/`technical`/`behavioral`/`hiring_manager`/`team_fit`/
`case`), `onsite` (one round, many `blocks`), `final`, `follow_up`, `offer`, `rejected`,
`withdrawn`, `role_cancelled`, `silent`.

🔧 **`withdrawn` and `role_cancelled` are load-bearing.** In one documented 21-company
search, self-declined was the **largest single bucket** — 8 withdrawals vs 6 rejections.
Without them the funnel misattributes your own decisions as rejections, and 100 Nos counts wrong.

🔧 **`promised_response_by`** — *"when they said I would get a response by."* Distinct from
applied-date and next-action-date, and it's the field that tells you when you've actually
been ghosted.

🔧 **`STAGE_DEPTH` — a total order, so `furthest_stage` and §14's depth points are
computable:**

```
applied 0 · ack 0 · oa 2 · recruiter_screen 3 · behavioral 4 · case 5 ·
technical 5 · hiring_manager 6 · team_fit 6 · onsite 8 · final 8 · offer 10

follow_up, silent, rejected, withdrawn, role_cancelled carry NO depth — they are
OUTCOMES. Depth comes from furthest_stage, independently of whether the outcome
counts as a No. A withdrawal after an onsite is depth 8 and zero Nos.
```

`onsite` takes `blocks[]` and no `round`. `applied_at` is **derived** from
`events[stage == "applied"].at`, never stored twice.

**Derived:** `current_stage`, `furthest_stage` (a post-onsite rejection is a completely
different data point from an auto-reject), `days_since_last_event`, 🔧 `is_stalled` → `silent` at
**`max(21 days since the last human event, promised_response_by + 14 days)`**. When
`promised_response_by` is set and still in the future the card is `awaiting`, never
`silent`, and does not score toward 100 Nos — otherwise a stated 45-day window would be
scored as a rejection on day 21 while §12 simultaneously tells you not to follow up until
day 48. Never entered by hand.

### 11.2 🔧 The design rule that governs every field here

> **Any field needed for end-of-search analysis must be captured automatically at submit
> time, or it will not exist.**

The practitioner corpus contains almost no "column X was useless" — that bucket is empty,
which is itself the finding. The failure is **schema collapse**: *"the next-date column is
the thing i keep meaning to do and then never actually keep up with."* Fields that pay off
*during* the search survive because they're used daily.

Corollary: **the tracker's daily value is retrieval; analytics are a byproduct.** A recruiter
calling about a job applied to three months earlier is the concrete case. If it only pays
off at the end, it won't survive to the end.

### 11.3 The interview journal falls out free

Topic frequency by company and category; the funnel drop-off histogram (no callbacks and
dying at onsite are different problems with different fixes); self-rating vs outcome
calibration.

### 11.4 🔧 Auto-archive the full job description

Two career centers say this unprompted ✅:

> **Georgia Tech:** *"Remember to download or copy job descriptions because they often will
> be taken down after the application deadline."*
> **Berkeley:** *"Companies will often take down the job posting if they have a large number
> of applicants."*

Every surveyed tracker asks a *human* to do this. **We have the full text at scrape time.**
On `saved`/`applied`, retain `descriptions/{id}.txt.gz` verbatim (§3.1) — it's the interview-prep material,
and by the time you need it the posting is gone. Genuine capability advantage over every
spreadsheet in the survey.

### 11.5 Supplemental question library

Every application asks a variant of "why do you want to work here" and you rewrite it each
time. Store `{question, answer}`; on a new application, offer your closest previous answers
by question similarity. Cuts the real cost of applying — which is what §14 is trying to increase.

### 11.6 `artifacts_required`

`["resume", "portfolio_pdf", "github", "cover_letter", "transcript"]`. After ~20
applications this answers, with data, how often hardware roles actually ask for a portfolio
— and therefore whether the 3D site is worth optimizing. Also stratifies the resume A/B.

---

## 12. 📬 Follow-ups — channel-aware, drafted not sent

**The app never sends email.** It detects state, drafts from the record, hands it to you.
A misfired automated follow-up damages a real relationship irreversibly, and that risk does
not belong to an unattended job. The friction was never typing — it was remembering.

| # | Trigger | Delay |
|---|---|---|
| 1 | **`promised_response_by` passed** | that date **+ 3 days** |
| 2 | **Posting close date known** | **close date + 14 days** — employers review after close |
| 3 | Interview, no stated timeline | 7 days |
| 4 | Referral said they'd submit, `submitted_at` null | 5–7 days |
| 5 | Applied via a named human | 7–10 days |
| 6 | Cold large-company ATS | 14 days, flagged low-value |

Cap: **two follow-ups, ≥10 days apart.** A third turns negative.

Verified SLAs ✅: Handshake **1 week**; Stanford BEAM **2–3 weeks**; thank-you **within 24h**
(unanimous); U. Oregon networking **monthly for advocates, once a term otherwise**.

Templates live in `templates/followup_*.txt`, plain-text substitution, user-editable.
Unfillable fields stay as obvious `[BRACKETS]`.

🔧 `got_reply` is **derived, never entered**: a follow-up is marked replied when any
subsequent event on that application has `auto != true` and postdates it. Asking the user
to maintain it would violate §11.2's own rule at the exact place §22 says the project dies.

Each follow-up is a logged event, so after ~15 the app can say:
*"12 sent, 4 replies — named contact 4/5, cold ATS 0/7."* Your one-week-vs-two-week question,
answered by your own data.

### 12.1 🎓 BC-specific: the Alternate 48-hour window

> *"Alternate candidates may sign up beginning at **8:00 a.m., 48 hours prior to the
> interview date**, pending available time slots."* ✅

Narrow window, first-come-first-served, easily missed.

🔧 **The app has no scheduler and pushes nothing.** §2 is a CLI plus a localhost server
you start by hand; §19 forbids cloud and accounts. So: the window opens at 8:00 a.m.
local, 48 hours prior, and the nudge lane surfaces it as the **top item, pinned**, from
24 hours before the window opens until it closes — computed at every refresh and every UI
open. **If you don't open the app, you don't see it.** Stated plainly so you don't rely
on it. Every trigger in §12 is pull, not push. BC OCI statuses (`Pending`/`Primary`/`Alternate`/`Declined`) map to
`events[].kind = "oci_decision"`. ⚠️ BC's page still lists `Pending`, which Handshake
removed student-side — accept both.

### 12.2 The nudge lane

Follow-ups due, Exflings forming, unfulfilled `i_owe_them`, and a stalled application pace
share **one lane, shown before the deck**. Swiping is the fun part; this lane is what converts.

---

## 13. Why this app exists

From Handshake's own employer documentation ✅:

> *"Students can track the status of their application. However, **they will not receive any
> notifications when a decision is made**."*

And the employer side has an **`Interviewing`** state with **no student-facing equivalent**.
The platform's status field is both silent and lower-resolution than the real pipeline. That
is why nine career centers all ship a spreadsheet.

---

## 14. 💔 100 Nos — rejection as the scoreboard

The goal is an offer. The *score* is rejections. You cannot reach 100 without applying
constantly — the scoreboard measures the hard thing and calls it winning. It also fixes the
app's worst data problem: logging a rejection becomes the moment you **gain** something.

| Outcome | Counts? |
|---|---|
| Explicit rejection | ✅ |
| **Silence → `silent` at 21 days** | ✅ **auto-scored, no logging required** |
| `withdrawn` (you left) | ❌ |
| `role_cancelled` | ❌ |
| `ack` (auto-reply) | ❌ |
| Offer | ❌ — **and it never resets the counter** |
| 🔧 **Exfling** (saved, never applied) | ❌ **never.** Saving is free; the scoreboard measures *applying*. Counting it would degenerate the mechanic worse than spray-400. Surfaced as its own stat and in the §12.2 nudge lane. |
| 🔧 `silent` while `promised_response_by` is still in the future | ❌ — see §11.1 |

🔧 **Exflings and rejections are disjoint by construction:** an Exfling is a save with *no
application record*, and `silent` requires an application plus 21 days. Note also that
excluding explicit `withdrawn` while counting a silent self-decline would create a
perverse incentive never to click "withdrawn."

🔧 An application created from a **reactivated** Exfling is tagged `reactivated: true` and
is **excluded from §20.2's expiry-curve buckets** — its posting age reflects your delay,
not the market's, and would otherwise poison the one measurement that retunes the clocks.

**Depth points** — headline count stays simple, but *where* it died is the information:
resume screen 1 · OA 2 · recruiter screen 3 · technical 5 · **onsite/final 8 (legendary)**.
Stops the mechanic degenerating into spray-400, and depth correlates with getting hired.

🔧 Independently validated: UKentucky Engineering's status dropdown encodes
`Rejected With No Interviews` / `After First Interview` / `After Final Interview` ✅ — same
conclusion, same reasoning.

**The Ex Collection:** every rejection is a collectible card — company, role, how far you
got, your notes. Deep ones render rare (ART_SPEC §5). Goalposts advance `100 → 250 → 500 →
1000`; the bar rising is the reward, never a reset.

**Pace, not just total:** `4.2 apps/week · 47 of 100 · 12 weeks at this pace`. Zero for 10+
days surfaces above every follow-up in the nudge lane — not applying is the real enemy.

**Tone rule:** celebration scales **inversely** with depth. Resume-screen rejection gets full
confetti (it's noise, it should feel like noise). A post-onsite rejection gets the `gentle`
portrait, the rare card, and a line about how few people get that far. Confetti there reads
as mockery.

**Calibration baselines** for any "am I behind?" view ✅: 100 apps : 10 interviews : 1 offer
(~20 YoE); 100 : 14 : 3 from logged data; 94 : 20 : 13 for a CMU new grad; 291 : 8 for a
bootcamp grad. From one tracker's DB: **36% of tracked opportunities end in no reply.**

---

## 15. 🧠 Your Type

### 15.1 🔧 Rocchio centroid, not logistic regression

At n<100 with p≫n, LR's coefficients diverge and its probabilities are meaningless. More
importantly, the Rocchio weight vector **is** `{term: weight}` — so the UI shows the top 30
terms **with sliders**, you correct them, and edits persist as `w_user_delta` added on each
retrain. "Trained on my swipes" and "I can see and fix it" become the same object.

```
w = 1.0 * centroid(positives) - 0.25 * centroid(negatives)
raw_score(doc) = cosine(tfidf(doc), w)
```

γ = 0.25 handles class imbalance and label noise in one knob. Pure numpy — **no hard
dependency**. sklearn LR becomes an optional stage-2 at `n_pos ≥ 40`. This inverts the
original degradation ladder, which put the most data-hungry model first.

### 15.2 🔧 Labels and weights

The original spec (`applied=1.0, saved=0.8, passed=0.0`) **does not run** — continuous
targets raise `ValueError: Unknown label type: continuous` ✅.

```
applied → y=1, weight 3.0     (a save you paid 30 minutes for — confidence, not a third class)
saved   → y=1, weight 1.0
passed  → y=0, weight by dwell:  <1.5s → 0.20  ·  1.5–6s → 0.60  ·  >6s → 1.00
          explicit "not my thing" → 1.50
          explicit "timing" / "applied elsewhere" → EXCLUDED (w=0), verdict still recorded
```

A swipe-down gesture meaning "timing, not fit" buys back the cleanest ~20% of negatives.
Without it, roughly 27% of the training set is mislabeled.

### 15.3 🔧 The gate must be a permutation test

`cv_auc >= 0.60` on 5-fold at n=45 **passes on randomly shuffled labels 19–23% of the time** ✅.
And the original `n_saved ≥ 25` gate needs ~250 decisions at a 10% save rate — the headline
feature would never have activated.

```
gate: n_pos >= 10 AND n_neg >= 15
      pooled out-of-fold AUC (LeaveOneOut for n<80) — never mean-of-fold-AUCs
      recompute on 200 label permutations; require p < 0.05 AND AUC >= 0.65
retrain: every 10 new decisions
```

Headline number shown to the user is **prequential**: *"the model ranked 14 of your last 20
saves in the top half of the deck"* — a countable claim, not an AUC.

### 15.4 🔧 Features

- **Section-extract** the requirements region by header regex; never the full description.
- **Strip per-company boilerplate**: any line appearing in ≥50% of that company's listings
  (min 3) — deletes the About Us and EEO block exactly.
- **Global ATS stoplist** (~200 terms) + drop any term ≥80% concentrated in one company.
- **Field-weighted blocks**: title ×3, tags ×2, location ×1.5, body ×1.
- **Fit the vectorizer on the whole ledger**, transform the decided subset — otherwise every
  retrain is a different feature space. `min_df=3, max_df=0.30, max_features=300`.
- **Company is not a model feature at all** — you only scrape companies you already listed,
  so it encodes "which board did we scrape," not preference.
- 🔧 **Position debiasing:** `age_at_decision`, `deck_position`, `deck_rank_pct`,
  `session_index` are included during fit and **clamped to their training median at
  inference**. Without this the model learns "recent = good" and recency is double-counted.

### 15.5 🔧 Suggestions — and the one irreversible failure mode

> **The model may NOT suggest `exclude_keywords`.** Deleted from the design.

Exclusions are hard filters, so a noisy negative coefficient becomes a **permanent, invisible
deletion** you can never recover from because you never see what vanished. ~3–4 accepted
rounds ≈ 100 swipes ≈ the app's entire expected data volume; 8 bad exclusions can plausibly
delete 30–50% of the corpus. **Collapse inside the app's lifetime.**

Negative terms are **display-only**. User-typed exclusions show a live preview — *"this drops
34 of 137 current cards — [see them]"* — and are individually revertible. Keywords are
**additive-only, never auto-removed.**

Company suggestions need all four: `n_shown ≥ 5`, `k_saved ≥ 3`, shrunk rate ≥ 2× base,
90% Wilson lower bound > base. Phrased as a **count**, never an inference: *"You've saved 3
of the 5 Anduril roles you've seen. [see the 5]"* — at n=20 your judgment beats any statistic;
the job is to surface evidence.

Keyword suggestions must be a bigram or in a curated technical vocabulary, appear in ≥3
distinct saves, ≤20% of passes, ≤25% corpus DF, and be **pre-validated by a probe fetch
returning ≥3 new results**. A suggestion that returns nothing is worse than no suggestion.

### 15.6 🔧 Cold start — three things, none of which is the model

1. **The config is the prior.** Seed the centroid from your keywords as a synthetic positive,
   decaying `w_seed = 5/(5+n_pos)`. Day one, Your Type *is* your stated preferences, honestly
   labeled *"based on your keywords — not your swipes yet."* No dead first 50 swipes.
2. **The calibration deck.** First run serves 20 **diversity-sorted** cards (greedy MMR)
   instead of recency-sorted. Twenty diverse swipes teach more than a hundred correlated
   ones, it's the only unbiased sample you'll ever get, and it reads as a dating-app intake quiz.
3. **Recency already is the smart part.** *"9 roles posted in the last 24h"* owes nothing to ML.

### 15.7 Decision record

```json
{"id": "...", "verdict": "saved", "decided_at": "...",
 "categories": ["hardware", "jobs"], "primary_category": "hardware",
 "deck_position": 7, "deck_size": 40, "deck_rank_pct": 0.175, "tier": 1,
 "session_id": "...", "session_index": 3, "age_at_decision": 1.4,
 "dwell_ms": 4200, "exploration": false, "reason": null,
 "score_at_decision": 71, "score_parts_at_decision": {...}, "model_version": "...",
 "snapshot": { "title": "...", "company": "...", "url": "...", "canonical_url": "...",
               "tags": [...], "posted_at": "...", "description_ref": "descriptions/{id}.txt.gz" }}
```

🔧 `score_at_decision` is the highest-value single addition — it makes **offline replay**
possible (*"under model B, where would my 22 saves have ranked?"*), the only honest
evaluation available at this n. 🔧 The snapshot **must** carry `url`; without it the match
list can't render a clickable card.

### 15.8 Honest display

Safe at any n (counts, not inferences): *"You save 34% of hardware cards and 6% of jobs."*
*"18 of your 22 saves have robotics/mechatronics/controls in the title."* *"Median save: 1.2
days old. Median pass: 3.8 days."* *"Your Type: 14 saves in. Still forming."*

**Dishonest at any reachable n:** a per-card probability ("87% chance you'll like this"). Any
dislike claim without ≥5 shown-and-passed listings behind it. A bare AUC when the 95% CI is ±0.15.

---

## 16. `feed.json` — the UI's only input

🔧 **Split into two files.** Under the original design the archive dominates: 400 deck +
4,000 archive ≈ 9.1 MB raw / 2.3 MB gzipped, re-downloaded on every cache miss. The deck
alone is 0.83 MB / 0.21 MB gzipped ✅.

```
feed.json     deck + matches + exflings + coffee_dates + stats + your_type + sources
archive.json  lazy-loaded only when the archive view is opened
```

Cache-bust both with `?v={generated_at}` — GitHub Pages serves `max-age=600` ✅.

```json
{"version": 1, "generated_at": "...", "last_refresh_at": "...",
 "stats": {"deck": 137, "matches": 22, "applied": 6, "exflings": 3, "hot": 9,
           "rejections": 47, "goal": 100, "pace_per_week": 4.2},
 "sources": {"greenhouse:andurilindustries": {"ok": true, "n": 2242, "error": null}},
 "ghost_check_ran": {"hardware": true, "jobs": false},
 "your_type": {"active": true, "n_pos": 24, "likes": [...], "prequential": "14 of 20"},
 "deck": [...], "matches": [...], "exflings": [...], "coffee_dates": [...]}
```

🔧 `sources` and `ghost_check_ran` are per-unit, not a flat error list — the user must be
able to see *"ghost detection was skipped for hardware because 3 of 10 boards failed,"*
which is exactly when the deck looks wrong.

---

## 17. Interfaces

**CLI:** `refresh [--category X]` · `deck` · `match/pass/applied/undo <id>` · `matches` ·
`exflings` · `add` (coffee date) · `apply <id>` · `event <app-id>` · `train` · `verify-slugs` ·
`publish` · `stats`

**HTTP** (localhost): `GET /` · `GET /api/feed` · `POST /api/decision` ·
`DELETE /api/decision/{id}` · `GET|POST /api/preferences` · `POST /api/refresh` (SSE, 409 if
locked) · `POST /api/train` · `POST /api/suggestions/accept` · `POST /api/application/{id}/event`

**Static mode:** UI detects `/api/*` unavailable, reads committed `feed.json`, keeps decisions
in `localStorage`, offers export/import. 🔧 Merges are over an **append-only op log**, not a verdict set. Undo appends
`{"verdict": null, "undone": true, "decided_at": ...}` — never a delete, because under
verdict precedence a deletion can never beat an existing `saved` and every static-mode
undo would be silently reverted on import. Resolution: **`decided_at` wins within a
device** (monotonic locally, per §5.5); **across devices** `applied > saved > passed >
null` breaks ties only when `|Δdecided_at| < 5 minutes`, since clock skew makes
sub-session ordering unreliable while multi-day ordering is trustworthy.

**Static mode reads the *published* (redacted) feed**, so it can swipe and export but
**cannot** show matches, Exflings, coffee dates, stats, Your Type, or archived
descriptions — §18 forbids publishing them. Static mode is a **capture surface, not a
review surface**, and the UI says so on first load rather than showing empty sections.

---

## 18. 🔒 Privacy — non-negotiable

`publish` copies to a **public GitHub Pages repo**. The original `feed.json` contained
`matches[]` with verdicts, `stats.applied`, and inferred likes/dislikes — that publishes
**which jobs you applied to and your preference profile to the open internet.**

🔧 **A blacklist is not enough.** The original rule kept `sources` — which is your exact
company watchlist, i.e. most of a preference profile — and kept `deck` *ranked by
`interest_pct`*, which publishes the model's output even with `your_type` stripped. Every
card also carried `fit_reasons.blockers`, i.e. **your citizenship and sponsorship status**.

> `publish` writes a **whitelist projection**, never a blacklist redaction.
>
> Published card fields, and nothing else: `id, title, company, location, remote,
> description, tags, url, canonical_url, posted_at, date_source, deadline, status,
> age_days, portrait_index`.
>
> Deck order is **`posted_at DESC`**, not `interest_pct` — the ranking is itself a
> decision-derived artifact. `sources` publishes an aggregate only:
> `{"units_ok": 47, "units_failed": 1}`. `fit_*`, `score_parts`, `interest_pct`, `tier`,
> `shown_count`, `still_live`, and `origin` are dropped. Output preserves §16's split:
> a redacted `feed.json` **and** a redacted `archive.json`.
>
> **The unit test asserts the published payload is byte-identical to
> `whitelist_project(feed)`** — set equality on keys at every nesting level. A blacklist
> over key *names* would never catch `interest_pct`, which is decision-derived but shares
> no name with anything in `decisions.jsonl`. `publish` also refuses to run if it finds
> `applications.json` inside the repo tree.

Profile, applications, interview notes, and resume labels are local files only. No API, no
network, no telemetry.

---

## 19. Non-goals

No LinkedIn / Indeed / Glassdoor / Handshake scraping (bot-blocked, ToS-hostile). No
auto-apply, no form submission, no login. No auto-sent email. No cloud, no accounts. No
resume parsing (§1.7). No offer-evaluation matrix until there's an offer.

---

## 20. Measurement loops

### 20.1 Resume A/B — statistically honest

```
callback_rate = apps reaching >= recruiter_screen ÷ apps terminal OR >=21 days old
```

Applications <21 days old with no response are **excluded from the denominator**, not counted
as failures — otherwise a recently-used variant looks bad purely for being recent.

🔧 Stratify on **one** axis: `channel ∈ {referral, cold}` (referrals convert ~10× and one
will swamp a variant). Category and recency are reported as **descriptive splits, never
verdict strata** — a three-way stratification needs 300+ applications, which at §14's
stated 4.2/week is 71 weeks, i.e. longer than the job search. Promising a verdict that
can't arrive is the false confidence this section exists to prevent.

Verdict shown only when **both variants have n ≥ 10 in the cold stratum** and a
Beta-Binomial posterior gives **P(A>B) ≥ 0.90**. Until then: raw counts plus *"not enough
data — ~14 more applications at current rates."*

⚠️ Ship the analysis view or the field is just storage — the one builder who shipped resume
versioning admitted he never wired up the analysis ✅.

### 20.2 🔧 Your own expiry curve

Every application records `posting_age_at_apply_days`. Bucket callbacks by it:

| Age when applied | Callbacks | Apps | Rate |
|---|---|---|---|
| 0–1 d | 6 | 18 | 33% |
| 2–3 d | 3 | 21 | 14% |
| 4–5 d | 1 | 15 | 7% |

This **empirically retunes `exfling_days` and the half-lives from your data**, not my
assumption. And it's a genuinely open question: the source audit found **zero** first-person
data quantifying response rate against posting age ✅ — every circulating number is vendor
marketing, Indeed hides the posted date, and LinkedIn fakes freshness via paid reposts.
`first_published` at 100% coverage makes you one of the few people who *can* measure it.

### 20.3 Outcome model

🔧 At **≥10 applications that reached ≥ recruiter_screen** — empirically ~100
applications at §14's baseline rate — train `P(callback | listing features, fit)`. Stated
as a *positive* count because that is what §15.3's gate consumes: at 30 terminal
applications the expected positive count is 3, and the gate could never pass. Labels: reached
≥ recruiter_screen = 1; rejected = 0; silent = 0. Feeds **`fit`**, never `interest`. Same
permutation gate as §15.3.

---

## 21. Build order

🔧 Rewritten — the previous list had no step for the refresh pipeline, ghosting,
`verify-slugs`, deck composition, or publish redaction, and its step 1 required computed
fields that step 4 produces.

```
1.  normalize.py + two-key identity + store.py with the lock.
    The ledger stores FACTS ONLY (§3.1 identity/card/provenance/time). status, tier,
    interest_pct, fit_pct, fit_reasons, score_parts are computed at feed-build time
    and are NOT ledger fields — §3.3's invariant requires it.
2.  Greenhouse first_published; per-unit `outcomes`; filter.py extraction; presence
    sets (§5.1); filter_fingerprint rollup; delete _UNFILTERED_ROW_CAP;
    `verify-slugs`; build_scraper `case _` raises; config.py atomic writes.
3.  Refresh pipeline: reconciliation, miss_streak, ghost check, rebound decay,
    the >80%-drop guard, run report.
4.  SimplifyJobs source — biggest recency win for the least work.
5.  rank.py: status ladder + urgency axis, tiers, ttl composition order.
6.  Deck (exploit + blind-date + last-call; the boundary lane waits for step 11)
    + swipe + decisions + undo.                    ← the app is usable here
7.  publish + §18 whitelist projection + its unit test.
    ← BEFORE any feed can leave the machine
8.  Applications, funnel, Exflings, 100 Nos, the §12.2 nudge-lane shell.
9.  Getro, Workday (http_post), Zintellect, ETAP, HN.
10. Profile, skills paste, fit scoring, the Blocked shelf.
11. Your Type + suggestions + the §7.5 boundary lane.
12. Follow-ups, resume A/B, expiry-curve retune.
```

🔧 `verify-slugs` moves to step 2 because §1 decision 3 makes `hardware` first-class while
§8's migration seeds it disabled pending slug confirmation — leaving it until the
suggestions engine would mean the headline category doesn't work until step 11.

## 22. Open risks

1. **First-seen is a weak date.** Mitigated by tier 3 + `backfilled`, not solved.
2. **Ghost detection needs per-source success tracking** — a real change to `CompositeScraper`,
   not a config flag.
3. **Slugs drift.** `verify-slugs` catches it; run it monthly.
4. **Model overfits early.** Permutation gate is deliberately conservative; Your Type can be
   switched off entirely.
5. **Workday's relative dates** (`"Posted 29 Days Ago"`) are coarse — day-resolution at best,
   and useless for the `hot` (<24h) band.
6. **Schema collapse** (§11.2) is the likeliest cause of death for this project. Any field
   requiring manual upkeep that doesn't pay off *today* should be cut.

---

## 23. Structural additions — do these now, they cannot be retrofitted

Three entity types and one dimension are missing. Everything in §24's backlog is cheap
once they exist and expensive as bolt-ons, so they land first.

### 23.1 `Company` — keyed on the ATS slug, never the display name

Company is currently a string on `Opportunity`, so three applications to Anduril share
nothing: not the referral, not the portal, not last cycle's onsite rejection.

```
company_key = f"{ats}:{slug}"          # greenhouse:andurilindustries
                                       # workday:bostondynamics.wd1
```

The key already exists inside every `canonical_url` — this stores no new data, it is a
`GROUP BY`. Derived from it: the company rollup (every card, note, referral, application,
person, and blocker sentence on one screen), the sponsorship memo (*"3 of 3 of their JDs
required US person status"*), and §23.4's reapply badge.

### 23.2 `Person` — one entity, many roles, over time

§10.3's `referral` is already person-shaped but welded to a single opportunity. Referrers,
recruiters, coordinators, hiring managers, interviewers, and recommenders are the same
entity, and **roles change**: a referrer becomes an interviewer; a recruiter hands off to a
coordinator, which is exactly where students lose track of who to email.

```json
person[id] = {"name": "...", "company_key": "...", "links": {"linkedin": "..."},
              "roles": [{"role": "referrer", "app_id": "...", "at": "...", "active": true}],
              "last_contact_at": "...", "alum": true, "degree": "1st"}
```

Pays off **within 24 hours** — the thank-you note, §12's one unanimous SLA, needs the name.
Then it becomes the cross-cycle warm-contact graph for free, with decay driven by
`last_contact_at` and the verified cadence (monthly for advocates, once a term otherwise).

### 23.3 Future-tense events

Every event's `at` means "when it happened." An interview is at a **future** time in
**someone else's timezone**, and that is currently unrepresentable.

```json
{"stage": "interview", "round": 2, "scheduled_at": "2026-09-09T18:00:00Z",
 "tz_stated": "3pm PT",
 "join_link_or_address": "https://...",
 "superseded_by": null}
```

`tz_stated` keeps the string they actually said, so the classic ET/PT off-by-three is
catchable by eye. `join_link_or_address` is what you need at T-2 minutes when inbox search
is panic. Reschedules **append** a superseding event rather than mutating, so reschedule
count is derived — and it is a real signal about how a company treats candidates.

No scheduler is required (§12.1 is pull-only); it is a nudge-lane row computed on open.

### 23.4 `cycle`

Auto-assigned from date; a cycle runs Aug→Jul. Everything time-sliced needs it: the 100 Nos
count, the expiry curve, recurrence, the reapply badge. **Free now, impossible to retrofit
cleanly** — next August the deck fills with dead 2026 rows and no count means anything.

**Reapply badge** falls out of `Company × cycle × furthest_stage`: *"you reached onsite here
last cycle"* / *"auto-rejected here twice."* It prevents both real errors — skipping a
company that liked you, and re-spraying one that never replied.

### 23.5 🔴 Resume content hash — a correctness fix, not a feature

§20.1 A/B-tests a **label**, but the file behind `hw-v3` mutates across a cycle. As
specified, the test silently compares two different resumes and reports a verdict anyway.

```
on `applied`:   resume_sha = sha256(file);   copy to resumes/{sha}.pdf
```

Hashing and copying only — no parsing, so §1 decision 7 holds. A/B strata key on
`resume_sha`; the label stays as the human name for a family of hashes.

### 23.6 The 24h debrief — one capture moment, not five fields

Five structured interview fields will not get filled. **One prompt, 24 hours after the
event, at peak recall**, opening a single sheet:

> who was in the room · what they asked · what you asked and what they said ·
> which story you told · one line on what you would change

This nudge row is **load-bearing**: without it every interview-capture field is dead schema;
with it they are one sitting. It also seeds the **question bank** (the same similarity
search as §11.5's supplementals — questions repeat across companies *and* within a company
across cycles) and **story reuse tracking**: *"your FSAE story is 4-for-5 to the next round;
your CAD story is 0-for-3."*

---

## 24. Backlog — after §23, not before

Ordered by value-to-capture-cost. None of this needs building yet.

| # | Item | Capture cost |
|---|---|---|
| 1 | **Seasonal recurrence detector** — *"Anduril posted this Aug 28 last year; expect it in ~7 days."* Only possible because §4.1 fought for real `first_published`. | zero, derived |
| 2 | **Company rollup panel** | zero, derived |
| 3 | **Portal identity** — `ats`, `tenant_host`, `email_used`. Workday makes a separate account **per tenant**; the school-vs-personal split is how students miss recruiter mail for a week. **Never passwords.** | auto + one enum |
| 4 | **Requisition ID** — what a recruiter asks for on the phone three months later | auto-extracted |
| 5 | **Recommenders / third-party artifacts** — REUs and fellowships need letters *someone else* submits on *their own* deadline. `artifacts_required` models only what you can do yourself. **This is the research/fellowship lane's blocker.** | Person + per-app status |
| 6 | **The Owes ledger** — generalize `i_owe_them` into two-sided `{owner, text, due}` commitments. Each row is created by a promise and closed by an event — never a column you maintain. | one line per promise |
| 7 | **Clock board** — *"Offer expires Oct 15. Live against it: Anduril (onsite Oct 2), Shield AI (OA sent), 4 awaiting."* Decision support with **zero new fields**. | zero |
| 8 | **Portfolio balance check** — §9 computes reach / safety / power per card but never aggregates: *"19 of your 23 live applications are reaches."* | zero |
| 9 | **Repost detection** — same `content_key`, new posting date ⇒ still unfilled, you were passed over. A read receipt you can actually compute. | zero |
| 10 | **Expected offers** — `Σ P(offer | stage)` over live applications. Turns "12 live apps" into "expect 0.8 offers — take more shots." | zero |
| 11 | **Offer payload** — comp, start, team, location, `decision_by`, plus one line of negotiation record. Most students never negotiate because they have no personal evidence it works. | ~5 fields, once |
| 12 | **Why you accepted / declined** — 15 seconds at maximum clarity; the most valuable sentence in the file next August | one line |
| 13 | **Behavioral burnout proxies** — pass:save drift, session length, days-since-open, `dwell_ms`. Unasked-for and honest. | zero |
| 14 | **`felt` on a rejection** — one tap, three states | one tap |
| 15 | **Inbound lane** — `recruiter-reachout` exists but is not split out as a funnel, and it converts far better | one flag |

### 24.1 Cut, with reasons

| Cut | Why |
|---|---|
| Glassdoor rating, funding, layoffs as **fields** | Manual, decays fast, and §19 blocks automating it. §10.4's append-only note log is *better* than a mutable rating — the timeline is the information. |
| Portal passwords | Never. Turns a job tracker into a breach. |
| Confirmation numbers · form screenshots | The email is searchable; the valuable part is already §11.5. |
| Full communication log | Manual hell, duplicates Gmail. `last_contact_at`, derived, is the 5% that matters. |
| Interview logistics (dress code, parking, front desk) | Expires after one use — a note on the event. |
| "What I would say differently" as a field | The archetypal never-filled field. Survives only as a debrief line. |
| **Self-reported mood / energy / confidence / burnout scales** | Worst retention of any field type, and decisively: **no consumer.** Anything the app did with it would amount to telling you how you feel, which `FRONTEND_SPEC` forbids outright. `felt`-on-rejection survives only because it changes the very next frame — §14 scales celebration by *depth*, and depth is the wrong proxy when a shallow rejection was one you actually cared about. |
| Offer comparison matrix | §19, correctly. The clock board delivers most of the value with no schema at all. |
| Hardcoded fellowship almanac | Drift plus manual upkeep — §22 risk 6. Acceptable only as a seed the recurrence detector overwrites after one cycle. |
| A `next_action_date` column | §11.2 quotes a practitioner on this exact field dying. |

---
