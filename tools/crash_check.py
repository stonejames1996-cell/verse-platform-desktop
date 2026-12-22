#!/usr/bin/env python3
"""Does footage survive a crash? Runs a real recorder (fake picture and sound) in another process, kills that
process the hard way, then checks what's left behind, the offer and the saved clip.

    python tools/crash_check.py [--ffmpeg PATH]
"""
import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import time

import psutil

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import recovery
import rewind_core as rc

CHILD = "--child"


def recorder(ff, clips, seg_dir=None):
    cfg = dict(rc.DEFAULT_CONFIG, clips_folder=clips, record_desktop_audio=False, encoder="libx264",
               capture="gdigrab" if rc.IS_WINDOWS else "x11grab")
    rec = rc.Recorder(cfg, ff)
    if seg_dir:
        rec.seg_dir = seg_dir
    rec.audio_info = None
    return rec


def child(ff, clips, root, ended):
    rec = recorder(ff, clips, os.path.join(root, f"buffer_{os.getpid()}"))
    rec.build_command = lambda: [
        ff, "-hide_banner", "-loglevel", "error", "-y", "-re", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=30",
        "-re", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-b:v", "4M", "-g", "60",
        "-force_key_frames", "expr:gte(t,n_forced*2)", "-c:a", "aac", "-ac", "2",
        "-f", "segment", "-segment_time", "2", "-segment_format", "mpegts", "-reset_timestamps", "0",
        os.path.join(rec.seg_dir, f"seg_{rec.run:05d}_%07d.ts")]
    rec.start(capture=False)
    rec.begin_capture("League of Legends")
    print("going", flush=True)
    if ended:
        time.sleep(6)
        rec.end_capture()
        print("ended", flush=True)
    time.sleep(120)


def crash(ff, clips, root, seconds, ended=False):
    p = subprocess.Popen([sys.executable, os.path.abspath(__file__), CHILD, ff, clips, root, "1" if ended else "0"],
                         stdout=subprocess.PIPE, text=True)
    p.stdout.readline()
    if ended:
        p.stdout.readline()
    time.sleep(seconds)
    kids = [k for k in psutil.Process(p.pid).children(recursive=True) if "ffmpeg" in k.name().lower()]
    alive_rec = recovery.Recovery(rc.SEGMENT_SECONDS, root)
    alive_rec.scan()
    touched = not os.path.isdir(os.path.join(root, f"buffer_{p.pid}")) or alive_rec.info()
    p.kill()
    p.wait()
    time.sleep(2)
    left = [k for k in kids if k.is_running() and k.status() != psutil.STATUS_ZOMBIE]
    return p.pid, kids, left, touched


def run(ff):
    wrong = []
    base = tempfile.mkdtemp(prefix="verse_crashcheck_")
    root, clips = os.path.join(base, "VersePlatform"), os.path.join(base, "clips")
    os.makedirs(root)
    try:
        pid, kids, left, touched = crash(ff, clips, root, 17)
        folder = os.path.join(root, f"buffer_{pid}")
        print(f"  recorder left running after the crash: {'yes' if left else 'no'}")
        if not kids:
            wrong.append("crash check: the test recorder never started")
        if rc.IS_WINDOWS and left:
            wrong.append("crash check: FFmpeg carried on recording after the app was killed")
        if touched:
            wrong.append("crash check: footage was touched while its app was still running")
        # what a power cut can leave: a last chunk full of nothing
        with open(os.path.join(folder, "seg_00001_0009999.ts"), "wb") as f:
            f.write(b"\0" * 300_000)
        r = recovery.Recovery(rc.SEGMENT_SECONDS, root)
        r.scan()
        if any(k.is_running() and k.status() != psutil.STATUS_ZOMBIE for k in kids):
            wrong.append("crash check: a left over recorder wasn't stopped")
        offer = r.info() or {}
        print("  offer:", offer)
        if offer.get("state") != "offer" or offer.get("game") != "League of Legends":
            wrong.append(f"crash check: no offer after a crash ({offer})")
        else:
            rec, made = recorder(ff, clips), []
            rec.audio_info = (48000, 2, None)
            r.save(lambda c, g, w: made.append(rec.recover(c, g, w)) or made[0])
            end = time.time() + 60
            while (r.info() or {}).get("state") == "saving" and time.time() < end:
                time.sleep(0.2)
            path = made[0] if made else None
            if (r.info() or {}).get("state") != "saved" or not path:
                wrong.append("crash check: the clip didn't save")
            else:
                _, out = rc.run_quiet([ff, "-hide_banner", "-i", path, "-f", "null", "-"], timeout=60)
                t = out.rsplit("time=", 1)[-1].split()[0].split(":")
                length = int(t[0]) * 3600 + int(t[1]) * 60 + float(t[2])
                print(f"  clip: {os.path.relpath(path, clips)}  {length:.1f}s  sound: {rec._has_sound(path)}")
                if not 10 <= length <= 22 or not rec._has_sound(path):
                    wrong.append(f"crash check: the saved clip is wrong ({length:.1f}s)")
            r.done()
            time.sleep(1)
            if r.info() or os.path.exists(folder):
                wrong.append("crash check: footage still there after saving it")
        # killed after the game had ended: nothing to ask about, just tidy up
        pid, _, _, _ = crash(ff, clips, root, 1, ended=True)
        r = recovery.Recovery(rc.SEGMENT_SECONDS, root)
        r.scan()
        if r.info() or os.path.exists(os.path.join(root, f"buffer_{pid}")):
            wrong.append("crash check: a finished game was offered, or its files weren't cleared")
        # said no / too old
        for age, name in ((0, "buffer_4000001"), (5, "buffer_4000002")):
            f = os.path.join(root, name)
            os.makedirs(f)
            recovery.mark_session(f, "Dota 2")
            for i in range(8):
                p = os.path.join(f, f"seg_00001_{i:07d}.ts")
                with open(p, "wb") as fh:
                    fh.write(b"x" * 9000)
                os.utime(p, (time.time() - age * 86400,) * 2)
        os.makedirs(os.path.join(root, "luts"))
        r = recovery.Recovery(rc.SEGMENT_SECONDS, root)
        r.scan()
        if os.path.exists(os.path.join(root, "buffer_4000002")):
            wrong.append("crash check: footage older than 3 days wasn't cleared")
        if (r.info() or {}).get("game") != "Dota 2" or not r.drop():
            wrong.append("crash check: couldn't say no to an offer")
        time.sleep(1)
        if r.info() or os.path.exists(os.path.join(root, "buffer_4000001")):
            wrong.append("crash check: footage still there after saying no")
        if not os.path.isdir(os.path.join(root, "luts")):
            wrong.append("crash check: cleared a folder that isn't footage")
    finally:
        shutil.rmtree(base, ignore_errors=True)
    return wrong


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == CHILD:
        child(sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5] == "1")
        sys.exit()
    ap = argparse.ArgumentParser()
    ap.add_argument("--ffmpeg", default="ffmpeg")
    bad = run(ap.parse_args().ffmpeg)
    print("\n".join(bad) or "RESULT ok")
    sys.exit(bool(bad))
