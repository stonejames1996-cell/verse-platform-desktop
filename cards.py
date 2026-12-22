"""Where Verse's own cards sit in a saved clip, so a preset or an effect can leave them alone.

The "Clipped by" card and the highlight card ("Double kill") are part of the saved picture, so a colour preset
would change them along with the game. Quick edits put the clip's own untouched pixels back over every card at
the end. This module knows when and where they are:
  * cards the app burned in (watermark.py): worked out, their size, spot and movement are known
  * The Finals' elimination card (shown live by the overlay and recorded with the game) and cards in videos that
    came from somewhere else: looked for in the picture (a few hundred points that must be bright or dark)
"""
import hashlib
import json
import logging
import operator
import os
import subprocess
import tempfile

from PIL import Image, ImageDraw, ImageFilter

import watermark
from rewind_core import NO_WINDOW

LOW_PRIORITY = 0x00004000 if os.name == "nt" else 0

log = logging.getLogger("rewind")
SPOT = (0.022, 0.035)      # top left of a card's picture, as a share of the frame (same as watermark.filter_graph)
VERSION = 1
FINALS_LABEL = "THE FINALS HIGHLIGHT"
_parts = {}


def _card_parts(height, label=None, name=None):
    key = (height, label, name)
    if key not in _parts:
        scale = max(0.7, height / 640)
        _parts[key] = watermark._card(scale) if label is None else watermark._card(scale, label, watermark._highlight_name(name))
    return _parts[key]


def _mask_parts(parts, height):
    """The same card as a plain white shape, a touch bigger so no coloured edge peeks out around it."""
    m, w, h, r = parts["m"], parts["w"], parts["h"], parts["r"]
    grow = max(4, round(height / 1080 * 6))          # drawn at 2x, so this is about 3 pixels in a 1080p clip
    shape = Image.new("L", parts["img"].size, 0)
    ImageDraw.Draw(shape).rounded_rectangle((m - grow, m - grow, m + w - 1 + grow, m + h - 1 + grow), radius=r + grow, fill=255)
    shape = shape.filter(ImageFilter.GaussianBlur(grow / 3))
    img = Image.new("RGBA", shape.size, (255, 255, 255, 0))
    img.putalpha(shape)
    return dict(parts, img=img)


def _folder(name):
    return os.path.join(tempfile.gettempdir(), "VersePlatformWatermark", f"mask{VERSION}_{watermark.VERSION}_{name}")


def _geometry(parts, spot, width, height):
    """The card itself at rest, as shares of the frame, for the live preview."""
    slide = int(34 * parts["s"])
    x = int(width * spot[0]) + (slide + parts["m"]) / 2
    y = int(height * spot[1]) + parts["m"] / 2
    return {"x": x / width, "y": y / height, "w": parts["w"] / 2 / width, "h": parts["h"] / 2 / height,
            "r": parts["r"] / 2 / height, "slide": slide / 2 / width}


def burned(clip, dur, width, height, highlight=None):
    """The cards add_watermark put in: "Clipped by" for the first seconds, then the highlight card.
    highlight: (label, game, when it happened) as ClipLibrary._highlight_at gives it."""
    if not clip.get("watermarked") or clip.get("vertical"):
        return []
    out = [{"kind": "tag", "t0": 0.0, "t1": watermark.SECONDS, "moving": True, "spot": SPOT, "label": None, "name": None}]
    if highlight and not clip.get("edited"):
        when = watermark.highlight_time(dur, highlight[2])
        if when is not None:
            small = f"{highlight[1]} highlight".strip().upper() if highlight[1] else "HIGHLIGHT"
            out.append({"kind": "highlight", "t0": when, "t1": when + watermark.HL_SECONDS, "moving": True, "spot": SPOT,
                        "label": small, "name": highlight[0]})
    return out


def new_card(label, name, height, frame_w):
    """A card that will be put on the finished clip, for the live preview: its picture and size as shares of
    the finished frame's width. height: the height cards are drawn for (1080 for vertical clips)."""
    import base64
    import io
    parts = _card_parts(height, label, name)
    img = watermark._frame(parts, watermark.HL_SECONDS / 2, watermark.HL_SECONDS)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return {"img": "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii"),
            "w": img.width / frame_w, "h": img.height / frame_w, "slide": int(34 * parts["s"]) / 2 / frame_w}


