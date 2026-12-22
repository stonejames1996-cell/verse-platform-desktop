#!/usr/bin/env python3
"""Do quick edits (finishes.py) come out right with this FFmpeg?

Makes a 10 second test clip (black, a white square in the middle, a red square in the top left corner,
a tone for sound), runs the real ClipLibrary.quick_edit on it and checks each result:
  * it's as long as the plan said (the slow part really is half speed)
  * the picture is the right shape and the sound is still there
  * during the slow part the middle is still white and the corner square has left the frame
    (so the zoom happened, and it pushed in on the middle rather than a corner)
  * outside the slow part the corner square is back
  * colour correction changes two test colours the way finishes.colour_matrix says it will (that sum is
    what the app's live preview shows, so this is the "what you see is what gets made" check)
  * a fade starts and ends on black, and the middle of the clip is untouched by it
  * words go where they were asked to go (top, middle, bottom)
  * the Clipped by card is never put on twice

    python tools/quick_edit_check.py [--ffmpeg PATH]

No game or graphics card needed, so it also runs on the build machine with the bundled FFmpeg.
"""
import argparse
import itertools
import os
import shutil
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def make_clip(ff, path, seconds=10):
    cmd = [ff, "-hide_banner", "-loglevel", "error", "-y",
           "-f", "lavfi", "-i", f"color=c=black:s=1280x720:r=60:d={seconds}",
           "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={seconds}",
           "-vf", "drawbox=x=600:y=320:w=80:h=80:color=white:t=fill,drawbox=x=0:y=0:w=60:h=60:color=red:t=fill,"
                  "drawbox=x=200:y=0:w=60:h=60:color=0x6080A8:t=fill,drawbox=x=300:y=0:w=60:h=60:color=0xC09050:t=fill",
           "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-g", "120",
           "-c:a", "aac", "-b:a", "128k", "-shortest", path]
    subprocess.run(cmd, check=True, creationflags=NO_WINDOW)


def pixel(ff, path, t, x, y):
    """(r, g, b) at a point of the frame at time t."""
    r = subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-ss", f"{t:.3f}", "-i", path, "-frames:v", "1",
                        "-vf", f"crop=2:2:{x}:{y},scale=1:1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=NO_WINDOW)
    return tuple(r.stdout[:3]) if len(r.stdout) >= 3 else None


