"""Background-removal + downsample + palette-lock for extracted sprite cells.

Pipeline per cell:
    1. detect the sheet background (modal border color)
    2. flood-fill from the edges so only *edge-connected* background becomes
       transparent -- interior cream (hair gaps, the inside of a mug) survives
    3. drop label-text components: small blobs sitting in the bottom fifth
    4. tight-crop to surviving content
    5. downsample to the target cell with BOX (area) resampling
    6. quantize every pixel to the locked palette
    7. write RGBA PNG

Step 5 differs from ``sprite_tools_new.sprite_to_rgb_matrix``, which uses
NEAREST. NEAREST is right for clean pixel art; these cells are JPEG-blurred, so
area-averaging before quantization recovers the intended color instead of
sampling one smeared pixel.

Batch file format (one job per line, ``#`` comments ignored):
    <src_png> <out_rel> <width> <height>
"""

from __future__ import annotations

import argparse
import json
import os
from collections import Counter, deque

import numpy as np
from PIL import Image


def _border_color(a: np.ndarray) -> tuple[int, int, int]:
    """Modal color around the 1px border -- more robust than four corners."""
    edge = np.concatenate([a[0], a[-1], a[:, 0], a[:, -1]])
    return Counter(map(tuple, edge)).most_common(1)[0][0]


def _edge_connected_bg(bg_mask: np.ndarray) -> np.ndarray:
    """True only for background pixels reachable from the image border."""
    h, w = bg_mask.shape
    seen = np.zeros((h, w), dtype=bool)
    q: deque[tuple[int, int]] = deque()
    for x in range(w):
        for y in (0, h - 1):
            if bg_mask[y, x] and not seen[y, x]:
                seen[y, x] = True
                q.append((y, x))
    for y in range(h):
        for x in (0, w - 1):
            if bg_mask[y, x] and not seen[y, x]:
                seen[y, x] = True
                q.append((y, x))
    while q:
        cy, cx = q.popleft()
        for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            ny, nx = cy + dy, cx + dx
            if 0 <= ny < h and 0 <= nx < w and bg_mask[ny, nx] and not seen[ny, nx]:
                seen[ny, nx] = True
                q.append((ny, nx))
    return seen


def _components(mask: np.ndarray) -> tuple[np.ndarray, int]:
    """Label 4-connected components of ``mask``; return (labels, count)."""
    h, w = mask.shape
    lab = np.zeros((h, w), dtype=np.int32)
    n = 0
    for sy in range(h):
        for sx in range(w):
            if mask[sy, sx] and lab[sy, sx] == 0:
                n += 1
                q = deque([(sy, sx)])
                lab[sy, sx] = n
                while q:
                    cy, cx = q.popleft()
                    for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                        ny, nx = cy + dy, cx + dx
                        if 0 <= ny < h and 0 <= nx < w and mask[ny, nx] and lab[ny, nx] == 0:
                            lab[ny, nx] = n
                            q.append((ny, nx))
    return lab, n


def _strip_labels(fg: np.ndarray, min_frac: float = 0.02) -> np.ndarray:
    """Remove small components lying in the bottom fifth (baked-in captions).

    Confetti and floating symbols survive because they sit above that band;
    caption glyphs are small *and* low, and need both to be dropped.
    """
    lab, n = _components(fg)
    if n <= 1:
        return fg

    spans = {}
    for i in range(1, n + 1):
        ys, _xs = np.where(lab == i)
        spans[i] = (ys.min(), ys.max(), len(ys))

    # The sprite is the largest component. A caption sits wholly beneath it;
    # confetti and floating symbols sit above or alongside, so overlap with
    # the sprite's vertical span is what separates them.
    main = max(spans, key=lambda i: spans[i][2])
    main_bottom = spans[main][1]

    keep = fg.copy()
    for i, (top, _bottom, size) in spans.items():
        if i != main and top > main_bottom and size / fg.sum() < 0.45:
            keep[lab == i] = False
    return keep