def tag_time(cards, start, out_len, out_time=lambda t: t):
    """When a new Clipped by card can go on a cut that starts at "start", so it's never on top of a card that's
    already in the picture: seconds into the cut, or None when it isn't needed or doesn't fit (there's a Verse
    card to see then anyway). out_time: from seconds after the start to seconds in the finished clip."""
    busy = []
    for c in cards:
        a, b = c["t0"] - (c.get("soft_in") or 0) - start, c["t1"] + (c.get("soft_out") or 0) - start
        if b <= 0.05 or out_time(max(0.0, a)) >= out_len:
            continue
        if c["kind"] == "tag" and b > 1.75:
            return None                       # the old one is still up long enough
        busy.append((out_time(max(0.0, a)), out_time(b)))
    at = 0.0
    for a, b in sorted(busy):
        if a < at + watermark.SECONDS and b > at:
            at = b
    return at if at == 0 or at + watermark.SECONDS <= out_len else None


def with_geometry(cards, width, height):
    return [dict(c, **_geometry(_card_parts(height, c["label"], c["name"]), c["spot"], width, height)) for c in cards]


def mask_input(card, height, skip):
    """FFmpeg input arguments for a card's mask. skip: seconds of a moving card that lie before the chosen part."""
    parts = _card_parts(height, card["label"], card["name"])
    key = f"{height}_" + hashlib.sha1(f"{card['kind']}|{card['label']}|{card['name']}".encode("utf-8")).hexdigest()[:10]
    if card["moving"]:
        length = watermark.SECONDS if card["kind"] == "tag" else watermark.HL_SECONDS
        pattern = watermark._draw_set(_folder(key), _mask_parts(parts, height), length)
        return ["-framerate", str(watermark.FPS), "-start_number", str(int(round(skip * watermark.FPS))), "-i", pattern]
    folder = _folder(key)
    path = os.path.join(folder, "still.png")
    if not os.path.exists(path):
        os.makedirs(folder, exist_ok=True)
        tmp = path + ".tmp.png"
        watermark._frame(_mask_parts(parts, height), watermark.HL_SECONDS / 2, watermark.HL_SECONDS).save(tmp)
        os.replace(tmp, path)
    return ["-i", path]


# ---------------------------------------------------------------- cards looked for in the picture
LOOK_H = 540             # the clip is shrunk to this height for looking
SOFT_IN, SOFT_OUT = 0.4, 0.35      # how long a found card's fade in and out are, if it has them


def looks_for(clip):
    """[(kind, label, name)] of the cards that could be in this clip without the app knowing where."""
    game = str(clip.get("game") or "")
    unsure = clip.get("imported") or clip.get("edited") or not game
    out = []
    if unsure:
        out.append(("tag", None, None))
    if unsure or "finals" in game.lower():
        from finals_overlay import TITLES, title_for
        out += [("live", FINALS_LABEL, n) for n in sorted({title_for(n) for n in list(TITLES) + [5]} | {title_for(1, True)})]
    if clip.get("edited") and clip.get("highlight") and "finals" not in game.lower():
        out.append(("highlight", f"{game} highlight".strip().upper(), clip["highlight"]))
    return out


def _still(height, label, name):
    return watermark._frame(_card_parts(height, label, name), watermark.HL_SECONDS / 2, watermark.HL_SECONDS)


