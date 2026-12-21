#!/usr/bin/env python3
"""How much memory does saving a clip take?

Makes fake footage shaped like the real thing (2 second .ts chunks at the recorder's bitrate, with
sound), then runs the recorder's own save_clip() on it and reports:
  * how far the app's (Python's) memory rose during the save, and
  * the most memory the FFmpeg helper used while it stitched the clip.
Each clip length runs in its own fresh process so one save's peak can't hide another's.

    python tools/save_mem_check.py [--ffmpeg PATH] [--seconds 60,120] [--bitrate 20M]

Windows numbers are private bytes (Task Manager's "Commit size"); elsewhere they are RSS.
No game or graphics card needed, so it also runs on the build machine.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time

import psutil

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
MB = 1024 * 1024


def mem(p):
    mi = p.memory_info()
    return getattr(mi, "private", mi.rss)


def make_footage(ff, folder, seconds, bitrate):
    """Chunks like the recorder writes: constant bitrate video padded to size, AAC sound, 2s each."""
    cmd = [ff, "-hide_banner", "-loglevel", "error", "-y",
           "-f", "lavfi", "-i", "testsrc2=s=640x360:r=60",
           "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
           "-t", str(seconds), "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
           "-b:v", bitrate, "-minrate", bitrate, "-maxrate", bitrate, "-bufsize", bitrate,
           "-x264-params", "nal-hrd=cbr", "-g", "120", "-force_key_frames", "expr:gte(t,n_forced*2)",
           "-c:a", "aac", "-b:a", "192k", "-ac", "2",
           "-f", "segment", "-segment_time", "2", "-segment_format", "mpegts", "-reset_timestamps", "0",
           os.path.join(folder, "seg_00001_%07d.ts")]
    subprocess.run(cmd, check=True)


def one(ff, footage, seconds):
    """Runs in a fresh process: one save, prints one line of JSON."""
    import rewind_core as rc
    out_dir = tempfile.mkdtemp(prefix="verse_memcheck_out_")
    cfg = dict(rc.DEFAULT_CONFIG, clips_folder=out_dir, record_desktop_audio=False,
               encoder="libx264", capture="gdigrab" if rc.IS_WINDOWS else "x11grab", sort_clips_by_game=False)
    rec = rc.Recorder(cfg, ff)
    rec.seg_dir = footage
    rec.audio_info = (48000, 2, None)   # this footage has sound, like a normal recording
    me = psutil.Process()
    peaks = {"py": 0, "ff": 0}
    stop = threading.Event()

    def sample():
        while not stop.is_set():
            try:
                peaks["py"] = max(peaks["py"], mem(me))
                kids = 0
                for k in me.children(recursive=True):
                    try:
                        kids += mem(k)
                    except psutil.Error:
                        pass
                peaks["ff"] = max(peaks["ff"], kids)
            except psutil.Error:
                pass
            time.sleep(0.004)

    import gc
    gc.collect()
    base = mem(me)
    t = threading.Thread(target=sample, daemon=True)
    t.start()
    t0 = time.time()
    path = rec.save_clip(seconds=seconds, quiet=True)
    took = time.time() - t0
    stop.set()
    t.join()
    mi = me.memory_info()
    exact = getattr(mi, "peak_pagefile", 0)   # Windows keeps the true peak, so nothing is missed between samples
    py_peak = max(peaks["py"], exact)
    has_audio = None
    size = 0
    if path and os.path.exists(path):
        size = os.path.getsize(path)
        r = subprocess.run([ff, "-hide_banner", "-i", path], capture_output=True, text=True, errors="replace")
        has_audio = "Audio:" in r.stderr
    shutil.rmtree(out_dir, ignore_errors=True)
    print(json.dumps({"seconds": seconds, "saved": bool(path), "clip_mb": round(size / MB, 1),
                      "py_rise_mb": round((py_peak - base) / MB, 1), "ffmpeg_peak_mb": round(peaks["ff"] / MB, 1),
                      "took_s": round(took, 2), "audio": has_audio}))


def run(ff, lengths=(60, 120), bitrate="20M", keep=None):
    """Makes the footage once and saves a clip of each length. Returns the result rows."""
    footage = keep or tempfile.mkdtemp(prefix="verse_memcheck_")
    try:
        if not any(n.endswith(".ts") for n in os.listdir(footage)):
            make_footage(ff, footage, max(lengths) + 6, bitrate)
        rows = []
        for n in lengths:
            r = subprocess.run([sys.executable, os.path.abspath(__file__), "--ffmpeg", ff, "--one", str(n),
                                "--footage", footage], capture_output=True, text=True, errors="replace")
            line = (r.stdout.strip().splitlines() or [""])[-1]
            try:
                rows.append(json.loads(line))
            except ValueError:
                rows.append({"seconds": n, "saved": False, "error": (r.stderr or r.stdout).strip()[-300:]})
        return rows
    finally:
        if not keep:
            shutil.rmtree(footage, ignore_errors=True)


def show(rows):
    print("clip   saved  size     app memory rise   FFmpeg peak   time   sound")
    for r in rows:
        if "error" in r:
            print(f"{r['seconds']:>3}s   FAILED: {r['error']}")
            continue
        print(f"{r['seconds']:>3}s   {'yes' if r['saved'] else 'NO ':<5}  {r['clip_mb']:>5} MB   {r['py_rise_mb']:>8} MB      "
              f"{r['ffmpeg_peak_mb']:>6} MB   {r['took_s']:>4}s   {r['audio']}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ffmpeg", default=shutil.which("ffmpeg") or "ffmpeg")
    ap.add_argument("--seconds", default="60,120")
    ap.add_argument("--bitrate", default="20M")
    ap.add_argument("--footage")
    ap.add_argument("--one", type=int)
    a = ap.parse_args()
    if a.one:
        return one(a.ffmpeg, a.footage, a.one)
    show(run(a.ffmpeg, [int(x) for x in a.seconds.split(",")], a.bitrate, a.footage))


if __name__ == "__main__":
    main()
