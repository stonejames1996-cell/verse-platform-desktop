"""
Windows only, needs the finished installer in Output: what happens when someone opens Verse while an update is
being installed? Installs the app for real (for this user), then updates it twice with Verse opened in the middle:
  * the old way (the app just starts): for information, this is what left W with new program + old pages on 26 Dec 2026
  * the way it works now: the app steps aside, everything gets replaced, and the installer opens the app after
Prints "RESULT ok" or what went wrong. Run by win_checks.py.
"""
import glob
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import psutil   # noqa: E402
import updater   # noqa: E402

APP = os.path.join(os.environ["LOCALAPPDATA"], "Programs", "Verse Platform")
EXE = os.path.join(APP, "Verse Platform.exe")
PAGE = os.path.join(APP, "_internal", "ui", "index.html")
NOTE = os.path.join(os.environ["APPDATA"], "Verse Platform", "open_after_update")
QUIET = ["/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CURRENTUSER"]


def running():
    return [p for p in psutil.process_iter(["name"]) if (p.info["name"] or "").lower() == "verse platform.exe"]


def stop_app():
    for p in running():
        try:
            p.kill()
            p.wait(10)
        except psutil.Error:
            pass


def update(setup, args):
    """Marks the page as old, starts the update, opens Verse as soon as the program file itself is new."""
    stop_app()
    with open(PAGE, "w") as f:
        f.write("OLD PAGE")
    os.utime(EXE, (1, 1))
    s = subprocess.Popen([setup, *QUIET])
    end = time.time() + 60
    seen = False
    while time.time() < end and s.poll() is None:
        seen = seen or updater.installer_running()
        try:
            if os.path.getmtime(EXE) > 1000 and os.path.getsize(EXE) > 1000000:
                break
        except OSError:
            pass
        time.sleep(0.02)
    app = None
    for _ in range(100):
        try:
            app = subprocess.Popen([EXE, *args])
            break
        except OSError:
            time.sleep(0.05)
    during = s.poll() is None
    code = s.wait(180)
    with open(PAGE, encoding="utf-8") as f:
        fresh = "Teamfight Tactics" in f.read()
    return {"installer seen": seen, "opened during the install": during, "installer exit": code,
            "page replaced": fresh, "app": app}


def run():
    wrong = []
    setup = max(glob.glob(os.path.abspath("Output/*.exe")), key=os.path.getmtime)
    code = subprocess.run([setup, *QUIET], timeout=240).returncode
    if code or not os.path.exists(EXE):
        return [f"the installer didn't install (exit {code})"]
    try:
        r = update(setup, ["--after-update", "--background"])
        r.pop("app")
        print("  before the fix:", r)
        subprocess.run([setup, *QUIET], timeout=240)
        stop_app()
        r = update(setup, [])
        app = r.pop("app")
        try:
            r["app stepped aside"] = app.wait(20) == 0
        except Exception:
            r["app stepped aside"] = False
        for _ in range(40):
            if running() and not os.path.exists(NOTE):
                break
            time.sleep(0.5)
        r["opened again after"] = bool(running())
        r["note cleared"] = not os.path.exists(NOTE)
        print("  now:", r)
        wrong += [k for k, v in r.items() if k != "installer exit" and not v]
        if r["installer exit"]:
            wrong.append(f"installer exit {r['installer exit']}")
        with open(os.path.join(APP, "_internal", "zz_installed.txt")) as f:
            if f.read().strip() != updater.APP_VERSION:
                wrong.append("zz_installed.txt has the wrong version: every app would reinstall over and over")
    finally:
        stop_app()
    return wrong


if __name__ == "__main__":
    bad = run()
    print("RESULT", "ok" if not bad else "; ".join(bad))
    sys.exit(1 if bad else 0)
