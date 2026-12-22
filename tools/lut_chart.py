#!/usr/bin/env python3
"""Turns a look from any grading program into a .cube, for programs that can't export one (Magic Bullet Looks).

    python tools/lut_chart.py make chart.png              the chart: every colour step as a small square
    python tools/lut_chart.py read graded.png look.cube   the same chart after the look was put on it

The chart is 1920x1080: 17 x 17 x 17 colours in 20 pixel squares, red changing fastest, plus mid grey squares spread
over the picture. The greys should all come out the same: when they don't, the look also changes with the place in
the picture (vignette, gradient, light leak), which no LUT can hold, and `read` says so. Only the middle of each
square is read and averaged, so light grain and slight blur don't matter.
"""
import sys

from PIL import Image, ImageDraw, ImageStat

N, CELL, COLS, ROWS = 17, 20, 96, 54
GREY_EVERY = (COLS * ROWS) // (COLS * ROWS - N ** 3)      # how often a control square comes


def layout():
    """(column, row, colour number or None for a grey control square) for every square."""
    out, k = [], 0
    for i in range(COLS * ROWS):
        left, spare = N ** 3 - k, COLS * ROWS - i - (N ** 3 - k)
        if spare > 0 and (i % GREY_EVERY == GREY_EVERY // 2 or left == 0):
            out.append((i % COLS, i // COLS, None))
        else:
            out.append((i % COLS, i // COLS, k))
            k += 1
    return out


def make(path):
    im = Image.new("RGB", (COLS * CELL, ROWS * CELL))
    d = ImageDraw.Draw(im)
    for c, r, k in layout():
        rgb = (128, 128, 128) if k is None else tuple(round(v * 255 / (N - 1)) for v in (k % N, k // N % N, k // N ** 2))
        d.rectangle([c * CELL, r * CELL, c * CELL + CELL - 1, r * CELL + CELL - 1], fill=rgb)
    im.save(path)


def read(path, out, title=""):
    im = Image.open(path).convert("RGB")
    if im.size != (COLS * CELL, ROWS * CELL):
        raise SystemExit(f"The picture is {im.size[0]}x{im.size[1]}, it has to be exactly {COLS * CELL}x{ROWS * CELL}")
    rows, greys, rough = [None] * N ** 3, [], []
    for c, r, k in layout():
        st = ImageStat.Stat(im.crop((c * CELL + 5, r * CELL + 5, (c + 1) * CELL - 5, (r + 1) * CELL - 5)))
        rough.append(max(st.stddev))
        if k is None:
            greys.append(st.mean)
        else:
            rows[k] = [v / 255 for v in st.mean]
    spread = max(max(g[i] for g in greys) - min(g[i] for g in greys) for i in range(3))
    with open(out, "w", encoding="ascii") as f:
        f.write(f"LUT_3D_SIZE {N}\n" + "".join("%.6f %.6f %.6f\n" % tuple(x) for x in rows))
    grain = sorted(rough)[len(rough) // 2]
    return {"grey_spread": round(spread, 1), "grain": round(grain, 1)}


if __name__ == "__main__":
    if sys.argv[1:2] == ["make"] and len(sys.argv) == 3:
        make(sys.argv[2])
    elif sys.argv[1:2] == ["read"] and len(sys.argv) == 4:
        r = read(sys.argv[2], sys.argv[3])
        print(r, "| place matters (vignette or gradient?), check the look" if r["grey_spread"] > 6 else "| even all over")
    else:
        raise SystemExit(__doc__)
