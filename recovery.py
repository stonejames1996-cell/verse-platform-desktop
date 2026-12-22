"""Getting footage back after a crash.

The recorder keeps the last couple of minutes as small files in %TEMP%\\VersePlatform\\buffer_<pid>. A normal
quit deletes that folder. If the app (or the PC) went down in the middle of a game, the folder is still there the
next time Verse starts: this finds it, offers the footage back as a clip and tidies up what nobody wants.

  owner.txt     written when a recorder starts, so a folder whose app is still running is never touched
  session.json  only there while a game is being recorded. No session.json = nothing worth offering
                (the game had ended, or Verse was on "Always record" when Windows shut down)
"""
import glob
import json
import logging
import os
import shutil
import tempfile
import threading
import time

log = logging.getLogger("Verse Platform")

KEEP_DAYS = 3        # an offer nobody answers is thrown away after this
MIN_SECONDS = 10     # less than this isn't worth asking about
PREFIX = "buffer_"


def root_dir():
    return os.path.join(tempfile.gettempdir(), "VersePlatform")


def mark_owner(folder):
    try:
        with open(os.path.join(folder, "owner.txt"), "w", encoding="utf-8") as f:
            f.write(str(os.getpid()))
    except OSError:
        pass


def mark_session(folder, game):
    """A game started recording (or stopped, with game="")."""
    path = os.path.join(folder, "session.json")
    try:
        if game:
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"game": game, "started": time.time()}, f)
        elif os.path.exists(path):
            os.remove(path)
    except OSError:
        pass


def _chunks(folder):
    out = []
    for p in sorted(glob.glob(os.path.join(glob.escape(folder), "seg_*.ts"))):
        try:
            if os.path.getsize(p) > 4096:
                out.append(p)
        except OSError:
            pass
    return out


def _last_write(folder, chunks):
    times = []
    for p in chunks or [folder]:
        try:
            times.append(os.path.getmtime(p))
        except OSError:
            pass
    return max(times, default=0.0)


def _owner_alive(folder):
    """Is the app that made this folder still running? Windows hands old process numbers out again, so a
    process that started after the folder was made is somebody else."""
    import psutil
    try:
        pid = int(os.path.basename(folder)[len(PREFIX):].split("_")[0])
    except ValueError:
        return False
    try:
        p = psutil.Process(pid)
        owner = os.path.join(folder, "owner.txt")
        if os.path.exists(owner):
            return p.create_time() <= os.path.getmtime(owner) + 2
        name = p.name().lower()      # folders from before 1.6.7 have no owner.txt
        return "verse" in name or "python" in name
    except psutil.NoSuchProcess:
        return False
    except Exception:
        return True      # can't tell: leave it alone


def _stop_orphans(folders):
    """An FFmpeg that outlived its app would keep filling the drive (and keep the folder in use)."""
    import psutil
    names = {os.path.basename(f).lower() for f in folders}
    if not names:
        return
    for p in psutil.process_iter(["name"]):
        try:
            if "ffmpeg" not in (p.info["name"] or "").lower():
                continue
            parts = {x for a in p.cmdline() for x in a.lower().replace("\\", "/").split("/")}
            if parts & names:
                log.info("Stopping a recorder left running after a crash")
                p.kill()
                p.wait(5)
        except (psutil.Error, OSError):
            pass


class Recovery:
    def __init__(self, seconds_per_chunk=2, root=None):
        self.step = seconds_per_chunk
        self.root = root or root_dir()
        self.lock = threading.Lock()
        self.found = []          # [{"folder", "game", "seconds", "when"}], newest first
        self.state = "checking"  # checking, idle, saving, saved, failed
        self.clip_id = ""

    def set_aside_own(self):
        """Before the recorder starts: if Windows gave this run the same number as the one that crashed,
        its folder would be wiped as our own."""
        own = os.path.join(self.root, f"{PREFIX}{os.getpid()}")
        if os.path.isdir(own):
            try:
                os.rename(own, f"{own}_{int(time.time())}")
            except OSError:
                pass

    def scan(self):
        own = f"{PREFIX}{os.getpid()}"
        try:
            dead = []
            for f in glob.glob(os.path.join(glob.escape(self.root), PREFIX + "*")):
                name = os.path.basename(f)
                if not os.path.isdir(f) or name == own:
                    continue
                if not name.startswith(own + "_") and _owner_alive(f):
                    continue
                dead.append(f)
            _stop_orphans(dead)
            offers = []
            for f in dead:
                chunks = _chunks(f)
                when = _last_write(f, chunks)
                game = ""
                try:
                    with open(os.path.join(f, "session.json"), encoding="utf-8") as fh:
                        game = str(json.load(fh).get("game") or "")
                except (OSError, ValueError, AttributeError):
                    pass
                seconds = len(chunks) * self.step
                if game and seconds >= MIN_SECONDS and time.time() - when < KEEP_DAYS * 86400:
                    offers.append({"folder": f, "game": game, "seconds": seconds, "when": when})
                else:
                    self._delete(f)
            offers.sort(key=lambda o: o["when"], reverse=True)
            with self.lock:
                self.found = offers
                self.state = "idle"
            for o in offers:
                log.info("Found %ss of %s from before a crash, offering it back", o["seconds"], o["game"])
            self._tidy_saves()
        except Exception:
            log.exception("Looking for footage from a crash failed")
            self.state = "idle"

    def _tidy_saves(self):
        """Half-made clips from a crash in the middle of a save."""
        for f in glob.glob(os.path.join(glob.escape(tempfile.gettempdir()), "verse_platform_save_*")):
            try:
                if time.time() - os.path.getmtime(f) > 86400:
                    shutil.rmtree(f, ignore_errors=True)
            except OSError:
                pass

    def _delete(self, folder):
        if (os.path.dirname(os.path.abspath(folder)) == os.path.abspath(self.root)
                and os.path.basename(folder).startswith(PREFIX)):
            shutil.rmtree(folder, ignore_errors=True)
            log.info("Cleared leftover recording files%s", " (some are still in use)" if os.path.exists(folder) else "")

    def info(self):
        with self.lock:
            if self.state != "idle":
                return {"state": self.state, "clip": self.clip_id}
            if not self.found:
                return None
            o = self.found[0]
            return {"state": "offer", "game": o["game"], "seconds": int(o["seconds"])}

    def save(self, make):
        """make(chunks, game, when) -> the new clip's id, or "". Runs in its own thread."""
        with self.lock:
            if self.state != "idle" or not self.found:
                return False
            offer = self.found[0]
            self.state = "saving"

        def work():
            clip = ""
            try:
                clip = make(_chunks(offer["folder"]), offer["game"], offer["when"]) or ""
            except Exception:
                log.exception("Saving footage from a crash failed")
            with self.lock:
                self.clip_id = clip
                self.state = "saved" if clip else "failed"
                self.found = [o for o in self.found if o is not offer]
            if clip:       # if it failed the files stay until they're too old, in case we need them
                self._delete(offer["folder"])
        threading.Thread(target=work, daemon=True, name="recovery").start()
        return True

    def drop(self):
        with self.lock:
            if self.state != "idle" or not self.found:
                return False
            offer = self.found.pop(0)
        threading.Thread(target=self._delete, args=(offer["folder"],), daemon=True).start()
        return True

    def done(self):
        """The page has shown "saved" or "failed": ready for the next one, if there is one."""
        with self.lock:
            if self.state in ("saved", "failed"):
                self.state, self.clip_id = "idle", ""
