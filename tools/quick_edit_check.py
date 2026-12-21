#!/usr/bin/env python3
"""Do quick edits (finishes.py) come out right with this FFmpeg?

Makes a 10 second test clip (black, a white square in the middle, a red square in the top left corner,
a tone for sound), runs the real ClipLibrary.quick_edit on it and checks each result:
  * it's as long as the plan said (the slow part really is half speed)
  * the picture is the right shape and the sound is still there
  * during the slow part the middle is still white and the corner square has left the frame
    (so the zoom happened, and it pushed in on the middle rather than a corner)
  * outside the slow part the corner square is back

    python tools/quick_edit_check.py [--ffmpeg PATH]

No game or graphics card needed, so it also runs on the build machine with the bundled FFmpeg.
"""
import argparse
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
           "-vf", "drawbox=x=600:y=320:w=80:h=80:color=white:t=fill,drawbox=x=0:y=0:w=60:h=60:color=red:t=fill",
           "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-g", "120",
           "-c:a", "aac", "-b:a", "128k", "-shortest", path]
    subprocess.run(cmd, check=True, creationflags=NO_WINDOW)


def pixel(ff, path, t, x, y):
    """(r, g, b) at a point of the frame at time t."""
    r = subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-ss", f"{t:.3f}", "-i", path, "-frames:v", "1",
                        "-vf", f"crop=2:2:{x}:{y},scale=1:1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=NO_WINDOW)
    return tuple(r.stdout[:3]) if len(r.stdout) >= 3 else None


def is_white(p):
    return bool(p) and min(p) > 180


def is_red(p):
    return bool(p) and p[0] > 150 and p[1] < 90 and p[2] < 90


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
                new = lib.quick_edit(clip["id"], recipe, "libx264", watermark=True)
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
