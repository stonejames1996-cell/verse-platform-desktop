"""
Quick edits: one-click finishes for a saved clip, made with the FFmpeg the app already ships.

A "recipe" is a plain dict saying what to do with one clip:

    {"start": 4.0, "end": 24.0,      the part of the clip to use (seconds into the clip)
     "moment": 18.5,                 the big moment (seconds into the clip), None if not marked
     "slowmo": True,                 slow down around the moment
     "zoom": True,                   push in on the middle of the screen around the moment
     "vertical": "blur",             "" (as recorded), "blur" or "crop" (9:16)
     "caption": "he never saw me"}   words on screen for the whole clip, "" for none

`plan()` checks a recipe and works out the timings, `graph()` turns the plan into one FFmpeg filter graph
(nothing here runs FFmpeg or touches files except `caption_png`). library.ClipLibrary.quick_edit does the rest:
probing, the Clipped by card, encoding and adding the new clip.

No timeline and no preview engine: this is phase 1. The recipe is kept small and readable on purpose,
so a later editor can grow it instead of replacing it.
"""

import hashlib
import os
import tempfile

SLOW_SPEED = 0.5      # half speed
SLOW_BEFORE = 1.3     # the slow part starts this long before the moment (games report a kill just after it lands)
SLOW_AFTER = 0.3      # ...and ends this long after it
ZOOM = 1.18           # how far the picture pushes in
ZOOM_RAMP = 0.18      # seconds of clip (not of output) for the push in, and again for the pull back
MIN_PART = 0.25       # a piece shorter than this on either side of the slow part is folded into it
CAPTION_MAX = 80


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
    caption = clean_caption(r.get("caption"))
    if not (slowmo or zoom or vertical or caption):
        raise RecipeError("Nothing to do: pick an edit or type a caption")
    moment = r.get("moment")
    a = b = None
    if slowmo or zoom:
        if moment is None:
            raise RecipeError("Mark the big moment first: pause the video on it and press Mark the big moment")
        moment = float(moment) - start
        if moment < 0 or moment > length:
            raise RecipeError("The big moment isn't inside the part you picked. Move the ends or mark it again")
        a, b = max(0.0, moment - SLOW_BEFORE), min(length, moment + SLOW_AFTER)
        if a < MIN_PART:
            a = 0.0
        if length - b < MIN_PART:
            b = length
    elif moment is not None:
        moment = float(moment) - start
        if moment < 0 or moment > length:
            moment = None
    speed = SLOW_SPEED if slowmo else 1.0
    out_len, moment_out = length, moment
    if a is not None:
        out_len = length + (b - a) * (1 / speed - 1)
        moment_out = a + (moment - a) / speed
    return {"start": start, "end": end, "length": length, "moment": moment, "a": a, "b": b, "speed": speed,
            "slowmo": slowmo, "zoom": zoom, "vertical": vertical, "caption": caption,
            "out_len": out_len, "moment_out": moment_out}


def _zoom_filter(p, width, height, fps):
    """Pushes in on the middle of the picture across the slow part, eased at both ends. zoompan keeps the
    frame size fixed, which every FFmpeg handles the same way (a scale that changes size per frame doesn't)."""
    frames = max(2, int(round((p["b"] - p["a"]) * fps)))
    ramp = max(1, min(frames // 2, int(round(ZOOM_RAMP * fps))))
    z = f"1+{ZOOM - 1:.3f}*min(1,on/{ramp})*min(1,({frames - 1}-on)/{ramp})"
    return (f"zoompan=z='{z}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:s={width}x{height}:fps={fps:g}")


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
            chain += f",atempo={speed:g}"      # slower, same pitch
        s.append(chain + f"[ap{i}]")
    joined = "".join(f"[ap{i}]" for i in range(n))
    s.append(joined + (f"concat=n={n}:v=0:a=1[ta]" if n > 1 else "anull[ta]"))
    return ";".join(v + s), "[tv]", "[ta]"


def vertical_graph(mode, base):
    """9:16 from whatever shape came in. Same look as the app's vertical copies. Returns (graph, label)."""
    if mode == "blur":
        return (f"{base}split=2[b1][b2];[b1]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,"
                "boxblur=24:3,eq=brightness=-0.08[bg];[b2]scale=1080:-2[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2[vv]", "[vv]")
    if mode == "crop":
        return f"{base}scale=-2:1920,crop=1080:1920[vv]", "[vv]"
    return "", base


# ---------------------------------------------------------------- caption picture
def _wrap(draw, text, font, max_w, max_lines=3):
    lines, line = [], ""
    for word in text.split(" "):
        test = (line + " " + word).strip()
        if draw.textlength(test, font=font) <= max_w or not line:
            line = test
        else:
            lines.append(line)
            line = word
    if line:
        lines.append(line)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        while lines[-1] and draw.textlength(lines[-1] + "...", font=font) > max_w:
            lines[-1] = lines[-1][:-1]
        lines[-1] = lines[-1].rstrip() + "..."
    return lines


def caption_png(text, frame_w, frame_h, vertical="", src_w=16, src_h=9):
    """Draws the caption once (bold white with a dark edge, so it reads on any game) and says where it goes.
    Returns (png path, x, y) for a frame of frame_w x frame_h.
    As recorded: low in the middle, above where games keep their ability bar. Vertical with blurred background: in the blurred band just above the
    picture. Vertical crop: lower third, clear of the buttons TikTok and Shorts put at the bottom."""
    from PIL import Image, ImageDraw, ImageFilter
    import watermark
    size = max(26, int(round((frame_w if vertical else frame_h * 16 / 9) / 1920 * (84 if vertical else 60))))
    font = watermark._font("InterDisplay-Bold.otf", size)
    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    lines = _wrap(probe, text, font, frame_w * (0.86 if vertical else 0.7))
    stroke = max(2, size // 9)
    asc, desc = font.getmetrics()
    line_h = int((asc + desc) * 1.08)
    pad = stroke + size // 3
    w = int(max(probe.textlength(l, font=font) for l in lines)) + pad * 2
    h = line_h * len(lines) + pad * 2
    shadow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow)
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    for i, l in enumerate(lines):
        x = (w - probe.textlength(l, font=font)) / 2
        y = pad + i * line_h
        sd.text((x, y + size // 14), l, font=font, fill=(0, 0, 0, 170), stroke_width=stroke, stroke_fill=(0, 0, 0, 170))
        d.text((x, y), l, font=font, fill=(255, 255, 255, 255), stroke_width=stroke, stroke_fill=(8, 8, 10, 255))
    out = shadow.filter(ImageFilter.GaussianBlur(max(2, size // 8)))
    out.alpha_composite(img)
    x = (frame_w - w) // 2
    if vertical == "blur":
        fg_h = frame_w * src_h / max(1, src_w)
        band = (frame_h - fg_h) / 2
        y = int(band - h - frame_h * 0.012) if band >= h + frame_h * 0.12 else int(frame_h * 0.72 - h)
        y = max(int(frame_h * 0.10), y)
    elif vertical == "crop":
        y = int(frame_h * 0.72 - h)
    else:
        y = int(frame_h * 0.84 - h)      # above the ability bar most games keep at the bottom
    key = hashlib.sha1(f"{text}|{frame_w}x{frame_h}|{vertical}|{src_w}x{src_h}".encode("utf-8")).hexdigest()[:12]
    folder = os.path.join(tempfile.gettempdir(), "VersePlatformWatermark")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, f"caption_{key}.png")
    out.save(path)
    return path, x, y
