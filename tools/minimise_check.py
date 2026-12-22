"""
Windows only: does minimise_quietly() really minimise the app's kind of window (pywebview / WebView2), does the
app hear about it (that's what unloads the page), does another window keep the keyboard, and does it come back?
Prints "RESULT ok" or what went wrong. Run by win_checks.py.
"""
import ctypes
import os
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import rewind_core as rc   # noqa: E402
import webview   # noqa: E402

GAME = ("import tkinter as t; r=t.Tk(); r.title('Fake game'); r.geometry('500x400+0+0'); r.lift(); "
        "r.after(200, r.focus_force); r.after(40000, r.destroy); r.mainloop()")
u = ctypes.WinDLL("user32")
u.GetForegroundWindow.restype = ctypes.c_void_p
u.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
u.FindWindowW.restype = ctypes.c_void_p
u.SetForegroundWindow.argtypes = [ctypes.c_void_p]
u.IsIconic.argtypes = [ctypes.c_void_p]
wrong, seen = [], []


def go(win):
    game = None
    try:
        time.sleep(4)
        hwnd = int(win.native.Handle.ToInt64())
        game = subprocess.Popen([sys.executable, "-c", GAME])
        time.sleep(4)
        fake = u.FindWindowW(None, "Fake game")
        u.SetForegroundWindow(fake)     # allowed: this process has the front window right now
        time.sleep(1)
        front = u.GetForegroundWindow()
        print("the game is in front:", bool(fake) and front == fake)
        if not fake or front != fake:
            wrong.append("couldn't put the fake game in front, so the test means nothing")
        if not rc.minimise_quietly(hwnd):
            wrong.append("Windows said there was nothing to minimise")
        time.sleep(2)
        if not u.IsIconic(hwnd):
            wrong.append("the window didn't minimise")
        if "minimized" not in seen:
            wrong.append("the app wasn't told it was minimised")
        if u.GetForegroundWindow() != front:
            wrong.append("the window in front changed")
        win.restore()
        time.sleep(2)
        if u.IsIconic(hwnd) or "restored" not in seen:
            wrong.append("it didn't come back")
        print("events:", seen)
    except Exception as e:
        wrong.append(repr(e))
    print("RESULT ok" if not wrong else "RESULT " + "; ".join(wrong), flush=True)
    if game:
        game.kill()
    os._exit(0)


w = webview.create_window("Verse check", html="<p>hello</p>", width=700, height=500)
w.events.minimized += lambda: seen.append("minimized")
w.events.restored += lambda: seen.append("restored")
threading.Timer(90, lambda: (print("RESULT timed out", flush=True), os._exit(0))).start()
webview.start(go, w, gui="edgechromium")
