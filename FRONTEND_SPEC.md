# 💗 Opportunity Monitor — Frontend Specification

Companion to `SPEC.md` (backend) and `ART_SPEC.md` (assets). **Authority: the wireframe.**
Where this document and the wireframe disagree, the wireframe wins.

**No dialogue system.** The character art is UI furniture and player identity — it never
narrates, never speaks, never interrupts. Expressions convey state; text conveys content.

---

## 1. Layout

Settled against the working prototype. Three screens, not five.

```
┌──────────────────────────────────────────────────┐
│  OPPORTUNITY MONITOR                          (◕)│  ← wordmark · your avatar
├──────────────────────────────────────────────────┤
│  ⚠ Follow-up due · Skydio said the 18th  [DISMISS]│  ← nudge, when non-empty
├──────────────────────────────────────────────────┤
│   ┌────────────────────────┐          ┌────┐     │
│   │      job portrait      │          │ ♥  │     │
│   ├────────────────────────┤          ├────┤     │
│   │       COMPANY          │          │ ✕  │     │
│   │       job title        │          ├────┤     │
│   │  🔥 2h · 87% · 74% fit │          │ ✈  │     │
│   ├────────────────────────┤          ├────┤     │
│   │ WHAT THEY WANT   3/5   │          │ ↺  │     │
│   │  ✓ … ✕ …               │          └────┘     │
│   │ description ▾          │                     │
│   ├────────────────────────┤                     │
│   │ APPLY ON GREENHOUSE ↗  │                     │
│   └────────────────────────┘                     │
├──────────────────────────────────────────────────┤
│  [ DECK ][ MATCHES ][ COLLECTION ]               │
└──────────────────────────────────────────────────┘
```

**No category filter chips.** They were toggled once and then ignored. The deck
filter lives in Preferences, set once.

**Top right — your avatar**, which is also the entry to everything that is not the
deck (§5). Expression reflects state silently: `nagging` when the nudge lane is
non-empty, `happy` just after a match, `neutral` otherwise.

**Bottom — three destinations.** The rail carries all four verdicts: `♥` and `✕`
full size as drawn, `✈ applied` and `↺ undo` at half height beneath.

### 1.1 🔧 Matches and Applications are one screen

They were two, and it created friction: a job lived in Matches until you applied,
then vanished and reappeared under Applications. Same job, two places, depending on
how far along it was.

> **A match is a conversation.** Saving opens the thread; applying is the first
> message you send. Nothing ever moves screens.

Matches is a **thread list** filtered by state — `ALL · SAVED · APPLIED · TALKING ·
EXFLINGS` — with the nudge lane pinned above it under `NEEDS YOU`.

| State | Meaning |
|---|---|
| `SAVED` | thread open, no message sent |
| `APPLIED` | you sent the first message |
| `TALKING` | they replied — OA, screen, interview, onsite |
| `EXFLING` | five days, never applied. **You** ghosted **them**. |

Rejections are not a state here — they leave for the Collection (§3.4). That is the
line: **Exflings are people you ghosted; the Collection is people who rejected you.**

## 2. The card

### 2.1 Anatomy

| Element | Source | Notes |
|---|---|---|
| Portrait | `jobs/face_NN.png`, `portrait_index` | Oval mask. Robot pool for hardware-tagged cards. |
| Company | `company` | Largest type on the card. |
| Title | `title` | Two lines max, then ellipsis. |
| Meta strip | status · interest · fuse | §2.2 |
| Description | `description` (2 KB truncation) | Scrolls inside the card, never grows it. |
| Tags | `tags[]` | Max 4 chips, `+N` for the rest. |
| Lane badge | ☕ / 🎲 / 🕶️ | Only when not a normal deck card (§2.3). |

The portrait is an **oval mask over a square sprite** — `border-radius: 50%` with
`image-rendering: pixelated`. A hard 2px `outline` ring keeps it readable on both themes.

### 2.2 The meta strip

One line, between title and description, because §SPEC 6 and 9 produce four numbers and
the wireframe has no other room:

