# Sprite generation prompts — v2 (visual novel style)

Tuned for the `sprite_tools_new.py` pipeline: **flat magenta background → corner auto-detect → `_fill_holes` → NEAREST downsample → shared 16-color palette**.

**What changed from v1:** v1 said "small round soft creature" and produced a featureless cream blob. v2 targets **anime visual-novel bust portraits** — the Stardew Valley / dating sim convention — which is both more fun and far more readable at pixel sizes.

---

## ⚠️ Five rules the pipeline imposes

Break these and the tooling fails:

1. **Background must be flat magenta `#FF00FF`.** `_detect_background()` majority-votes the four corners; magenta never appears in the art. Tolerance is ±10 per channel — uniform, no gradient, no vignette, no shadows cast onto it.
2. **Portraits must not touch.** `segment_sprites()` splits by connected components. Leave **wide magenta gutters**, at least 20% of a cell's width.
3. **Floating symbols detach.** A sweatdrop, sparkle, or heart that doesn't touch the head becomes *its own sprite* in the split. Either **touch them to the hair/head**, or generate them in a separate pass as a symbol sheet (recommended — then they can be composited and animated independently).
4. **Hard edges only.** No anti-aliasing, no soft shadows, no glow, no gradients. NEAREST downsampling can't recover from blur.
5. **No text, no labels, no borders, no captions** anywhere in the image.

---

## Prompt A — portraits, core four (start here)

