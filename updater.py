"""
Auto update. Release info comes from the Verse website (SITE_LATEST), with GitHub Releases as the backup.

Every release the GitHub workflow publishes includes "VersePlatformSetup.exe". The app checks
the latest release a minute after starting and then every 2 hours. When a newer version is out
it downloads the installer quietly, checks it, and then:
  * installs it straight away if nothing is being recorded and the window isn't open
    (for example right after Windows starts), or
  * offers "Update now" in the tray and in My clips, and installs it next time the app quits.
The installer runs silently, keeps settings and clips, and reopens the app when it's done.
"""

import hashlib
import json
import logging
import os
import re
import subprocess
import tempfile
import threading
import time
import urllib.request

from rewind_core import APP_VERSION, DATA_DIR, FROZEN, IS_WINDOWS, RES, UPDATE_REPO

log = logging.getLogger("verse.update")

ASSET_NAME = "VersePlatformSetup.exe"
CHECK_EVERY = 2 * 3600
SITE_LATEST = "https://verseplatform.gg/functions/desktopLatest"
FOLDER = os.path.join(tempfile.gettempdir(), "VersePlatformUpdate")
UA = f"VersePlatform/{APP_VERSION}"


def _ver(s):
    """'v1.2.10' -> (1, 2, 10)"""
    return tuple(int(x) for x in re.findall(r"\d+", s or "")[:3]) or (0,)


MUTEX = "VersePlatformInstalling"      # SetupMutex in installer.iss
OPEN_AFTER = os.path.join(DATA_DIR, "open_after_update")


def installer_running():
    """Is our installer copying files right now?"""
    if not IS_WINDOWS:
        return False
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32")
    k.OpenMutexW.argtypes, k.OpenMutexW.restype = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR], wintypes.HANDLE
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    h = k.OpenMutexW(0x00100000, False, MUTEX)     # SYNCHRONIZE
    if h:
        k.CloseHandle(h)
    return bool(h)


def wait_for_installer(args):
    """Opened in the middle of an update? Running now would lock files the installer still has to replace,
    and leave half of the old version behind. True = close straight away, the installer opens the app after."""
    if "--after-update" in args or not installer_running():
        try:
            os.remove(OPEN_AFTER)
        except OSError:
            pass
        return False
    try:
        open(OPEN_AFTER, "w").close()
    except OSError:
        pass
    return True


def half_installed():
    """An update was cut short: this program is new, but files next to it are still the old ones."""
    if not FROZEN:
        return False
    try:
        with open(os.path.join(RES, "zz_installed.txt"), encoding="utf-8") as f:
            return f.read().strip() != APP_VERSION
    except OSError:
        return True


# what to compare releases with: a half installed version gets installed again
HAVE = "0.0.0" if half_installed() else APP_VERSION


def _get_json(url, headers):
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)


def _from_site(d):
    """The website answers {"version", "notes", "url", "size", "sha256"}. The installer link must be
    https and must come with its sha256, so a wrong or swapped file is never installed."""
    version, url, sha = str(d.get("version") or ""), str(d.get("url") or ""), str(d.get("sha256") or "").lower()
    if not re.fullmatch(r"v?\d+\.\d+\.\d+", version):
        raise ValueError("no version")
    if not url.startswith("https://") or not re.fullmatch(r"[0-9a-f]{64}", sha):
        raise ValueError("no safe installer link")
    return {"tag_name": "v" + version.lstrip("v"), "body": d.get("notes") or "",
            "assets": [{"name": ASSET_NAME, "size": int(d.get("size") or 0), "digest": "sha256:" + sha,
                        "browser_download_url": url}]}


