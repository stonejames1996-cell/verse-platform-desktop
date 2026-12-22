"""
Quick edits: one-click finishes for a saved clip, made with the FFmpeg the app already ships.

A "recipe" is a plain dict saying what to do with one clip:

    {"start": 4.0, "end": 24.0,      the part of the clip to use (seconds into the clip)
     "moment": 18.5,                 the big moment (seconds into the clip), None if not marked
     "slowmo": True,                 slow down around the moment
     "zoom": True,                   push in on the middle of the screen around the moment
     "slow": {"before": 1.3, "after": 0.3, "speed": 0.5},
                                     optional: how far before and after the moment the slow part runs (seconds)
                                     and how slow (a share of normal speed, one of SPEEDS). Defaults below.
     "vertical": "blur",             "" (as recorded), "blur" or "crop" (9:16)
     "words": [{"text": "he never saw me", "from": 2.0, "to": 4.5, "size": 1.4, "pos": "auto"}],
                                     words on screen, as many as you like (WORDS_MAX). from and to are seconds into
                                     the clip, None for the whole clip. size is a share of the normal size. pos is
                                     "auto", "top", "middle", "bottom" or "custom" (dragged on the video: x and y
                                     are the middle of the words as shares of the picture).
     "caption": "gg",                short for one line of words over the whole clip ("caption_pos" places it)
     "colour": {"contrast": 1.12},   colour correction, only the controls that were moved (see CONTROLS)
     "fade": {"in": 0.5, "out": 0.8, "color": "black"}}
                                     fade in and out in seconds (0 = none), from black or white. A name from FADES
                                     ("smooth") works too. Fades sit at the start and end of the chosen part.
     "sound": {"in": 0.5, "out": 0.8}   the same for the sound, on its own

`plan()` checks a recipe and works out the timings, `graph()` turns the plan into one FFmpeg filter graph
(nothing here runs FFmpeg or touches files except `words_png`). library.ClipLibrary.quick_edit does the rest:
probing, the Clipped by card, encoding and adding the new clip.

No timeline and no preview engine: this is phase 1. The recipe is kept small and readable on purpose,
so a later editor can grow it instead of replacing it.
"""

import hashlib
import os
import sys
import tempfile

SLOW_SPEED = 0.5      # half speed
SLOW_BEFORE = 1.3     # the slow part starts this long before the moment (games report a kill just after it lands)
SLOW_AFTER = 0.3      # ...and ends this long after it
SLOW_LIMITS = {"before": (0.2, 4.0), "after": (0.0, 3.0)}    # what the sliders in the app allow
SPEEDS = [{"key": 0.25, "label": "Quarter speed"}, {"key": 0.5, "label": "Half speed"},
          {"key": 0.75, "label": "Three quarter speed"}]
ZOOM = 1.18           # how far the picture pushes in
ZOOM_RAMP = 0.18      # seconds of clip (not of output) for the push in, and again for the pull back
MIN_PART = 0.25       # a piece shorter than this on either side of the slow part is folded into it
CAPTION_MAX = 120     # letters in one piece of words
WORDS_MAX = 40        # pieces of words in one clip
WORDS_SIZE = {"min": 0.5, "max": 3.0, "step": 0.05, "default": 1.0}
WORDS_LINES = 4       # longer than this and the words are drawn smaller instead of being cut off
WORDS_LINE = 1.307    # height of a line, as a share of the letter size (InterDisplay-Bold's own height times 1.08)


POSITIONS = ("auto", "top", "middle", "bottom", "custom")   # custom = dragged on the video, x and y say where

# Colour correction. The panel in the app is drawn from this list, so a new control is one more line here
# (plus its sum in colour_matrix and its filter in colour_filters).
CONTROLS = [
    {"key": "brightness", "label": "Brightness", "min": -0.3, "max": 0.3, "default": 0.0, "step": 0.01},
    {"key": "contrast", "label": "Contrast", "min": 0.6, "max": 1.6, "default": 1.0, "step": 0.01},
    {"key": "saturation", "label": "Saturation", "min": 0.0, "max": 2.0, "default": 1.0, "step": 0.01},
    {"key": "warmth", "label": "Warmth", "min": -1.0, "max": 1.0, "default": 0.0, "step": 0.01},
]
# Our own picture effects, 0 (off) to 1. Sizes go by the picture's height, so a clip looks the same at any resolution.
# The app's preview draws the same sums (ui/app.js drawLut, drawVignette, drawGrain).
EFFECTS = [
    {"key": "glow", "label": "Glow", "min": 0.0, "max": 1.0, "default": 0.0, "step": 0.01},
    {"key": "vignette", "label": "Vignette", "min": 0.0, "max": 1.0, "default": 0.0, "step": 0.01},
    {"key": "fringe", "label": "Colour split", "min": 0.0, "max": 1.0, "default": 0.0, "step": 0.01},
    {"key": "grain", "label": "Film grain", "min": 0.0, "max": 1.0, "default": 0.0, "step": 0.01},
]
FX = {"glow_from": 0.45,      # only what's brighter than this glows
      "glow_h": 270,          # the glow is worked out on a small copy this high
      "glow_blur": 9.0,       # how far it spreads, in pixels of that small copy
      "glow_gain": 0.9,
      "vig_from": 0.35, "vig_to": 1.05, "vig_dark": 0.85,    # 0 is the middle of the picture, 1 a corner
      "fringe_zoom": 0.004,   # green is this much bigger than blue at full strength, red twice this
      "grain_h": 720, "grain_fps": 24, "grain_noise": 42}    # like film: soft specks that change 24 times a second