```
🔥 2h   ·   87% match   ·   62% fit   ·   ▓▓▓▓░░ 4d left
```

- **Status icon + age** — from `icons/`, `status` field. `hot` gets the flame.
- **Match %** = `interest_pct`. Labeled "match", never "chance you'll like this" (SPEC §15.8).
- **Fit %** = `fit_pct`. Tap → the `{have, missing, stretch}` breakdown (SPEC §9.2).
- **The fuse** — a segmented bar, `days_left / ttl_days`. Only shown when `urgency > 0` or
  `status == "cooling"`. **Never shown for `undated`** — a fuse implies a clock we don't have.

Numbers the backend can't support don't appear. If `fit_pct` has no profile behind it yet,
the segment is omitted rather than showing 0%.

### 2.3 Lane badges

Exploration cards are **labeled**, per SPEC §7.5 — an unlabeled wildcard is a worse
recommendation, not a braver one.

| Badge | Meaning |
|---|---|
| ☕ | Coffee date. Also gets a warmth pip: `referred` / `contact` / `tip`. |
| 🎲 | Boundary card — *"outside your usual type"* |
| 🕶️ | Blind date — *"picked at random"* |
| 🎀 | Referral attached |
| 🔒 | Blocked shelf (clearance / sponsorship) — SPEC §9.2 |

### 2.4 Swipe

Drag the card; horizontal displacement past 35% of card width commits. Left = pass,
right = match. Vertical swipe **up** = applied. Vertical **down** = `reason: "timing"` —
the gesture that buys back the cleanest 20% of negative labels (SPEC §15.2), and the only
reason the app has a fourth direction.

Rail buttons do the same thing without the gesture. Keyboard: `←` `→` `↑` `↓`, `z` = undo.

**`dwell_ms` starts when the card becomes frontmost** and stops on commit. It's a training
feature (SPEC §15.2) and it must be captured automatically — the user is never asked.

Undo restores the last decision and re-inserts the card at the front. Available for the
last 10 decisions, not just the most recent.

---

## 3. Screens

### 3.1 Deck
The wireframe. Empty state names the reason, never "no jobs found": stale feed →
*"Last refresh was 3 days ago"*; all decided → *"Deck clear"*; static mode → §7.

### 3.2 Matches — the thread list
Per §1.1. Each row: portrait, company, role, last event as preview, next date, and a
state pill. Rows stack vertically and truncate rather than wrap.

Tapping opens the **conversation**:
- **Header** — company, role, resume variant, channel, req ID, and
  **OPEN ON GREENHOUSE ↗** (the board is named, not hidden behind "view posting").
- **Events as messages** — yours right-aligned in accent, theirs left, **upcoming
  ones dashed and blue** (the `scheduled_at` field from SPEC §23.3).
- **Footer** — `✈ MARK APPLIED` on a saved thread, `+ ADD EVENT` otherwise, plus
  `DRAFT FOLLOW-UP`.

A saved-but-unapplied thread opens with one message: *"Saved — you have not applied
yet."* Reviving an Exfling is the same button.

### 3.3 Where the apply link comes from
Never a search. `canonical_url` is what the two-key identity hashes, so a listing
cannot exist without one. Manual coffee dates carry a user-entered portal link; a
missing one renders as **NO LINK — ADD ONE** rather than a dead button.

### 3.4 Collection
The Ex Collection. Rarity frames at 96×132 with the portrait and labels **inside**
the frame. Progress header, stat tiles, and the honest line: silence counts at 21
days, withdrawing never does.

---

## 4. The nudge lane

Follow-ups due, Exflings forming, `i_owe_them` outstanding, coffee dates untouched 30 days,
and a stalled application pace. Rendered as a **banner above the deck** when non-empty, and
in full on Applications.

**It pushes nothing.** SPEC §12.1 — there is no scheduler; everything is computed on
refresh and on open. The banner says when it was last computed.

Each row is one line, one action, dismissible. Never a modal.

---

## 5. Profile panel

Opens from the avatar. Four sections:

1. **Skills** — paste box, recognized list, unknown-token offers, strength toggles.
2. **Preferences** — deck filter, keywords, exclusions, weights. Edit-then-confirm, with
   the live preview on exclusions (*"this drops 34 of 137 cards — see them"*).
3. **Resume variants** — labels only. Performance table once SPEC §20.1's gate passes;
   until then raw counts and *"~14 more applications."*
4. **Add coffee date** — Company · Role · **Link to application portal**, then one of
   `NETWORKING EVENT` · `LINKEDIN` · `FRIEND OF FRIEND` · `OTHER`. Two of those open a
   follow-up inline: networking asks for a date and what you owe them; friend-of-friend
   asks **who**, because the connector is a contact (SPEC §23.2), not a footnote.
5. **Your Type** — the term/weight vector with sliders. Hidden until the model activates.
6. **Export** — decisions as JSONL.

Exflings are **not** here — they live only under Matches. Clearance/sponsorship blocking
happens in the backend (SPEC §9.2) with no screen of its own.

**Every record carries a ✎.** Listings, threads, events, nudges, skills, preferences,
resume variants, portal links.

The full-body `chibi` sprite is the panel's header art.

---

## 6. Styling

**Everything from `assets/palette.json`.** Tokens on `:root`, redefined under
`@media (prefers-color-scheme: dark)` and `[data-theme="dark"]`. Body gets an explicit
background — never transparent.

| Token | Light | Dark |
|---|---|---|
| `--bg` | `cream #fdedd4` | `outline #291d35` |
| `--panel` | `#fff` mixed toward cream | `ink #473953` |
| `--text` | `outline` | `cream` |
| `--accent` | `cloth #ff85ac` | `cloth` |
| `--ok` | `mint #6bb294` | `mint-hi` |
| `--muted` | `dust #827388` | `dust` |

**Panels** use a 9-slice pixel border, 2px `outline`, hard corners, no shadows, no
gradients, no border-radius except the portrait oval.

**Type**: one pixel display face for headings and numbers; a normal readable sans for
description body text. Job descriptions are long — a pixel font there is unreadable and
that's a real cost for zero benefit.

**All sprites** get `image-rendering: pixelated` and integer scaling only.

**Motion**: swipe follows the finger 1:1; commit animates out over 180ms; the card behind
scales up 4%. Rejection celebration scales **inversely with depth** (SPEC §14) — full
confetti for a resume screen, a quiet card-flip for a legendary. All motion respects
`prefers-reduced-motion`.

---

## 7. Two modes

The UI detects whether `/api/*` answers.

**Local** — full app. Refresh, train, applications, everything.

**Static (GitHub Pages)** — reads the *published, redacted* feed. Per SPEC §18 it contains
deck and archive only, so Matches, Applications, Collection, and Your Type **have no data**.
The UI says so on first load rather than rendering empty screens:

> *"Capture mode. You can swipe and export; matches and applications live on your machine."*

Decisions accumulate in `localStorage` as an append-only op log and export as JSONL for
merge (SPEC §17). The bottom nav shows only **Deck** here.

---

## 8. Asset map

| Asset | Used for |
|---|---|
| `portrait/*` 64×64 | your avatar, top-right, expression by state |
| `chibi/*` 48×64 | Profile panel header |
| `jobs/face_NN` 64×64 | card portrait — 14 human, 14 robot |
| `icons/*` 32×32 | status, lane badges, meta strip |
| `actions/*` 32×32 | the right rail (pass, match, applied, undo) |
| `frames/*` 96×132 | Ex Collection rarity |

Everything base64-inlined into one HTML file. Budget: sprites <200 KB, page <500 KB before
the feed.

---

## 9. Open

1. **Top-row contents** — assumed category filters. Vetoable.
2. **Portrait for programs/research** — those have no company. Falls back to the human pool
   hashed on program name; may want a third pool.
3. **Two nav rows on narrow screens** cost ~120px of vertical. May need the top row to
   collapse into a filter button under ~600px tall.
