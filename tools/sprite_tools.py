"""
sprite_tools.py
===============
Two utility functions for sprite sheet processing:

  1. segment_sprites(image_path, bg_color=None, padding=1)
     → Detects and crops individual sprites from a sprite sheet,
       trimming to just outside each sprite's bounding box.

  2. sprite_to_rgb_matrix(image_path, width, height, bg_color=None)
     → Removes the background and down-samples the sprite to a
       w×h RGB matrix (list of lists of (R,G,B) tuples).

Dependencies:  Pillow  (pip install Pillow)
"""

from __future__ import annotations

from typing import Optional
from PIL import Image
import numpy as np


# ──────────────────────────────────────────────────────────────────────────────
# Helpers
# ──────────────────────────────────────────────────────────────────────────────

def _detect_background(img_rgba: np.ndarray) -> tuple[int, int, int, int]:
    """
    Auto-detect the background colour by majority-voting the four corners.
    Returns an RGBA tuple.
    """
    corners = [
        tuple(img_rgba[0,  0]),
        tuple(img_rgba[0,  -1]),
        tuple(img_rgba[-1, 0]),
        tuple(img_rgba[-1, -1]),
    ]
    from collections import Counter
    return Counter(corners).most_common(1)[0][0]


def _bg_mask(img_rgba: np.ndarray,
             bg: tuple[int, int, int, int],
             tolerance: int = 10) -> np.ndarray:
    """
    Return a boolean mask that is True wherever a pixel matches *bg*
    within *tolerance* (per-channel L∞ distance).
    Fully-transparent pixels (alpha == 0) are always treated as background.
    """
    diff = np.abs(img_rgba.astype(int) - np.array(bg, dtype=int))
    color_match = np.max(diff[..., :3], axis=-1) <= tolerance
    alpha_zero  = img_rgba[..., 3] == 0
    return color_match | alpha_zero


def _load_rgba(image_path: str) -> tuple[Image.Image, np.ndarray]:
    img = Image.open(image_path).convert("RGBA")
    return img, np.array(img)


# ──────────────────────────────────────────────────────────────────────────────
# Function 1 – segment_sprites
# ──────────────────────────────────────────────────────────────────────────────

def segment_sprites(
    image_path: str,
    bg_color: Optional[tuple[int, int, int]] = None,
    padding: int = 1,
    tolerance: int = 10,
    min_size: int = 4,
) -> list[Image.Image]:
    """
    Segment a sprite sheet into individual sprites.

    Each sprite is cropped tightly to its bounding box plus *padding* pixels
    on every side (clamped to the image border).

    Parameters
    ----------
    image_path : str
        Path to the sprite sheet image.
    bg_color : (R, G, B) or None
        Background colour to treat as empty space.
        If None the colour is auto-detected from the image corners.
    padding : int
        Extra pixels added around each bounding box (default 1).
    tolerance : int
        Per-channel colour tolerance for background matching (default 10).
    min_size : int
        Connected components smaller than this many pixels are ignored.

    Returns
    -------
    list[PIL.Image.Image]
        One cropped RGBA image per detected sprite, in reading order
        (top-to-bottom, left-to-right).
    """
    img, arr = _load_rgba(image_path)
    h, w = arr.shape[:2]

    # Resolve background colour
    bg_rgba: tuple[int, int, int, int]
    if bg_color is not None:
        bg_rgba = (*bg_color, 255)
    else:
        bg_rgba = _detect_background(arr)

    # Build foreground mask (True = sprite pixel)
    bg   = _bg_mask(arr, bg_rgba, tolerance)
    fore = ~bg                          # shape (H, W), dtype bool

    # Label connected components with a simple flood-fill BFS
    labels = np.zeros((h, w), dtype=int)
    label  = 0
    from collections import deque

    for start_y in range(h):
        for start_x in range(w):
            if fore[start_y, start_x] and labels[start_y, start_x] == 0:
                label += 1
                queue = deque([(start_y, start_x)])
                labels[start_y, start_x] = label
                while queue:
                    cy, cx = queue.popleft()
                    for dy, dx in ((-1,0),(1,0),(0,-1),(0,1)):
                        ny, nx = cy+dy, cx+dx
                        if 0 <= ny < h and 0 <= nx < w:
                            if fore[ny, nx] and labels[ny, nx] == 0:
                                labels[ny, nx] = label
                                queue.append((ny, nx))

    if label == 0:
        return []

    # Collect bounding boxes for each label
    sprites: list[Image.Image] = []
    for lbl in range(1, label + 1):
        ys, xs = np.where(labels == lbl)
        if len(ys) < min_size:
            continue

        y0 = max(int(ys.min()) - padding, 0)
        y1 = min(int(ys.max()) + padding + 1, h)
        x0 = max(int(xs.min()) - padding, 0)
        x1 = min(int(xs.max()) + padding + 1, w)

        sprites.append(img.crop((x0, y0, x1, y1)))

    # Sort reading-order: top-to-bottom, left-to-right
    sprites.sort(key=lambda im: (im.getbbox() or (0,0,0,0)))
    return sprites