# One tap fills the sliders. "original" puts everything back.
LOOKS = [
    {"key": "original", "label": "Original", "values": {}},
    {"key": "clean", "label": "Clean", "values": {"contrast": 1.08, "saturation": 1.10}},
    {"key": "punchy", "label": "Punchy", "values": {"contrast": 1.12, "saturation": 1.30}},
    {"key": "cinematic", "label": "Cinematic", "values": {"contrast": 1.15, "saturation": 0.95, "warmth": 0.25}},
    {"key": "warm", "label": "Warm", "values": {"saturation": 1.05, "warmth": 0.40}},
    {"key": "cold", "label": "Cold", "values": {"contrast": 1.05, "warmth": -0.40}},
    {"key": "night", "label": "Night boost", "values": {"brightness": 0.07, "contrast": 1.05}},
]
# Looks made in a grading program and saved as a LUT (a .cube file in assets/luts: a table saying what every colour
# turns into). A new one is the file plus one line here. The app's preview runs the same table (ui/app.js).
# "fx" is what the look adds on top (EFFECTS); the strength bar turns table and effects down together.
def _look(key, label, **fx):
    return {"key": key, "label": label, "values": {}, "lut": True, "fx": fx}


LOOKS += [
    _look("sensei", "Sensei"),
    _look("ice", "Ice", glow=.35, glow_tint=(.8, .85, 1), vignette=.65),
    _look("violet", "Violet", glow=.35, glow_tint=(.75, .6, 1), vignette=.55),
    _look("refraction", "Refraction", fringe=.65, vignette=.55),
    _look("glass", "Glass", glow=.18, fringe=.15, vignette=.45),
    _look("redmoon", "Red Moon", glow=.85, glow_tint=(1, .22, .15), fringe=.3, vignette=.5),
    _look("midnight", "Midnight", glow=.3, glow_tint=(.7, .9, 1), fringe=.6, vignette=.5),
    _look("shiny", "Shiny", glow=.12, fringe=.3),
    _look("bright", "Bright", glow=.55, glow_tint=(1, .9, .6)),
    _look("memories", "Memories", glow=1, glow_tint=(.95, .9, 1), fringe=.25),
    _look("snow", "Snow", vignette=.12),
    _look("extra", "Extra contrast"),
    _look("eighties", "80s", glow=.4, glow_tint=(1, .7, .9), fringe=.45, vignette=.6, grain=.6),
    _look("deep", "Deep", glow=.35, fringe=1),
]
# name, seconds in, seconds out, colour
FADES = [
    {"key": "none", "label": "No fade", "in": 0.0, "out": 0.0, "color": "black"},
    {"key": "quick", "label": "Quick fade", "in": 0.3, "out": 0.6, "color": "black"},
    {"key": "smooth", "label": "Smooth fade", "in": 0.5, "out": 0.8, "color": "black"},
    {"key": "cinematic", "label": "Slow fade", "in": 0.8, "out": 1.2, "color": "black"},
    {"key": "flash", "label": "White flash", "in": 0.2, "out": 0.2, "color": "white"},
]
# What "brightness of a colour" means depends on how a clip's colours are stored. Our recordings are "601";
# clips from elsewhere are often "709". Only the live preview needs to know (library.probe_matrix tells it).
FADE_MAX = 3.0                    # the longest a fade in or a fade out can be, seconds
# "How much of this look": every colour control is pulled towards (below 1) or pushed past (above 1) its setting.
# The app works the final numbers out before it asks for an edit, so a recipe only ever holds final values.
STRENGTH = {"min": 0.0, "max": 2.0, "default": 1.0, "step": 0.05}
LUMAS = {"601": (0.299, 0.587, 0.114), "709": (0.2126, 0.7152, 0.0722)}
# eq's whole-number sums land one step low on each colour-difference channel whenever saturation is changed;
# on screen that is this small push to red, green and blue (it leans a hair green). Kept so the preview is exact.
SAT_NUDGE = {"601": (-1.402 / 224, (0.344136 + 0.714136) / 224, -1.772 / 224),
             "709": (-1.5748 / 224, (0.1873 + 0.4681) / 224, -1.8556 / 224)}
WARM = 0.16                       # how far full warmth pushes red up and blue down


def options():
    """Everything the app's panel needs to draw itself."""
    return {"controls": CONTROLS, "looks": LOOKS, "effects": EFFECTS, "fx": FX, "fades": FADES, "positions": list(POSITIONS),
            "lumas": LUMAS, "sat_nudge": SAT_NUDGE, "strength": STRENGTH, "fade_max": FADE_MAX,
            "words": {"size": WORDS_SIZE, "max": WORDS_MAX, "letters": CAPTION_MAX, "lines": WORDS_LINES, "line": WORDS_LINE},
            "slow": {"before": SLOW_BEFORE, "after": SLOW_AFTER, "speed": SLOW_SPEED,
                     "limits": SLOW_LIMITS, "speeds": SPEEDS}}