def _points(card, spot, width, height, box):
    """(bright points, dark points) of a card in the shrunk cut-out "box" (x, y, w, h in shrunk pixels)."""
    k = LOOK_H / height
    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    canvas.paste(card, (int(width * spot[0]), int(height * spot[1])))
    small = canvas.resize((round(width * k), LOOK_H), Image.BOX).crop((box[0], box[1], box[0] + box[2], box[1] + box[3]))
    luma, alpha = small.convert("RGB").convert("L").tobytes(), small.getchannel("A").tobytes()
    w = box[2]
    bright, dark = [], []
    for i in range(w + 1, len(luma) - w - 1):      # points whose neighbours look alike, so being a pixel off is fine
        if alpha[i] < 225:
            continue
        around = [luma[j] for j in (i, i - 1, i + 1, i - w, i + w)]
        if luma[i] > 175 and min(around) > 70:
            bright.append(i)
        elif max(around) < 45 and (i % w) % 3 == 0 and (i // w) % 3 == 0:
            dark.append(i)
    return bright, dark


def _score(b, d):
    return min(sum(v > 125 for v in b) / len(b), sum(v < 75 for v in d) / len(d))


def _frames(ff, src, vf, size, fast=False):
    p = subprocess.Popen([ff, "-hide_banner", "-loglevel", "error", *(["-skip_frame", "nokey"] if fast else []), "-i", src,
                          "-map", "0:v:0", "-vf", vf, *(["-fps_mode", "passthrough"] if fast else []), "-f", "rawvideo", "-"],
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW | LOW_PRIORITY)
    try:
        while True:
            frame = p.stdout.read(size)
            if len(frame) < size:
                return
            yield frame
    finally:
        p.stdout.close()
        p.wait()


def find(ff, src, width, height, fps, dur, wanted, spots):
    """The wanted cards in a clip: [{"kind", "t0", "t1", "soft_in", "soft_out", "spot", "label", "name"}], to the frame."""
    k = LOOK_H / height
    sw = round(width * k)
    for spot in spots:
        stills = [(w, _still(height, w[1], w[2])) for w in wanted]
        x, y = int(width * spot[0] * k), int(height * spot[1] * k)
        box = (x, y, min(sw - x, int(max(c.width for _, c in stills) * k) + 4), min(LOOK_H - y, int(max(c.height for _, c in stills) * k) + 4))
        gets = []
        for w, card in stills:
            bright, dark = _points(card, spot, width, height, box)
            if len(bright) > 30 and len(dark) > 30:
                gets.append((w, operator.itemgetter(*bright), operator.itemgetter(*dark)))
        if not gets:
            continue
        size = box[2] * box[3]
        cut = f"scale={sw}:{LOOK_H}:flags=area,crop={box[2]}:{box[3]}:{box[0]}:{box[1]},format=gray"

        def best(frame):
            return max(((_score(b(frame), d(frame)), i) for i, (_, b, d) in enumerate(gets)))
        # a quick look at the key frames first. Cards stay up for about 2 seconds or more, so if there's a key frame
        # at least that often and none shows a card, there isn't one
        n, hit = 0, False
        for frame in _frames(ff, src, cut, size, fast=True):
            n += 1
            hit = hit or best(frame)[0] >= 0.6
        if not hit and n and dur / n <= 1.3:
            continue
        seen, clear = [], []       # which card each frame shows, and how clearly each one shows in it
        for frame in _frames(ff, src, f"fps={fps:g}," + cut, size):
            top, i = best(frame)
            seen.append(i if top >= 0.8 else None)
            clear.append([sum(v) / len(v) - sum(u) / len(u) for v, u in ((b(frame), d(frame)) for _, b, d in gets)])
        found = _runs(seen, clear, fps)
        if found:
            return [_settle(dict(c, kind=gets[i][0][0], label=gets[i][0][1], name=gets[i][0][2], spot=list(spot), moving=False)) for i, c in found]
    return []


def _settle(c):
    """A found card that fades both ways and stayed up as long as a burned in one is one: it slides in and out too."""
    length = watermark.SECONDS if c["kind"] == "tag" else watermark.HL_SECONDS
    if c["soft_in"] and c["soft_out"] and abs(c["t1"] - c["t0"] - (length - 0.72)) < 0.1:
        t0 = max(0.0, round((c["t0"] + c["t1"] - length) / 2, 4))
        c.update(t0=t0, t1=round(t0 + length, 4), moving=True, soft_in=0, soft_out=0)
    return c


def _runs(seen, clear, fps):
    for i in range(1, len(seen) - 1):          # a frame or two that couldn't be read inside a card
        if seen[i] is None and seen[i - 1] is not None and seen[i - 1] in (seen[i + 1], seen[min(len(seen) - 1, i + 2)]):
            seen[i] = seen[i - 1]
    out, start = [], 0
    for i in range(1, len(seen) + 1):
        if i < len(seen) and seen[i] == seen[start]:
            continue
        c, a = seen[start], start
        start = i
        if c is None or i - a < fps * 0.15:
            continue
        full = clear[(a + i) // 2][c]          # half there just outside: it fades, otherwise it was shown at once
        soft_in = a >= 1 and clear[a - 1][c] > full * 0.22
        soft_out = i < len(seen) and clear[i][c] > full * 0.22
        out.append((c, {"t0": round(a / fps, 4), "t1": round(i / fps, 4), "soft_in": SOFT_IN if soft_in else 0, "soft_out": SOFT_OUT if soft_out else 0}))
    return out


def looked_up(ff, clip, src, cache, width, height, fps, dur, spots):
    """find(), remembered in a small file next to the clip's thumbnail."""
    wanted = looks_for(clip)
    if not wanted:
        return []
    try:
        with open(cache, encoding="utf-8") as f:
            data = json.load(f)
        if data.get("v") == VERSION:
            return data["cards"]
    except (OSError, ValueError, KeyError, AttributeError):
        pass
    found = find(ff, src, width, height, fps, dur, wanted, spots)
    tmp = cache + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"v": VERSION, "cards": found}, f)
    os.replace(tmp, cache)
    log.info("Cards found in %s: %s", clip.get("id"), ", ".join(f"{c['name'] or 'Clipped by'} {c['t0']:.1f}-{c['t1']:.1f}s" for c in found) or "none")
    return found