# ──────────────────────────────────────────────────────────────────────────────
# Function 2 – sprite_to_rgb_matrix
# ──────────────────────────────────────────────────────────────────────────────

def print_rgb_stream(matrix, out_path, w, h):
    """
    Save the RGB matrix as a flat stream of numbers to a text file.
    Format:
        width
        height
        R
        G
        B
        R
        G
        B
        ...
    Background pixels become 0 0 0.
    """
    with open(out_path, "w") as f:
        f.write(f"{w}\n")
        f.write(f"{h}\n")

        for row in matrix:
            for px in row:
                if px is None:
                    r, g, b = 0, 0, 0
                else:
                    r, g, b = px
                f.write(f"{r}\n")
                f.write(f"{g}\n")
                f.write(f"{b}\n")


def run_batch_file_s(batch_path, out_dir):
    import os

    os.makedirs(out_dir, exist_ok=True)

    with open(batch_path, "r") as f:
        lines = [line.strip() for line in f.readlines() if line.strip()]

    for line in lines:
        parts = line.split()
        if len(parts) != 4:
            print(f"Skipping invalid line: {line}")
            continue

        in_file, w, h, out_rel = parts
        w, h = int(w), int(h)

        in_path = os.path.join("sprites_in", in_file)
        out_path = os.path.join(out_dir, out_rel.lstrip("/"))
        os.makedirs(os.path.dirname(out_path), exist_ok=True)

        print(f"Processing {in_path} -> {out_path} ({w}x{h})")

        matrix = sprite_to_rgb_matrix(in_path, w, h)
        print_rgb_stream(matrix, out_path, w, h)

        print(f"Saved: {out_path}")


def run_batch_file_r(batch_path, out_dir):
    import os

    os.makedirs(out_dir, exist_ok=True)

    with open(batch_path, "r") as f:
        lines = [line.strip() for line in f.readlines() if line.strip()]

    for line in lines:
        parts = line.split()
        if len(parts) != 4:
            print(f"Skipping invalid line: {line}")
            continue

        in_file, restrict_type, value, out_rel = parts
        value = int(value)

        in_path = os.path.join("sprites_in", in_file)
        out_path = os.path.join(out_dir, out_rel.lstrip("/"))
        os.makedirs(os.path.dirname(out_path), exist_ok=True)

        print(f"Processing {in_path} -> {out_path} ({restrict_type}={value})")

        img, arr = _load_rgba(in_path)
        h0, w0 = arr.shape[:2]

        if restrict_type == "w":
            scale = value / w0
        elif restrict_type == "h":
            scale = value / h0
        else:
            print(f"Invalid restrict type: {restrict_type}")
            continue

        new_w = max(1, int(round(w0 * scale)))
        new_h = max(1, int(round(h0 * scale)))

        matrix = sprite_to_rgb_matrix(in_path, new_w, new_h)
        print_rgb_stream(matrix, out_path, new_w, new_h)

        print(f"Saved: {out_path}")