def loud(ff, path, t):
    """How loud a tenth of a second of the clip is."""
    import array
    r = subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-ss", f"{t:.3f}", "-t", "0.1", "-i", path, "-map", "0:a:0",
                        "-ac", "1", "-f", "s16le", "-"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=NO_WINDOW)
    a = array.array("h")
    a.frombytes(r.stdout[: len(r.stdout) // 2 * 2])
    return (sum(x * x for x in a) / max(1, len(a))) ** .5


def card_checks(ff, lib, clip, root):
    """Verse's own cards stay clean under a preset, and are found again in a video the app knows nothing about."""
    import cards
    import library
    rows, bad = [], []
    t = time.time()
    wrong = []
    copy = shutil.copy(lib.abs_path(clip), os.path.join(root, "clips", "marked.mp4"))
    m = lib.add(copy, game="Test game", highlight="Double kill", extra={"moment_from_end": 4.0})
    if not lib.add_watermark(m["id"], "libx264"):
        return [("cards", 0, 0, "", ["couldn't put the cards on"])], ["cards: couldn't put the cards on"]
    m = lib.get(m["id"])
    src = lib.abs_path(m)
    w, h, fps = library.probe_video(ff, src)
    kept = lib.cards_in(m)
    if [c["kind"] for c in kept] != ["tag", "highlight"]:
        wrong.append(f"cards worked out: {kept}")
    red = {"start": 0, "end": 10, "lut": {"key": "redmoon", "strength": 1.0}, "effects": {"glow": .8, "vignette": .8, "fringe": .8}}
    out = lib.abs_path(lib.quick_edit(m["id"], red, "libx264"))
    for c in kept:
        at, y = (c["t0"] + c["t1"]) / 2, int((c["y"] + c["h"] * .5) * h)
        for x in (int((c["x"] + c["w"] * .04) * w), int((c["x"] + c["w"] * .97) * w)):
            a, b = pixel(ff, src, at, x, y), pixel(ff, out, at, x, y)
            if not near(a, b, 8):
                wrong.append(f"{c['kind']} card at {x},{y} was {a} and came out {b}")
    side = int((kept[0]["x"] + kept[0]["w"]) * w + 40), int((kept[0]["y"] + kept[0]["h"] / 2) * h)
    if near(pixel(ff, src, 1.5, *side), pixel(ff, out, 1.5, *side), 3):
        wrong.append("the preset didn't reach the game picture beside the card")
    # the same picture as a video from somewhere else: both cards are found, to about a frame
    found = cards.find(ff, src, w, h, fps, m["duration"], [("tag", None, None), ("highlight", "TEST GAME HIGHLIGHT", "Double kill")], [cards.SPOT])
    if [c["kind"] for c in found] != ["tag", "highlight"] or any(abs(a["t0"] - b["t0"]) > .08 for a, b in zip(found, kept)):
        wrong.append(f"cards found: {[(c['kind'], c['t0'], c['t1']) for c in found]}, put on: {[(c['kind'], c['t0'], c['t1']) for c in kept]}")
    if cards.find(ff, lib.abs_path(clip), w, h, fps, clip["duration"], [("tag", None, None)], [cards.SPOT]):
        wrong.append("found a card in a clip without one")
    # a video from the PC that already has its card: a plain edit still works and doesn't add a second one
    copy = shutil.copy(src, os.path.join(root, "clips", "from pc.mp4"))
    pc = lib.add(copy, extra={"imported": True})
    if any("VersePlatformWatermark" in str(a) and "mask" not in str(a) for a in lib.quick_edit_cmd(pc, {"start": 0, "end": 10, "card": True}, "x.mp4", "libx264")[0]):
        wrong.append("a second Clipped by card would go on a video that has one")
    lib.quick_edit(pc["id"], {"start": 0, "end": 10}, "libx264")
    # a new card never lands on one that's already there
    for start, want in ((0.5, None), (2.0, 1.0), (4.0, None)):
        got = lib._tag_time(m, start, 10)
        if (got is None) != (want is None) or (want is not None and start == 2.0 and not 0.9 < got < 10):
            wrong.append(f"cut at {start}: new card at {got}")
    # zoomed in with a card on screen: the card is still whole. Without one the zoom goes to the middle
    import finishes
    for name, who, mid in (("a card", m, (kept[1]["t0"] + kept[1]["t1"]) / 2), ("no card", clip, 5.0)):
        _, p = lib.quick_edit_cmd(who, {"start": 0, "end": 10, "slowmo": True, "zoom": True, "slow": {"from": mid - .8, "to": mid + .8, "speed": .5}},
                                  "x.mp4", "libx264", watermark=False)
        spot = p.get("zoom_at")
        if name == "no card" and spot != (0.5, 0.5):
            wrong.append(f"zoom off the middle with no card: {spot}")
        if name == "a card":
            c = kept[1]
            for at, side, anchor in zip("xy", "wh", spot or (0.5, 0.5)):
                first, last = (anchor + (v - anchor) * finishes.ZOOM for v in (c[at], c[at] + c[side]))
                if first < 0.015 or last > 0.985:
                    wrong.append(f"the zoom cuts the card off ({at}: {first:.3f} to {last:.3f})")
            if min(spot or (0,)) < 0.2:
                wrong.append(f"the zoom leans too far: {spot}")
    rows.append(("Verse cards stay clean", round(time.time() - t, 1), 0, "", wrong))
    return rows, [f"cards: {x}" for x in wrong]


def is_white(p):
    return bool(p) and min(p) > 180


def is_red(p):
    return bool(p) and p[0] > 150 and p[1] < 90 and p[2] < 90


def predicted(colour, rgb):
    """What finishes.colour_matrix says a colour turns into."""
    import finishes
    m = finishes.colour_matrix(colour)
    x = [v / 255 for v in rgb]
    return tuple(int(round(255 * min(1, max(0, sum(m[i][j] * x[j] for j in range(3)) + m[i][3])))) for i in range(3))


def from_table(size, table, rgb):
    """What a LUT turns a colour into (straight-line average of the 8 points around it)."""
    n, out = size - 1, [0.0, 0.0, 0.0]
    p = [v / 255 * n for v in rgb]
    i = [min(n - 1, int(v)) for v in p]
    for corner in range(8):
        step = [corner >> k & 1 for k in range(3)]
        w = 1.0
        for k in range(3):
            w *= p[k] - i[k] if step[k] else 1 - (p[k] - i[k])
        q = table[(i[0] + step[0]) + (i[1] + step[1]) * size + (i[2] + step[2]) * size * size]
        out = [o + w * v for o, v in zip(out, q)]
    return tuple(int(round(255 * v)) for v in out)


def near(a, b, slack):
    return bool(a) and bool(b) and all(abs(x - y) <= slack for x, y in zip(a, b))


def words_checks(ff, lib, clip, root):
    """Timed words come and go when they should, also through slow-mo and in a vertical copy."""
    import library
    rows, bad = [], []

    def lit(path, t, box):
        """Share of near-white dots in a box (x, y, w, h) of the frame at t."""
        r = subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-ss", f"{t:.3f}", "-i", path, "-frames:v", "1",
                            "-vf", "crop={2}:{3}:{0}:{1}".format(*box), "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=NO_WINDOW).stdout
        return sum(1 for b in r if b > 200) / max(1, len(r))
    words = [{"text": "MMMM", "from": 1.0, "to": 2.0, "size": 2.0, "pos": "custom", "x": 0.25, "y": 0.75},
             {"text": "MMMM", "from": 5.0, "to": 7.0, "size": 1.0, "pos": "custom", "x": 0.75, "y": 0.75}]
    # slow part 4.7 to 6.3: 5.0 lands at 5.3 and 7.0 at 8.6
    jobs = [("words that come and go", {"slowmo": True, "moment": 6.0}, (0, 400, 640, 320), (640, 440, 640, 200), [(0.5, 0, 0), (1.5, 1, 0), (2.5, 0, 0), (5.1, 0, 0), (5.6, 0, 1), (8.4, 0, 1), (8.9, 0, 0)]),
            ("words, vertical", {"vertical": "blur"}, (0, 1200, 540, 480), (540, 1200, 540, 480), [(0.5, 0, 0), (1.5, 1, 0), (6.0, 0, 1), (7.4, 0, 0)])]
    for name, more, left, right, looks in jobs:
        t, wrong = time.time(), []
        out = lib.abs_path(lib.quick_edit(clip["id"], {"start": 0, "end": 10, "words": words, **more}, "libx264", watermark=False))
        for at, l, r in looks:
            got = (lit(out, at, left), lit(out, at, right))
            if (got[0] > 0.01, got[1] > 0.01) != (bool(l), bool(r)):
                wrong.append(f"at {at}s left {got[0]:.3f} right {got[1]:.3f}, wanted {l} {r}")
        rows.append((name, round(time.time() - t, 1), round(library.probe_duration(ff, out), 2), "", wrong))
        bad += [f"{name}: {w}" for w in wrong]
    return rows, bad


def colour_checks(ff, lib, clip, root):
    """Colour, fades, word placement and the card rule. Returns (rows, what's wrong)."""
    import finishes
    import library
    rows, bad = [], []
    src = lib.abs_path(clip)
    blue, sand = pixel(ff, src, 5.0, 230, 30), pixel(ff, src, 5.0, 330, 30)
    for look in [x for x in finishes.LOOKS[1:] if not x.get("lut")]:
        t = time.time()
        wrong = []
        new = lib.quick_edit(clip["id"], {"start": 0, "end": 6, "colour": look["values"]}, "libx264", watermark=False)
        out = lib.abs_path(new)
        for name, before, at in (("blue", blue, (230, 30)), ("sand", sand, (330, 30))):
            got, want = pixel(ff, out, 3.0, *at), predicted(look["values"], before)
            if not near(got, want, 5):
                wrong.append(f"{name} {before} came out {got}, the preview sum says {want}")
        rows.append((f"look: {look['label']}", round(time.time() - t, 1), new["duration"], "", wrong))
        bad += [f"{look['label']}: {w}" for w in wrong]
    # LUT looks: every bundled table loads, and the two test colours come out the way the table says
    for look in [x for x in finishes.LOOKS if x.get("lut")]:
        for strength in ((1.0, 0.5) if look["key"] == "sensei" else (1.0,)):
            t = time.time()
            wrong = []
            new = lib.quick_edit(clip["id"], {"start": 0, "end": 6, "lut": {"key": look["key"], "strength": strength}}, "libx264", watermark=False)
            out = lib.abs_path(new)
            size, table = finishes.load_lut(look["key"])
            table = finishes.lut_table(size, table, strength)
            for name, before, at in (("blue", blue, (230, 30)), ("sand", sand, (330, 30))):
                got, want = pixel(ff, out, 3.0, *at), from_table(size, table, before)
                # the colour we read from the clip is only right to a couple of shades, and a high contrast preset
                # stretches that: take what the table gives for every neighbour of it as fine too
                around = [from_table(size, table, tuple(min(255, max(0, c + d)) for c, d in zip(before, step)))
                          for step in itertools.product((-2, 0, 2), repeat=3)]
                if not all(min(x[i] for x in around) - 6 <= got[i] <= max(x[i] for x in around) + 6 for i in range(3)):
                    wrong.append(f"{name} {before} came out {got}, the table says {want}")
            if library.probe_matrix(ff, out) != library.probe_matrix(ff, src):
                wrong.append("the colours are stored another way than in the clip it came from")
            rows.append((f"look: {look['label']} {strength:.0%}", round(time.time() - t, 1), new["duration"], "", wrong))
            bad += [f"{look['label']}: {w}" for w in wrong]
    # effects: each one alone, then everything at once in every shape. The right size and length come out, a
    # vignette darkens the edge, and a glow never makes anything darker
    all_on = {k["key"]: .8 for k in finishes.EFFECTS}
    tries = [(k, {k: .8}, "") for k in all_on] + [("all of them", all_on, v) for v in ("", "blur", "crop")]
    for name, fx, shape in tries:
        t = time.time()
        wrong = []
        new = lib.quick_edit(clip["id"], {"start": 0, "end": 6, "effects": fx, "vertical": shape}, "libx264", watermark=False)
        out = lib.abs_path(new)
        w, h = library.probe_video(ff, out)[:2]
        if (h > w) != bool(shape):
            wrong.append(f"came out {w}x{h}")
        if abs(new["duration"] - 6) > .2:
            wrong.append(f"came out {new['duration']}s long")
        if name == "vignette" and sum(pixel(ff, out, 3.0, 230, 30)) >= sum(blue) - 5:
            wrong.append("the edge of the picture didn't get darker")
        if name == "glow" and sum(pixel(ff, out, 3.0, 330, 30)) < sum(sand) - 12:
            wrong.append("a glow made the picture darker")
        rows.append((f"effect: {name} {shape}".strip(), round(time.time() - t, 1), new["duration"], "", wrong))
        bad += [f"{name} {shape}: {x}" for x in wrong]
    # a table in a folder with a name FFmpeg's filter language could trip over (a player called O'Neil)
    odd = os.path.join(root, "O'Neil, [x] a;b")
    os.makedirs(odd, exist_ok=True)
    first = next((x["key"] for x in finishes.LOOKS if x.get("lut")), None)
    if first:
        odd = shutil.copy(finishes.lut_file({"key": first, "strength": 1.0}), os.path.join(odd, "t.cube"))
        r = subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-i", src, "-filter_complex",
                            f"[0:v]lut3d=file={finishes.filter_path(odd)}[v]", "-map", "[v]", "-frames:v", "1", "-f", "null", "-"],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=NO_WINDOW)
        if r.returncode:
            bad.append("a LUT in an oddly named folder can't be read: " + r.stderr.decode(errors="replace")[-200:])
    # fades: black at both ends, untouched in the middle; sound still there
    for fade in finishes.FADES[1:]:
        t = time.time()
        wrong = []
        new = lib.quick_edit(clip["id"], {"start": 0, "end": 6, "fade": fade["key"]}, "libx264", watermark=False)
        out = lib.abs_path(new)
        first, mid, last = pixel(ff, out, 0.0, 640, 360), pixel(ff, out, 3.0, 640, 360), pixel(ff, out, 5.95, 640, 360)
        edge = pixel(ff, out, 0.0, 900, 600)       # a black part of the picture: white at the ends of a white flash
        if fade["color"] == "black" and not (first and max(first) < 60 and last and max(last) < 90):
            wrong.append(f"ends aren't dark ({first}, {last})")
        if fade["color"] == "white" and not (edge and min(edge) > 150):
            wrong.append(f"start isn't white ({edge})")
        if not is_white(mid):
            wrong.append(f"middle changed ({mid})")
        if library.probe_audio_tracks(ff, out) < 1:
            wrong.append("no sound")
        rows.append((f"fade: {fade['label']}", round(time.time() - t, 1), new["duration"], "", wrong))
        bad += [f"{fade['label']}: {w}" for w in wrong]
    # a fade set by hand: 1.2 seconds in, none out. Still dark half way through the fade, bright at the very end
    t = time.time()
    wrong = []
    new = lib.quick_edit(clip["id"], {"start": 0, "end": 6, "fade": {"in": 1.2, "out": 0}}, "libx264", watermark=False)
    out = lib.abs_path(new)
    half, done, last = pixel(ff, out, 0.6, 640, 360), pixel(ff, out, 1.5, 640, 360), pixel(ff, out, 5.95, 640, 360)
    if not (half and 70 < max(half) < 200):
        wrong.append(f"half way through a 1.2s fade in the white square is {half}")
    if not (is_white(done) and is_white(last)):
        wrong.append(f"after the fade in ({done}) or at the end with no fade out ({last}) it isn't white")
    if new.get("edited", {}).get("fade") != {"in": 1.2, "out": 0.0, "color": "black"}:
        wrong.append(f"the clip remembers the fade as {new.get('edited', {}).get('fade')}")
    rows.append(("fade: 1.2s in, by hand", round(time.time() - t, 1), new["duration"], "", wrong))
    bad += [f"fade by hand: {w}" for w in wrong]
    # the sound fades on its own: quiet at both ends, the picture stays as it is
    t = time.time()
    wrong = []
    new = lib.quick_edit(clip["id"], {"start": 0, "end": 6, "sound": {"in": 1.0, "out": 1.0}}, "libx264", watermark=False)
    out = lib.abs_path(new)
    first, mid, last = loud(ff, out, 0.0), loud(ff, out, 3.0), loud(ff, out, 5.8)
    if not (first < mid * 0.3 and last < mid * 0.3 and mid > 100):
        wrong.append(f"loudness at the start, middle and end: {first:.0f}, {mid:.0f}, {last:.0f}")
    if not is_white(pixel(ff, out, 0.0, 640, 360)):
        wrong.append("the picture faded too")
    new = lib.quick_edit(clip["id"], {"start": 0, "end": 6, "fade": {"in": 1.0, "out": 1.0}}, "libx264", watermark=False)
    if loud(ff, lib.abs_path(new), 0.0) < mid * 0.7:
        wrong.append("a picture fade turned the sound down")
    rows.append(("sound fade on its own", round(time.time() - t, 1), new["duration"], "", wrong))
    bad += [f"sound fade: {w}" for w in wrong]
    # strength: half of Punchy is half way there, double is clamped inside each control's range
    half_look = finishes.with_strength({"contrast": 1.12, "saturation": 1.30}, 0.5)
    if half_look != {"contrast": 1.06, "saturation": 1.15}:
        bad.append(f"Punchy at half strength came out {half_look}")
    if finishes.with_strength({"contrast": 1.5, "warmth": 0.8}, 2.0) != {"contrast": 1.6, "warmth": 1.0}:
        bad.append("double strength isn't kept inside the controls' ranges")
    if finishes.with_strength({"contrast": 1.12}, 0) != {}:
        bad.append("zero strength should leave nothing to do")
    # the slow part set by hand: 2s before, 0.5s after the moment, quarter speed, no zoom.
    # 2.5s of clip at quarter speed lasts 10s, so 6s of clip comes out 13.5s long; sound must still be there
    t = time.time()
    wrong = []
    new = lib.quick_edit(clip["id"], {"start": 0, "end": 6, "moment": 4.0, "slowmo": True, "zoom": False,
                                      "slow": {"before": 2.0, "after": 0.5, "speed": 0.25}}, "libx264", watermark=False)
    out = lib.abs_path(new)
    dur = library.probe_duration(ff, out)
    if abs(dur - 13.5) > 0.3:
        wrong.append(f"{dur:.2f}s long, wanted 13.5")
    if library.probe_audio_tracks(ff, out) < 1:
        wrong.append("no sound")
    if not is_red(pixel(ff, out, 6.0, 20, 20)):
        wrong.append("corner square gone with zoom off")
    rows.append(("slow-mo set by hand", round(time.time() - t, 1), round(dur, 2), "", wrong))
    bad += [f"slow-mo by hand: {w}" for w in wrong]
    if finishes.clean_slow({"before": 99, "after": -1, "speed": 0.3}) != {"before": 4.0, "after": 0.0, "speed": 0.25}:
        bad.append(f"slow settings aren't kept in range: {finishes.clean_slow({'before': 99, 'after': -1, 'speed': 0.3})}")
    if finishes.atempo_chain(0.25) != "atempo=0.5,atempo=0.5" or finishes.atempo_chain(0.75) != "atempo=0.75":
        bad.append("sound slow-down steps are off")
    # videos from elsewhere on the PC (the editor's Add videos button): an H.264 one is copied, a VP9 WebM one
    # is converted; both land in My clips, and a plain edit of one gets the Clipped by card
    for name, args in (("phone video.mp4", ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac"]),
                       ("screen grab.webm", ["-c:v", "libvpx-vp9", "-deadline", "realtime", "-c:a", "libopus"])):
        t = time.time()
        wrong = []
        try:
            outside = os.path.join(root, name)
            subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                            "color=c=0x305070:s=640x360:r=30:d=4", "-f", "lavfi", "-i", "sine=frequency=330:duration=4",
                            "-shortest", *args, outside], check=True, creationflags=NO_WINDOW)
            added = lib.import_video(outside, "libx264")
            if not added.get("imported") or added.get("watermarked"):
                wrong.append(f"not marked as added ({added})")
            if not os.path.exists(outside):
                wrong.append("the original file was moved")
            got = lib.abs_path(added)
            if not got.endswith(".mp4") or library.probe_codecs(ff, got)[0] != "h264":
                wrong.append(f"not an H.264 MP4: {library.probe_codecs(ff, got)}")
            new = lib.quick_edit(added["id"], {"start": 0, "end": 4}, "libx264", watermark=True)
            out = lib.abs_path(new)
            # the card sits top left for the first 3 seconds: that corner must change from the plain background
            before, after = pixel(ff, got, 1.0, 60, 30), pixel(ff, out, 1.0, 60, 30)
            if not before or not after or max(abs(x - y) for x, y in zip(before, after)) < 25:
                wrong.append(f"no Clipped by card on the edit ({before} -> {after})")
            if library.probe_audio_tracks(ff, out) < 1:
                wrong.append("no sound")
            rows.append((f"added: {name}", round(time.time() - t, 1), new["duration"], "", wrong))
        except Exception as e:
            wrong.append(repr(e)[:200])
            rows.append((f"added: {name}", round(time.time() - t, 1), 0, "", wrong))
        bad += [f"added {name}: {w}" for w in wrong]
    try:
        lib.import_video(os.path.join(root, "notes.txt"), "libx264")
        bad.append("a text file was let in as a video")
    except library.ExportError:
        pass
    # word placement: the words' own height tells top from middle from bottom
    ys = {}
    for pos in finishes.POSITIONS:
        for vertical, size in (("", (1280, 720)), ("blur", (1080, 1920)), ("crop", (1080, 1920))):
            ys[(pos, vertical)] = finishes.words_png("some words", size[0], size[1], vertical, 1280, 720, pos, 0.5, 0.5)[2]
    for vertical in ("", "blur", "crop"):
        if not ys[("top", vertical)] < ys[("middle", vertical)] < ys[("bottom", vertical)]:
            bad.append(f"word placement order is off ({vertical or 'as recorded'}): "
                       + ", ".join(f"{p} {ys[(p, vertical)]}" for p in finishes.POSITIONS))
    # bigger words are bigger, stay inside the picture and are never cut off
    from PIL import Image
    last = 0
    for scale in (0.5, 1.0, 2.0, 3.0):
        for size, vertical in (((1280, 720), ""), ((1080, 1920), "blur")):
            for text in ("gg", "a long line of words that has to wrap on to a few lines to fit the picture", "W" * 60):
                path, x, y = finishes.words_png(text, size[0], size[1], vertical, 1280, 720, "custom", 0.95, 0.99, scale)
                w, h = Image.open(path).size
                if x < 0 or y < 0 or x + w > size[0] or y + h > size[1]:
                    bad.append(f"words at {scale} leave the picture ({text[:12]}, {x},{y} {w}x{h} in {size})")
                if text == "gg" and not vertical:
                    if h <= last:
                        bad.append(f"words at {scale} aren't bigger ({h} after {last})")
                    last = h
    # the card rule
    marked, plain = {"watermarked": True}, {}
    want = {(True, 0.0, ""): (False, False), (True, 0.0, "blur"): (False, False), (True, 0.0, "crop"): (True, True),
            (True, 4.0, ""): (True, False), (True, 4.0, "blur"): (True, False), (False, 0.0, ""): (True, True),
            (False, 0.0, "blur"): (True, True)}
    for (was_marked, start, vertical), cards in want.items():
        got = library.ClipLibrary._cards_needed(marked if was_marked else plain, start, vertical, True)
        if got != cards:
            bad.append(f"cards for marked={was_marked} start={start} {vertical or 'as recorded'}: {got}, wanted {cards}")
    if library.ClipLibrary._cards_needed(plain, 0.0, "crop", False) != (False, False):
        bad.append("cards put on with the Clipped by setting off")
    return rows, bad