class Updater:
    def __init__(self, on_ready):
        self.on_ready = on_ready          # called with the new version once the installer is downloaded
        self.version = ""                 # newer version that's ready to install
        self.notes = ""
        self.path = ""
        self.installing = False
        self._busy = threading.Lock()

    @property
    def enabled(self):
        return bool(UPDATE_REPO) and "/" in UPDATE_REPO

    def cleanup(self):
        """Removes installers for versions that are already installed."""
        try:
            for f in os.listdir(FOLDER):
                m = re.fullmatch(r"VersePlatformSetup-v(\d+\.\d+\.\d+)\.exe(\.part)?", f)
                if m and _ver(m.group(1)) <= _ver(HAVE):
                    os.remove(os.path.join(FOLDER, f))
        except OSError:
            pass

    def start(self):
        self.cleanup()
        if not self.enabled:
            log.info("Auto update is off (no UPDATE_REPO set)")
            return
        threading.Thread(target=self._loop, daemon=True).start()

    def pending_on_disk(self):
        """An update downloaded (and checked) by an earlier run that never got installed."""
        best = None
        try:
            for f in os.listdir(FOLDER):
                m = re.fullmatch(r"VersePlatformSetup-v(\d+\.\d+\.\d+)\.exe", f)
                if m and _ver(m.group(1)) > _ver(HAVE) and (not best or _ver(m.group(1)) > _ver(best[0])):
                    best = (m.group(1), os.path.join(FOLDER, f))
        except OSError:
            pass
        return best

    def use_pending(self):
        found = self.pending_on_disk()
        if found:
            self.version, self.path = found
            log.info("Update %s was already downloaded", self.version)
        return bool(found)

    def _loop(self):
        time.sleep(8)  # let recording and the window settle first
        while True:
            try:
                self.check()
            except Exception:
                log.warning("Update check failed", exc_info=True)
            time.sleep(CHECK_EVERY)

    @property
    def busy(self):
        return self._busy.locked()

    def check(self, wait=0):
        """Looks for a newer release. Also replaces an already downloaded update when an even newer one is
        out (two releases in a day). wait: seconds to wait if a check or download is already running."""
        if self.installing:
            return
        got = self._busy.acquire(timeout=wait) if wait else self._busy.acquire(blocking=False)
        if not got:
            return
        try:
            rel = self._latest()
            latest = rel.get("tag_name", "")
            if self.version and _ver(latest) <= _ver(self.version):
                return
            if _ver(latest) <= _ver(HAVE):
                log.info("Up to date (%s, latest %s)", APP_VERSION, latest)
                return
            asset = next((a for a in rel.get("assets", []) if a.get("name") == ASSET_NAME), None)
            if not asset:
                log.warning("Release %s has no %s", latest, ASSET_NAME)
                return
            path = self._download(asset, latest)
            self.version = latest.lstrip("v")
            self.notes = (rel.get("body") or "").strip()
            self.path = path
            log.info("Update %s downloaded to %s", self.version, path)
            self.on_ready(self.version)
        finally:
            self._busy.release()

    def _latest(self):
        """The newest release. Asks the Verse website first (SITE_LATEST), then GitHub, so the app keeps
        updating whichever one is up. Both answers end up in GitHub's shape."""
        try:
            return _from_site(_get_json(SITE_LATEST, {"User-Agent": UA}))
        except Exception as e:
            log.info("Verse website has no update info yet (%s), asking GitHub", e)
        return _get_json(f"https://api.github.com/repos/{UPDATE_REPO}/releases/latest",
                         {"User-Agent": UA, "Accept": "application/vnd.github+json"})

    def _download(self, asset, tag):
        os.makedirs(FOLDER, exist_ok=True)
        path = os.path.join(FOLDER, f"VersePlatformSetup-{tag}.exe")
        if os.path.exists(path) and asset.get("size") and os.path.getsize(path) == asset["size"]:
            return path  # already downloaded by an earlier run
        part = path + ".part"
        h = hashlib.sha256()
        req = urllib.request.Request(asset["browser_download_url"], headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=60) as r, open(part, "wb") as f:
            while True:
                chunk = r.read(1 << 20)
                if not chunk:
                    break
                h.update(chunk)
                f.write(chunk)
        size = os.path.getsize(part)
        if asset.get("size") and size != asset["size"]:
            os.remove(part)
            raise IOError(f"Update download was incomplete ({size} of {asset['size']} bytes)")
        digest = asset.get("digest") or ""   # GitHub gives "sha256:<hex>" for release files
        if digest.startswith("sha256:") and digest[7:].lower() != h.hexdigest():
            os.remove(part)
            raise IOError("Update download didn't match its checksum")
        os.replace(part, path)
        return path

    def install(self, relaunch=True, background=False):
        """Start the silent installer. The caller should quit the app straight after."""
        if not self.path or not os.path.exists(self.path) or self.installing:
            return False
        self.installing = True
        log.info("Installing update %s", self.version)
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        args = [self.path, "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"]
        if relaunch:
            args.append("/RELAUNCH=background" if background else "/RELAUNCH")
        subprocess.Popen(args, creationflags=flags, close_fds=True)
        return True
