# 🎨 Art Spec — sprites, palette, and technical constraints

**v2 — rewritten after the first pass produced a featureless blob.** The changes that matter are §3 (the silhouette rule) and §2 (a palette with actual mid-tones).

Everything here is driven by one hard constraint: **the UI must be a single self-contained HTML file** (it ships to GitHub Pages and possibly as a Claude Artifact, where a strict CSP blocks every external host). All art is **inlined as base64 data URIs**. Small files aren't a nicety — they're the format. A 64×64 PNG-8 is ~2 KB; the whole set should land under 200 KB.

---

## 1. Technical constraints

| Constraint | Value | Why |
|---|---|---|
| Format | **PNG-8, indexed, transparent background** | Smallest possible; palette-locked by construction |
| Companion size | **64×64** (was 48×48) | A chibi human needs head + torso + arms + legs. 48 was too tight — it's why v1 collapsed into a head with nubs. |
| Icons / actions | 16×16 / 32×32 | unchanged |
| Scaling | `image-rendering: pixelated`, integer multiples only | Non-integer scaling destroys pixel art |
| Outline | **1px `#2B2138` around the full silhouette of every sprite** | Readability on both light and dark backgrounds |
| Palette | The 16 colors in §2, locked across the whole set | What makes a sprite set read as a *set* |
| Animation | Horizontal strips, frames left→right | CSS `steps()`, no JS |

---

## 2. Palette — v3 (measured)

**Superseded by reality.** These are the actual values, sampled from the swatch
column of the generated sheet and merged by perceptual distance (22 raw
swatches collapsed to 16 real colors). Canonical copy: `assets/palette.json`.

```
outline    #291d35   <- 1px outline on EVERY sprite. Non-negotiable.
ink        #473953   interior lines, eyes
dust       #827388   muted / ghosted / disabled
cream      #fdedd4   lightest value in the set

skin       #ffc9a7
blond-hi   #ffe8a5   hair highlight
blond      #facc76   hair base
blond-sh   #be8b56   hair shadow

cloth      #ff85ac   hoodie pink
cloth-sh   #d35181
rose-dk    #ce5e86
rose       #f65574   hearts / the match action

mint-hi    #9dd7bf   hoodie trim
mint       #6bb294
eye-green  #348356
steel      #446b8a   robot portraits / the applied action
```

**No pure `#ffffff`.** `cream` is the lightest value -- pure white beside these
pastels is what made the first pass look washed out.

### 2.1 One palette is not enough

Worth recording as a mistake: locking *every* group to these 16 flattened the
job-portrait roster's skin tones and turned every robot mint-green. Three
palettes, by group:

| Group | Palette | Colors |
|---|---|---|
| `portrait`, `chibi` | the locked 16 above | 16 |
| `icons`, `actions`, `frames` | derived from those sources | 24 |
| `jobs` (roster) | derived from the roster | 48 |

The roster needs the range -- its diversity is a feature, and a 16-color
character palette erases it.

Ghosted/expired states render by desaturating to `dust` + outline -- no
separate sprites needed.

---

## 3. 🔴 The silhouette rule — the thing v1 got wrong

**Acceptance test:** fill every sprite with solid black. If you cannot tell `idle` from `gentle` from `sleeping`, the sprite set has failed and no amount of face detail will save it.

At the sizes we display, **pose reads from outline; expression reads from face.** v1 put all the information in the face, so every pose had an identical egg silhouette. Three rules follow:

1. **Every pose must change the outline** — arms away from the body, a leg bent, the torso leaning, the head tilted. A pose that only changes the face is not a pose.
2. **Hair is the silhouette anchor.** Give the character one distinctive, asymmetric hairstyle and keep it identical across all poses. It's what makes a chibi instantly recognizable, and it moves with the body.
3. **Three visible color regions minimum** — hair, skin, clothing — plus one accent. v1 was monochrome cream; that's why it read as "a white thing."

Also: **fill the frame.** The character should occupy ≥80% of the 64px cell height. v1 used about half.

---

## 4. 💬 The portrait — the primary asset

**This is a dating sim. Dating sims are portrait-driven.** A bust portrait beside a dialogue box carries far more personality per pixel than a small full-body sprite, and it's the single most recognizable convention of the genre.

**Reference point: Stardew Valley character portraits.** Pixel art, bust framing, swappable expressions, unmistakably readable. That's the target.

**Size: 64×64**, displayed at 3×–4× (192–256px) beside the text box.

### 4.1 Framing

Head and shoulders — chin around 60% down the frame, top of hair near the top edge. Head fills most of the width. **Not** a full body, **not** a floating head: shoulders and a collar ground it.

### 4.2 Anime expression grammar

This is what makes it read as a dating sim rather than a generic mascot. Expressions are built from **face + a symbol**, and the symbols do a lot of the work at 64px:

