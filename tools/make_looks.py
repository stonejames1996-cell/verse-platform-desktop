#!/usr/bin/env python3
"""Verse's own looks: turns the short recipes below into the .cube files in assets/luts.

    python tools/make_looks.py

Each recipe is a small grade written for game footage, on display values from 0 to 1:
  gain       brightness, times this           lift     raises (or sinks) the blacks by this
  contrast   0 is none, 1 is a strong S curve around `pivot`
  sat        colourfulness, 1 as it was
  bleach     mixes a hard black and white copy over the picture: silvery, less colour, more punch
  low, mid, high  a colour pushed into the shadows / middle / highlights, as (red, green, blue) added or taken
  top        the brightest white there is              mute_green  greens turned towards grey
  duo        (dark colour, light colour, share): the picture rebuilt from two colours
Neither the names of the steps nor the sums come from another program. The effects a look uses on top (glow,
vignette, colour split, grain) are in finishes.LOOKS.
"""
import os

import numpy as np

N = 33
W = np.array([0.2126, 0.7152, 0.0722])

RECIPES = {
    # icy: colours half gone, navy in the dark parts, lights a cold white
    "ice": dict(contrast=.55, sat=.42, low=(.01, .0, .10), high=(-.03, -.01, .05), gain=1.08),
    # two colours only: deep indigo shadows and cream lights
    "violet": dict(contrast=.50, duo=((.045, .015, .22), (1.0, .93, .82), .92), gain=1.12),
    # maroon blacks against lilac whites
    "refraction": dict(contrast=.55, sat=1.10, low=(.135, -.025, .0), high=(-.02, .0, .07), gain=1.06),
    # clean and calm: teal comes forward, whites go soft grey, corners navy
    "glass": dict(contrast=.40, sat=1.10, low=(-.02, .005, .075), high=(-.015, .02, .02), top=.93, lift=.01, gain=1.10),
    # red in every shadow, greens pushed to grey
    "redmoon": dict(contrast=.45, sat=.90, mute_green=.65, low=(.21, -.03, -.02), high=(.05, -.02, -.03), gain=1.06),
    # indigo shadows, lights that lean yellow and green
    "midnight": dict(contrast=.72, sat=1.18, low=(.015, -.01, .19), high=(.02, .055, -.05), gain=1.12),
    # glossy: true blacks, blue middle tones, cream lights
    "shiny": dict(contrast=1.0, sat=1.22, low=(-.03, -.01, .01), mid=(-.03, -.005, .06), high=(.03, .025, -.04), gain=1.18),
    # late sun: golden lights, brown shadows
    "bright": dict(contrast=.45, sat=1.15, low=(.03, .012, -.02), mid=(.02, .01, -.02), high=(.08, .055, -.10), gain=1.16),
    # a memory: milky lilac shadows, warm lights that bloom (the glow does the rest)
    "memories": dict(contrast=.05, sat=.92, low=(.045, .03, .115), high=(.05, .03, -.04), lift=.075, gain=1.02),
    # pale and quiet: whites stay under a ceiling, colours thin, a cold breath over the middle
    "snow": dict(contrast=.10, sat=.58, low=(.0, .01, .02), mid=(-.02, .012, .035), top=.84, lift=.045, gain=1.16),
    # as hard as it gets while faces still read
    "extra": dict(contrast=1.25, sat=1.14, low=(.0, .0, -.005), high=(.015, .008, -.01), gain=1.08),
    # a worn tape: dim pink lights, brown shadows, magenta over everything
    "eighties": dict(contrast=.15, sat=1.0, low=(.075, .015, .03), mid=(.07, -.01, -.03), high=(.04, -.05, -.05), top=.86, lift=.04, gain=.98),
    # bleached film: silver, hard, lights blown out, a warm brown in the darks
    "deep": dict(contrast=.70, sat=.62, bleach=.45, low=(.030, .012, -.005), high=(.0, -.012, -.02), gain=1.06),
}


def s_curve(x, amount, pivot=0.42):
    """An S that keeps black, white and the pivot where they are."""
    g = 1 + amount
    lo = pivot * (np.clip(x, 0, None) / pivot) ** g
    hi = 1 - (1 - pivot) * (np.clip(1 - x, 0, None) / (1 - pivot)) ** g
    return np.where(x < pivot, lo, hi)


def luma(x):
    return (x @ W)[..., None]


def grade(x, r):
    x = x * r.get("gain", 1.0)
    x = x / (1 + np.clip(x - .85, 0, None) * .6)             # lights roll off instead of clipping
    x = np.clip(x, 0, 1)
    y = luma(x)
    x = x + (s_curve(y, r.get("contrast", 0)) - y) * .5 + (s_curve(x, r.get("contrast", 0)) - x) * .5
    if r.get("bleach"):
        y = luma(x)
        hard = np.where(y < .5, 2 * x * y, 1 - 2 * (1 - x) * (1 - y))
        x = x + (hard - x) * r["bleach"]
        x = luma(x) + (x - luma(x)) * (1 - .45 * r["bleach"])
    y = luma(x)
    x = y + (x - y) * r.get("sat", 1.0)
    y = np.clip(luma(x), 0, 1)
    if r.get("mute_green"):          # how much greener than the other two a colour is, taken back
        over = np.clip(x[:, 1:2] - np.maximum(x[:, 0:1], x[:, 2:3] * .75), 0, None) * r["mute_green"]
        x = x + over * np.array([1.0, -.35, .35])
    if r.get("duo"):
        dark, light, share = r["duo"]
        two = np.array(dark) * (1 - y) + np.array(light) * y
        x = x + (two - x) * share
    low, high = (1 - y) ** 2.2, y ** 1.6 * (1 - .55 * y ** 6)        # pure white stays nearly white
    mid = 4 * y * (1 - y)
    for part, name in ((low, "low"), (mid, "mid"), (high, "high")):
        x = x + part * np.array(r.get(name, (0, 0, 0)))
    lift, top = r.get("lift", 0), r.get("top", 1.0)
    return np.clip(lift + x * (top - lift), 0, 1)


def grid(n=N):
    a = np.linspace(0, 1, n)
    b, g, r = np.meshgrid(a, a, a, indexing="ij")
    return np.stack([r, g, b], -1).reshape(-1, 3)


if __name__ == "__main__":
    folder = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets", "luts")
    for name, r in RECIPES.items():
        with open(os.path.join(folder, name + ".cube"), "w", encoding="ascii") as f:
            f.write(f'TITLE "Verse {name}"\nLUT_3D_SIZE {N}\n' + "".join("%.5f %.5f %.5f\n" % tuple(v) for v in grade(grid(), r)))
        print("wrote", name)