def plan_checks():
    """The timing sums, no FFmpeg needed. Returns a list of what's wrong."""
    import finishes
    bad = []
    p = finishes.plan({"start": 2, "end": 10, "moment": 6, "slowmo": True, "zoom": True}, 10)
    if not (abs(p["a"] - 2.7) < 1e-6 and abs(p["b"] - 4.3) < 1e-6 and abs(p["out_len"] - 9.6) < 1e-6
            and abs(p["moment_out"] - (2.7 + 1.3 * 2)) < 1e-6):
        bad.append(f"plain plan is off: {p}")
    p = finishes.plan({"start": 0, "end": 10, "moment": 0.1, "slowmo": True}, 10)     # moment right at the start
    if p["a"] != 0 or abs(p["b"] - 0.4) > 1e-6:
        bad.append(f"moment at the start: {p}")
    p = finishes.plan({"start": 0, "end": 10, "moment": 9.9, "slowmo": True}, 10)     # ...and right at the end
    if p["b"] != 10:
        bad.append(f"moment at the end: {p}")
    for recipe, why in (({"slowmo": True}, "no moment"), ({"slowmo": True, "moment": 1, "start": 3, "end": 9}, "moment outside"),
                        ({}, "nothing to do"), ({"caption": "x", "start": 5, "end": 5.5}, "too short")):
        try:
            finishes.plan(recipe, 10)
            bad.append(f"no complaint about: {why}")
        except finishes.RecipeError:
            pass
    words = [{"text": "one", "from": 3, "to": 5}, {"text": "cut", "from": 1, "to": 2.5}, {"text": "gone", "from": 0, "to": 1.5}, {"text": " "},
             {"text": "all"}, {"text": "bad", "from": "x", "to": None, "size": 99, "pos": "nowhere", "x": float("nan")}]
    p = finishes.plan({"start": 2, "end": 10, "moment": 6, "slowmo": True, "words": words + [{"text": "slow", "from": 5.3, "to": 7}]}, 10)
    got = [(w["text"], None if w["t0"] is None else round(w["t0"], 2), None if w["t1"] is None else round(w["t1"], 2), w["size"], w["pos"])
           for w in p["words"]]
    # slow part: 4.7 to 6.3 of the clip at half speed, so 5.0 lands at 3.3, 5.3 at 3.9 and 7.0 at 6.6
    want = [("one", 1.0, 3.3, 1.0, "auto"), ("cut", 0.0, 0.5, 1.0, "auto"), ("all", None, None, 1.0, "auto"),
            ("bad", None, None, 3.0, "auto"), ("slow", 3.9, 6.6, 1.0, "auto")]
    if got != want:
        bad.append(f"word times are off: {got}")
    try:
        finishes.plan({"start": 5, "end": 10, "words": [{"text": "x", "from": 0, "to": 2}]}, 10)
        bad.append("no complaint about words outside the part")
    except finishes.RecipeError:
        pass
    if finishes.clean_caption("  gg \U0001F60E  ez\n") != "gg ez":
        bad.append("caption clean-up is off: %r" % finishes.clean_caption("  gg \U0001F60E  ez\n"))
    return bad


