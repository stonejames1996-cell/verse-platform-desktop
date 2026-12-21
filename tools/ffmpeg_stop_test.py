#!/usr/bin/env python3
"""Which ways of stopping the recorder's FFmpeg leave a clean last chunk?

The recorder stops FFmpeg with terminate() (a hard kill on Windows) and copes with the cut-off last
chunk when saving. This tries the gentler ways on the FFmpeg it's given, with the same shape of
command the recorder uses (sound on stdin, 2 second .ts chunks), and reports for each: did FFmpeg
exit, how fast, and is the last chunk whole. Nothing in the app changes because of it.

    python tools/ffmpeg_stop_test.py --ffmpeg PATH

On Windows the test runs in a process with no console, like the installed (windowed) app.
"""
import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

WIN = sys.platform == "win32"
NO_WINDOW, NEW_GROUP, DETACHED = 0x08000000, 0x00000200, 0x00000008


def launch(ff, folder, flags):
    cmd = [ff, "-hide_banner", "-loglevel", "warning", "-y",
           "-re", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=30",
           "-f", "s16le", "-ar", "48000", "-ac", "2", "-i", "pipe:0",
           "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-g", "60",
           "-force_key_frames", "expr:gte(t,n_forced*2)", "-c:a", "aac", "-b:a", "192k",
           "-f", "segment", "-segment_time", "2", "-segment_format", "mpegts", "-reset_timestamps", "0",
           os.path.join(folder, "seg_%05d.ts")]
    err = open(os.path.join(folder, "ffmpeg.log"), "ab")
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=err, creationflags=flags)
    stop = threading.Event()

    def feed():   # silence in real time, like the app's sound writer
        block = b"\0" * 1920
        nxt = time.perf_counter()
        while not stop.is_set():
            try:
                p.stdin.write(block)
                p.stdin.flush()
            except (OSError, ValueError):
                return
            nxt += 0.01
            time.sleep(max(0, nxt - time.perf_counter()))

    threading.Thread(target=feed, daemon=True).start()
    return p, stop


def attach_and_signal(pid, event, group):
    """Join the child's hidden console for a moment and send it Ctrl+C / Ctrl+Break."""
    import ctypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.FreeConsole()
    if not k32.AttachConsole(pid):
        return f"AttachConsole failed ({ctypes.get_last_error()})"
    if event == 0:
        # Ctrl+C goes to everything on the console, us included, so we have to ignore it ourselves.
        # (That setting is inherited by programs started afterwards, which is why the app doesn't
        # use this way: the next FFmpeg would ignore Ctrl+C too.)
        k32.SetConsoleCtrlHandler(None, True)
    ok = k32.GenerateConsoleCtrlEvent(event, group)
    err = ctypes.get_last_error()
    time.sleep(0.5)
    k32.FreeConsole()
    if event == 0:
        k32.SetConsoleCtrlHandler(None, False)
    return "sent" if ok else f"GenerateConsoleCtrlEvent failed ({err})"


def chunk_report(ff, folder):
    segs = sorted(x for x in os.listdir(folder) if x.endswith(".ts"))
    if not segs:
        return {"chunks": 0}
    last = os.path.join(folder, segs[-1])
    size = os.path.getsize(last)
    r = subprocess.run([ff, "-hide_banner", "-v", "error", "-i", last, "-f", "null", "-"],
                       capture_output=True, text=True, errors="replace")
    info = subprocess.run([ff, "-hide_banner", "-i", last], capture_output=True, text=True, errors="replace").stderr
    dur = ""
    for line in info.splitlines():
        if "Duration:" in line:
            dur = line.split("Duration:")[1].split(",")[0].strip()
    return {"chunks": len(segs), "last_bytes": size, "whole_packets": size % 188 == 0, "last_duration": dur,
            "read_errors": len([x for x in r.stderr.splitlines() if x.strip()])}


def try_one(ff, name):
    folder = tempfile.mkdtemp(prefix="verse_stoptest_")
    flags = 0
    if WIN:
        flags = NO_WINDOW | (NEW_GROUP if "break" in name or name == "stop_gently" else 0)
    p, stop = launch(ff, folder, flags)
    time.sleep(5)
    row = {"how": name}
    if p.poll() is not None:
        row["note"] = "FFmpeg had already stopped"
    t0 = time.time()
    try:
        if name == "terminate":
            p.terminate()
        elif name == "close stdin":
            stop.set()
            p.stdin.close()
        elif name == "sigint":
            p.send_signal(signal.SIGINT)
        elif name == "ctrl_break":
            p.send_signal(signal.CTRL_BREAK_EVENT)
        elif name == "attach + ctrl_c":
            row["note"] = attach_and_signal(p.pid, 0, 0)
        elif name == "attach + ctrl_break":
            row["note"] = attach_and_signal(p.pid, 1, p.pid)
        elif name == "stop_gently":   # the recorder's own helper
            sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
            import rewind_core as rc
            stop.set()
            p.stdin.close()
            row["note"] = f"returned {rc.stop_gently(p)}"
    except Exception as e:
        row["note"] = f"{type(e).__name__}: {e}"
    try:
        p.wait(6)
        row.update(exited=True, seconds=round(time.time() - t0, 2), code=p.returncode)
    except subprocess.TimeoutExpired:
        row.update(exited=False)
        p.kill()
        p.wait(5)
    stop.set()
    row.update(chunk_report(ff, folder))
    shutil.rmtree(folder, ignore_errors=True)
    return row


def child(ff, out):
    names = (["terminate", "close stdin", "ctrl_break", "attach + ctrl_c", "attach + ctrl_break", "stop_gently",
              "stop_gently", "stop_gently"] if WIN else ["terminate", "close stdin", "sigint", "stop_gently"])
    rows = []
    for n in names:
        try:
            rows.append(try_one(ff, n))
        except Exception as e:
            rows.append({"how": n, "note": f"crashed: {type(e).__name__}: {e}"})
        with open(out, "w", encoding="utf-8") as f:
            json.dump(rows, f)


def run(ff):
    """Runs the tries in a console-less process (Windows) and returns the rows."""
    out = os.path.join(tempfile.mkdtemp(prefix="verse_stoptest_res_"), "rows.json")
    cmd = [sys.executable, os.path.abspath(__file__), "--ffmpeg", ff, "--child", out]
    with open(out + ".err", "wb") as err:
        subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=err,
                       creationflags=DETACHED if WIN else 0, timeout=240)
    try:
        with open(out, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        with open(out + ".err", "rb") as f:
            return [{"how": "all", "note": "test didn't finish: " + f.read().decode(errors="replace")[-300:]}]


def show(rows):
    for r in rows:
        print("  " + "  ".join(f"{k}={v}" for k, v in r.items()))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--ffmpeg", default=shutil.which("ffmpeg") or "ffmpeg")
    ap.add_argument("--child")
    a = ap.parse_args()
    if a.child:
        child(a.ffmpeg, a.child)
    else:
        show(run(a.ffmpeg))
