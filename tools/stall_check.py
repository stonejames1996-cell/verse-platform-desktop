"""
A game whose picture stops reaching the recorder while the sound carries on (TFT in full screen did this):
  * the app notices, restarts capture and moves to the other method when that doesn't help
  * a save made during it is never far longer than what was asked for
  * nothing happens when the game isn't the window in front
  * capture that never sends a picture is spotted too
Runs anywhere: the "screen" is a pipe we stop feeding. Needs FFmpeg: stall_check.py [ffmpeg]
"""
import os
import re
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import rewind_core as rc   # noqa: E402

ff = sys.argv[1] if len(sys.argv) > 1 else "ffmpeg"
W, H, FPS = 160, 90, 10
rc.pick_encoder = lambda *a: "libx264"
rc.pick_capture = lambda *a: "gfxcapture"
rc.open_loopback = lambda: None
rc.IS_WINDOWS = False                  # no Windows sound or input checks here
rc.NO_PICTURE_SECONDS = 6
bad = []


def make(frames, in_front):
    """A recorder whose picture comes from a small program that sends 'frames' pictures and then hangs."""
    cfg = dict(rc.DEFAULT_CONFIG)
    cfg.update(fps=FPS, bitrate="1M", clips_folder=tempfile.mkdtemp(), mic_device="", output_height=0)
    rec = rc.Recorder(cfg, ff)
    rec.audio_info = None
    rec.seg_dir = tempfile.mkdtemp()
    rec.game_in_front = lambda: in_front
    rec.fallback_capture = lambda: "ddagrab"
    rec.zero_copy = False
    feeder = (f"import sys,time,os\n"
              f"for i in range({frames}):\n"
              f"    sys.stdout.buffer.write(os.urandom({W * H * 3})); sys.stdout.buffer.flush(); time.sleep({1 / FPS})\n"
              f"time.sleep(600)\n")
    rec.events = []

    def command():
        rec.events.append((round(time.time() - rec.t0, 1), rec.capture))
        rec.freeze_path = os.path.join(rec.seg_dir, f"freeze_{rec.run:05d}.txt")
        rec.unfreeze_path = os.path.join(rec.seg_dir, f"unfreeze_{rec.run:05d}.txt")
        seg = os.path.join(rec.seg_dir, f"seg_{rec.run:05d}_%07d.ts")
        return [ff, "-hide_banner", "-loglevel", "error", "-y",
                "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "pipe:0",
                "-re", "-f", "lavfi", "-i", "sine=frequency=300:sample_rate=48000",
                "-map", "0:v", "-map", "1:a", "-c:a", "aac",
                "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency", "-pix_fmt", "yuv420p", "-g", str(FPS * 2),
                "-f", "segment", "-segment_time", "2", "-segment_format", "mpegts", "-reset_timestamps", "0", seg]
    rec.build_command = command
    real_popen = subprocess.Popen

    def launch():
        rec.run += 1
        cmd = rec.build_command()
        rec.feed = real_popen([sys.executable, "-c", feeder], stdout=subprocess.PIPE)
        rec.proc = real_popen(cmd, stdin=rec.feed.stdout)
        rec.feed.stdout.close()

    def kill():
        for p in (rec.proc, rec.feed):
            if p and p.poll() is None:
                p.kill()
                p.wait()
        rec.proc = None
    rec._launch, rec._kill = launch, kill
    rec.t0 = time.time()
    return rec


def length(path):
    err = subprocess.run([ff, "-hide_banner", "-i", path], capture_output=True, text=True).stderr
    h, m, s = re.search(r"Duration: (\d+):(\d+):([\d.]+)", err).groups()
    return int(h) * 3600 + int(m) * 60 + float(s)


def run(name, frames, in_front, seconds, check):
    rec = make(frames, in_front)
    rec.start(capture=False)
    rec.t0 = time.time()
    rec.begin_capture("Test game")
    time.sleep(seconds)
    try:
        check(rec)
    except Exception as e:
        bad.append(f"{name}: {e!r}")
    print(name, "capture starts:", rec.events, flush=True)
    rec.capturing = False
    time.sleep(0.6)
    rec.stop()


def stall(rec):
    if [m for _, m in rec.events[:2]] != ["gfxcapture", "gfxcapture"] or rec.events[-1][1] != "ddagrab":
        bad.append(f"stall: expected a restart, then the other method, got {rec.events}")


def behind(rec):
    if len(rec.events) != 1:
        bad.append(f"game not in front: capture was restarted {rec.events}")
    path = rec.save_clip(seconds=10)
    n = length(path)
    print("asked for 10s while the picture is stuck, saved", n)
    if n > 30:
        bad.append(f"a 10 second save came out {n:.0f} seconds long")


def nothing(rec):
    if len(rec.events) < 2 or rec.events[1][1] != "ddagrab":
        bad.append(f"no picture at all: {rec.events}")


jobs = [("stall", 60, True, 50, stall), ("tabbed out", 60, False, 50, behind), ("no picture", 0, False, 10, nothing)]
ts = [threading.Thread(target=run, args=j) for j in jobs]
for i, t in enumerate(ts):
    t.start()
    time.sleep(0.2)
for t in ts:
    t.join()
print("RESULT", "ok" if not bad else "PROBLEM " + "; ".join(bad))
sys.exit(1 if bad else 0)