def _quantize(rgb: np.ndarray, pal: np.ndarray) -> np.ndarray:
    """Map each pixel to its nearest palette entry (squared RGB distance)."""
    flat = rgb.reshape(-1, 1, 3).astype(np.int32)
    d = ((flat - pal.reshape(1, -1, 3).astype(np.int32)) ** 2).sum(axis=2)
    return pal[np.argmin(d, axis=1)].reshape(rgb.shape).astype(np.uint8)


def process(src: str, out: str, w: int, h: int, pal: np.ndarray, tol: int = 30) -> tuple[int, int]:
    """Run the full pipeline for one cell. Returns the pre-resize crop size."""
    img = Image.open(src).convert("RGB")
    a = np.array(img)
    bg = np.array(_border_color(a), dtype=int)

    near_bg = np.max(np.abs(a.astype(int) - bg), axis=-1) <= tol
    transparent = _edge_connected_bg(near_bg)
    fg = _strip_labels(~transparent)

    ys, xs = np.where(fg)
    if len(ys) == 0:
        raise ValueError(f"{src}: nothing survived background removal")
    y0, y1, x0, x1 = ys.min(), ys.max() + 1, xs.min(), xs.max() + 1

    crop_rgb = a[y0:y1, x0:x1]
    crop_a = (fg[y0:y1, x0:x1] * 255).astype(np.uint8)

    rgba = np.dstack([crop_rgb, crop_a])
    small = Image.fromarray(rgba, "RGBA").resize((w, h), Image.BOX)
    sa = np.array(small)

    # Quantize color, then re-binarize alpha: BOX leaves soft edges, and a
    # pixel-art sprite must have hard alpha.
    sa[..., :3] = _quantize(sa[..., :3], pal)
    sa[..., 3] = np.where(sa[..., 3] >= 128, 255, 0)

    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    Image.fromarray(sa, "RGBA").save(out)
    return (x1 - x0, y1 - y0)


def _derive_palette(srcs: list[str], n: int) -> np.ndarray:
    """Median-cut a palette from the sources themselves.

    Used for groups whose colors aren't the companion's -- the job-portrait
    roster spans skin tones, suit greys, and robot metals that a 16-colour
    character palette cannot represent without flattening them.
    """
    px = []
    for s in srcs:
        a = np.array(Image.open(s).convert("RGB"))
        bg = np.array(_border_color(a), dtype=int)
        keep = np.max(np.abs(a.astype(int) - bg), axis=-1) > 30
        px.append(a[keep])
    stack = np.concatenate(px)
    strip = Image.new("RGB", (len(stack), 1))
    strip.putdata([tuple(v) for v in stack])
    q = strip.quantize(colors=n, method=Image.Quantize.MEDIANCUT)
    raw = q.getpalette()[: n * 3]
    return np.array(raw, dtype=np.uint8).reshape(-1, 3)


def run_batch(batch: str, outdir: str, palette: str) -> None:
    jobs = []
    with open(batch) as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#"):
                jobs.append(line.split())

    if palette.startswith("auto:"):
        pal = _derive_palette([j[0] for j in jobs], int(palette.split(":")[1]))
        print(f"  derived {len(pal)}-colour palette from {len(jobs)} sources")
    else:
        pal = np.array(
            [[int(c[i:i + 2], 16) for i in (1, 3, 5)] for c in json.load(open(palette)).values()],
            dtype=np.uint8,
        )
    for src, rel, w, h in jobs:
            dst = os.path.join(outdir, rel)
            try:
                sw, sh = process(src, dst, int(w), int(h), pal)
                print(f"  ok  {rel:28s} {sw}x{sh} -> {w}x{h}")
            except Exception as exc:  # noqa: BLE001 - report and continue the batch
                print(f"  ERR {rel:28s} {exc}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--batch", required=True)
    ap.add_argument("--out", default="assets/sprites")
    ap.add_argument("--palette", default="assets/palette.json")
    a = ap.parse_args()
    run_batch(a.batch, a.out, a.palette)