def run_batch_file_m(batch_path, out_dir):
    import os
    sprites_in = "sprites_in"

    with open(batch_path, "r") as f:
        lines = [line.strip() for line in f.readlines() if line.strip()]

    for line in lines:
        parts = line.split()
        if len(parts) != 5:
            print(f"Skipping invalid line: {line}")
            continue

        in_file, restrict_type, max_w, max_h, out_rel = parts
        max_w = int(max_w)
        max_h = int(max_h)

        in_path = os.path.join(sprites_in, in_file)
        out_path = os.path.join(out_dir, out_rel.lstrip("/"))
        os.makedirs(os.path.dirname(out_path), exist_ok=True)

        print(f"Processing {in_path} -> {out_path} (max {max_w}x{max_h})")

        img, arr = _load_rgba(in_path)
        h0, w0 = arr.shape[:2]

        # Compute scale factor for both axes
        scale_w = max_w / w0
        scale_h = max_h / h0

        # Choose the smaller scale so neither dimension exceeds its limit
        scale = min(scale_w, scale_h)

        new_w = max(1, int(round(w0 * scale)))
        new_h = max(1, int(round(h0 * scale)))

        matrix = sprite_to_rgb_matrix(in_path, new_w, new_h)
        print_rgb_stream(matrix, out_path, new_w, new_h)

        print(f"Saved: {out_path}")


def sprite_to_rgb_matrix(
    image_path: str,
    width: int,
    height: int,
    bg_color: Optional[tuple[int, int, int]] = None,
    tolerance: int = 10,
) -> list[list[tuple[int, int, int] | None]]:
    """
    Reduce a sprite to a w×h RGB matrix, removing all background pixels.

    The sprite is first cropped to its non-background bounding box, then
    resized to (width, height) using nearest-neighbour resampling so pixel
    art edges stay crisp.  Background pixels in the result are returned as
    None; sprite pixels are (R, G, B) tuples.

    Parameters
    ----------
    image_path : str
        Path to a single sprite image (or a sprite sheet – the tightest
        non-background bounding box is used).
    width : int
        Target number of columns.
    height : int
        Target number of rows.
    bg_color : (R, G, B) or None
        Background colour.  Auto-detected if None.
    tolerance : int
        Per-channel colour tolerance for background matching.

    Returns
    -------
    list[list[tuple[int,int,int] | None]]
        A *height* × *width* matrix.  Each cell is an (R,G,B) tuple for
        sprite pixels or None for background / transparent pixels.
    """
    img, arr = _load_rgba(image_path)
    h, w = arr.shape[:2]

    # Resolve background
    bg_rgba: tuple[int, int, int, int]
    if bg_color is not None:
        bg_rgba = (*bg_color, 255)
    else:
        bg_rgba = _detect_background(arr)

    bg   = _bg_mask(arr, bg_rgba, tolerance)
    fore = ~bg

    # Tight crop to foreground bounding box
    ys, xs = np.where(fore)
    if len(ys) == 0:
        return [[None] * width for _ in range(height)]

    y0, y1 = int(ys.min()), int(ys.max()) + 1
    x0, x1 = int(xs.min()), int(xs.max()) + 1
    cropped = img.crop((x0, y0, x1, y1))

    # Resize to target resolution (nearest-neighbour keeps pixel-art crisp)
    resized = cropped.resize((width, height), Image.NEAREST)
    resized_arr = np.array(resized.convert("RGBA"))

    # Rebuild background mask at new resolution
    # Use the same original bg_rgba; re-detect if the crop changed things
    bg_small = _bg_mask(resized_arr, bg_rgba, tolerance)

    # Build output matrix
    matrix: list[list[tuple[int, int, int] | None]] = []
    for row in range(height):
        matrix_row: list[tuple[int, int, int] | None] = []
        for col in range(width):
            if bg_small[row, col]:
                matrix_row.append(None)
            else:
                r, g, b, _ = resized_arr[row, col]
                matrix_row.append((int(r), int(g), int(b)))
        matrix.append(matrix_row)

    return matrix