def run(ff):
    """Returns (rows, problems). Each row: name, seconds it took, length, size, what was wrong."""
    import library
    problems = plan_checks()
    rows = []
    root = tempfile.mkdtemp(prefix="verse_quick_")
    try:
        os.makedirs(os.path.join(root, "clips", "Test game"))
        src = os.path.join(root, "clips", "Test game", "Test clip.mp4")
        make_clip(ff, src)
        lib = library.ClipLibrary(os.path.join(root, "clips"), os.path.join(root, "data"), ff)
        clip = lib.add(src, game="Test game", highlight="Double kill", extra={"moment_from_end": 4.0})
        # moment at 6.0: slow part is 4.7 to 6.3 of the clip, 3.2 seconds of output
        jobs = [
            ("slow-mo + zoom", {"start": 0, "end": 10, "moment": 6.0, "slowmo": True, "zoom": True}, (1280, 720), 11.6),
            ("TikTok ready", {"start": 2, "end": 10, "moment": 6.0, "slowmo": True, "zoom": True, "vertical": "blur",
                              "caption": "it's 4:20, c'était 100% \"clean\" [gg]"}, (1080, 1920), 9.6),
            ("vertical crop + words", {"start": 0, "end": 6, "vertical": "crop", "caption": "words only: no slow-mo"}, (1080, 1920), 6.0),
            ("words only", {"start": 0, "end": 5, "caption": "a long line of words that has to wrap on to a second line to fit the picture"}, (1280, 720), 5.0),
        ]
        for name, recipe, size, want_len in jobs:
            t = time.time()
            wrong = []
            try:
                steps = []
                new = lib.quick_edit(clip["id"], recipe, "libx264", watermark=True, progress=steps.append)
                if steps != sorted(steps) or not steps or max(steps) > 1 or (time.time() - t > 4 and len({round(x, 2) for x in steps}) < 4):
                    wrong.append(f"progress went {[round(x, 2) for x in steps][:12]}")
                out = lib.abs_path(new)
                w, h, fps = library.probe_video(ff, out)
                dur = library.probe_duration(ff, out)
                if (w, h) != size:
                    wrong.append(f"size {w}x{h}")
                if abs(dur - want_len) > 0.25:
                    wrong.append(f"{dur:.2f}s long, wanted {want_len}")
                if library.probe_audio_tracks(ff, out) < 1:
                    wrong.append("no sound")
                if name == "slow-mo + zoom":
                    mid, corner = pixel(ff, out, 6.3, 640, 360), pixel(ff, out, 6.3, 20, 20)   # inside the slow part
                    before, after = pixel(ff, out, 2.0, 20, 20), pixel(ff, out, 10.5, 20, 20)
                    if not is_white(mid):
                        wrong.append(f"middle isn't white in the zoom ({mid})")
                    if is_red(corner):
                        wrong.append("corner square still there in the zoom (no zoom?)")
                    if not (is_red(before) and is_red(after)):
                        wrong.append(f"corner square missing outside the slow part ({before}, {after})")
                rows.append((name, round(time.time() - t, 1), round(dur, 2), f"{w}x{h}", wrong))
            except Exception as e:
                wrong.append(repr(e)[:300])
                rows.append((name, round(time.time() - t, 1), 0, "", wrong))
            problems += [f"{name}: {x}" for x in wrong]
        more, bad = words_checks(ff, lib, clip, root)
        rows += more
        problems += bad
        more, bad = colour_checks(ff, lib, clip, root)
        rows += more
        problems += bad
        more, bad = card_checks(ff, lib, clip, root)
        rows += more
        problems += bad
    finally:
        shutil.rmtree(root, ignore_errors=True)
    return rows, problems


def show(rows):
    for name, took, dur, size, wrong in rows:
        print(f"  {name:24} {took:5.1f}s to make   {dur:5.2f}s long   {size:10} {'OK' if not wrong else 'WRONG: ' + '; '.join(wrong)}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--ffmpeg", default=shutil.which("ffmpeg") or "ffmpeg")
    a = ap.parse_args()
    rows, problems = run(a.ffmpeg)
    show(rows)
    print("All good" if not problems else "Problems:\n  " + "\n  ".join(problems))
    sys.exit(1 if problems else 0)
