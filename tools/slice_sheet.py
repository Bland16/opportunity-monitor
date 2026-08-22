"""Grid-slice an asset sheet into numbered cells.

Detects the background from the sheet corners, projects the foreground mask
onto each axis to find gutters, and cuts the sheet at those gaps. More robust
than hardcoded coordinates and, unlike connected-component segmentation, it
keeps a sprite whole when its parts don't touch (floating confetti, detached
sweatdrops).

Usage:
    python tools/slice_sheet.py SHEET.jpg OUTDIR [--left 250] [--top 0]
                               [--min-gap 6] [--trim-label 0.22]
"""

from __future__ import annotations

import argparse
import os

import numpy as np
from PIL import Image


def _bg_color(arr: np.ndarray) -> np.ndarray:
    """Majority color among the four corners."""
    corners = [arr[0, 0], arr[0, -1], arr[-1, 0], arr[-1, -1]]
    vals, counts = np.unique(np.array(corners), axis=0, return_counts=True)
    return vals[int(np.argmax(counts))]


def _fg_mask(arr: np.ndarray, bg: np.ndarray, tol: int = 26) -> np.ndarray:
    """True where a pixel differs from the background beyond ``tol``.

    Tolerance is generous because these sheets are JPEGs -- compression
    smears a flat background into a cloud of near-identical colors.
    """
    return np.max(np.abs(arr.astype(int) - bg.astype(int)), axis=-1) > tol


def _bands(
    profile: np.ndarray, min_gap: int, min_run: int, thresh: float = 0.0
) -> list[tuple[int, int]]:
    """Return (start, end) runs of activity separated by gaps >= ``min_gap``.

    ``thresh`` is a fraction of the profile's peak. Raising it above 0 ignores
    low-density rows -- which is how label text gets separated from artwork:
    a line of text has far fewer foreground pixels than a row of portraits,
    so it falls below the threshold and reads as gutter.
    """
    active = profile > (thresh * profile.max() if thresh else 0)
    runs: list[tuple[int, int]] = []
    start = None
    gap = 0
    for i, on in enumerate(active):
        if on:
            if start is None:
                start = i
            gap = 0
        elif start is not None:
            gap += 1
            if gap >= min_gap:
                runs.append((start, i - gap + 1))
                start = None
    if start is not None:
        runs.append((start, len(active)))
    return [(a, b) for a, b in runs if b - a >= min_run]


def slice_sheet(
    path: str,
    outdir: str,
    left: int = 0,
    top: int = 0,
    right: int = 0,
    bottom: int = 0,
    min_gap: int = 6,
    min_run: int = 12,
    trim_label: float = 0.0,
    row_thresh: float = 0.0,
    col_thresh: float = 0.0,
    row_gap: int = 0,
) -> list[tuple[int, tuple[int, int, int, int]]]:
    """Slice ``path`` into cells; write numbered PNGs into ``outdir``."""
    img = Image.open(path).convert("RGB")
    arr = np.array(img)
    bg = _bg_color(arr)

    y_end = arr.shape[0] - bottom if bottom else arr.shape[0]
    x_end = arr.shape[1] - right if right else arr.shape[1]
    work = arr[top:y_end, left:x_end]
    mask = _fg_mask(work, bg)

    # Rows first: a horizontal band per sheet row.
    row_bands = _bands(mask.sum(axis=1), row_gap or min_gap, min_run, row_thresh)

    os.makedirs(outdir, exist_ok=True)
    cells: list[tuple[int, tuple[int, int, int, int]]] = []
    index = 0

    for y0, y1 in row_bands:
        strip = mask[y0:y1]
        col_bands = _bands(strip.sum(axis=0), min_gap, min_run, col_thresh)
        for x0, x1 in col_bands:
            cy1 = y1
            if trim_label:
                # Label text sits under each cell; drop the bottom fraction,
                # then re-tighten to whatever content survives.
                cy1 = y1 - int((y1 - y0) * trim_label)
            sub = mask[y0:cy1, x0:x1]
            if not sub.any():
                continue
            ys, xs = np.where(sub)
            ay0, ay1 = y0 + int(ys.min()), y0 + int(ys.max()) + 1
            ax0, ax1 = x0 + int(xs.min()), x0 + int(xs.max()) + 1
            box = (left + ax0, top + ay0, left + ax1, top + ay1)
            img.crop(box).save(os.path.join(outdir, f"cell_{index:03d}.png"))
            cells.append((index, box))
            index += 1

    return cells


def contact_sheet(cells, outdir: str, out_path: str, cols: int = 8, scale: int = 2) -> None:
    """Render every cell at ``scale``x with its index burned in below."""
    from PIL import ImageDraw

    imgs = [Image.open(os.path.join(outdir, f"cell_{i:03d}.png")) for i, _ in cells]
    if not imgs:
        return
    cw = max(im.width for im in imgs) * scale
    ch = max(im.height for im in imgs) * scale
    pad, label_h = 8, 14
    rows = (len(imgs) + cols - 1) // cols

    sheet = Image.new(
        "RGB",
        (cols * (cw + pad) + pad, rows * (ch + pad + label_h) + pad),
        (24, 20, 32),
    )
    draw = ImageDraw.Draw(sheet)

    for n, im in enumerate(imgs):
        r, c = divmod(n, cols)
        x = pad + c * (cw + pad)
        y = pad + r * (ch + pad + label_h)
        big = im.resize((im.width * scale, im.height * scale), Image.NEAREST)
        sheet.paste(big, (x + (cw - big.width) // 2, y + (ch - big.height) // 2))
        draw.text((x + 2, y + ch + 2), f"{n:03d}  {im.width}x{im.height}", fill=(255, 220, 160))

    sheet.save(out_path)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("sheet")
    ap.add_argument("outdir")
    ap.add_argument("--left", type=int, default=0)
    ap.add_argument("--top", type=int, default=0)
    ap.add_argument("--right", type=int, default=0)
    ap.add_argument("--bottom", type=int, default=0)
    ap.add_argument("--min-gap", type=int, default=6)
    ap.add_argument("--min-run", type=int, default=12)
    ap.add_argument("--trim-label", type=float, default=0.0)
    ap.add_argument("--row-thresh", type=float, default=0.0)
    ap.add_argument("--col-thresh", type=float, default=0.0)
    ap.add_argument("--row-gap", type=int, default=0)
    ap.add_argument("--contact", default=None)
    ap.add_argument("--cols", type=int, default=8)
    args = ap.parse_args()

    found = slice_sheet(
        args.sheet, args.outdir, args.left, args.top, args.right, args.bottom,
        args.min_gap, args.min_run, args.trim_label,
        args.row_thresh, args.col_thresh, args.row_gap,
    )
    print(f"{len(found)} cells -> {args.outdir}")
    for i, box in found:
        print(f"  {i:03d}  {box}")
    if args.contact:
        contact_sheet(found, args.outdir, args.contact, cols=args.cols)
        print(f"contact sheet -> {args.contact}")