# ---------------------------------------------------------------- the filter graph
def keep_graph(cards, p, width, height, fps, first_input, time_graph):
    """Puts the clip's own pixels back over the cards. cards: from ClipLibrary.cards_in; p: finishes.plan.
    time_graph(source label, prefix): the same slow-mo and zoom as the picture gets, for this layer.
    Returns (input arguments, [graph parts], label, width, height) or None when no card is in the chosen part."""
    here = [c for c in cards if c["t0"] - (c.get("soft_in") or 0) < p["end"] - 0.02 and c["t1"] + (c.get("soft_out") or 0) > p["start"] + 0.02]
    if not here:
        return None
    # only the corner with the cards goes through the graph, except with the zoom, which needs the whole frame
    if p["zoom"] and p["a"] is not None:
        bw, bh = width, height
    else:
        bw = min(width, 2 * int((max(c["x"] + c["w"] for c in here) * width + 16) / 2 + 1))
        bh = min(height, 2 * int((max(c["y"] + c["h"] for c in here) * height + 16) / 2 + 1))
    cmd, parts, n = [], [], first_input
    parts.append(f"color=black:s={bw}x{bh}:r={fps:g}:d={p['length']:.3f},format=gbrp[km]")
    label = "[km]"
    for i, c in enumerate(here):
        at, fade = c["t0"] - p["start"], ""
        x, y = int(width * c["spot"][0]), int(height * c["spot"][1])
        if c["moving"]:
            args = mask_input(c, height, max(0.0, -at))
            cmd += (["-itsoffset", f"{at:.3f}"] if at > 0 else []) + args
            how = "eof_action=pass"
        else:
            cmd += mask_input(c, height, 0)
            half, end = 0.5 / fps, c["t1"] - p["start"]
            si, so = c.get("soft_in") or 0, c.get("soft_out") or 0
            how = f"enable='between(t,{at - si - half:.4f},{end + so - half:.4f})':shortest=1"
            args = f"loop=-1:1,fps={fps:g},"
            if si and at > 0:        # the card fades in and out, so its mask does too
                fade += f",fade=t=in:st={max(0, at - si):.4f}:d={min(si, at):.4f}:alpha=1"
            if so:
                fade += f",fade=t=out:st={max(0, end):.4f}:d={so:.4f}:alpha=1"
        parts.append(f"[{n}:v]{'' if c['moving'] else args}format=rgba{fade}[k{i}];{label}[k{i}]overlay={x}:{y}:format=gbrp:{how}[kn{i}]")
        label, n = f"[kn{i}]", n + 1
    parts.append(f"{label}extractplanes=g[ka];[0:v:0]fps={fps:g},crop={bw}:{bh}:0:0,format=yuv420p[kc];[kc][ka]alphamerge[ks]")
    g, label = time_graph("[ks]", "k")
    if g:
        parts.append(g)
    return cmd, parts, label, bw, bh
