"""
Clip library: keeps track of every saved clip (game, length, thumbnail, posted to Verse or not),
makes trimmed copies for posting, and serves clips + thumbnails to the app window through a
tiny local web server on 127.0.0.1. Clips never leave the PC unless the player posts one.
"""

import datetime
import re
import http.server
import json
import logging
import os
import secrets
import shutil
import socketserver
import subprocess
import tempfile
import threading
import time
import urllib.parse
import uuid

log = logging.getLogger("Verse Platform")
NO_WINDOW = 0x08000000 if os.name == "nt" else 0

# websites allowed to read clips from this PC (only when the player hits Publish)
ALLOWED_ORIGINS = {"https://verseplatform.gg", "https://www.verseplatform.gg",
                   "https://verse-platform-ac398069.base44.app"}


def probe_duration(ff, path):
    try:
        r = subprocess.run([ff, "-hide_banner", "-i", path], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=20, creationflags=NO_WINDOW)
        m = re.search(rb"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", r.stderr)
        if m:
            h, mi, sec = m.groups()
            return int(h) * 3600 + int(mi) * 60 + float(sec)
    except Exception:
        pass
    return 0.0


def probe_height(ff, path):
    try:
        r = subprocess.run([ff, "-hide_banner", "-i", path], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=20, creationflags=NO_WINDOW)
        m = re.search(rb"Video:.*?, (\d{2,5})x(\d{2,5})", r.stderr)
        if m:
            return int(m.group(2))
    except Exception:
        pass
    return 1080


def probe_video(ff, path):
    """(width, height, frames a second) of a clip's picture. Falls back to 1920x1080 at 60."""
    try:
        r = subprocess.run([ff, "-hide_banner", "-i", path], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=20, creationflags=NO_WINDOW)
        line = re.search(rb"Stream #0:\d+.*?: Video:.*", r.stderr)
        if line:
            size = re.search(rb", (\d{2,5})x(\d{2,5})", line.group(0))
            rate = re.search(rb"([\d.]+) tbr", line.group(0)) or re.search(rb"([\d.]+) fps", line.group(0))
            fps = float(rate.group(1)) if rate else 60.0
            if abs(fps - round(fps)) < 0.6:      # 59.94 and a capture's "59.55" are 60 for our purposes
                fps = float(round(fps))
            if size:
                return int(size.group(1)), int(size.group(2)), min(240.0, max(15.0, fps))
    except Exception:
        pass
    return 1920, 1080, 60.0


def probe_matrix(ff, path):
    """ "601" or "709": how the clip's colours are stored, the way a browser will read them (the tag if
    there is one, else 709 for HD and 601 for smaller pictures)."""
    try:
        r = subprocess.run([ff, "-hide_banner", "-i", path], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=20, creationflags=NO_WINDOW)
        line = re.search(rb"Stream #0:\d+.*?: Video:.*", r.stderr)
        if line:
            text = line.group(0)
            tags = re.search(rb"yuv\w+\(([^)]*)\)", text)
            for part in (tags.group(1).split(b",") if tags else []):
                space = part.strip().split(b"/")[0]
                if space in (b"bt470bg", b"smpte170m", b"bt470m"):
                    return "601"
                if space == b"bt709":
                    return "709"
            size = re.search(rb", (\d{2,5})x(\d{2,5})", text)
            if size and int(size.group(2)) < 720:
                return "601"
    except Exception:
        pass
    return "709"


def probe_codecs(ff, path):
    """(video codec, pixel format, audio codec or "") of a file, from FFmpeg's description. ("", "", "") if unreadable."""
    try:
        r = subprocess.run([ff, "-hide_banner", "-i", path], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=20, creationflags=NO_WINDOW)
        text = r.stderr.decode("utf-8", "replace")
        v = re.search(r"Stream #0:\d+.*?: Video: (\w+)[^,]*, (\w+)", text)
        a = re.search(r"Stream #0:\d+.*?: Audio: (\w+)", text)
        return (v.group(1) if v else "", v.group(2) if v else "", a.group(1) if a else "")
    except Exception:
        return ("", "", "")


VIDEO_TYPES = (".mp4", ".m4v", ".mov", ".mkv", ".webm", ".avi", ".wmv", ".flv", ".ts")
IMPORT_FOLDER = "Added videos"


def probe_audio_tracks(ff, path):
    try:
        r = subprocess.run([ff, "-hide_banner", "-i", path], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=20, creationflags=NO_WINDOW)
        return len(re.findall(rb"Stream #0:\d+.*?: Audio:", r.stderr))
    except Exception:
        return 0


# how good each auto highlight is, used to pick the best clips for weekly recaps
HIGHLIGHT_RANK = [("penta", 10), ("quadra", 9), ("steal", 8), ("triple", 6), ("ace", 5.8), ("victory", 5.5),
                  ("baron", 5), ("elder", 5), ("double", 4), ("teamfight", 3.5), ("first blood", 3),
                  ("dragon", 2.5), ("inhibitor", 2), ("tower", 1.5), ("kill", 1), ("defeat", 0.5), ("death", 0.5)]


def highlight_score(label):
    label = (label or "").lower()
    return max([r for k, r in HIGHLIGHT_RANK if k in label] or [0])


LOW_PRIORITY = 0x00004000 if os.name == "nt" else 0   # BELOW_NORMAL_PRIORITY_CLASS, so games stay smooth


def recycle(paths):
    """Moves files to the Windows Recycle Bin. Elsewhere (testing on Linux) just deletes them."""
    if os.name != "nt":
        for p in paths:
            try:
                os.remove(p)
            except OSError:
                pass
        return
    import ctypes
    from ctypes import wintypes as wt

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [("hwnd", wt.HWND), ("wFunc", wt.UINT), ("pFrom", ctypes.c_void_p), ("pTo", ctypes.c_void_p),
                    ("fFlags", wt.WORD), ("fAnyOperationsAborted", wt.BOOL), ("hNameMappings", ctypes.c_void_p),
                    ("lpszProgressTitle", wt.LPCWSTR)]
    text = "\0".join(os.path.abspath(p) for p in paths) + "\0\0"   # list ends with a double null
    buf = (ctypes.c_wchar * len(text))(*text)
    op = SHFILEOPSTRUCTW(None, 3, ctypes.cast(buf, ctypes.c_void_p), None,
                         0x0004 | 0x0010 | 0x0040 | 0x0400, 0, None, None)  # silent, no prompts, allow undo, no error UI
    sh = ctypes.WinDLL("shell32")
    sh.SHFileOperationW.argtypes = [ctypes.POINTER(SHFILEOPSTRUCTW)]
    r = sh.SHFileOperationW(ctypes.byref(op))
    if r:
        log.warning("Recycle Bin move returned %s", r)


def safe_file(text):
    return "".join(ch for ch in (text or "") if ch not in '<>:"/\\|?*').strip()[:80] or "Clip"


class ExportError(Exception):
    pass