def clean_slow(slow):
    """The slow part's settings: before and after the moment (seconds, inside SLOW_LIMITS) and the speed."""
    out = {"before": SLOW_BEFORE, "after": SLOW_AFTER, "speed": SLOW_SPEED}
    if not isinstance(slow, dict):
        return out
    for k in ("from", "to"):   # or the slow part's own start and end (seconds into the clip), picked by the player
        try:
            out[k] = round(max(0.0, float(slow[k])), 2)
        except (KeyError, TypeError, ValueError):
            pass
    for k, (lo, hi) in SLOW_LIMITS.items():
        try:
            out[k] = round(min(hi, max(lo, float(slow.get(k, out[k])))), 2)
        except (TypeError, ValueError):
            pass
    try:
        sp = float(slow.get("speed", SLOW_SPEED))
        out["speed"] = min((x["key"] for x in SPEEDS), key=lambda x: abs(x - sp))
    except (TypeError, ValueError):
        pass
    return out


def atempo_chain(speed):
    """atempo only goes down to half speed in one step, so slower speeds are made of several steps."""
    steps, left = [], speed
    while left < 0.5 - 1e-9:
        steps.append("atempo=0.5")
        left /= 0.5
    if abs(left - 1.0) > 1e-9:
        steps.append(f"atempo={left:g}")
    return ",".join(steps)


def with_strength(colour, strength=1.0):
    """A colour setting at some strength: each control moved that share of the way from its resting value."""
    out = {}
    for c in CONTROLS:
        if isinstance(colour, dict) and colour.get(c["key"]) is not None:
            v = c["default"] + (float(colour[c["key"]]) - c["default"]) * float(strength)
            out[c["key"]] = min(c["max"], max(c["min"], v))
    return clean_colour(out)


def clean_colour(colour):
    """Only the controls that are away from their default, kept inside their range. {} when nothing is."""
    out = {}
    if not isinstance(colour, dict):
        return out
    for c in CONTROLS:
        try:
            v = float(colour.get(c["key"], c["default"]))
        except (TypeError, ValueError):
            continue
        v = min(c["max"], max(c["min"], v))
        if abs(v - c["default"]) > 0.004:
            out[c["key"]] = round(v, 3)
    return out


def clean_effects(fx, strength=1.0):
    """Only the effects that are on, inside their range, plus the glow's colour when it isn't white. {} for none."""
    out = {}
    if not isinstance(fx, dict):
        return out
    for c in EFFECTS:
        try:
            v = min(c["max"], max(c["min"], float(fx.get(c["key"]) or 0) * strength))
        except (TypeError, ValueError):
            continue
        if v > 0.004:
            out[c["key"]] = round(v, 3)
    tint = fx.get("glow_tint")
    if "glow" in out and isinstance(tint, (list, tuple)) and len(tint) == 3:
        try:
            out["glow_tint"] = [round(min(1.0, max(0.0, float(x))), 3) for x in tint]
        except (TypeError, ValueError):
            pass
    return out


def clean_look(values):
    """A look the player saved: the colour sliders and the effects together."""
    return {**clean_colour(values), **{k: v for k, v in clean_effects(values).items() if k != "glow_tint"}}


def read_cube(path):
    """A .cube file as (size, [(r, g, b), ...]) on 0 to 1 values, red changing fastest."""
    size, rows = 0, []
    with open(path, encoding="utf-8-sig", errors="replace") as f:
        for line in f:
            p = line.split("#")[0].split()
            if not p:
                continue
            if p[0] == "LUT_3D_SIZE":
                size = int(p[1])
            elif p[0] in ("DOMAIN_MIN", "DOMAIN_MAX"):
                if any(abs(float(x) - (p[0] == "DOMAIN_MAX")) > 1e-6 for x in p[1:4]):
                    raise ValueError("only 0 to 1 LUTs are supported")
            elif len(p) == 3 and p[0][0] in "-.0123456789":
                rows.append(tuple(float(x) for x in p))
    if not 2 <= size <= 65 or len(rows) != size ** 3:
        raise ValueError(f"not a 3D LUT ({size}, {len(rows)} rows)")
    return size, rows


def load_lut(key):
    """The table of a LUT look from LOOKS."""
    if not any(x.get("lut") and x["key"] == key for x in LOOKS):
        raise ValueError(f"no LUT look called {key!r}")
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return read_cube(os.path.join(base, "assets", "luts", f"{key}.cube"))


def clean_lut(lut):
    """A LUT look as {"key", "strength"}, None when there's none (or it's turned all the way down)."""
    if not isinstance(lut, dict) or not any(x.get("lut") and x["key"] == lut.get("key") for x in LOOKS):
        return None
    try:
        s = float(lut.get("strength", 1.0))
    except (TypeError, ValueError):
        s = 1.0
    s = round(min(1.0, max(0.0, s)), 2)      # past 100% a table flips colours (faded blue turns red)
    return {"key": lut["key"], "strength": s} if s > 0 else None