| Mark | Meaning | Used in |
|---|---|---|
| 💧 sweatdrop (corner of head) | awkward, nervous, "yikes" | `worried`, `awkward` |
| ✨ sparkles around head | delight, excitement | `excited`, `heart_eyes` |
| ♥ floating hearts | smitten | `heart_eyes` |
| ➕ anger cross / vein pop | mock-exasperation | `nagging` |
| 💤 "z" trail | asleep | `sleeping` |
| ❗ / ❓ above head | alert / confused | `curious`, `excited` |
| ● ● shadow over eyes | deadpan | `deadpan` |
| blush lines on cheeks | warmth, embarrassment | several |

Eyes carry the rest: **large, with 1–2 white highlight dots**, and eyebrows doing the heavy lifting. Half-lidded, wide, closed-happy (`^ ^`), closed-sad (`u u`), heart-shaped, and spiral are all distinct at this size.

### 4.3 Expression set

| # | State | Trigger | Expression |
|---|---|---|---|
| 1 | `neutral` | default | soft smile, relaxed brows, eyes open |
| 2 | `happy` | you save a match | bright smile, eyes closed happy `^ ^`, cheeks up |
| 3 | `heart_eyes` | power match | heart-shaped pupils, big blush, floating ♥ |
| 4 | `excited` | 🔥 listing <24h | wide sparkling eyes, open grin, ✨, ❗ |
| 5 | `curious` | wildcard / blind date | head tilt, one brow up, small `?`, slight frown |
| 6 | `celebrate` | common rejection | eyes closed, huge open grin, both fists up into frame, confetti |
| 7 | `proud` | milestone / tier up | chin slightly raised, calm confident smirk, eyes half-lidded warm |
| 8 | `gentle` | legendary rejection | soft downturned brows, small closed sympathetic smile, eyes gentle. **No sparkles, no confetti** |
| 9 | `nagging` | follow-up due / Exfling | one brow raised, mouth open mid-scold, finger raised into frame, ➕ |
| 10 | `worried` | fuse about to blow | brows angled up, small frown, 💧 |
| 11 | `sleeping` | idle 3+ days | eyes closed `u u`, head tilted, 💤 |
| 12 | `deadpan` | you pass on a power match | half-lidded flat stare, straight mouth, shadow over eyes |

`deadpan` is new and it's the funniest one — the companion silently judging you for swiping left on a 94% match.

**Deliver as:** `portrait.png`, horizontal strip, 64px per frame, plus `portrait.json` mapping state → index.

**Minimum first pass: 1, 2, 8, 9** (`neutral`, `happy`, `gentle`, `nagging`).

### 4.4 The dialogue box

The portrait sits beside a text box with a **name plate**, typewriter-reveal text, and a blinking ▼ continue indicator. Standard VN furniture, and it's where every nudge, milestone, and Your Type observation gets delivered — instead of as a notification badge.

---

## 4.5 Full-body chibi — optional, later

**Proportions: 2 heads tall.** Head ≈ 28px, body ≈ 32px in a 64px cell. Big head, big eyes, small simple hands and feet — but *visible* hands and feet, not nubs.

**Identity:** an engineering student. Hoodie with an accent-colored detail (cuffs or a drawstring), distinctive hair, expressive eyebrows. Pick hair color, skin tone, and outfit color once from §2 and keep them identical across every pose — that consistency *is* the character. Their gender is yours to decide or leave open; the poses below don't depend on it.

| # | State | Trigger | **Body** (the part that matters) | Face |
|---|---|---|---|---|
| 1 | `idle` | default, 2-frame breathe | standing, arms relaxed at sides, weight even | small pleasant smile |
| 2 | `happy` | you save a match | one arm raised waving, slight lean | warm open smile |
| 3 | `heart_eyes` | power match | both hands clasped at chest, leaning forward | heart-shaped eyes, blush |
| 4 | `excited` | 🔥 listing <24h | mid-jump, both arms up, one knee bent | wide sparkling eyes, open grin |
| 5 | `curious` | wildcard / blind date | head tilted, one hand raised to chin | one eyebrow up, small "?" mouth |
| 6 | `celebrate` | common rejection | arms thrown up in a wide V, legs apart, confetti | eyes closed, big grin |
| 7 | `proud` | milestone / 100 Nos tier | **arms crossed**, chin up, standing tall | calm closed-mouth smile |
| 8 | `gentle` | legendary rejection | one hand extended forward, other at chest, slight forward lean | soft downturned eyes, small closed smile |
| 9 | `nagging` | follow-up due / Exfling | **one hand on hip, other arm pointing at viewer**, leaning in | raised eyebrows, open mouth |
| 10 | `worried` | fuse about to blow | both hands together at chest, shoulders raised | angled-up brows, small frown |
| 11 | `sleeping` | idle 3+ days | **sitting, knees up, head down on knees** | closed curved-line eyes, "z" |
| 12 | `coffee` | Coffee Dates lane | holding a mug with both hands at chest, relaxed stance | content half-smile |

Note how 7 (arms crossed), 9 (hand on hip + pointing), and 11 (sitting, curled) are unmistakable in pure silhouette. That's the bar.

**Deliver as:** `companion.png`, one horizontal strip, 64px per frame, plus a `companion.json` mapping state → frame index.

**Minimum viable first pass: 1, 6, 8, 9** (`idle`, `celebrate`, `gentle`, `nagging`). Four poses ships a working UI and covers the full emotional range.