def rgb_stream_to_png(stream_path, out_path):
    """
    Reconstruct a PNG from a saved RGB stream file.
    The first two lines must be width and height respectively.
    Background pixels (0,0,0) become transparent.
    """
    import numpy as np
    from PIL import Image

    with open(stream_path, "r") as f:
        lines = [line.strip() for line in f.readlines()]

    width  = int(lines[0])
    height = int(lines[1])
    values = [int(v) for v in lines[2:]]

    arr = np.array(values, dtype=np.uint8).reshape(height, width, 3)

    # Build alpha channel: 0,0,0 becomes transparent
    alpha = np.where(
        (arr[..., 0] == 0) & (arr[..., 1] == 0) & (arr[..., 2] == 0),
        0, 255
    ).astype(np.uint8)

    rgba = np.dstack([arr, alpha])

    img = Image.fromarray(rgba, "RGBA")
    img.save(out_path)


# ──────────────────────────────────────────────────────────────────────────────
# Quick demo (run this file directly to test)
# ──────────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import sys, os

    # ───────────────────────────────────────────────
    # 1. BATCH MODE (runs first, exits immediately)
    # ───────────────────────────────────────────────
    if "--batch" in sys.argv:
        idx = sys.argv.index("--batch")
        batch_file = sys.argv[idx + 1]
        out_dir = sys.argv[idx + 2]
        run_batch_file_m(batch_file, out_dir)
        sys.exit(0)

    # ───────────────────────────────────────────────
    # 2. NORMAL MODE (segment + matrix)
    # ───────────────────────────────────────────────
    args   = [a for a in sys.argv[1:] if not a.startswith("--")]
    plain  = "--plain" in sys.argv

    # ── Segment sprites ───────────────────────────────────────────────────────
    if len(args) >= 1:
        sheet_path = args[0]

        print(f"[segment_sprites] Loading: {sheet_path}")
        sprites = segment_sprites(sheet_path, padding=2)
        print(f"  -> Found {len(sprites)} sprite(s)")

        out_dir = "sprites_out"
        os.makedirs(out_dir, exist_ok=True)
        for i, sp in enumerate(sprites):
            out = os.path.join(out_dir, f"sprite_{i:03d}.png")
            sp.save(out)
            print(f"  Saved {out}  ({sp.width}x{sp.height})")

    # ── RGB matrix ────────────────────────────────────────────────────────────
    if len(args) >= 3:
        sprite_path = args[0]
        W = int(args[1])
        H = int(args[2])

        print(f"\n[sprite_to_rgb_matrix] {sprite_path} -> {W}x{H}\n")
        matrix = sprite_to_rgb_matrix(sprite_path, W, H)

        if plain:
            # ── Plain text: one pixel per line ────────────────────────────────
            try:
                plain_index = sys.argv.index("--plain")
                out_dir = sys.argv[plain_index + 1]
                if out_dir.startswith("--"):
                    out_dir = "."
            except (ValueError, IndexError):
                out_dir = "."

            os.makedirs(out_dir, exist_ok=True)

            out_file = os.path.join(out_dir, "sprite_rgb_stream.txt")
            print_rgb_stream(matrix, out_file, W, H)
            print(f"Saved RGB stream to {out_file}")

        else:
            # ── ANSI colour preview in terminal ───────────────────────────────
            for row in matrix:
                line = ""
                for px in row:
                    if px is None:
                        line += ".  "
                    else:
                        r, g, b = px
                        line += f"\033[38;2;{r};{g};{b}m#\033[0m  "
                print(line)