> Pixel art character portraits in the style of a Japanese visual novel or dating sim, in the style of Stardew Valley character portraits. Solid flat magenta background (#FF00FF), completely uniform, no gradient.
>
> **4 bust portraits of the same anime character** arranged in a **2×2 grid** with wide empty magenta gaps between them so none touch.
>
> **Framing:** head and shoulders only. The head fills most of each cell, chin roughly 60% down, top of the hair near the top edge. Shoulders and a shirt collar visible at the bottom. Not a full body, not a floating disembodied head.
>
> **Character:** a cute anime engineering student with a distinctive asymmetric hairstyle featuring a lighter highlight streak, large expressive eyes with two small white highlight dots in each, thick expressive eyebrows, and small blush marks on the cheeks. Wearing a soft pink hoodie with mint-green trim on the collar. **Keep the exact same character, hairstyle, hair color, skin tone, and outfit in all four portraits** — only the expression changes.
>
> **The four expressions:**
> 1. **Neutral** — soft pleasant closed-mouth smile, relaxed eyebrows, eyes open and calm
> 2. **Happy** — bright open smile, eyes closed in a happy upward curve, cheeks raised, cheerful
> 3. **Gentle sympathy** — eyebrows angled softly upward, small closed understanding smile, eyes warm and slightly downcast. Kind and quiet. NOT crying, NOT sad, NOT sparkly
> 4. **Playful scolding** — one eyebrow raised, mouth open mid-sentence as if lecturing, index finger raised into frame beside the face, head tilted slightly. Teasing and warm, never angry
>
> **Style:** 16-bit pixel art, anime aesthetic, bold 1-pixel dark outline (#2B2138) around the entire silhouette and around the hair. Flat color fills with exactly one shadow tone per color — hair has a base, a shadow, and a highlight streak; skin has a base and a shadow. Strictly limited palette: soft pink, mint green, cream, purple hair, warm skin tones, dark outline. Crisp uniform pixel grid with every pixel the same size. High contrast.
>
> No anti-aliasing. No blur. No glow. No gradients. No text. No borders or frames. No background decoration.

---

## Prompt B — portraits, expressive eight

Run as a **second sheet**, feeding Prompt A's output as a reference image if your tool supports image-to-image.

> [Same style block as Prompt A — magenta background, same character, wide gaps, bust framing. 4×2 grid, 8 portraits.]
>
> 1. **Heart eyes** — pupils replaced with hearts, heavy blush across the nose, delighted open smile
> 2. **Excited** — very wide sparkling eyes, big open grin, eyebrows raised high, energetic
> 3. **Curious** — head tilted to one side, one eyebrow raised, small uncertain frown, questioning
> 4. **Proud** — chin slightly raised, confident closed-mouth smirk, eyes half-lidded and warm, self-assured but not smug
> 5. **Celebrating** — eyes closed in joy, huge open grin, both fists raised up into the bottom of the frame
> 6. **Worried** — eyebrows angled sharply upward in concern, small frown, single large sweatdrop on the side of the head **touching the hair**
> 7. **Sleeping** — eyes closed as simple downward curves, head tilted to one side, peaceful expression, small "z" shape **touching the hair**
> 8. **Deadpan** — half-lidded flat unimpressed stare, completely straight mouth, dark horizontal shadow band across the upper eyes, faintly judgmental

⚠️ Note the "touching the hair" instructions on 6 and 7 — detached symbols split into separate sprites.

---

## Prompt C — expression symbols (separate pass, recommended)

Generating symbols separately lets them be composited and animated independently — a pulsing heart, a sliding sweatdrop.

> Pixel art anime expression symbols on a solid flat magenta background (#FF00FF).
>
> **8 small symbols** in a **4×2 grid**, wide magenta gaps between them, none touching.
>
> In order: a teardrop-shaped sweatdrop; a four-pointed sparkle; a heart; an anger cross / vein-pop mark; a lowercase "z"; an exclamation mark; a question mark; three small motion lines.
>
> **Style:** simple 16-bit anime manga expression symbols, bold 1-pixel dark outline (#2B2138), flat fills, 2 colors maximum per symbol. Extremely simple and readable at very small size. Uniform pixel grid.
>
> No anti-aliasing, no gradients, no text, no frames.

---

## Prompt D — status icons

> Pixel art icon set on a solid flat magenta background (#FF00FF).
>
> **12 small simple icons** in a **4×3 grid**, wide magenta gaps, none touching.
>
> Left to right, row by row: a flame; a four-pointed sparkle; an hourglass; a cute round ghost; a broken heart in two halves **that still touch each other**; a coffee cup with steam; a gift ribbon bow; a paper airplane; a heart; a six-sided die; a pair of sunglasses; a stack of books.
>
> **Style:** minimal 16×16 pixel art icons, bold 1-pixel dark outline (#2B2138), flat fills, 3 colors maximum per icon, from a palette of soft pink, cream, mint, purple, gold, muted grey. Silhouette clarity matters far more than detail. Uniform pixel grid.
>
> No anti-aliasing, no gradients, no text, no frames, no background decoration.

---

## Prompt E — rarity card frames

> Pixel art decorative border frames on a solid flat magenta background (#FF00FF).
>
> **4 empty rectangular card frames** in a row, wide magenta gaps, each roughly 64 wide by 88 tall in portrait orientation. Each is a **border only — the entire interior is flat magenta**, completely empty.
>
> Left to right, increasing in ornateness:
> 1. Plain thin muted-grey border, unadorned
> 2. Mint green border with small notched corners
> 3. Purple border with a subtle repeating ornamental edge pattern
> 4. Ornate gold border with elaborate decorated corner flourishes, clearly the most precious
>
> **Style:** pixel art, bold 1-pixel dark outline (#2B2138) on both outer and inner edges, flat fills, uniform pixel grid.
>
> No anti-aliasing, no gradients, no text, no content inside the frames.

⚠️ The magenta interior is deliberate — it keys to transparent so the card shows through.

---

## Acceptance check before you commit

1. **Same character?** Put all portraits side by side. If hair color, hairstyle, or outfit drifts between frames, regenerate — consistency is the character.
2. **Expression readable at 1×?** Shrink to actual 64px. If `gentle` and `neutral` are indistinguishable, the eyebrows aren't doing enough work.
3. **Under 16 colors?** The palette pass will force it, but starting close means less damage.
4. **Grid uniform?** Zoom to 800%. If some "pixels" are 3px wide and others 2px, it's fake pixel art — run it through the NEAREST downsample to grid-lock it.

---

## Workflow

```
1. Generate Prompt A at the largest size available (1024×1024+).
2. python sprite_tools_new.py --split-sheet raw/portrait_a.png   -> 4 loose portraits
3. Eyeball them. Regenerate if any expression reads wrong — cheaper than pixel-editing.
4. Repeat for B, C, D, E.
5. python sprite_tools_new.py --pack --size 64 --palette palette.json
      -> assets/portrait.png (uniform strip) + portrait.json
6. Open the contact sheet, check 1x/2x/4x on light AND dark.
```

Steps 2, 5, and 6 are flags I'm adding to `sprite_tools_new.py` — `segment_sprites`, `sprite_to_rgb_matrix`, and `build_shared_palette` already do the hard parts.

**Prompt A alone is enough to start.** Four expressions wires up a working dialogue box with real personality.