---

## 4.6 🎭 Job portraits — every card gets a face

**The best idea in the art set, and it wasn't in v1 of this spec.** A dating app card without a portrait is a table row. Each opportunity gets an avatar from a roster, so the deck reads as a series of *people to meet* rather than a list of postings.

### 4.6.1 What these are — and what they must never claim to be

These are **decorative avatars for the opportunity**, personifying the *role*. They are **not** photographs, not real employees, and not the hiring manager.

**Hard rule:** never label a portrait with a person's name, a job title like "Hiring Manager," or anything implying a real individual. That would fabricate a person at a real company. The portrait is the *job's* face — the card it sits on is titled with the role and the company, and that's the only identity claim on screen.

### 4.6.2 Assignment must be stable

```
portrait_index = int(sha256(normalized_company).hexdigest(), 16) % len(roster_pool)
```

Hash the **company**, not the listing — so every Anduril role shows the same face, every time, across refreshes. Stability is what makes it feel like a profile instead of a slot machine. A company you've swiped on ten times becomes recognizable at a glance, which is genuinely useful *and* the whole charm of the mechanic.

### 4.6.3 Roster pools — the robots earn their keep

Two pools, selected by category and tags:

| Pool | Used for | Why |
|---|---|---|
| `robot` | `hardware` category, or any listing tagged `robotics` / `embedded` / `mechatronics` / `firmware` / `pcb` | Hardware roles literally show robots. The pool becomes a visual signal — you can see the category before reading a word. |
| `human` | everything else | jobs, programs, research, leadership, ambassador |

**Coffee Dates (§17.5) draw from `human` regardless of category** — a real-world connection is a person.

### 4.6.4 Roster manifest

The generated sheet's labels are garbled (`Ruman Profile R-01`, several humans labeled `R-*`, `R-03`/`R-04` each appearing twice, `H-05`–`H-07` mixed into the `F`/`M` series). Labels don't matter functionally — **position in the strip is the identity** — so the fix is a clean manifest generated at pack time:

```json
{"pools": {
  "human": [0,1,2,3,4,5,6,7,8,9,10,11,12,13,14,25,26,27],
  "robot": [15,16,17,18,19,20,21,22,23,24,25,26,27]
}}
```

Index-based, no names. `--split-sheet` numbers them left-to-right, top-to-bottom, and the contact sheet renders each with its index so pool assignment is a visual check rather than a guess.

### 4.6.5 Diversity is a feature, keep it

The roster spans ages, ethnicities, and presentations. Since assignment is a hash over company names, distribution is effectively arbitrary — which is correct. **Do not** correlate any portrait attribute with any job attribute beyond the human/robot split. No inferring anything about a company from its avatar; the hash is deliberately meaningless.

---

## 5. Rarity frames — The Ex Collection

Card frames for collected rejections. **64×88**, border only, transparent center.

| Rarity | Rejected after | Treatment |
|---|---|---|
| `common` | resume screen | thin plain border, `dust` |
| `uncommon` | OA / recruiter screen | `accent` border, notched corners |
| `rare` | technical round | `hair` (purple) border, edge ornament |
| `legendary` | onsite / final loop | `gold` border, ornate corners, 4-frame shimmer ⭐ |

The legendary shimmer is the one animation worth the effort — it's the payoff for the hardest thing in the app.

---

## 6. Status icons — 16×16

One strip, `icons.png`, in this order:

`hot` 🔥 · `fresh` ✨ · `cooling` ⏳ · `ghosted` 👻 · `exfling` 💔 · `coffee` ☕ · `referral` 🎀 · `applied` ✈️ · `match` 💗 · `wildcard` 🎲 · `blind_date` 🕶️ · `gap` 📚

At 16×16 the silhouette rule is even stricter — 3 colors max per icon, shape over detail.

---

## 7. Action buttons — 32×32

`pass` (✕) · `match` (♥) · `applied` (✈) · `undo` (↺). Two frames each: rest + pressed. One strip, `actions.png`.

---

## 8. Optional

Card backs (64×88 tileable) · progress-bar segments for the 100 Nos meter (8×16 empty/filled) · a wordmark · a seamless 16×16 background tile that doesn't fight the cards.

---

## 9. File drop

```
assets/
  companion.png   64px frames, horizontal strip
  companion.json  state → frame index
  icons.png       16px cells
  actions.png     32px cells, rest+pressed
  frames.png      64×88 rarity frames
tools/
  sprite_tools_new.py   ← already here; I'm extending it
```

**What I'm building on top of your existing tools:** `--split-sheet` (wraps `segment_sprites`, with the reading-order sort fixed — it currently sorts on `getbbox()` of the already-cropped image, which is self-relative and meaningless), `--pack` (uniform-cell strips), PNG-8 RGBA output instead of BMP-plus-magenta-sentinel, `--palette` (force §2 instead of deriving one), `--outline` (auto-dilate the alpha mask so the outline is identical across every sprite regardless of generator), and `--contact-sheet` — a preview page at 1×/2×/4× on both light and dark, **with a silhouette view** so you can run the §3 test in one glance.
