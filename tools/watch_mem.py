#!/usr/bin/env python3
"""watch_mem.py <pid> [seconds]: sample the Verse app and its children once a second.

Run it against the app's main process while it sits in the tray, while it records a game, and while
a clip saves (press the save key while this runs). The peak column and the per-process breakdown
show which phase owns the memory.
Windows: private bytes (Task Manager's "Commit size"); elsewhere RSS.
"""
import sys
import time

import psutil


def total(pid):
    try:
        p = psutil.Process(pid)
        procs = [p] + p.children(recursive=True)
    except psutil.Error:
        return 0, []
    out, names = 0, []
    for q in procs:
        try:
            mi = q.memory_info()
            n = getattr(mi, "private", mi.rss)
            out += n
            names.append(f"{q.name()}:{n >> 20}M")
        except psutil.Error:
            pass
    return out, names


def main():
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    pid = int(sys.argv[1])
    secs = int(sys.argv[2]) if len(sys.argv) > 2 else 60
    peak = 0
    for _ in range(secs):
        t, names = total(pid)
        peak = max(peak, t)
        print(f"{time.strftime('%H:%M:%S')} total={t >> 20}M peak={peak >> 20}M " + " ".join(names), flush=True)
        time.sleep(1)


if __name__ == "__main__":
    main()