class ClipLibrary:
    def __init__(self, clips_folder, data_dir, ff):
        self.ff = ff
        self.clips_folder = clips_folder
        self.thumb_dir = os.path.join(data_dir, "thumbnails")
        self.export_dir = os.path.join(data_dir, "exports")
        os.makedirs(self.export_dir, exist_ok=True)
        self.index_path = os.path.join(data_dir, "clips.json")
        os.makedirs(self.thumb_dir, exist_ok=True)
        self.lock = threading.RLock()
        self.clips = {}
        self.stats_path = os.path.join(data_dir, "stats.json")
        self.stats = {"clips_saved": 0, "highlights": {}, "vertical_exports": 0, "recaps": 0, "posts": 0,
                      "first_seen": datetime.datetime.now().isoformat(timespec="seconds")}
        try:
            with open(self.stats_path, encoding="utf-8") as f:
                self.stats.update(json.load(f))
        except Exception:
            pass
        self.matches_path = os.path.join(data_dir, "matches.json")
        self.matches = {}   # one entry per League match: mode, champion, result, K/D/A...
        try:
            with open(self.matches_path, encoding="utf-8") as f:
                self.matches = {m["id"]: m for m in json.load(f)}
        except Exception:
            pass
        try:
            with open(self.index_path, encoding="utf-8") as f:
                for c in json.load(f):
                    self.clips[c["id"]] = c
        except FileNotFoundError:
            pass
        except Exception as e:
            log.warning("Clip list unreadable, rebuilding it (%s)", e)

    # ---- storage
    def _save(self):
        tmp = self.index_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(list(self.clips.values()), f, indent=1)
        os.replace(tmp, self.index_path)

    def bump_stat(self, key, label=""):
        """Counts things for Verse badges: clips saved, each highlight type, exports, recaps, posts."""
        with self.lock:
            if label:
                h = self.stats.setdefault("highlights", {})
                for part in label.split(" + "):
                    part = part.strip().lower()
                    if part:
                        h[part] = h.get(part, 0) + 1
            if key:
                self.stats[key] = self.stats.get(key, 0) + 1
            try:
                with open(self.stats_path, "w", encoding="utf-8") as f:
                    json.dump(self.stats, f, indent=1)
            except OSError:
                pass

    def save_match(self, match):
        """Adds or updates a match. Fields not in this update (like the end of game "summary") are kept."""
        with self.lock:
            merged = {**self.matches.get(match["id"], {}), **match}
            if self.matches.get(match["id"]) == merged:
                return
            self.matches[match["id"]] = merged
            tmp = self.matches_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(list(self.matches.values()), f, indent=1)
            os.replace(tmp, self.matches_path)

    def list_matches(self):
        with self.lock:
            used = {c.get("match") for c in self.clips.values()}
            return [dict(m) for m in self.matches.values() if m["id"] in used]

    def abs_path(self, clip):
        return os.path.join(self.clips_folder, clip["path"])

    def thumb_path(self, clip):
        return os.path.join(self.thumb_dir, clip["thumb"]) if clip.get("thumb") else ""

    def strip_path(self, clip):
        """A row of 10 small frames across the whole clip, shown behind the trim bar. Made the first time
        the clip is opened (keyframes only, so it takes a moment even for long clips)."""
        out = os.path.join(self.thumb_dir, f"{clip['id']}.strip.jpg")
        if os.path.exists(out):
            return out
        src = self.abs_path(clip)
        dur = float(clip.get("duration") or 0)
        if not os.path.exists(src) or dur <= 0:
            return ""
        tmp = out + ".tmp.jpg"
        try:
            fast = ["-skip_frame", "nokey"] if dur >= 30 else []   # short clips may not have 10 keyframes
            subprocess.run([self.ff, "-hide_banner", "-loglevel", "error", "-y", *fast, "-i", src,
                            "-vf", f"fps={10 / dur:.5f},scale=192:-2,tile=10x1", "-frames:v", "1", "-q:v", "5", tmp],
                           timeout=60, creationflags=NO_WINDOW, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if os.path.exists(tmp):
                os.replace(tmp, out)
        except Exception:
            pass
        return out if os.path.exists(out) else ""

    WAVE_BARS = 240

    def wave_path(self, clip):
        """How loud the clip is along its length (WAVE_BARS numbers from 0 to 1), for the sound bar under
        the trim bar. Saved as a small JSON file the first time the clip is opened; [] if it has no sound."""
        out = os.path.join(self.thumb_dir, f"{clip['id']}.wave.json")
        if os.path.exists(out):
            return out
        src = self.abs_path(clip)
        if not os.path.exists(src):
            return ""
        try:
            import array
            import math
            rate = 2000   # plenty for a bar chart, and quick to read
            r = subprocess.run([self.ff, "-hide_banner", "-loglevel", "error", "-i", src, "-map", "0:a:0?", "-ac", "1",
                                "-ar", str(rate), "-f", "s16le", "-"], capture_output=True, timeout=60, creationflags=NO_WINDOW)
            samples = array.array("h")
            samples.frombytes(r.stdout[: len(r.stdout) // 2 * 2])
            peaks = []
            if len(samples) >= self.WAVE_BARS:
                step = len(samples) / self.WAVE_BARS
                for i in range(self.WAVE_BARS):
                    part = samples[int(i * step): int((i + 1) * step)]
                    peaks.append(math.sqrt(sum(x * x for x in part) / max(1, len(part))))   # loudness, not single spikes
                top = max(peaks) or 1
                peaks = [round(math.sqrt(p / top), 3) for p in peaks]   # square root so quiet parts still show
            tmp = out + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(peaks, f)
            os.replace(tmp, out)
        except Exception:
            log.exception("Couldn't read the clip's sound for the sound bar")
            return ""
        return out

    def list(self):
        with self.lock:
            return sorted((dict(c) for c in self.clips.values()), key=lambda c: c.get("created", ""), reverse=True)

    def get(self, clip_id):
        with self.lock:
            c = self.clips.get(clip_id)
            return dict(c) if c else None

    # ---- adding clips
    def add(self, path, game="", highlight="", match=None, extra=None):
        rel = os.path.relpath(path, self.clips_folder)
        with self.lock:
            for c in self.clips.values():
                if c["path"] == rel:
                    return c
        with self.lock:
            if match:   # inside a match folder: "Clip 1", "Clip 2"... for the ones saved with the key
                number = 1 + sum(1 for c in self.clips.values() if c.get("match") == match and not c.get("highlight"))
                title = highlight or f"Clip {number}"
            else:
                number = 1 + sum(1 for c in self.clips.values() if c.get("game", "") == game)
                title = highlight or f"{game or 'Clip'} #{number}"
        clip = {
            "id": uuid.uuid4().hex[:12],
            "path": rel,
            "title": title,
            "game": game,
            "highlight": highlight,
            "match": match,
            "created": datetime.datetime.fromtimestamp(os.path.getmtime(path)).isoformat(timespec="seconds"),
            "duration": round(probe_duration(self.ff, path), 1),
            "size": os.path.getsize(path),
            "thumb": "",
            "posted": None,   # {"at": "...", "url": "..."} once it's on Verse
        }
        clip.update(extra or {})   # e.g. {"review": True} for death review clips, {"squad": {...}} for squad POV
        clip["thumb"] = self._make_thumb(path, clip["id"], clip["duration"])
        with self.lock:
            self.clips[clip["id"]] = clip
            self._save()
        return clip

    def _make_thumb(self, path, clip_id, duration):
        name = f"{clip_id}.jpg"
        at = str(min(3.0, max(0.0, (duration or 2) / 2)))
        try:
            subprocess.run([self.ff, "-hide_banner", "-loglevel", "error", "-y", "-ss", at, "-i", path,
                            "-frames:v", "1", "-vf", "scale=480:-2", "-q:v", "4", os.path.join(self.thumb_dir, name)],
                           timeout=30, creationflags=NO_WINDOW, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            pass
        return name if os.path.exists(os.path.join(self.thumb_dir, name)) else ""

    def scan(self):
        """Picks up clips made before the library existed, and forgets deleted ones."""
        found = set()
        if os.path.isdir(self.clips_folder):
            for root, _, files in os.walk(self.clips_folder):
                for fn in files:
                    if fn.lower().endswith(".mp4") and not fn.lower().endswith(".wm.mp4"):
                        full = os.path.join(root, fn)
                        found.add(os.path.relpath(full, self.clips_folder))
        with self.lock:
            known = {c["path"] for c in self.clips.values()}
            gone = [cid for cid, c in self.clips.items() if c["path"] not in found]
            for cid in gone:
                self.clips.pop(cid, None)
            if gone:
                self._save()
        with self.lock:
            by_folder = {m.get("folder"): m["id"] for m in self.matches.values() if m.get("folder")}
        for rel in sorted(found - known):
            parts = rel.replace("\\", "/").split("/")
            game = parts[0] if len(parts) > 1 else ""
            match = by_folder.get(parts[1]) if len(parts) > 2 else None
            self.add(os.path.join(self.clips_folder, rel), game=game, match=match)

    # ---- changes
    def mark_posted(self, clip_id, url=""):
        with self.lock:
            if clip_id in self.clips:
                self.clips[clip_id]["posted"] = {"at": datetime.datetime.now().isoformat(timespec="seconds"),
                                                 "url": url}
                self._save()

    def rename(self, clip_id, title):
        with self.lock:
            if clip_id in self.clips:
                self.clips[clip_id]["title"] = title.strip()[:120] or self.clips[clip_id]["title"]
                self._save()

    def delete(self, clip_id):
        return self.delete_many([clip_id])

    def delete_many(self, clip_ids, permanent=False):
        """Sends the clips' videos to the Recycle Bin (so a mistake can be undone) and forgets them.
        Returns (deleted, failed) counts. A clip whose file can't be moved (open somewhere) is kept."""
        with self.lock:
            picked = [(cid, self.clips[cid]) for cid in dict.fromkeys(clip_ids) if cid in self.clips]
        videos = [self.abs_path(c) for _, c in picked if os.path.exists(self.abs_path(c))]
        if videos:
            if permanent:
                for v in videos:
                    try:
                        os.remove(v)
                    except OSError:
                        pass
            else:
                recycle(videos)
        deleted = failed = 0
        folders = set()
        with self.lock:
            for cid, c in picked:
                path = self.abs_path(c)
                if os.path.exists(path):
                    failed += 1
                    continue
                strip = os.path.join(self.thumb_dir, f"{cid}.strip.jpg")
                wave = os.path.join(self.thumb_dir, f"{cid}.wave.json")
                found = os.path.join(self.thumb_dir, f"{cid}.cards.json")
                for p in (self.thumb_path(c), strip, wave, found, self.export_path(cid), path + ".wm.mp4"):
                    try:
                        if p and os.path.exists(p):
                            os.remove(p)
                    except OSError:
                        pass
                self.clips.pop(cid, None)
                folders.add(os.path.dirname(path))
                deleted += 1
            if deleted:
                self._save()
        for d in folders:  # tidy up a match folder that's now empty (never the main clips folder)
            try:
                if os.path.normcase(os.path.abspath(d)) != os.path.normcase(os.path.abspath(self.clips_folder)) \
                        and os.path.isdir(d) and not os.listdir(d):
                    os.rmdir(d)
            except OSError:
                pass
        return deleted, failed

    # ---- posting
    def export_path(self, clip_id):
        return os.path.join(self.export_dir, f"{clip_id}.mp4")

    def export(self, clip_id, start, end, encoder="libx264", max_seconds=60, watermark=False, remove_voice=False):
        """Makes the copy that gets posted: the part between start and end (seconds),
        at most max_seconds long. Cutting on the 2 second keyframes is instant and lossless;
        any other cut point is re-encoded (fast on the GPU)."""
        clip = self.get(clip_id)
        if not clip:
            raise ExportError("That clip isn't on this PC any more")
        src = self.abs_path(clip)
        dur = clip.get("duration") or probe_duration(self.ff, src)
        start = max(0.0, float(start or 0))
        end = min(float(end or dur), dur) if dur else float(end or 0)
        if end - start > max_seconds + 0.05:
            start = end - max_seconds
        if end - start < 1:
            raise ExportError("Pick at least 1 second of the clip")
        out = self.export_path(clip_id)
        track = self.audio_track(src, remove_voice)
        whole = start < 0.05 and (not dur or end > dur - 0.05)
        on_keyframes = abs(start / 2 - round(start / 2)) < 0.01
        # the saved clip already starts with the watermark. If the start was trimmed off, add it again
        # (clips that never got it burned in, like death reviews, get it here so every post has it)
        wm = watermark and (start >= 0.05 or not clip.get("watermarked"))
        if wm and clip.get("watermarked"):
            wm = self._tag_time(clip, start, end) is not None       # e.g. cut early: the old card is still up long enough
        if wm:
            on_keyframes = False
        if whole:
            cmd = [self.ff, "-hide_banner", "-loglevel", "error", "-y", "-i", src, "-map", "0:v:0",
                   "-map", f"0:a:{track}?", "-c", "copy", "-movflags", "+faststart", out]
        elif on_keyframes:
            cmd = [self.ff, "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{start:.3f}", "-i", src,
                   "-t", f"{end - start:.3f}", "-map", "0:v:0", "-map", f"0:a:{track}?", "-c", "copy",
                   "-avoid_negative_ts", "make_zero",
                   "-movflags", "+faststart", out]
        else:
            cmd = self._encode_cmd(src, start, end, out, encoder, wm, audio=track, clip=clip)
        r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=600, creationflags=NO_WINDOW)
        if r.returncode != 0 and encoder != "libx264" and not whole and not on_keyframes:
            log.warning("GPU trim failed, using CPU: %s", r.stderr.decode(errors="replace")[-200:])
            r = subprocess.run(self._encode_cmd(src, start, end, out, "libx264", wm, audio=track, clip=clip), stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, timeout=900, creationflags=NO_WINDOW)
        if r.returncode != 0 or not os.path.exists(out):
            raise ExportError("Couldn't prepare the clip: " + r.stderr.decode(errors="replace").strip()[-200:])
        return {"path": out, "duration": round(probe_duration(self.ff, out) or (end - start), 2),
                "size": os.path.getsize(out)}

    def audio_track(self, src, remove_voice=False):
        """Clips recorded with a mic have 2 sound tracks: 0 = game and mic, 1 = game only."""
        return 1 if remove_voice and probe_audio_tracks(self.ff, src) >= 2 else 0

    def _highlight_at(self, clip, start, end, again=False):
        """For an auto highlight: (label, game, seconds into this cut) for the "Double kill" card, else None.
        The app notes how far before the end the big moment was ("moment_from_end") when it saves.
        again: also when The Finals' own card is in the recording (a centre crop cuts it off)."""
        if not clip or not clip.get("highlight") or clip.get("moment_from_end") is None or (clip.get("live_card") and not again):
            return None
        dur = clip.get("duration") or probe_duration(self.ff, self.abs_path(clip))
        at = dur - float(clip["moment_from_end"]) - start
        if at < 0 or at > end - start:
            return None   # the big moment was trimmed out
        return clip["highlight"], clip.get("game", ""), at

    def _tag_time(self, clip, start, end):
        """When the Clipped by card goes on a cut of a clip that already has its cards (see cards.tag_time)."""
        import cards
        dur = clip.get("duration") or probe_duration(self.ff, self.abs_path(clip))
        return cards.tag_time(cards.burned(clip, dur, 0, 0, self._highlight_at(clip, 0, dur)), start, end - start)

    def _encode_cmd(self, src, start, end, out, encoder, wm=False, audio=None, vertical="", clip=None):
        """clip: the library record, so an auto highlight also gets its "Double kill" card.
        audio: None keeps every sound track, a number keeps just that one.
        vertical: "" (as recorded), "blur" (9:16 with a blurred copy behind) or "crop" (9:16 centre crop)."""
        cmd = [self.ff, "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{start:.3f}", "-i", src]
        graph, vlabel = "", "0:v:0"
        if vertical == "blur":
            graph = ("[0:v]split=2[b1][b2];[b1]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,"
                     "boxblur=24:3,eq=brightness=-0.08[bg];[b2]scale=1080:-2[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2[vv]")
            vlabel = "[vv]"
        elif vertical == "crop":
            graph = "[0:v]scale=-2:1920,crop=1080:1920[vv]"
            vlabel = "[vv]"
        if wm:
            import watermark
            height = 1080 if vertical else probe_height(self.ff, src)
            delay = 0.0
            if clip and clip.get("watermarked") and not vertical:
                delay = self._tag_time(clip, start, end) or 0.0        # never on top of a card that's already there
            cmd += watermark.inputs(watermark.png_for(height), delay)
            hl, when = self._highlight_at(clip, start, end), None
            if hl:
                when = watermark.highlight_time(end - start, hl[2])
                if when is not None:
                    try:
                        cmd += watermark.inputs(watermark.highlight_png_for(height, hl[0], hl[1]), when)
                    except Exception:
                        log.exception("Couldn't draw the highlight card, the clip just gets the Clipped by tag")
                        when = None
            base = vlabel if vertical else "[0:v]"
            graph = (graph + ";" if graph else "") + watermark.filter_graph(base=base, highlight=when is not None)
            vlabel = "[vo]"
        cmd += ["-t", f"{end - start:.3f}"]
        if graph:
            cmd += ["-filter_complex", graph]
        cmd += ["-map", vlabel, "-map", "0:a?" if audio is None else f"0:a:{audio}?"]
        return cmd + self._encoder_args(encoder) + [out]

    @staticmethod
    def _encoder_args(encoder):
        """Picture and sound settings for a finished clip, for the GPU encoders and the CPU one."""
        cmd = ["-c:v", encoder]
        if "nvenc" in encoder:
            cmd += ["-preset", "p5", "-rc", "vbr", "-cq", "21", "-b:v", "0"]
        elif "amf" in encoder:
            cmd += ["-quality", "quality", "-rc", "cqp", "-qp_i", "20", "-qp_p", "22"]
        elif "qsv" in encoder:
            cmd += ["-global_quality", "21"]
        else:
            cmd += ["-preset", "veryfast", "-crf", "20"]
        return cmd + ["-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart"]

    def _run_encode(self, make_cmd, encoder, timeout=900, progress=None, length=None):
        """Runs an encode on the GPU, falling back to the CPU if that fails.
        progress: called with 0..1 while it runs. length: a function giving the finished clip's seconds."""
        last = None
        for enc in ([encoder, "libx264"] if encoder != "libx264" else ["libx264"]):
            cmd = make_cmd(enc)
            done, watcher, pfile = threading.Event(), None, None
            if progress:
                fd, pfile = tempfile.mkstemp(prefix="verse_progress_", suffix=".txt")
                os.close(fd)
                cmd = [cmd[0], "-progress", pfile, "-nostats"] + cmd[1:]
                progress(0.0)
                watcher = threading.Thread(target=self._watch_progress, args=(pfile, done, progress, length() or 1), daemon=True)
                watcher.start()
            try:
                r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout,
                                   creationflags=NO_WINDOW | LOW_PRIORITY)
            finally:
                done.set()
                if watcher:
                    watcher.join(2)
                    try:
                        os.remove(pfile)
                    except OSError:
                        pass
            if r.returncode == 0:
                return True, ""
            last = r.stderr.decode(errors="replace").strip()[-300:]
            log.warning("Encode with %s failed: %s", enc, last)
        return False, last or "unknown error"

    @staticmethod
    def _watch_progress(pfile, done, progress, seconds):
        """Turns how far FFmpeg says it has got into 0..1, until done."""
        while not done.wait(0.3):
            try:
                with open(pfile, "r", encoding="utf-8", errors="replace") as f:
                    found = re.findall(r"out_time_us=(\d+)", f.read())
                if found:
                    progress(min(0.99, int(found[-1]) / 1e6 / seconds))
            except (OSError, ValueError):
                pass

    def _new_clip_path(self, clip_like, suffix):
        game = clip_like.get("game") or ""
        folder = os.path.join(self.clips_folder, safe_file(game)) if game else self.clips_folder
        folder = os.path.join(folder, "Exports")
        os.makedirs(folder, exist_ok=True)
        stamp = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        return os.path.join(folder, f"{safe_file(clip_like.get('title') or 'Clip')} {suffix} {stamp}.mp4")

    # ---- videos from elsewhere on the PC, for the editor
    def import_video(self, path, encoder="libx264", progress=None):
        """Brings a video from the PC into the library as an MP4 the app's player can show: a straight copy
        when it's already H.264 with AAC sound, otherwise converted. The original file is left alone.
        Added videos never had the Clipped by card, so every edit made from one gets it."""
        if not os.path.isfile(path) or not path.lower().endswith(VIDEO_TYPES):
            raise ExportError("That isn't a video file the editor can use")
        vcodec, pix, acodec = probe_codecs(self.ff, path)
        if not vcodec:
            raise ExportError(f"Couldn't read {os.path.basename(path)}")
        dur = probe_duration(self.ff, path)
        if dur < 1:
            raise ExportError(f"{os.path.basename(path)} is shorter than a second")
        name = os.path.splitext(os.path.basename(path))[0]
        folder = os.path.join(self.clips_folder, IMPORT_FOLDER)
        os.makedirs(folder, exist_ok=True)
        stamp = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        out = os.path.join(folder, f"{safe_file(name) or 'Video'} {stamp}.mp4")
        tmp = out + ".part.mp4"
        # FFmpeg writes how far it has got to a small file; a watcher turns that into 0..1 for the progress bar
        pfile = out + ".progress.txt"
        done = threading.Event()

        def watch():
            while not done.wait(0.4):
                try:
                    with open(pfile, "r", encoding="utf-8", errors="replace") as f:
                        found = re.findall(r"out_time_us=(\d+)", f.read())
                    if found and progress:
                        progress(min(0.99, int(found[-1]) / 1e6 / dur))
                except (OSError, ValueError):
                    pass
        if progress:
            progress(0.0)
            threading.Thread(target=watch, daemon=True, name="import-progress").start()
        prog = ["-progress", pfile, "-nostats"]
        copy_ok = vcodec == "h264" and pix in ("yuv420p", "yuvj420p") and acodec in ("aac", "")
        ok, err = False, ""
        if copy_ok:
            r = subprocess.run([self.ff, "-hide_banner", "-loglevel", "error", "-y", "-i", path, "-map", "0:v:0",
                                "-map", "0:a?", "-c", "copy", "-movflags", "+faststart", *prog, tmp],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=1800,
                               creationflags=NO_WINDOW | LOW_PRIORITY)
            ok = r.returncode == 0 and os.path.exists(tmp)
            err = r.stderr.decode(errors="replace")[-300:]
        if not ok:
            ok, err = self._run_encode(lambda enc: [self.ff, "-hide_banner", "-loglevel", "error", "-y", "-i", path,
                                                     "-map", "0:v:0", "-map", "0:a?", "-vf", "format=yuv420p"]
                                       + self._encoder_args(enc) + prog + [tmp], encoder)
            ok = ok and os.path.exists(tmp)
        done.set()
        try:
            os.remove(pfile)
        except OSError:
            pass
        if not ok:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise ExportError(f"Couldn't bring in {os.path.basename(path)}: {err}")
        os.replace(tmp, out)
        clip = self.add(out, extra={"imported": True})
        with self.lock:
            c = self.clips.get(clip["id"])
            if c:
                c["title"] = name[:80] or "Video"
                self._save()
        return self.get(clip["id"])

    # ---- vertical (9:16) copies for TikTok, Shorts and Reels
    def export_vertical(self, clip_id, start, end, mode="blur", encoder="libx264", watermark=True, remove_voice=False):
        clip = self.get(clip_id)
        if not clip:
            raise ExportError("That clip isn't on this PC any more")
        src = self.abs_path(clip)
        dur = clip.get("duration") or probe_duration(self.ff, src)
        start = max(0.0, float(start or 0))
        end = min(float(end or dur), dur) if dur else float(end or 0)
        if end - start < 1:
            raise ExportError("Pick at least 1 second of the clip")
        out = self._new_clip_path(clip, "(vertical)")
        track = self.audio_track(src, remove_voice)
        wm = self._cards_needed(clip, start, mode, watermark)[0]    # never the Clipped by card twice
        ok, err = self._run_encode(lambda enc: self._encode_cmd(src, start, end, out, enc, wm=wm,
                                                                audio=track, vertical=mode, clip=clip), encoder)
        if not ok or not os.path.exists(out):
            raise ExportError("Couldn't make the vertical clip: " + err)
        new = self.add(out, game=clip.get("game", ""), highlight=clip.get("highlight", ""), match=clip.get("match"))
        with self.lock:
            c = self.clips.get(new["id"])
            if c:
                c["title"] = f"{clip.get('title') or 'Clip'} (vertical)"
                c["vertical"] = True
                c["watermarked"] = True
                self._save()
        self.bump_stat("vertical_exports")
        return self.get(new["id"])

    # ---- quick edits (one-click finishes, see finishes.py)
    card_spots = staticmethod(lambda: {})      # where the player moved the overlays to (the app sets this)

    def cards_in(self, clip):
        """Verse's own cards in a clip's picture: when, where and how big (see cards.py)."""
        import cards
        src = self.abs_path(clip)
        if clip.get("vertical") or not os.path.exists(src):
            return []
        width, height, fps = probe_video(self.ff, src)
        dur = clip.get("duration") or probe_duration(self.ff, src)
        found = cards.burned(clip, dur, width, height, self._highlight_at(clip, 0, dur))
        moved = (self.card_spots() or {}).get("combo")
        spots = ([tuple(float(v) for v in moved)] if moved else []) + [cards.SPOT]
        cache = os.path.join(self.thumb_dir, f"{clip['id']}.cards.json")
        if clip.get("edited"):
            found = []        # slow-mo or a trim may have moved them, so they're all looked for
        found += cards.looked_up(self.ff, clip, src, cache, width, height, fps, dur, spots)
        return cards.with_geometry(found, width, height)

    def new_cards(self, clip, watermark=True):
        """The cards an edit of this clip can get, for the live preview: for as recorded ("") and vertical ("v"),
        the Clipped by card and the highlight card, as pictures. Which ones it gets: _cards_needed."""
        import cards
        if not watermark:
            return None
        width, height, _ = probe_video(self.ff, self.abs_path(clip))
        dur = clip.get("duration") or 0
        hl = self._highlight_at(clip, 0, dur, again=True)
        out = {"marked": bool(clip.get("watermarked")), "live": bool(clip.get("live_card")), "at": hl[2] if hl else None}
        for key, h, w in (("", height, width), ("v", 1080, 1080)):
            out["tag" + key] = cards.new_card(None, None, h, w)
            if hl:
                small = f"{hl[1]} highlight".strip().upper() if hl[1] else "HIGHLIGHT"
                out["hl" + key] = cards.new_card(small, hl[0], h, w)
        return out

    def quick_edit_cmd(self, clip, recipe, out, encoder, watermark=True, remove_voice=False):
        """The FFmpeg command for a quick edit, and the plan it came from. Raises finishes.RecipeError
        with words for the person when the recipe can't be done."""
        import finishes
        import watermark as wmk
        src = self.abs_path(clip)
        dur = clip.get("duration") or probe_duration(self.ff, src)
        p = finishes.plan(recipe, dur)
        width, height, fps = probe_video(self.ff, src)
        tracks = probe_audio_tracks(self.ff, src)
        track = None if not tracks else (1 if remove_voice and tracks >= 2 else 0)
        cmd = [self.ff, "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{p['start']:.3f}",
               "-t", f"{p['length']:.3f}", "-i", src]
        n_in = 1
        parts = []
        if p["zoom"] and p["a"] is not None and p["vertical"] != "crop":    # a crop cuts the cards off anyway
            try:
                a, b = p["start"] + p["a"], p["start"] + p["b"]
                p["zoom_at"] = finishes.zoom_at([c for c in self.cards_in(clip) if c["t0"] - (c.get("soft_in") or 0) < b
                                                 and c["t1"] + (c.get("soft_out") or 0) > a])
            except Exception:
                log.exception("Couldn't look for cards in the zoom, it goes to the middle")
        g, vlabel, alabel = finishes.graph(p, width, height, fps, track)
        if g:
            parts.append(g)
        if not vlabel.startswith("["):
            vlabel = f"[{vlabel}]"
        if p["colour"]:      # before the cards and the words, so only the game picture changes colour
            parts.append(f"{vlabel}{','.join(finishes.colour_filters(p['colour']))}[cv]")
            vlabel = "[cv]"
        fx = p["effects"]
        if p["lut"] or fx:
            g, vlabel = finishes.picture_graph(p["lut"], fx, width, height, probe_matrix(self.ff, src), vlabel)
            if g:
                parts.append(g)
        out_w, out_h = (1080, 1920) if p["vertical"] else (width, height)
        if p["vertical"]:
            g, vlabel = finishes.vertical_graph(p["vertical"], vlabel)
            parts.append(g)
        if fx.get("vignette"):       # these two go on the finished frame, vertical or not
            cmd += ["-i", finishes.vignette_png(out_w, out_h, fx["vignette"])]
            parts.append(f"{vlabel}[{n_in}:v]overlay=0:0[vg]")
            vlabel, n_in = "[vg]", n_in + 1
        if fx.get("grain"):
            g, vlabel = finishes.grain_graph(fx["grain"], out_w, out_h, vlabel)
            parts.append(g)
        if (p["colour"] or p["lut"] or fx) and p["vertical"] != "crop":     # Verse's own cards stay as they were
            try:
                import cards
                keep = cards.keep_graph(self.cards_in(clip), p, width, height, fps, n_in,
                                        lambda base, name: finishes.layer_graph(p, width, height, fps, base, name))
            except Exception:
                log.exception("Couldn't keep the cards clear of the colour, the edit goes on")
                keep = None
            if keep:
                args, more, label, kw, kh = keep
                cmd += args
                n_in += args.count("-i")
                parts += more
                x = y = 0
                if p["vertical"]:        # the picture sits shrunk in the middle of the blurred frame
                    k = 1080 / width
                    parts.append(f"{label}scale={round(kw * k)}:{round(kh * k)}[kz]")
                    label, y = "[kz]", (1920 - 2 * round(height * k / 2)) // 2
                parts.append(f"{vlabel}{label}overlay={x}:{y}:eof_action=pass,format=yuv420p[kv]")
                vlabel = "[kv]"
        tag, hl_card = self._cards_needed(clip, p["start"], p["vertical"], watermark)
        delay = 0.0
        if tag and not p["vertical"]:
            import cards
            try:
                delay = cards.tag_time(self.cards_in(clip), p["start"], p["out_len"], lambda t: finishes.out_time(p, t))
            except Exception:
                log.exception("Couldn't look for the cards already in the clip")
            tag, delay = delay is not None, delay or 0.0
        if tag:
            card_h = 1080 if p["vertical"] else height
            pos = "x='W*0.022':y='H*0.035':eof_action=pass"
            cmd += wmk.inputs(wmk.png_for(card_h), delay)
            parts.append(f"[{n_in}:v]format=rgba[wm];{vlabel}[wm]overlay={pos}[w1]")
            vlabel, n_in = "[w1]", n_in + 1
            hl = self._highlight_at(clip, p["start"], p["end"], again=p["vertical"] == "crop") if hl_card else None
            if hl:
                at = p["moment_out"] if p["moment_out"] is not None else hl[2]
                when = wmk.highlight_time(p["out_len"], at)
                if when is not None:
                    try:
                        cmd += wmk.inputs(wmk.highlight_png_for(card_h, hl[0], hl[1]), when)
                        parts.append(f"[{n_in}:v]format=rgba[hl];{vlabel}[hl]overlay={pos}[w2]")
                        vlabel, n_in = "[w2]", n_in + 1
                    except Exception:
                        log.exception("Couldn't draw the highlight card, the edit goes on without it")
        for i, w in enumerate(p["words"]):
            png, x, y = finishes.words_png(w["text"], out_w, out_h, p["vertical"], width, height, w["pos"], w["x"], w["y"], w["size"])
            cmd += ["-i", png]
            when = "" if w["t0"] is None else f":enable='gte(t,{w['t0']:.3f})*lt(t,{w['t1']:.3f})'"
            parts.append(f"{vlabel}[{n_in}:v]overlay={x}:{y}{when}[wd{i}]")
            vlabel, n_in = f"[wd{i}]", n_in + 1
        vfade, afade = finishes.fade_filters(p)      # last, so a fade reaches true black (or white)
        if vfade:
            parts.append(f"{vlabel}{','.join(vfade)}[fv]")
            vlabel = "[fv]"
        if afade and alabel:
            parts.append(f"{alabel if alabel.startswith('[') else '[' + alabel + ']'}{','.join(afade)}[fa]")
            alabel = "[fa]"
        if parts:
            cmd += ["-filter_complex", ";".join(parts)]
        cmd += ["-map", "0:v:0" if vlabel == "[0:v:0]" else vlabel]      # nothing changed the picture (a sound fade alone)
        if alabel:
            cmd += ["-map", alabel if alabel.startswith("[") else alabel + "?"]
        return cmd + ["-t", f"{p['out_len']:.3f}"] + self._encoder_args(encoder) + [out], p

    @staticmethod
    def _cards_needed(clip, start, vertical, watermark=True):
        """(Clipped by card, highlight card): which ones a copy needs put on. Never twice: a saved clip
        already carries both in its top left corner, and they come along into every copy.
          * as recorded or vertical with a blurred background: only a clip that was never marked gets them,
            or a new Clipped by card when the start (where the old one sits) was trimmed off
          * vertical centre crop: the crop cuts the corner off, so both go on again"""
        if not watermark:
            return False, False
        if not clip.get("watermarked") or vertical == "crop":
            return True, True
        return start >= 0.05, False

    def quick_edit(self, clip_id, recipe, encoder="libx264", watermark=True, remove_voice=False, progress=None):
        """Makes a finished copy of a clip from a recipe (slow-mo and zoom on the big moment, a caption,
        vertical) and adds it to the library. The clip it came from is left as it is."""
        import finishes
        clip = self.get(clip_id)
        if not clip or not os.path.exists(self.abs_path(clip)):
            raise ExportError("That clip isn't on this PC any more")
        out = self._new_clip_path(clip, "(edit)")
        plan = {}

        def cmd(enc):
            r = dict(recipe or {})
            if watermark and not clip.get("watermarked"):
                r["card"] = True      # never had the Clipped by card: adding it is enough of an edit
            c, p = self.quick_edit_cmd(clip, r, out, enc, watermark=watermark, remove_voice=remove_voice)
            plan.update(p)
            return c
        try:
            ok, err = self._run_encode(cmd, encoder, progress=progress, length=lambda: plan.get("out_len"))
        except finishes.RecipeError as e:
            raise ExportError(str(e))
        if not ok or not os.path.exists(out):
            raise ExportError("Couldn't make the edit: " + err)
        new = self.add(out, game=clip.get("game", ""), highlight=clip.get("highlight", ""), match=clip.get("match"))
        with self.lock:
            c = self.clips.get(new["id"])
            if c:
                c["title"] = f"{clip.get('title') or 'Clip'} (edit)"
                c["edited"] = {k: plan[k] for k in ("slowmo", "slow", "zoom", "vertical", "words", "colour", "lut", "effects", "fade", "sound") if plan.get(k)}
                c["watermarked"] = True
                if plan.get("vertical"):
                    c["vertical"] = True
                self._save()
        self.bump_stat("quick_edits")
        return self.get(new["id"])

    # ---- weekly recap
    def recap_candidates(self, days=7, max_seconds=60):
        """Best clips of the last few days, in the order they happened, trimmed to fit max_seconds."""
        since = (datetime.datetime.now() - datetime.timedelta(days=days)).isoformat(timespec="seconds")
        pool = []
        for c in self.list():
            if c.get("created", "") < since or c.get("vertical") or c.get("recap") or c.get("edited"):
                continue
            score = highlight_score(c.get("highlight")) if c.get("highlight") else 3
            score += 3 if c.get("starred") else 0
            score += 1 if (c.get("posted") or {}).get("at") else 0
            pool.append((score, c))
        pool.sort(key=lambda x: (-x[0], x[1].get("created", "")))
        picked, total = [], 0.0
        for score, c in pool:
            dur = float(c.get("duration") or 0)
            if dur < 2:
                continue
            # auto highlights are already short; for key-saved clips the moment is at the end
            length = min(dur, 14.0) if c.get("highlight") else min(dur, 10.0)
            start = 0.0 if c.get("highlight") and dur <= 14 else dur - length
            if total + length > max_seconds:
                length = max_seconds - total
                if length < 4:
                    continue
                start = max(0.0, dur - length) if not c.get("highlight") else 0.0
            picked.append({"clip": c, "start": round(start, 2), "length": round(length, 2)})
            total += length
            if total >= max_seconds - 3:
                break
        picked.sort(key=lambda p: p["clip"].get("created", ""))
        return picked

    def make_recap(self, encoder="libx264", days=7, max_seconds=60):
        parts = self.recap_candidates(days, max_seconds)
        if len(parts) < 2:
            raise ExportError("Not enough clips from the last week for a recap yet. Save a few more!")
        now = datetime.datetime.now()
        first = now - datetime.timedelta(days=days - 1)
        title = f"Weekly recap {first.day} {first.strftime('%b')} to {now.day} {now.strftime('%b')}"
        out = self._new_clip_path({"title": title}, "")
        fade = 0.25

        def cmd(enc):
            c = [self.ff, "-hide_banner", "-loglevel", "error", "-y"]
            graph = []
            for i, p in enumerate(parts):
                src = self.abs_path(p["clip"])
                c += ["-ss", f"{p['start']:.2f}", "-t", f"{p['length']:.2f}", "-i", src]
            n = len(parts)
            for i, p in enumerate(parts):
                c += ["-f", "lavfi", "-t", f"{p['length']:.2f}", "-i", "anullsrc=r=48000:cl=stereo"]
            for i, p in enumerate(parts):
                L = p["length"]
                has_audio = probe_audio_tracks(self.ff, self.abs_path(p["clip"])) > 0
                graph.append(f"[{i}:v]scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2,"
                             f"fps=60,setsar=1,format=yuv420p,fade=t=in:st=0:d={fade},fade=t=out:st={max(0, L - fade):.2f}:d={fade}[v{i}]")
                asrc = f"[{i}:a:0]" if has_audio else f"[{n + i}:a]"
                graph.append(f"{asrc}aresample=48000,aformat=channel_layouts=stereo,"
                             f"afade=t=in:st=0:d={fade},afade=t=out:st={max(0, L - fade):.2f}:d={fade}[a{i}]")
            graph.append("".join(f"[v{i}][a{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=1[v][a]")
            c += ["-filter_complex", ";".join(graph), "-map", "[v]", "-map", "[a]", "-c:v", enc]
            if "nvenc" in enc:
                c += ["-preset", "p5", "-rc", "vbr", "-cq", "21", "-b:v", "0"]
            elif "amf" in enc:
                c += ["-quality", "quality", "-rc", "cqp", "-qp_i", "20", "-qp_p", "22"]
            elif "qsv" in enc:
                c += ["-global_quality", "21"]
            else:
                c += ["-preset", "veryfast", "-crf", "21"]
            return c + ["-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", out]

        ok, err = self._run_encode(cmd, encoder, timeout=1800)
        if not ok or not os.path.exists(out):
            raise ExportError("Couldn't make the recap: " + err)
        games = {p["clip"].get("game") for p in parts if p["clip"].get("game")}
        new = self.add(out, game=games.pop() if len(games) == 1 else "")
        with self.lock:
            c = self.clips.get(new["id"])
            if c:
                c["title"] = title
                c["recap"] = True
                self._save()
        self.bump_stat("recaps")
        return self.get(new["id"])

    # ---- stars and storage
    def mark(self, clip_id, **fields):
        """Sets (or with None, removes) little flags on a clip, e.g. wm_pending."""
        with self.lock:
            c = self.clips.get(clip_id)
            if c is not None:
                for k, v in fields.items():
                    if v is None:
                        c.pop(k, None)
                    else:
                        c[k] = v
                self._save()

    def set_star(self, clip_id, on):
        with self.lock:
            if clip_id in self.clips:
                self.clips[clip_id]["starred"] = bool(on)
                self._save()

    def old_clips(self, days):
        """Clips older than `days` that aren't starred or posted: what auto clean would remove."""
        if not days:
            return []
        cutoff = (datetime.datetime.now() - datetime.timedelta(days=int(days))).isoformat(timespec="seconds")
        return [c for c in self.list() if c.get("created", "") < cutoff and not c.get("starred")
                and not (c.get("posted") or {}).get("at")]

    def storage_info(self, days=0):
        used = 0
        with self.lock:
            for c in self.clips.values():
                used += c.get("size") or 0
        try:
            du = shutil.disk_usage(self.clips_folder if os.path.isdir(self.clips_folder) else os.path.expanduser("~"))
            free, total = du.free, du.total
        except OSError:
            free = total = 0
        old = self.old_clips(days)
        return {"used": used, "count": len(self.clips), "free": free, "total": total,
                "old_count": len(old), "old_bytes": sum(c.get("size") or 0 for c in old)}

    def add_watermark(self, clip_id, encoder):
        """Burns "Clipped by Verse Platform" into the first 3 seconds of a saved clip, in place
        (plus the "Double kill" card at the big moment for auto highlights).
        Runs at low priority. Keeps the original if anything goes wrong."""
        clip = self.get(clip_id)
        if not clip or clip.get("watermarked"):
            return False
        src = self.abs_path(clip)
        dur = clip.get("duration") or probe_duration(self.ff, src)
        if not dur:
            return False
        tmp = src + ".wm.mp4"
        ok = False
        for enc in ([encoder, "libx264"] if encoder != "libx264" else ["libx264"]):
            cmd = self._encode_cmd(src, 0, dur, tmp, enc, wm=True, clip=clip)
            # keep the original audio as is (no re-encode)
            i = cmd.index("-c:a")
            cmd[i + 1:i + 4] = ["copy"]
            r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=1800,
                               creationflags=NO_WINDOW | LOW_PRIORITY)
            if r.returncode == 0 and os.path.exists(tmp) and probe_duration(self.ff, tmp) > dur - 1:
                ok = True
                break
            log.warning("Watermark with %s failed: %s", enc, r.stderr.decode(errors="replace")[-300:])
        if not ok:
            try:
                os.remove(tmp)
            except OSError:
                pass
            return False
        for _ in range(20):  # the player may have the file open for a moment
            try:
                os.replace(tmp, src)
                break
            except OSError:
                time.sleep(1)
        else:
            log.warning("Couldn't swap in the watermarked clip, keeping the original")
            try:
                os.remove(tmp)
            except OSError:
                pass
            return False
        with self.lock:
            if clip_id in self.clips:
                self.clips[clip_id]["watermarked"] = True
                self.clips[clip_id].pop("wm_pending", None)
                self.clips[clip_id]["size"] = os.path.getsize(src)
                self._save()
        return True

    def set_folder(self, folder):
        with self.lock:
            self.clips_folder = folder


# --------------------------------------------------------------------------- local media server

class MediaServer:
    """Serves clips and thumbnails to the app window on 127.0.0.1 only, behind a random
    secret path. Supports Range requests so the video player can seek."""

    def __init__(self, library, ui_dir="", on_command=None):
        self.library = library
        self.secret = secrets.token_urlsafe(16)
        lib, secret = library, self.secret
        ui_root = os.path.realpath(ui_dir) if ui_dir else ""
        types = {".html": "text/html; charset=utf-8", ".css": "text/css", ".js": "application/javascript",
                 ".png": "image/png", ".svg": "image/svg+xml", ".woff2": "font/woff2", ".ttf": "font/ttf", ".otf": "font/otf", ".ico": "image/x-icon"}

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _cors(self):
                # only verseplatform.gg may read clips, and only through the secret URL the app hands it
                origin = self.headers.get("Origin", "")
                if origin in ALLOWED_ORIGINS:
                    self.send_header("Access-Control-Allow-Origin", origin)
                    self.send_header("Vary", "Origin")
                    self.send_header("Access-Control-Allow-Private-Network", "true")
                    self.send_header("Access-Control-Expose-Headers", "Content-Length, Content-Range")

            def do_OPTIONS(self):
                self.send_response(204)
                self._cors()
                self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Range")
                self.send_header("Access-Control-Max-Age", "600")
                self.end_headers()

            def _send_file(self, path):
                with open(path, "rb") as f:
                    data = f.read()
                self.send_response(200)
                self.send_header("Content-Type", types.get(os.path.splitext(path)[1].lower(), "application/octet-stream"))
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                parts = urllib.parse.unquote(urllib.parse.urlparse(self.path).path).strip("/").split("/", 2)
                if len(parts) < 2 or parts[0] != secret:
                    return self.send_error(404)
                if parts[1] == "show" and on_command:  # a second copy was launched: bring the window up
                    on_command("show")
                    self.send_response(204)
                    self.end_headers()
                    return
                if parts[1] == "ui" and ui_root and len(parts) == 3:
                    path = os.path.realpath(os.path.join(ui_root, parts[2]))
                    if parts[2] == "fonts/InterDisplay-Bold.otf":    # the font words are drawn with, for the preview
                        path = os.path.join(os.path.dirname(ui_root), "assets", "fonts", "InterDisplay-Bold.otf")
                        if os.path.isfile(path):
                            return self._send_file(path)
                    if not path.startswith(ui_root + os.sep) or not os.path.isfile(path):
                        return self.send_error(404)
                    return self._send_file(path)
                if len(parts) != 3:
                    return self.send_error(404)
                clip = lib.get(parts[2].split(".")[0])
                if not clip:
                    return self.send_error(404)
                if parts[1] == "clip":
                    path, ctype = lib.abs_path(clip), "video/mp4"
                elif parts[1] == "export":
                    path, ctype = lib.export_path(clip["id"]), "video/mp4"
                elif parts[1] == "thumb":
                    path, ctype = lib.thumb_path(clip), "image/jpeg"
                elif parts[1] == "strip":
                    path, ctype = lib.strip_path(clip), "image/jpeg"
                elif parts[1] == "wave":
                    path, ctype = lib.wave_path(clip), "application/json"
                else:
                    return self.send_error(404)
                if not path or not os.path.exists(path):
                    return self.send_error(404)
                size = os.path.getsize(path)
                start, end = 0, size - 1
                rng = self.headers.get("Range")
                if rng and rng.startswith("bytes="):
                    a, _, b = rng[6:].split(",")[0].partition("-")
                    try:
                        if a:
                            start = int(a)
                            end = int(b) if b else end
                        else:
                            start = max(0, size - int(b))
                    except ValueError:   # a Range that isn't numbers: ignore it and send the whole file
                        start, end, rng = 0, size - 1, None
                    end = min(end, size - 1)
                    if start > end:
                        self.send_response(416)
                        self.send_header("Content-Range", f"bytes */{size}")
                        self.end_headers()
                        return
                if rng and rng.startswith("bytes="):
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                else:
                    self.send_response(200)
                self._cors()
                self.send_header("Content-Type", ctype)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(end - start + 1))
                self.send_header("Cache-Control", "no-store" if ctype == "video/mp4" else "max-age=3600")
                self.end_headers()
                try:
                    with open(path, "rb") as f:
                        f.seek(start)
                        left = end - start + 1
                        while left > 0:
                            chunk = f.read(min(512 * 1024, left))
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                            left -= len(chunk)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass

        class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
            daemon_threads = True

        self.httpd = Server(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def url(self, kind, clip_id=""):
        return f"http://127.0.0.1:{self.port}/{self.secret}/{kind}/{clip_id}"