def lut_table(size, rows, strength):
    """The table at some strength: every colour moved that share of the way from itself to the look's colour."""
    n, out = size - 1, []
    for i, row in enumerate(rows):
        home = (i % size / n, i // size % size / n, i // size ** 2 / n)
        out.append(tuple(min(1.0, max(0.0, h + (v - h) * strength)) for h, v in zip(home, row)))
    return out


def lut_file(lut):
    """Writes the table at the asked strength to a .cube for FFmpeg and returns its path (kept for next time)."""
    size, rows = load_lut(lut["key"])
    text = f"LUT_3D_SIZE {size}\n" + "".join("%.6f %.6f %.6f\n" % r for r in lut_table(size, rows, lut["strength"]))
    name = hashlib.sha1(text.encode()).hexdigest()[:16]
    folder = os.path.join(tempfile.gettempdir(), "VersePlatform", "luts")
    path = os.path.join(folder, name + ".cube")
    if not os.path.exists(path):
        os.makedirs(folder, exist_ok=True)
        tmp = f"{path}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="ascii") as f:
            f.write(text)
        os.replace(tmp, path)
    return path


def filter_path(path):
    """A file path written so FFmpeg's filter language reads it back as it is (drive colons, apostrophes, spaces)."""
    p = path.replace("\\", "/")
    for special in ("\\':", "\\'[],; "):      # once for the filter's own options, once for the whole graph
        p = "".join("\\" + ch if ch in special else ch for ch in p)
    return p


def picture_graph(lut, fx, width, height, luma, base):
    """A LUT look, the colour split and the glow: (FFmpeg graph, label). They work on red, green and blue, so the
    picture is turned into those and back, both times the way this clip stores its colours (library.probe_matrix)."""
    if not (lut or fx.get("glow") or fx.get("fringe")):
        return "", base
    m = "bt709" if luma == "709" else "bt470bg"
    flags = "flags=accurate_rnd+full_chroma_int+bicubic"
    g = [f"{base}scale=in_color_matrix={m}:{flags},format=gbrp"
         + (f",lut3d=file={filter_path(lut_file(lut))}:interp=tetrahedral" if lut else "") + "[p0]"]
    at = "[p0]"
    if fx.get("fringe"):      # green a hair bigger than blue, red a hair bigger than green
        k = fx["fringe"] * FX["fringe_zoom"]
        g.append(f"{at}split=3[f0][f1][f2];[f0]extractplanes=r[pr];[f1]extractplanes=g[pg];[f2]extractplanes=b[pb]")
        for name, zoom in (("pg", 1 + k), ("pr", 1 + 2 * k)):
            w, h = 2 * round(width * zoom / 2), 2 * round(height * zoom / 2)
            g.append(f"[{name}]scale={w}:{h}:flags=bicubic,crop={width}:{height},setsar=1[{name}z]")
        g.append("[pb]setsar=1[pbz];[pgz][pbz][prz]mergeplanes=map0s=0:map0p=0:map1s=1:map1p=0:map2s=2:map2p=0:format=gbrp,setsar=1[p1]")
        at = "[p1]"
    if fx.get("glow"):
        t, gain, tint = FX["glow_from"], fx["glow"] * FX["glow_gain"], fx.get("glow_tint") or (1, 1, 1)
        h = FX["glow_h"]
        w = 2 * round(width * h / height / 2)
        part = ":".join(f"{c}='clip((val/maxval-{t})/{1 - t:.3f}\\,0\\,1)*maxval*{gain * v:.4f}'" for c, v in zip("rgb", tint))
        g.append(f"{at}split=2[ga][gb];[gb]scale={w}:{h}:flags=area,format=gbrp16le,lutrgb={part},"
                 f"gblur=sigma={FX['glow_blur']}:steps=2,scale={width}:{height}:flags=bilinear,format=gbrp[gc];"
                 "[ga][gc]blend=all_mode=screen[p2]")
        at = "[p2]"
    g.append(f"{at}scale=out_color_matrix={m}:out_range=tv:{flags},format=yuv420p[pv]")
    return ";".join(g), "[pv]"


def vignette_at(x, y, amount):
    """How much darker (0 to 1) a spot gets. x and y go from -1 to 1 across the picture."""
    d = min(1.0, max(0.0, (((x * x + y * y) / 2) ** 0.5 - FX["vig_from"]) / (FX["vig_to"] - FX["vig_from"])))
    return amount * FX["vig_dark"] * d * d * (3 - 2 * d)


def vignette_png(width, height, amount):
    """A black picture that's see-through in the middle, laid over the finished frame."""
    folder = os.path.join(tempfile.gettempdir(), "VersePlatform", "luts")
    path = os.path.join(folder, f"vignette_{width}x{height}_{round(amount * 1000)}.png")
    if not os.path.exists(path):
        from PIL import Image
        os.makedirs(folder, exist_ok=True)
        w, h = 160, 90
        small = Image.new("F", (w, h))
        small.putdata([255 * vignette_at((i % w + 0.5) / w * 2 - 1, (i // w + 0.5) / h * 2 - 1, amount) for i in range(w * h)])
        full = small.resize((width, height), Image.BICUBIC).convert("L")
        im = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        im.putalpha(full)
        tmp = f"{path}.{os.getpid()}.tmp"
        im.save(tmp, "PNG")
        os.replace(tmp, path)
    return path


def grain_graph(amount, width, height, base):
    """Film grain: a grey picture full of noise, mixed in so the middle tones show it and black and white don't."""
    h = min(height, width) * FX["grain_h"] // 1080
    w, h = 2 * round(width * h / min(height, width) / 2), 2 * round(height * h / min(height, width) / 2)
    return (f"color=c=gray:s={w}x{h}:r={FX['grain_fps']},format=yuv420p,lutyuv=y=128,"
            f"noise=c0s={max(1, round(amount * FX['grain_noise']))}:c0f=t,scale={width}:{height}:flags=bilinear[gn];"
            f"{base}format=yuv420p[gv];[gv][gn]blend=c0_mode=overlay:c1_mode=normal:c2_mode=normal:shortest=1[gr]", "[gr]")


def warmth_gains(w):
    """Red, green, blue multipliers for a warmth of -1 (cold) to 1 (warm), keeping overall brightness."""
    r, g, b = 1 + WARM * w, 1.0, 1 - WARM * w
    k = 0.2126 * r + 0.7152 * g + 0.0722 * b
    return r / k, g / k, b / k


def colour_matrix(colour, luma="601"):
    """What the filters below do to a colour, as 3 rows of (red, green, blue, add) on 0 to 1 values.
    The app's live preview uses the same sums (ui/app.js colourMatrix), so what you see is what gets made."""
    LUMA = LUMAS.get(luma, LUMAS["601"])
    c = clean_colour(colour)
    b, k, s, w = c.get("brightness", 0.0), c.get("contrast", 1.0), c.get("saturation", 1.0), c.get("warmth", 0.0)
    # eq works on TV-range brightness codes (16 to 235) with whole-number sums: new = k * (old - 128) + 127,
    # plus brightness in steps of a hundredth. Untouched when contrast and brightness are both at rest.
    add = 0.0
    if "brightness" in c or "contrast" in c:
        codes = (int(100 * b + 100 + 1e-9) * 511) // 200 - 255
        add = (111 - 112 * k + codes) / 219
    nudge = SAT_NUDGE.get(luma, SAT_NUDGE["601"]) if "saturation" in c else (0.0, 0.0, 0.0)
    rows = []
    for i, gain in enumerate(warmth_gains(w)):
        row = [(s if i == j else 0.0) + (k - s) * LUMA[j] for j in range(3)]
        rows.append([x * gain for x in row] + [(add + nudge[i]) * gain])
    return rows


def colour_filters(colour):
    """The FFmpeg filters for a colour setting, defaults left out. Brightness, contrast and saturation are
    one eq filter (works on the video as it is, costs next to nothing). Warmth needs the picture turned
    into red/green/blue and back, which about doubles the time an edit takes on the processor."""
    c = clean_colour(colour)
    out = []
    eq = [f"{k}={c[k]:g}" for k in ("brightness", "contrast", "saturation") if k in c]
    if eq:
        out.append("eq=" + ":".join(eq))
    if "warmth" in c:
        r, g, b = warmth_gains(c["warmth"])
        out.append(f"colorchannelmixer=rr={r:.4f}:gg={g:.4f}:bb={b:.4f}")
    return out


def clean_fade(fade):
    """A fade as {"in": seconds, "out": seconds, "color": "black" or "white"}. Takes that, or a name from FADES."""
    if isinstance(fade, str):
        fade = next((f for f in FADES if f["key"] == fade), None)
    out = {"in": 0.0, "out": 0.0, "color": "black"}
    if not isinstance(fade, dict):
        return out
    for k in ("in", "out"):
        try:
            out[k] = round(min(FADE_MAX, max(0.0, float(fade.get(k) or 0))), 2)
        except (TypeError, ValueError):
            pass
    if fade.get("color") == "white":
        out["color"] = "white"
    return out


class RecipeError(Exception):
    """Something about the request can't be done; the text is shown to the person."""


def clean_caption(text):
    """One line, no emoji (the bundled font has none, they'd come out as empty boxes)."""
    out = []
    for ch in " ".join(str(text or "").split()):
        o = ord(ch)
        if o > 0xFFFF or 0x2600 <= o <= 0x27BF or o in (0xFE0F, 0x200D) or 0x2190 <= o <= 0x21FF or o < 32:
            continue
        out.append(ch)
    return " ".join("".join(out).split())[:CAPTION_MAX]


def _num(x, default=None):
    try:
        x = float(x)
    except (TypeError, ValueError):
        return default
    return x if x == x and abs(x) < 1e9 else default


def clean_words(recipe):
    """The pieces of words in a recipe, checked: [{text, from, to, size, pos, x, y}]. Empty ones are left out."""
    raw = recipe.get("words")
    raw = list(raw) if isinstance(raw, (list, tuple)) else []
    if recipe.get("caption"):
        raw.append({"text": recipe["caption"], "pos": recipe.get("caption_pos")})
    out = []
    for w in raw:
        if not isinstance(w, dict):
            continue
        text = clean_caption(w.get("text"))
        if not text:
            continue
        a, b = _num(w.get("from")), _num(w.get("to"))
        if a is None or b is None or b <= a:
            a = b = None
        x, y = _num(w.get("x")), _num(w.get("y"))
        pos = w.get("pos") if w.get("pos") in POSITIONS else "auto"
        if pos == "custom" and y is None:
            pos = "auto"
        size = min(WORDS_SIZE["max"], max(WORDS_SIZE["min"], _num(w.get("size"), 1.0)))
        out.append({"text": text, "from": a, "to": b, "size": size, "pos": pos,
                    "x": min(1.0, max(0.0, 0.5 if x is None else x)) if pos == "custom" else 0.5,
                    "y": min(1.0, max(0.0, y)) if pos == "custom" else None})
    return out[:WORDS_MAX]


def plan(recipe, duration):
    """Checks the recipe against the clip's length. Returns a dict with everything in seconds from the
    start of the chosen part: length, moment, the slow part (a, b), the output length, where the moment
    lands in the output, plus the cleaned options."""
    r = dict(recipe or {})
    duration = float(duration or 0)
    start = max(0.0, float(r.get("start") or 0))
    end = float(r.get("end") or duration)
    if duration:
        end = min(end, duration)
    if end - start < 1:
        raise RecipeError("Pick at least 1 second of the clip")
    length = end - start
    slowmo, zoom = bool(r.get("slowmo")), bool(r.get("zoom"))
    vertical = r.get("vertical") if r.get("vertical") in ("blur", "crop") else ""
    asked = clean_words(r)
    words = [w for w in asked if w["from"] is None or (w["to"] > start + 0.05 and w["from"] < end - 0.05)]
    lut = clean_lut(r.get("lut"))
    colour = {} if lut else clean_colour(r.get("colour"))     # a LUT look is a whole look, never on top of the sliders
    effects = clean_effects(r.get("effects"))
    fade, sound = clean_fade(r.get("fade")), clean_fade(r.get("sound"))      # the picture and the sound fade on their own
    if not (slowmo or zoom or vertical or words or colour or lut or effects or fade["in"] or fade["out"] or sound["in"] or sound["out"] or r.get("card")):
        if asked:
            raise RecipeError("Your words aren't inside the part you picked. Move them on the bar under the trim bar")
        raise RecipeError("Nothing to do yet: add words, a colour look or a fade, or pick an edit")
    moment = r.get("moment")
    slow = clean_slow(r.get("slow"))
    a = b = None
    if moment is not None:
        moment = float(moment) - start
        if moment < 0 or moment > length:
            moment = None if "from" in slow else moment
    if (slowmo or zoom) and "from" in slow and "to" in slow:   # the player picked the slow part's start and end
        a, b = max(0.0, slow["from"] - start), min(length, slow["to"] - start)
        if b - a < 0.2:
            raise RecipeError("The slow-mo part isn't inside the part you picked. Drag it on the trim bar")
        if a < MIN_PART:
            a = 0.0
        if length - b < MIN_PART:
            b = length
    elif slowmo or zoom:
        if moment is None:
            raise RecipeError("Pick where the slow-mo starts and ends first")
        if moment < 0 or moment > length:
            raise RecipeError("The slow-mo part isn't inside the part you picked. Drag it on the trim bar")
        a, b = max(0.0, moment - slow["before"]), min(length, moment + slow["after"])
        if a < MIN_PART:
            a = 0.0
        if length - b < MIN_PART:
            b = length
    elif moment is not None and (moment < 0 or moment > length):
        moment = None
    speed = slow["speed"] if slowmo else 1.0
    out_len, moment_out = length, moment
    if a is not None:
        out_len = length + (b - a) * (1 / speed - 1)
        if moment is not None:   # where the moment lands once the slow part is stretched
            moment_out = moment if moment <= a else a + (min(moment, b) - a) / speed + max(0.0, moment - b)
    timing = {"a": a, "b": b, "speed": speed}
    for w in words:       # when each piece shows in the finished clip (None = all the way through)
        whole = w["from"] is None
        w["t0"] = None if whole else out_time(timing, max(0.0, w["from"] - start))
        w["t1"] = None if whole else out_time(timing, min(length, w["to"] - start))
    # fades never eat more than a third of a short clip each
    fade_in, fade_out = min(fade["in"], out_len / 3), min(fade["out"], out_len / 3)
    sound_in, sound_out = min(sound["in"], out_len / 3), min(sound["out"], out_len / 3)
    return {"start": start, "end": end, "length": length, "moment": moment, "a": a, "b": b, "speed": speed,
            "slowmo": slowmo, "zoom": zoom, "slow": slow if slowmo else None, "vertical": vertical, "words": words,
            "colour": colour, "lut": lut, "effects": effects,
            "fade": {"in": round(fade_in, 2), "out": round(fade_out, 2), "color": fade["color"]} if (fade_in or fade_out) else "",
            "fade_in": fade_in, "fade_out": fade_out, "fade_color": fade["color"],
            "sound": {"in": round(sound_in, 2), "out": round(sound_out, 2)} if (sound_in or sound_out) else "",
            "sound_in": sound_in, "sound_out": sound_out,
            "out_len": out_len, "moment_out": moment_out}


def out_time(p, t):
    """Where t (seconds from the start of the chosen part) lands in the finished clip."""
    a, b = p["a"], p["b"]
    if a is None or t <= a:
        return t
    return a + (min(t, b) - a) / p["speed"] + max(0.0, t - b)


def fade_filters(p):
    """(video filters, sound filters) for the plan's fades, to go last so a fade reaches true black."""
    v, a = [], []
    if p["fade_in"] > 0:
        v.append(f"fade=t=in:st=0:d={p['fade_in']:.3f}:color={p['fade_color']}")
    if p["fade_out"] > 0:
        st = max(0.0, p["out_len"] - p["fade_out"])
        v.append(f"fade=t=out:st={st:.3f}:d={p['fade_out']:.3f}:color={p['fade_color']}")
    if p["sound_in"] > 0:
        a.append(f"afade=t=in:st=0:d={p['sound_in']:.3f}")
    if p["sound_out"] > 0:
        a.append(f"afade=t=out:st={max(0.0, p['out_len'] - p['sound_out']):.3f}:d={p['sound_out']:.3f}")
    return v, a


def _zoom_filter(p, width, height, fps):
    """Pushes in on the middle of the picture across the slow part, eased at both ends. zoompan keeps the
    frame size fixed, which every FFmpeg handles the same way (a scale that changes size per frame doesn't)."""
    frames = max(2, int(round((p["b"] - p["a"]) * fps)))
    ramp = max(1, min(frames // 2, int(round(ZOOM_RAMP * fps))))
    z = f"1+{ZOOM - 1:.3f}*min(1,on/{ramp})*min(1,({frames - 1}-on)/{ramp})"
    ax, ay = p.get("zoom_at") or (0.5, 0.5)
    return (f"zoompan=z='{z}':x='{ax:.4f}*(iw-iw/zoom)':y='{ay:.4f}*(ih-ih/zoom)':d=1:s={width}x{height}:fps={fps:g}")


def zoom_at(cards, margin=0.02):
    """The spot the zoom pushes in on, as shares of the picture. The middle, unless one of Verse's own cards
    is on screen during the zoom: then just far enough towards it that the card isn't pushed off the edge.
    cards: [{x, y, w, h}] in shares of the picture."""
    out = []
    for at, size in (("x", "w"), ("y", "h")):
        low, high = 0.0, 1.0
        for c in cards:
            m = min(margin, max(0.0, c[at]), max(0.0, 1 - c[at] - c[size]))
            high = min(high, (c[at] * ZOOM - m) / (ZOOM - 1))
            low = max(low, ((c[at] + c[size]) * ZOOM - (1 - m)) / (ZOOM - 1))
        spot = (low + high) / 2 if low > high else min(max(0.5, low), high)
        out.append(min(1.0, max(0.0, spot)))
    return tuple(out)


def graph(p, width, height, fps, audio=None):
    """The time part of the filter graph: slow motion and zoom around the moment.
    audio: the sound track number to carry through, or None when the clip has no sound.
    Returns (graph text, video label, audio label). With nothing to do in time, the graph is "" and the
    labels are the plain inputs ("0:v:0" and "0:a:N")."""
    a_in = None if audio is None else f"0:a:{audio}"
    if p["a"] is None:
        return "", "0:v:0", a_in
    a, b, speed, length = p["a"], p["b"], p["speed"], p["length"]
    pieces = []                       # (trim args, is the slow part)
    if a > 0:
        pieces.append((f"0:{a:.3f}", False))
    pieces.append((f"{a:.3f}:{b:.3f}", True))
    if b < length:
        pieces.append((f"start={b:.3f}", False))
    n = len(pieces)
    v, s = [], []
    v.append("[0:v:0]" + (f"split={n}" + "".join(f"[vi{i}]" for i in range(n)) if n > 1 else "null[vi0]"))
    for i, (cut, slow) in enumerate(pieces):
        chain = f"[vi{i}]trim={cut},setpts=PTS-STARTPTS"
        if slow:
            if p["zoom"]:
                chain += "," + _zoom_filter(p, width, height, fps)
            if speed != 1.0:
                chain += f",setpts=PTS/{speed:g}"
        v.append(chain + f"[vp{i}]")
    joined = "".join(f"[vp{i}]" for i in range(n))
    # fps at the end makes the frame rate steady again after the slow part
    v.append(joined + (f"concat=n={n}:v=1:a=0," if n > 1 else "") + f"fps={fps:g}[tv]")
    if a_in is None:
        return ";".join(v), "[tv]", None
    if speed == 1.0:                  # zoom only: the sound isn't touched
        return ";".join(v), "[tv]", a_in
    s.append(f"[{a_in}]" + (f"asplit={n}" + "".join(f"[ai{i}]" for i in range(n)) if n > 1 else "anull[ai0]"))
    for i, (cut, slow) in enumerate(pieces):
        chain = f"[ai{i}]atrim={cut},asetpts=PTS-STARTPTS"
        if slow:
            chain += "," + atempo_chain(speed)      # slower, same pitch
        s.append(chain + f"[ap{i}]")
    joined = "".join(f"[ap{i}]" for i in range(n))
    s.append(joined + (f"concat=n={n}:v=0:a=1[ta]" if n > 1 else "anull[ta]"))
    return ";".join(v + s), "[tv]", "[ta]"


def layer_graph(p, width, height, fps, base, name):
    """The time part of graph() for one more picture layer (the untouched cards), so it stays in step with
    the clip through slow-mo and zoom. Labels start with "name"."""
    if p["a"] is None:
        return "", base
    g = graph(p, width, height, fps)[0].replace("[0:v:0]", base)
    for label in ("vi", "vp", "tv"):
        g = g.replace(f"[{label}", f"[{name}{label}")
    return g, f"[{name}tv]"


def vertical_graph(mode, base):
    """9:16 from whatever shape came in. Same look as the app's vertical copies. Returns (graph, label)."""
    if mode == "blur":
        return (f"{base}split=2[b1][b2];[b1]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,"
                "boxblur=24:3,eq=brightness=-0.08[bg];[b2]scale=1080:-2[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2[vv]", "[vv]")
    if mode == "crop":
        return f"{base}scale=-2:1920,crop=1080:1920[vv]", "[vv]"
    return "", base


# ---------------------------------------------------------------- the words' pictures
def words_layout(text, frame_w, frame_h, vertical, scale, measure):
    """How a piece of words is set: (letter size, lines, line height, edge, padding, width, height), in pixels of
    the finished clip. measure(line, size) gives a line's width. Words that wouldn't fit are drawn smaller, never
    cut off. ui/app.js wordsLayout does the same sums for the preview: keep both in step."""
    size = max(26, round((frame_w if vertical else frame_h * 16 / 9) / 1920 * (84 if vertical else 60))) * scale
    max_w = frame_w * min(0.92, (0.86 if vertical else 0.7) * max(1.0, scale))
    while True:
        size = max(10, int(size + 0.5))
        stroke = max(2, size // 9)
        pad = stroke + size // 3
        room = min(max_w, frame_w - 2 * pad)
        lines, line = [], ""
        for word in text.split(" "):
            test = (line + " " + word).strip()
            if not line or measure(test, size) <= room:
                line = test
            else:
                lines.append(line)
                line = word
        lines.append(line)
        widest = max(measure(l, size) for l in lines)
        line_h = int(size * WORDS_LINE + 0.5)
        if size <= 10 or (widest <= room - 1 and len(lines) <= WORDS_LINES and line_h * len(lines) <= frame_h * 0.6):
            break
        size *= 0.94
    return size, lines, line_h, stroke, pad, int(widest + 0.999) + pad * 2, line_h * len(lines) + pad * 2


def words_spot(w, h, frame_w, frame_h, vertical="", src_w=16, src_h=9, pos="auto", cx=0.5, cy=None):
    """Where a w x h piece of words goes: (x, y) of its top left corner.
    pos "auto" picks the best spot: as recorded that's low in the middle, above where games keep their
    ability bar; vertical with blurred background, the blurred band just above the picture; vertical crop,
    the lower third, clear of the buttons TikTok and Shorts put at the bottom. "top", "middle" and "bottom"
    put it there instead (top sits under the Clipped by card, never on it). "custom" = where it was dragged."""
    fg_h = frame_w * src_h / max(1, src_w)            # height of the picture inside a blurred vertical
    band = (frame_h - fg_h) / 2                       # ...and of the blurred band above and below it
    roomy = vertical == "blur" and band >= h + frame_h * 0.12
    x = (frame_w - w) / 2
    if pos == "custom" and cy is not None:
        x = max(0, min(frame_w * cx - w / 2, frame_w - w)) if w < frame_w else x
        return int(x), int(max(0, min(frame_h * cy - h / 2, frame_h - h)))
    if pos == "middle":
        y = (frame_h - h) / 2
    elif pos == "top":
        if vertical == "blur":
            y = band - h - frame_h * 0.012 if roomy else frame_h * 0.14
        else:
            y = frame_h * (0.14 if vertical else 0.16)
    elif pos == "bottom" and vertical == "blur":
        y = band + fg_h + frame_h * 0.012 if roomy else frame_h * 0.72 - h
    elif pos == "auto" and vertical == "blur" and roomy:
        y = band - h - frame_h * 0.012
    else:                                # above the ability bar most games keep at the bottom
        y = frame_h * (0.72 if vertical else 0.84) - h
    return int(x), int(max(frame_h * 0.10, min(y, frame_h - h)))


def words_png(text, frame_w, frame_h, vertical="", src_w=16, src_h=9, pos="auto", cx=0.5, cy=None, scale=1.0):
    """Draws a piece of words once (bold white with a dark edge, so it reads on any game) and says where it goes.
    Returns (png path, x, y) for a frame of frame_w x frame_h."""
    from PIL import Image, ImageDraw, ImageFilter
    import watermark
    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    fonts = {}

    def font_at(size):
        if size not in fonts:
            fonts[size] = watermark._font("InterDisplay-Bold.otf", size)
        return fonts[size]

    def measure(line, size):
        return probe.textlength(line, font=font_at(size))
    size, lines, line_h, stroke, pad, w, h = words_layout(text, frame_w, frame_h, vertical, scale, measure)
    font = font_at(size)
    shadow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow)
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    for i, l in enumerate(lines):
        x = (w - measure(l, size)) / 2
        y = pad + i * line_h
        sd.text((x, y + size // 14), l, font=font, fill=(0, 0, 0, 170), stroke_width=stroke, stroke_fill=(0, 0, 0, 170))
        d.text((x, y), l, font=font, fill=(255, 255, 255, 255), stroke_width=stroke, stroke_fill=(8, 8, 10, 255))
    out = shadow.filter(ImageFilter.GaussianBlur(max(2, size // 8)))
    out.alpha_composite(img)
    x, y = words_spot(w, h, frame_w, frame_h, vertical, src_w, src_h, pos, cx, cy)
    key = hashlib.sha1(f"{text}|{frame_w}x{frame_h}|{vertical}|{scale:g}".encode("utf-8")).hexdigest()[:12]
    folder = os.path.join(tempfile.gettempdir(), "VersePlatformWatermark")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, f"words_{key}.png")
    out.save(path)
    return path, x, y
