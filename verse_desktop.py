"""
Verse Platform for Windows.

  * the window shows the real Verse website (verseplatform.gg), so the feed, profiles,
    messages, game tags and the Upload screen are always the live ones
  * on top of that, the desktop extras: game capture with a save-clip hotkey, a clip
    library on this PC (preview + trim), and Publish, which hands a clip to Verse's
    own Upload screen
  * clips stay on the PC. Nothing is uploaded unless the player publishes it
  * a tray icon keeps recording when the window is closed

Run with --background to start hidden in the tray (used by "Start with Windows").
"""

import json
try:   # check https certificates with Windows itself, like Edge does. Python's own copy of Windows'
    import truststore   # list can miss roots Windows hasn't fetched yet ("unable to get issuer certificate")
    truststore.inject_into_ssl()
except Exception:
    pass
import logging
import logging.handlers
import os
import datetime
import queue
import subprocess
import sys
import threading
import uuid
import time
import urllib.parse

from rewind_core import (APP_NAME, APP_VERSION, DATA_DIR, IS_WINDOWS, KNOWN_GAMES, LOG_PATH, NOT_GAMES, RES,
                         SEGMENT_SECONDS, VERSE_URL, GameWatcher, Recorder, already_running, find_ffmpeg,
                         get_autostart, list_mics, load_config, load_icon_image, message_box, minimise_quietly, open_path,
                         save_config, screen_rect, set_autostart, trim_memory, visible_windows, _size)
from library import ALLOWED_ORIGINS, ClipLibrary, ExportError, MediaServer
from updater import Updater, half_installed, wait_for_installer
from overlay import MoveMode, Overlay, secs_text
from highlights import DEFAULT_EVENTS, GAME_EVENTS, LeagueHighlights, events_config
from lol_live import LeagueCompanion
from triggers import COMBOS, ControllerTrigger, VoiceTrigger
from gsi import CS2Highlights, DotaHighlights, GSIServer, install_cfgs
from apex_live import ApexTournament
from finals import FinalsHighlights, is_finals
from wow import WowHighlights, is_wow, sync_addon
from squad import Squad, make_code
from recovery import Recovery
from library import highlight_score

log = logging.getLogger(APP_NAME)
INSTANCE_FILE = os.path.join(DATA_DIR, "instance.json")
# what the window shows while it's closed to the tray: nothing, so the Verse site (feed videos and all) isn't
# running in the background while people play
PARKED_HTML = "<html><body style='margin:0;background:#0A0A0A'></body></html>"

# settings that need capture restarted to take effect
RESTART_KEYS = {"fps", "bitrate", "output_height", "monitor", "record_desktop_audio", "mic_device",
                "encoder", "capture", "draw_mouse", "audio_offset_ms"}
LIVE_KEYS = {"hotkey", "buffer_seconds", "record_mode", "detect_fullscreen_apps", "stop_delay_seconds",
             "custom_games", "ignored_apps", "tft_record", "play_sound_on_save", "sort_clips_by_game",
             "auto_highlights", "highlight_events", "highlight_before",
             "highlight_after", "highlight_max_per_game", "voice_command",
             "death_review", "death_review_before", "squad_code", "squad_name", "squad_share",
             "controller_combo", "auto_clean_days", "auto_clean_permanent", "follow_game_screen",
             "lol_item_ideas", "lol_objective_timers", "lol_match_summary",
             "lol_benchmarks", "lol_opgg", "item_ideas_hotkey",
             "lol_box_hotkey", "lol_box_visible", "overlay_move_hotkey",
             "finals_combo", "finals_box", "finals_summary",
             "finals_box_hotkey", "finals_box_visible", "finals_move_hotkey", "wow_auto_combatlog", "wow_move_hotkey",
             "apex_tournament_mode", "minimize_in_game"}

# A small "Clips" tab added to the left edge of Verse pages inside the app, so the clip library
# is always one click away. Verse can render its own button instead: if the page has an element
# with id "verse-desktop-nav", this tab stays hidden.
DOCK_JS = r"""
(function () {
  if (window.__verseDock) return;
  window.__verseDock = true;
  function ready(fn) {
    if (window.pywebview && window.pywebview.api) fn();
    else window.addEventListener('pywebviewready', fn, { once: true });
  }
  ready(function () {
    var css = document.createElement('style');
    css.textContent =
      '#vp-dock{position:fixed;left:0;top:50%;transform:translateY(-50%);z-index:2147483000;display:flex;' +
      'flex-direction:column;align-items:center;gap:8px;padding:12px 7px;background:rgba(14,14,17,.92);-webkit-backdrop-filter:blur(24px);backdrop-filter:blur(24px);' +
      'border:1px solid rgba(255,255,255,.14);border-left:0;border-radius:0 14px 14px 0;cursor:pointer;color:#fff;' +
      'font:700 11px/1 "Space Grotesk",system-ui,Segoe UI,sans-serif;letter-spacing:.08em;' +
      'box-shadow:0 6px 24px rgba(0,0,0,.5);transition:background .15s}' +
      '#vp-dock:hover{background:#18181b;border-color:#0DA2E7}' +
      '#vp-dock .d{width:9px;height:9px;border-radius:50%;background:#404040}' +
      '#vp-dock.rec .d{background:#ef4444;box-shadow:0 0 0 3px rgba(239,68,68,.25)}' +
      '#vp-dock .t{writing-mode:vertical-rl;transform:rotate(180deg)}' +
      '#vp-dock .n{min-width:18px;padding:3px 5px;border-radius:999px;background:#0DA2E7;color:#000;text-align:center}';
    document.head.appendChild(css);
    var d = document.createElement('div');
    d.id = 'vp-dock';
    d.title = 'Your clips on this PC';
    d.innerHTML = '<span class="d"></span><span class="t">CLIPS</span><span class="n">0</span>';
    d.onclick = function () { window.pywebview.api.open_library(); };
    document.body.appendChild(d);
    function tick() {
      // hide this tab only while Verse's own My clips button is actually on screen
      var nav = document.getElementById('verse-desktop-nav'), r = nav && nav.getBoundingClientRect();
      var shown = r && r.width > 0 && r.height > 0 && r.bottom > 0 && r.top < innerHeight &&
                  getComputedStyle(nav).visibility !== 'hidden';
      d.style.display = shown ? 'none' : 'flex';
      if (shown) return;
      window.pywebview.api.dock_state().then(function (s) {
        if (!s) return;
        d.classList.toggle('rec', !!s.capturing);
        d.title = s.title + ' - ' + s.clips + ' clip' + (s.clips === 1 ? '' : 's') + ' on this PC';
        d.querySelector('.n').textContent = s.clips;
      }).catch(function () {});
    }
    // "What's new" card after an update, shown once the window is in front
    var wnAsked = false;
    function whatsNew() {
      if (wnAsked || !document.hasFocus()) return;
      wnAsked = true;
      window.pywebview.api.whats_new().then(function (w) {
        if (!w || !w.notes || !w.notes.length) return;
        var host = document.createElement('div');
        host.style.cssText = 'position:fixed;inset:0;z-index:2147483600';
        var root = host.attachShadow({ mode: 'open' });
        var items = w.notes.map(function (n, i) {
          return '<section><h3>' + (i ? 'Version ' + n.version : "What's new in " + n.version) + '</h3>' + n.html + '</section>';
        }).join('');
        root.innerHTML = '<style>' +
          '.bg{position:fixed;inset:0;background:rgba(0,0,0,.65);-webkit-backdrop-filter:blur(6px);backdrop-filter:blur(6px);display:grid;place-items:center;padding:16px;font:14px/1.5 "Space Grotesk",system-ui,Segoe UI,sans-serif;letter-spacing:-.01em;color:#fff}' +
          '.box{width:min(520px,100%);max-height:min(640px,90vh);display:flex;flex-direction:column;background:rgba(14,14,17,.92);-webkit-backdrop-filter:blur(24px);backdrop-filter:blur(24px);border:1px solid rgba(255,255,255,.14);border-radius:20px;box-shadow:0 16px 48px rgba(0,0,0,.6);overflow:hidden}' +
          '.top{display:flex;align-items:center;gap:12px;padding:20px 22px 6px}.top b{font-size:13px;letter-spacing:.08em;text-transform:uppercase;color:#3DB5EE}' +
          '.body{overflow:auto;padding:4px 22px 6px}h3{font-size:20px;margin:12px 0 6px}section+section h3{font-size:15px;color:rgba(240,240,240,.62);margin-top:18px}' +
          'ul{margin:0;padding-left:20px}li{margin:6px 0}strong{color:#fff}code{background:#1f1f1f;padding:1px 5px;border-radius:5px;font-size:12.5px}p{margin:6px 0;color:#d4d4d4}' +
          '.foot{display:flex;justify-content:flex-end;padding:14px 22px 18px}button{background:#0DA2E7;color:#000;border:0;border-radius:999px;padding:10px 22px;font:700 14px "Space Grotesk",system-ui,Segoe UI,sans-serif;cursor:pointer}button:hover{background:#2BB0EE}' +
          '</style><div class="bg" role="dialog" aria-modal="true" aria-label="What\'s new"><div class="box"><div class="top"><b>Verse Platform updated</b></div>' +
          '<div class="body">' + items + '</div><div class="foot"><button>Got it</button></div></div></div>';
        function close() { host.remove(); window.pywebview.api.whats_new_seen(); document.removeEventListener('keydown', key, true); }
        function key(e) { if (e.key === 'Escape' || e.key === 'Enter') close(); }
        root.querySelector('button').onclick = close;
        root.querySelector('.bg').onclick = function (e) { if (e.target === e.currentTarget) close(); };
        document.addEventListener('keydown', key, true);
        document.body.appendChild(host);
        root.querySelector('button').focus();
      }).catch(function () { wnAsked = false; });
    }
    tick();
    setInterval(function () { tick(); whatsNew(); }, 1500);
  });
})();
"""


# After a crash: "want your footage back?" Sits in the bottom corner of Verse and My clips (see recovery.py)
RECOVER_JS = r"""
(function () {
  if (window.__verseRecover) return; window.__verseRecover = true;
  var host, root, api;
  function el(id) { return root.getElementById(id); }
  function esc(t) { var d = document.createElement('i'); d.textContent = t; return d.innerHTML; }
  function gone() { if (host) { host.remove(); host = null; } }
  function draw(title, text, buttons) {
    if (!host) {
      host = document.createElement('div'); host.id = 'verse-recover';
      host.style.cssText = 'position:fixed;right:20px;bottom:20px;z-index:2147483500;max-width:calc(100vw - 40px)';
      root = host.attachShadow({ mode: 'open' });
      document.body.appendChild(host);
    }
    root.innerHTML = '<style>' +
      '.box{box-sizing:border-box;width:380px;max-width:100%;padding:18px 20px;background:rgba(14,14,17,.94);-webkit-backdrop-filter:blur(24px);backdrop-filter:blur(24px);border:1px solid rgba(255,255,255,.14);border-radius:18px;box-shadow:0 16px 48px rgba(0,0,0,.6);font:14px/1.5 "Space Grotesk",system-ui,Segoe UI,sans-serif;color:#fff}' +
      'b{display:block;font-size:15px;margin-bottom:4px}p{margin:0;color:rgba(240,240,240,.72)}' +
      '.row{display:flex;gap:8px;margin-top:14px}button{border:0;border-radius:999px;padding:9px 18px;font:700 13px "Space Grotesk",system-ui,Segoe UI,sans-serif;cursor:pointer;background:rgba(255,255,255,.1);color:#fff}' +
      'button:hover{background:rgba(255,255,255,.18)}button.go{background:#0DA2E7;color:#000}button.go:hover{background:#2BB0EE}button:focus-visible{outline:2px solid #fff;outline-offset:2px}' +
      '</style><div class="box" role="status"><b>' + title + '</b><p>' + text + '</p>' +
      (buttons.length ? '<div class="row">' + buttons.map(function (b, i) { return '<button id="b' + i + '"' + (b.go ? ' class="go"' : '') + '>' + b.t + '</button>'; }).join('') + '</div>' : '') + '</div>';
    buttons.forEach(function (b, i) { el('b' + i).onclick = b.f; });
  }
  function howLong(s) { return s < 60 ? s + ' seconds' : s < 90 ? 'minute' : Math.round(s / 60) + ' minutes'; }
  function ended() { api.recovery_done().then(function () { gone(); look(); }); }
  function look() {
    api.recovery_info().then(function (r) {
      if (!r) { gone(); return; }
      if (r.state === 'checking') { setTimeout(look, 1500); return; }
      if (r.state === 'offer') {
        draw('Want your last clip back?', 'Verse closed suddenly while you were playing ' + esc(r.game) + '. We kept the last ' + howLong(r.seconds) + '.', [
          { t: 'Save clip', go: true, f: function () { api.recovery_save().then(look); } },
          { t: 'Delete it', f: function () { api.recovery_delete().then(function () { gone(); look(); }); } }]);
      } else if (r.state === 'saving') {
        draw('Saving your clip', 'This only takes a moment.', []);
        setTimeout(look, 700);
      } else if (r.state === 'saved') {
        draw('Your clip is saved', 'It\'s in My clips.', [
          { t: 'Open My clips', go: true, f: function () { api.recovery_done().then(function () { gone(); api.open_library(); }); } },
          { t: 'Close', f: ended }]);
      } else {
        draw('We couldn\'t save that clip', 'The recording was too damaged to use. Sorry about that.', [{ t: 'Close', f: ended }]);
      }
    }).catch(function () {});
  }
  (function wait(n) {
    if (window.pywebview && window.pywebview.api && window.pywebview.api.recovery_info) { api = window.pywebview.api; look(); }
    else if (n < 60) setTimeout(function () { wait(n + 1); }, 500);
  })(0);
})();
"""


def pretty_hotkey(h):
    return h.upper().replace("+", " + ")


def length_text(sec):
    return f"{sec // 60} min" if sec % 60 == 0 else f"{sec} seconds"


def origin_of(url):
    p = urllib.parse.urlparse(url or "")
    return f"{p.scheme}://{p.netloc}" if p.scheme and p.netloc else ""


_crash_file = None

GAME_TAGS = {"League of Legends": "leagueoflegends", "Teamfight Tactics": "tft", "VALORANT": "valorant", "Counter-Strike 2": "cs2", "CS2": "cs2",
             "Fortnite": "fortnite", "Apex Legends": "apexlegends", "Overwatch 2": "overwatch2",
             "Rocket League": "rocketleague", "Minecraft": "minecraft", "Marvel Rivals": "marvelrivals"}


def _tag(text):
    return "".join(ch for ch in (text or "").lower() if ch.isalnum())


def caption_info(clip, match):
    """A ready-made caption and hashtags from what the app knows about the clip, for Verse's Upload
    screen to pre-fill (and to give its AI caption writer context)."""
    match = match or {}
    game, hl = clip.get("game") or "", clip.get("highlight") or ""
    champ, mode = match.get("champion") or "", match.get("mode") or ""
    if clip.get("recap"):
        text = f"My week{' in ' + game if game else ''} 🎬"
    elif hl:
        text = hl + (f" on {champ}" if champ else "") + (f" in {mode}" if mode and mode not in ("Summoner's Rift", "Dota") else "")
        text += " 🔥" if highlight_score(hl) >= 5 else " 🎮"
    elif champ:
        text = f"{champ} in {mode or game} 🎮"
    else:
        text = f"{game} clip 🎮" if game else ""
    tags = [GAME_TAGS.get(game) or _tag(game)]
    tags += [_tag(p) for p in hl.split(" + ")] if hl else []
    tags += [_tag(champ), _tag(mode) if mode and mode not in ("Summoner's Rift", "Dota") else ""]
    tags += ["weeklyrecap"] if clip.get("recap") else []
    tags += ["vertical"] if clip.get("vertical") else []
    tags = [t for i, t in enumerate(tags) if t and t not in tags[:i]] + ["verse"]
    out = {"suggested_caption": text, "suggested_hashtags": tags, "highlight": hl,
           "is_recap": bool(clip.get("recap")), "is_vertical": bool(clip.get("vertical"))}
    if match:
        out["match"] = {k: match.get(k) for k in ("mode", "champion", "result", "kills", "deaths", "assists", "length")}
    return out


class App:
    def __init__(self, ff, background):
        self.ff = ff
        self.background = background
        self.cfg = load_config()
        self.rec = None
        self.title, self.subtitle = "Starting up", "Getting capture ready"
        self.quitting = False
        self.notices = []
        self.mics = []
        self.window = None
        self.win_hidden = background   # closed to the tray
        self.parked = background       # page unloaded while closed to the tray (see park)
        self.park_url = ""
        self.win_minimized = False
        self.game_paused = False       # a game is on: the window shows the plain paused page (see pause_for_game)
        self.pause_skip = False        # they clicked "Open anyway" (or opened a page themselves) during this game
        self._view_lock = threading.RLock()
        self.icon = None
        self.clips_rev = 0
        self.lock = threading.RLock()

        self.recovery = Recovery(SEGMENT_SECONDS)
        self.watcher = GameWatcher(lambda: self.cfg)
        self.library = ClipLibrary(self.cfg["clips_folder"], DATA_DIR, ff)
        self.library.card_spots = lambda: self.cfg.get("overlay_positions") or {}
        self.media = MediaServer(self.library, os.path.join(RES, "ui"), self.on_command)
        self.updater = Updater(self.on_update_ready)
        self.overlay = Overlay(self.popup_screen, get_positions=self.overlay_positions)
        self.move_mode = None
        self.wm_queue = queue.Queue()
        self.wm_tries = {}
        threading.Thread(target=self._watermark_loop, daemon=True, name="watermark").start()
        # clips still waiting for their "Clipped by" card when the app last closed (an update, a restart,
        # quitting from the tray) get it now; the queue itself only lives in memory
        catch_up = not self.cfg.get("wm_catchup_done") and self.cfg.get("clip_watermark", True)
        recent = (datetime.datetime.now() - datetime.timedelta(days=3)).isoformat(timespec="seconds")
        for c in self.library.list():
            if c.get("watermarked") or c.get("review") or c.get("squad"):
                continue
            # once (1.4.5): clips from the last 3 days that lost their card to a restart before this fix
            if c.get("wm_pending") or (catch_up and c.get("created", "") >= recent):
                self.wm_queue.put(c["id"])
        if catch_up:
            self.cfg["wm_catchup_done"] = True
            save_config(self.cfg)
        self.current_match = None
        self.voice = VoiceTrigger(self.trigger_save)
        self.pad = ControllerTrigger(lambda: self.cfg.get("controller_combo", ""), self.trigger_save)
        # League: objective timers, the panel while you're dead (stats, lane gold, item ideas), match summary
        self.timer_strip = Overlay(self.popup_screen, name="VersePlatformTimers",
                                   get_positions=self.overlay_positions)
        self.item_ideas = LeagueCompanion(
            lambda: self.cfg, self.is_playing, self.overlay, self.timer_strip, DATA_DIR,
            get_match=lambda: self.highlights.match, on_summary=self.on_match_summary, notify=self.notify,
            count_clips=lambda mid: sum(1 for c in self.library.list() if mid and c.get("match") == mid
                                        and c.get("highlight") and not c.get("review")))
        self.highlights = LeagueHighlights(lambda: self.cfg, self.is_playing, self.save_highlight,
                                           on_match=self.on_match, on_death=self.on_death)
        # auto clips, death reviews and squad clips queue up here, so two at once never collide
        self.save_q = queue.Queue()
        threading.Thread(target=self._save_loop, daemon=True, name="saves").start()
        self.gsi_games = {
            "cs2": CS2Highlights(lambda: self.cfg, self.is_playing, self.save_highlight,
                                 on_match=self.on_match, on_death=self.on_death),
            "dota2": DotaHighlights(lambda: self.cfg, self.is_playing, self.save_highlight,
                                    on_match=self.on_match, on_death=self.on_death),
        }
        self.gsi_setup = {}
        self.apex = ApexTournament(DATA_DIR, version=APP_VERSION)
        self.apex.set_key(self.cfg.get("apex_results_key") or "")
        # The Finals: no game data feed, so highlights come from reading its on-screen pop-ups
        self.finals = FinalsHighlights(lambda: self.cfg, self.is_playing, self.save_highlight,
                                       on_match=self.on_match, on_death=self.on_death,
                                       on_combo=self.finals_combo_show, on_stats=self.finals_stats)
        # World of Warcraft: highlights from the game's own combat log (/combatlog in chat)
        self.wow = WowHighlights(lambda: self.cfg, self.is_playing, self.save_highlight,
                                 on_match=self.on_match, on_death=self.on_death, on_hint=self.wow_hint)
        # the tiny Verse add-on that turns WoW's combat log on at every login (ready before the game starts)
        threading.Thread(target=sync_addon, args=(self.cfg.get("wow_auto_combatlog", True),), daemon=True,
                         name="wow-addon").start()
        self.finals_combo = Overlay(self.popup_screen, name="VersePlatformCombo",
                                    get_positions=self.overlay_positions)
        self._combo_token = 0
        self._finals_last = None
        self.squad = Squad(self)
        try:
            with open(INSTANCE_FILE, "w", encoding="utf-8") as f:
                json.dump({"port": self.media.port, "secret": self.media.secret}, f)
        except OSError:
            pass

    # ------------------------------------------------------------ small helpers
    @property
    def verse(self):
        return (self.cfg.get("verse_url") or VERSE_URL).rstrip("/")

    def library_url(self):
        return self.media.url("ui", "index.html")

    def current_url(self):
        try:
            return self.window.get_current_url() or ""
        except Exception:
            return ""

    def on_verse(self, url=None):
        o = origin_of(url if url is not None else self.current_url())
        return o in ALLOWED_ORIGINS or o == origin_of(self.verse)

    def on_library(self, url=None):
        return (url if url is not None else self.current_url()).startswith(f"http://127.0.0.1:{self.media.port}/")

    def bump(self):
        self.clips_rev += 1

    def notice(self, text):
        self.notices.append(text)

    def notify(self, title, text):
        """Windows notification from the tray icon."""
        try:
            if self.icon:
                self.icon.notify(text, title)
        except Exception:
            pass

    def on_command(self, cmd):
        if cmd == "show":
            self.show_window()

    def paused_url(self):
        return self.media.url("ui", "paused.html")

    def parked_url(self):
        return self.media.url("ui", "parked.html")

    def _lean_window(self, lean):
        """Tell the web engine (Edge WebView2) the window isn't being looked at, so it can hand memory back to
        Windows, or that it's in use again. Runs on the window's own thread. If this PC's WebView2 is too old
        for it, nothing happens and the window works as before."""
        w = self.window
        form = getattr(w, "native", None) if w else None
        if not IS_WINDOWS or form is None:
            return

        def go():
            try:
                core = form.webview.CoreWebView2
                if core is None:
                    return
                from Microsoft.Web.WebView2.Core import CoreWebView2MemoryUsageTargetLevel as Level
                if lean:
                    core.MemoryUsageTargetLevel = Level.Low
                    if not form.Visible or str(form.WindowState) == "Minimized":
                        core.TrySuspendAsync()      # only allowed while the window can't be seen
                else:
                    if core.IsSuspended:
                        core.Resume()
                    core.MemoryUsageTargetLevel = Level.Normal
            except Exception:
                log.debug("couldn't change the window's memory mode", exc_info=True)

        try:
            from System import Action
            form.BeginInvoke(Action(go))
        except Exception:
            log.debug("couldn't reach the window's thread", exc_info=True)

    def _wake_url(self):
        """The page to show when the window comes back: the paused page while a game is on, otherwise
        wherever they were."""
        return self.paused_url() if self.game_paused else (self.park_url or (self.verse + "/Home"))

    def _remember_page(self):
        """Keep the page they're on, so it can come back later. Never the blank or paused page."""
        url = self.current_url()
        if url.startswith("http") and not url.startswith((self.paused_url(), self.parked_url())):
            self.park_url = url

    def show_window(self, *_):
        """Bring the window back only if it's hidden or minimized. Never touch its size,
        so a maximized window stays maximized."""
        if not self.window:
            return
        with self._view_lock:
            if self.parked:   # the page was unloaded (tray or minimized): bring back where they were
                self.parked = False
                self._lean_window(False)
                self.window.load_url(self._wake_url())
                log.info("Window opened, page loaded again")
        if self.win_hidden:
            self.window.show()
            self.win_hidden = False
        if self.win_minimized:
            self.window.restore()
            self.win_minimized = False

    def park(self, why="closed to the tray"):
        """Closed to the tray or minimized: unload the page so the website (and its videos), or My clips,
        stops running in the background. The recorder, overlays and highlights don't need it.
        show_window brings the same page back."""
        with self._view_lock:
            if self.parked or not self.window or self.quitting:
                return
            if why == "minimized" and not self.win_minimized:
                return      # restored again before it got going
            self._remember_page()
            try:
                # a page of our own, not a blank one inside the website's tab: the web engine then drops
                # the Verse site's memory instead of keeping it around
                self.window.load_url(self.parked_url())
                self.parked = True
                log.info("Window %s, page unloaded until it's opened again", why)
            except Exception:
                log.debug("couldn't unload the page", exc_info=True)
                return
        threading.Timer(3.0, self._settle_parked).start()

    def _park_at_start(self):
        """Started hidden in the tray: swap the stand-in page for our own small one and let the web engine
        hand its memory back, same as closing the window to the tray later."""
        with self._view_lock:
            if not (self.parked and self.window) or self.quitting:
                return      # they already opened it
            try:
                self.window.load_url(self.parked_url())
            except Exception:
                log.debug("couldn't load the tray page", exc_info=True)
                return
        threading.Timer(3.0, self._settle_parked).start()

    def _settle_parked(self):
        """A few seconds after the window went to the tray: ask the web engine and Windows to take back
        the memory nobody is using."""
        if self.parked and not self.quitting:
            self._lean_window(True)
            if not (self.rec and self.rec.capturing):
                trim_memory()

    def on_restored_window(self):
        """Back from minimized: load the page again (the paused page if a game is still on)."""
        self.win_minimized = False
        if self.parked and not self.win_hidden:
            with self._view_lock:
                if self.parked:
                    self.parked = False
                    self._lean_window(False)
                    self.window.load_url(self._wake_url())

    # ------------------------------------------------------------ quiet window while a game is on
    def pause_for_game(self, game):
        """A game started: swap whatever page is open (Verse, My clips, Settings) for a plain page with
        nothing running, so the window takes nothing from the game. Recording, highlights and overlays
        don't use the window. Clicking "Open anyway" (or opening a page themselves) leaves it alone
        until the next game."""
        with self._view_lock:
            if self.game_paused or self.pause_skip or not self.window or self.quitting:
                return
            self.game_paused = True
            if self.parked:      # already unloaded (tray or minimized): it opens on the paused page
                log.info("Window paused while %s is on", game)
                return
            self._remember_page()
            try:
                self.window.load_url(self.paused_url())
                log.info("Window paused while %s is on", game)
            except Exception:
                log.debug("couldn't pause the window", exc_info=True)
        self._minimise_for_game(game)

    def _minimise_for_game(self, game):
        """Once per game: minimise the window too, which lets park() put the web engine to sleep (it can't
        sleep while it's on screen). If they open it again during the game it stays open. After the game it
        stays minimised, so nothing jumps up over what they're doing, and opens on the page they were on."""
        if not self.cfg.get("minimize_in_game", True) or self.win_hidden or self.win_minimized:
            return
        try:
            if minimise_quietly(_hwnd(self.window)):
                log.info("Window minimised while %s is on", game)
        except Exception:
            log.debug("couldn't minimise the window", exc_info=True)

    def resume_after_game(self, opened=False):
        """The game ended (or they clicked "Open anyway"): go back to the page they were on."""
        with self._view_lock:
            if opened:
                self.pause_skip = True
            if not self.game_paused:
                return
            self.game_paused = False
            if not self.window or self.parked or self.quitting:
                return       # it comes back on the right page when they open it
            try:
                self.window.load_url(self.park_url or (self.verse + "/Home"))
                log.info("Window back from pause%s", " (opened anyway)" if opened else "")
            except Exception:
                log.debug("couldn't bring the page back", exc_info=True)

    def game_over_for_window(self):
        self.pause_skip = False
        self.resume_after_game()
        threading.Timer(45.0, self.free_game_memory).start()   # after the match summary has been drawn

    def free_game_memory(self):
        """The game is over: let go of what was only needed during it (item and champion data, icons)
        so the app goes back to its resting size. All of it loads again by itself next game."""
        if self.quitting or (self.rec and self.rec.capturing):
            return      # another game already started
        try:
            import lol_live
            import finals_overlay
            lol_live._icons.clear()
            finals_overlay._game_icons.clear()
            gd = getattr(self.item_ideas, "gd", None)
            if gd is not None:
                gd.unload()
        except Exception:
            log.debug("couldn't clear game data", exc_info=True)
        trim_memory()
        log.info("Game over, memory used for it handed back")

    def _opened_on_purpose(self):
        """They opened a page themselves (tray menu, a link): that counts as "Open anyway" for this game."""
        if self.game_paused or (self.rec and self.rec.capturing and self.rec.label):
            self.pause_skip = True
        self.game_paused = False
        if self.parked:
            self._lean_window(False)
        self.parked = False

    def open_library(self, *_):
        if self.window:
            with self._view_lock:
                self._opened_on_purpose()
                self.window.load_url(self.library_url())
            self.show_window()

    def open_verse(self, path="/Home"):
        if self.window:
            path = path if str(path).startswith("/") else "/" + str(path)
            with self._view_lock:
                self._opened_on_purpose()
                self.window.load_url(self.verse + path)
            self.show_window()

    # ------------------------------------------------------------ sign-in pop-up (Link Xbox)
    SIGN_IN_HOSTS = {"login.microsoftonline.com", "login.live.com"}

    def open_sign_in(self, url):
        """Microsoft's sign-in in a small pop-up inside the app (Link Xbox on a Verse profile).
        When Microsoft sends the player back to Verse, the pop-up closes and the main window
        loads that page, so the profile shows the new gamertag straight away. The pop-up gets
        no js_api, so Microsoft's pages can't call into the app."""
        p = urllib.parse.urlparse(url or "")
        if p.scheme != "https" or p.hostname not in self.SIGN_IN_HOSTS:
            log.warning("Sign-in pop-up refused for %s", p.hostname)
            return False
        import webview
        old = getattr(self, "signin_win", None)
        if old:
            try:
                old.destroy()
            except Exception:
                pass
        win = webview.create_window("Link Xbox", url, width=520, height=720, min_size=(420, 560),
                                    background_color="#0A0A0A")
        self.signin_win = win
        state = {"closed": False}

        def on_closed():
            state["closed"] = True
            if getattr(self, "signin_win", None) is win:
                self.signin_win = None

        win.events.closed += on_closed
        win.events.shown += lambda: dark_title_bar(win)
        threading.Thread(target=self._watch_sign_in, args=(win, state), daemon=True, name="signin").start()
        log.info("Sign-in pop-up opened")
        return True

    def _back_on_verse(self, url):
        """The page Microsoft finally sends the player to, as a Verse address, or None while
        they're still signing in. The /functions/ step is Verse working, not the end yet."""
        p = urllib.parse.urlparse(url or "")
        host = (p.hostname or "").lower()
        verse_host = (urllib.parse.urlparse(self.verse).hostname or "").lower()
        ours = self.on_verse(url) or host == verse_host or host.endswith(".base44.app")
        if not ours or p.path.startswith("/functions/"):
            return None
        return self.verse + (p.path or "/") + (("?" + p.query) if p.query else "")

    def _watch_sign_in(self, win, state):
        deadline = time.time() + 15 * 60
        while not state["closed"] and time.time() < deadline:
            time.sleep(0.4)
            try:
                url = win.get_current_url() or ""
            except Exception:
                continue
            back = self._back_on_verse(url)
            if back:
                log.info("Sign-in finished, refreshing Verse")
                try:
                    win.destroy()
                except Exception:
                    pass
                if self.window:
                    self.window.load_url(back)
                    self.show_window()
                return
        if not state["closed"]:
            try:
                win.destroy()
            except Exception:
                pass

    # ------------------------------------------------------------ recording
    def start_recorder(self):
        with self.lock:
            if self.rec:
                self.rec.stop()
                self.rec = None
            rec = Recorder(self.cfg, self.ff)
            rec.on_saved = self.on_saved
            rec.tap = self.finals.feed_frame
            rec.game_in_front = self.watcher.in_front
            rec.tap_for = lambda label: is_finals(label) and self.cfg.get("auto_highlights", True)
            rec.start(capture=False)  # the watch loop decides when to actually record
            self.rec = rec
        self.register_hotkey()

    def register_hotkey(self):
        import keyboard
        try:
            keyboard.unhook_all_hotkeys()
        except Exception:
            pass
        try:
            keyboard.add_hotkey(self.cfg["hotkey"], self.save_clip_async)
        except Exception as e:
            log.error("Bad hotkey %r: %s", self.cfg["hotkey"], e)
            self.notice(f"The shortcut {pretty_hotkey(self.cfg['hotkey'])} can't be used, pick another")
            return False
        self.register_items_hotkey()   # a bad League shortcut never stops the save shortcut working
        return True

    def game_shortcuts(self):
        """Each game's own in-game shortcuts: setting -> (game, what it does). The same keys can be set in
        two games; pressing them does whatever belongs to the game being played."""
        return {
            "item_ideas_hotkey": ("League of Legends", self.item_ideas.show_now),
            "lol_box_hotkey": ("League of Legends", self.toggle_lol_box),
            "overlay_move_hotkey": ("League of Legends", lambda: self.toggle_move_mode("League of Legends")),
            "finals_box_hotkey": ("The Finals", self.toggle_finals_box),
            "finals_move_hotkey": ("The Finals", lambda: self.toggle_move_mode("The Finals")),
            "wow_move_hotkey": ("World of Warcraft", lambda: self.toggle_move_mode("World of Warcraft")),
        }

    def playing_game(self):
        """The game being recorded, with every WoW flavour (WoW: Forever etc) counted as World of Warcraft."""
        rec = getattr(self, "rec", None)
        playing = rec.label if rec and rec.capturing else ""
        return "World of Warcraft" if is_wow(playing) else playing

    def overlay_positions(self):
        """Saved overlay spots for the game being played. WoW has its own save pop-up spot (top middle by
        default) because the shared top left spot sits on WoW's character frame."""
        pos = dict(self.cfg.get("overlay_positions") or {})
        if self.playing_game() == "World of Warcraft":
            from overlay import WOW_POPUP
            pos["popup"] = pos.get("wow_popup") or list(WOW_POPUP)
        return pos

    def register_items_hotkey(self):
        """The in-game shortcuts of every game (see game_shortcuts). Each key combo is registered once and
        decides what to do from the game being played. In another game with shortcuts it does nothing; with no
        such game running, the first one listed (League's) works, so overlays can be moved before a match."""
        import keyboard
        ok = True
        combos = {}
        for key, (game, action) in self.game_shortcuts().items():
            combo = str(self.cfg.get(key) or "").lower()
            if combo:
                combos.setdefault(combo, []).append((game, action, key))

        def run(entries):
            playing = self.playing_game()
            if self.move_mode:   # the same key closes move mode, whichever game opened it
                movers = [e for e in entries if e[2] in ("overlay_move_hotkey", "finals_move_hotkey", "wow_move_hotkey")]
                if movers:
                    self.move_mode.stop()
                    return
            owners = {g for g, _ in self.game_shortcuts().values()}
            pick = [e for e in entries if e[0] == playing]
            if not pick and playing not in owners:   # no game with its own shortcuts running: League's (set up spots early)
                pick = entries[:1]
            for _, action, _ in pick[:1]:
                action()
        for combo, entries in combos.items():
            try:
                keyboard.add_hotkey(combo, run, args=(entries,))
            except Exception as e:
                log.warning("Shortcut %r can't be used: %s", combo, e)
                ok = False
        return ok

    def register_items_hotkey_ok(self, key="item_ideas_hotkey"):
        """Is this shortcut a combo Windows can use?"""
        import keyboard
        try:
            keyboard.parse_hotkey(self.cfg.get(key) or "")
            return True
        except Exception:
            return False

    def toggle_move_mode(self, game="League of Legends"):
        """Alt+Shift+M: drag that game's overlays where you want them, press again to save."""
        if self.move_mode:
            self.move_mode.stop()
            return
        key = {"The Finals": "finals_move_hotkey", "World of Warcraft": "wow_move_hotkey"}.get(game, "overlay_move_hotkey")
        def screen_rect_now():
            r = self.popup_screen()
            return tuple(r) if isinstance(r, (tuple, list)) else self.overlay._monitor_rect()
        self.item_ideas.paused = True
        self.timer_strip.hide_static()
        self.finals_combo.hide_static()
        self.move_mode = MoveMode(screen_rect_now, self.cfg.get("overlay_positions") or {}, self._move_done,
                                  pretty_hotkey(self.cfg.get(key) or "alt+shift+m"), game=game)
        log.info("Move mode on")

    def _move_done(self, positions):
        self.move_mode = None
        if positions:   # only this game's boxes were moved, so keep every other game's spots
            self.cfg["overlay_positions"] = {**(self.cfg.get("overlay_positions") or {}), **positions}
            save_config(self.cfg)
            log.info("Overlay spots saved: %s", positions)
            self.overlay.show("Overlay spots saved", accent="", sub="Reset them any time in Settings")
        self.item_ideas.paused = False
        self.item_ideas.strip_shown = ""     # redraw the box in its new spot
        self.finals_stats()

    # ------------------------------------------------------------ The Finals overlays
    def _ov_scale(self):
        try:
            return self.overlay._scale()
        except Exception:
            return 1.0

    def finals_combo_show(self, n, wipe, cash):
        """A pop-up on each elimination with its title ("Double kill", "Team wipe"), like League's highlight
        pop-ups. Shows in clips. Goes 3s after the last one."""
        if not (self.cfg.get("finals_combo", True) and self.is_playing("The Finals")) or self.move_mode:
            return
        from finals_overlay import render_title
        try:
            l, t, r, b = self.finals_combo._monitor_rect()
            screen_h = b - t
        except Exception:
            screen_h = 1080
        self.finals_combo.show_static(render_title(n, wipe, cash, screen_h=screen_h), place="combo", in_clips=True)
        self._combo_token += 1
        tok = self._combo_token

        def gone():
            if tok == self._combo_token:
                self.finals_combo.hide_static()
        threading.Timer(4.0 if wipe else 3.0, gone).start()

    def finals_stats(self, stats=None):
        """'Your game so far' box on the right. Never in clips. Hidden with the stats box shortcut."""
        if stats is not None:
            self._finals_last = stats
        stats = self._finals_last
        show = (stats is not None and self.cfg.get("finals_box", True) and self.cfg.get("finals_box_visible", True)
                and self.is_playing("The Finals") and not self.move_mode)
        if not show:
            if self.is_playing("The Finals") or stats is None:
                self.timer_strip.hide_static()
            return
        from finals_overlay import render_box
        self.timer_strip.show_static(render_box(stats, self._ov_scale()), place="finals_box")

    def finals_end(self):
        """The Finals closed: hide its overlays, keep the session's numbers, show the summary."""
        self.timer_strip.hide_static()
        self.finals_combo.hide_static()
        self._finals_last = None
        summary = self.finals.end_session()
        if not summary:
            return
        hist_path = os.path.join(DATA_DIR, "finals_history.json")
        try:
            with open(hist_path, encoding="utf-8") as f:
                hist = json.load(f)
        except (OSError, ValueError):
            hist = []
        past = [h for h in hist if h.get("minutes", 0) >= 5][-20:]
        avg = None
        if len(past) >= 3:   # "your usual" needs a few sessions first
            avg = {k: sum(h.get(k, 0) for h in past) / len(past)
                   for k in ("elims", "wipes", "cashouts", "steals", "best", "cash")}
        if summary["minutes"] >= 5:
            hist.append(dict(summary, date=time.strftime("%Y-%m-%dT%H:%M:%S")))
            try:
                with open(hist_path, "w", encoding="utf-8") as f:
                    json.dump(hist[-200:], f)
            except OSError:
                log.warning("Couldn't save The Finals history", exc_info=True)
        m = self.finals.match
        if m:
            m = dict(m, summary=dict(summary, game="The Finals", avg=avg))
            self.finals.match = m
            self.on_match_summary(m)
        log.info("The Finals session: %s", summary)
        if self.cfg.get("finals_summary", True):
            from finals_overlay import render_summary
            self.overlay.show_image(render_summary(summary, avg, self._ov_scale()), seconds=12, place="top")

    def toggle_lol_box(self, *_):
        """The League box on the right (benchmarks and timers): hide or bring back. Remembered between games."""
        self.cfg["lol_box_visible"] = not self.cfg.get("lol_box_visible", True)
        save_config(self.cfg)
        hk = pretty_hotkey(self.cfg.get("lol_box_hotkey") or "")
        if self.cfg["lol_box_visible"]:
            self.overlay.show("Stats box is back", accent="", sub=f"Press {hk} to hide it")
        else:
            self.overlay.show("Stats box hidden", accent="", sub=f"Press {hk} to bring it back")
        log.info("League box %s", "shown" if self.cfg["lol_box_visible"] else "hidden")

    def wow_hint(self, text):
        """WoW highlights need the game's combat log: remind once a session if it isn't on."""
        if self.cfg.get("auto_highlights", True):
            self.notice(text)
            self.notify(APP_NAME, text)

    def toggle_finals_box(self, *_):
        """The Finals' "your game so far" box: hide or bring back. Remembered between games."""
        self.cfg["finals_box_visible"] = not self.cfg.get("finals_box_visible", True)
        save_config(self.cfg)
        hk = pretty_hotkey(self.cfg.get("finals_box_hotkey") or "")
        if self.cfg["finals_box_visible"]:
            self.overlay.show("Your game so far is back", accent="", sub=f"Press {hk} to hide it")
        else:
            self.overlay.show("Your game so far hidden", accent="", sub=f"Press {hk} to bring it back")
        log.info("The Finals box %s", "shown" if self.cfg["finals_box_visible"] else "hidden")
        self.finals_stats()

    def save_clip_async(self, *_):
        if self.rec:
            threading.Thread(target=self.rec.save_clip, daemon=True).start()

    def _watermark_loop(self):
        """Adds "Clipped by Verse Platform" to new clips, one at a time, in the background."""
        while True:
            clip_id = self.wm_queue.get()
            try:
                encoder = self.rec.encoder if self.rec else "libx264"
                # never while a game is being recorded: re-encoding a clip mid-game costs frames
                self.wait_for_game_end()
                encoder = self.rec.encoder if self.rec else "libx264"
                if self.library.add_watermark(clip_id, encoder):
                    self.wm_tries.pop(clip_id, None)
                    log.info("Clipped by card added to %s", clip_id)
                    self.bump()
                    continue
            except Exception:
                log.exception("Watermark failed")
            # didn't work (often the clip was open in a player): try again in a couple of minutes, a few times
            clip = self.library.get(clip_id)
            if clip and not clip.get("watermarked"):
                n = self.wm_tries[clip_id] = self.wm_tries.get(clip_id, 0) + 1
                if n <= 5:
                    log.info("Clipped by card for %s will be tried again (try %d)", clip_id, n)
                    threading.Timer(120, self.wm_queue.put, args=(clip_id,)).start()
                else:
                    log.warning("Gave up adding the Clipped by card to %s", clip_id)

    def queue_watermark(self, clip_id):
        """Adds the "Clipped by" card once no game is on. Remembered in clips.json so a restart doesn't lose it."""
        self.library.mark(clip_id, wm_pending=True)
        self.wm_queue.put(clip_id)

    def on_match(self, m):
        """League match details came in or changed: clips from now on go in that match's folder."""
        old = self.current_match
        self.current_match = m
        if self.rec and self.rec.label == m.get("game"):
            self.rec.subfolder = m["folder"]
        self.library.save_match(m)
        if not old or old.get("id") != m["id"] or old.get("result") != m.get("result"):
            self.bump()

    def on_match_summary(self, m):
        """End of a League game: keep the summary with the match so My clips can show it."""
        self.library.save_match(m)
        if self.current_match and self.current_match.get("id") == m["id"]:
            self.current_match = {**self.current_match, **m}
        self.bump()

    def trigger_save(self):
        """Voice command or controller combo: same as pressing the shortcut."""
        if self.rec and (self.rec.capturing or self.rec.segments()):
            self.rec.save_clip()

    def usage(self):
        """How much memory and processor the app uses right now, split into the app itself, the recorder
        (FFmpeg) and the window (Edge WebView2). CPU is % of the whole PC, averaged over a second."""
        import psutil
        me = psutil.Process()
        groups = {"app": [me], "recorder": [], "window": []}
        for c in me.children(recursive=True):
            try:
                n = c.name().lower()
            except psutil.Error:
                continue
            groups["recorder" if "ffmpeg" in n else "window" if "webview" in n else "app"].append(c)
        for ps in groups.values():
            for p in ps:
                try:
                    p.cpu_percent(None)
                except psutil.Error:
                    pass
        time.sleep(1.0)
        cores = psutil.cpu_count() or 1
        out = {}
        for k, ps in groups.items():
            mb = cpu = 0.0
            for p in ps:
                try:
                    mb += p.memory_info().rss / 2 ** 20
                    cpu += p.cpu_percent(None) / cores
                except psutil.Error:
                    pass
            out[k] = (round(mb), round(cpu, 1))
        return out

    def _usage_loop(self):
        """Every 5 minutes while a game is recording (and once a minute after start): note the app's own memory
        and processor use in the log, so we can quote real numbers."""
        time.sleep(60)
        while not self.quitting:
            try:
                u = self.usage()
                total = sum(v[0] for v in u.values())
                playing = self.rec.label if self.rec and self.rec.capturing else ""
                log.info("Resource use%s: %d MB in all (app %d MB %.1f%%, recorder %d MB %.1f%%, window %d MB %.1f%%%s)",
                         f" while recording {playing}" if playing else "", total, u["app"][0], u["app"][1],
                         u["recorder"][0], u["recorder"][1], u["window"][0], u["window"][1],
                         ", page unloaded" if self.parked else (", paused for the game" if self.game_paused else ""))
            except Exception:
                log.debug("usage check", exc_info=True)
            time.sleep(300)

    def _auto_clean_loop(self):
        """Once a day: clips older than the chosen number of days that aren't starred or posted go."""
        time.sleep(90)
        while not self.quitting:
            days = int(self.cfg.get("auto_clean_days") or 0)
            if days:
                try:
                    old = self.library.old_clips(days)
                    if old:
                        n, _ = self.library.delete_many([c["id"] for c in old],
                                                        permanent=bool(self.cfg.get("auto_clean_permanent")))
                        log.info("Auto clean removed %d clips older than %d days", n, days)
                        if n:
                            self.bump()
                            self.notice(f"Cleaned up {n} old clip{'s' if n != 1 else ''}")
                except Exception:
                    log.exception("Auto clean failed")
            for _ in range(24 * 60):
                if self.quitting:
                    return
                time.sleep(60)

    def wait_for_game_end(self):
        """Heavy work (watermarks, squad copies, side by sides) waits until no game is being recorded."""
        while self.rec and self.rec.capturing and not self.quitting:
            time.sleep(5)

    def is_playing(self, game):
        return bool(self.rec and self.rec.capturing and self.rec.label == game)

    def save_highlight(self, label, start, end):
        self.save_q.put(("highlight", label, start, end))

    def on_death(self, game, t):
        """Death review: the lead up to every death, saved privately in the match's Deaths folder."""
        if self.cfg.get("death_review"):
            before = float(self.cfg.get("death_review_before", 10) or 10)
            self.save_q.put(("death", game, t - before, t + 2))

    def _save_loop(self):
        while True:
            job = self.save_q.get()
            try:
                kind, a, start, end = job
                wait = end + 2.5 - time.time()      # let the recorder finish the last chunk
                if wait > 0:
                    time.sleep(min(wait, 20))
                rec = self.rec
                if not rec or not (rec.capturing or rec.segments()):
                    continue
                if kind == "highlight":
                    path = rec.save_clip(tag=a, window=(start, end), wait=True)
                    if path:
                        clip = self.library.add(path)   # on_saved already added it, this just looks it up
                        self.squad.announce(clip, a, start, end)
                elif kind == "death":
                    n = 1 + sum(1 for c in self.library.list() if c.get("review") and c.get("match") ==
                                (self.current_match or {}).get("id"))
                    path = rec.save_clip(tag=f"Death {n}", window=(start, end), wait=True, quiet=True,
                                         folder_extra="Deaths")
                    if path:
                        self.add_saved_clip(path, f"Death {n}", extra={"review": True}, watermark=False)
                        log.info("Death review saved")
            except Exception:
                log.exception("Saving queued clip failed")

    def add_saved_clip(self, path, label, extra=None, match=None, watermark=True):
        """Adds a clip saved without the usual announcement (death reviews, squad POVs)."""
        game = self.rec.label if self.rec else ""
        if match is None:
            match = self.current_match["id"] if (self.current_match and self.rec and self.rec.subfolder) else None
        clip = self.library.add(path, game=game, highlight=label, match=match, extra=extra)
        self.bump()
        if clip and watermark and not clip.get("watermarked"):
            self.queue_watermark(clip["id"])
        return clip

    def flash(self, title, sub=""):
        self.overlay.show(title, accent="", sub=sub)
        self.notice(f"{title}: {sub}" if sub else title)

    def on_saved(self, path, msg):
        if self.cfg.get("play_sound_on_save") and IS_WINDOWS:
            import winsound
            winsound.MessageBeep(winsound.MB_OK if path else winsound.MB_ICONHAND)
        if not path:
            self.notice(msg)
            self.overlay.show(msg, accent="", ok=False)
            self.notify(APP_NAME, msg)
            return
        game = self.rec.label if self.rec else ""
        tag = getattr(self.rec, "last_tag", "") if self.rec else ""
        secs = secs_text(getattr(self.rec, "last_seconds", 0) or self.cfg["buffer_seconds"])
        match = self.current_match["id"] if (self.current_match and self.rec and self.rec.subfolder) else None
        # auto highlights end "highlight_after" seconds after the big moment; noting that lets the
        # watermark show the "Double kill" card right when it happens (the last 2s chunk can run a bit long)
        extra = {"moment_from_end": float(self.cfg.get("highlight_after", 5)) + 0.5} if tag else None
        if tag and is_finals(game) and self.cfg.get("finals_combo", True):
            extra["live_card"] = True   # The Finals' card is already in the recording, don't add a second one
        clip = self.library.add(path, game=game, highlight=tag, match=match, extra=extra)
        self.library.bump_stat("clips_saved", tag)
        self.bump()
        if clip and self.cfg.get("clip_watermark", True):
            self.queue_watermark(clip["id"])
        if tag:
            self.notice(f"Highlight saved: {tag}")
            # always on, and visible in recordings: Verse should be seen in people's clips
            self.overlay.show(tag, accent="", sub=f"{game}  \u00b7  last {secs} saved by Verse Platform", in_clips=True)
            return
        self.notice("Clip saved to your library")
        self.overlay.show(f"Last {secs} saved by", in_clips=True)

    def watch_loop(self):
        """Every 2 seconds: is a game running? Start or stop recording to match."""
        last_seen = 0.0
        while not self.quitting:
            rec, c = self.rec, self.cfg
            now = time.time()
            hk = pretty_hotkey(c["hotkey"])
            try:
                if rec and rec.running:
                    if c.get("record_mode") == "always":
                        if not rec.capturing:
                            rec.begin_capture("")
                        rec.label = ""
                        self.title = "Recording"
                        if self.game_paused:
                            self.game_over_for_window()
                        self.subtitle = f"Always on. Press {hk} to save the last {length_text(c['buffer_seconds'])}"
                    else:
                        game = self.watcher.detect()
                        if is_finals(game):
                            game = "The Finals"     # same name whichever way it was spotted
                        if game:
                            last_seen = now
                            self.follow_game_screen(rec)
                            if not rec.capturing:
                                rec.subfolder = ""          # new game: the next match folder comes from its details
                                self.current_match = None
                                rec.begin_capture(game)
                                if is_finals(game):
                                    self.finals.new_session()
                                    from finals_overlay import preload_icons
                                    preload_icons()
                                elif is_wow(game):
                                    self.wow.new_session(game)
                                self.notify(f"Recording {game}", f"Press {hk} to save a clip")
                            rec.label = game
                            self.title = game
                            if self.cfg.get("pause_window_in_game", True):
                                self.pause_for_game(game)
                            self.subtitle = f"Recording. Press {hk} to save the last {length_text(c['buffer_seconds'])}"
                        elif rec.capturing:
                            if now - last_seen > c.get("stop_delay_seconds", 20):
                                if is_finals(rec.label):
                                    self.finals_end()
                                elif is_wow(rec.label):
                                    self.wow.end_session()
                                rec.end_capture()
                                self.game_over_for_window()
                            else:
                                self.title = rec.label or "Recording"
                                self.subtitle = "Game closed. Recording stops in a moment"
                        if not rec.capturing:
                            self.title = "Waiting for a game"
                            self.subtitle = (f"Game ended. {hk} still saves its last moments" if rec.segments()
                                             else "Recording starts by itself when a game opens")
            except Exception:
                log.exception("Game detection hiccup")
            if self.icon:
                try:
                    self.icon.title = f"{APP_NAME}: {self.title}"[:120]
                except Exception:
                    pass
            time.sleep(2)

    def follow_game_screen(self, rec):
        """Record the screen the game is on (multi screen setups), unless that's turned off."""
        if not self.cfg.get("follow_game_screen", True):
            rec.follow_screen(None)
            return
        hmon = self.watcher.game_screen()
        if hmon:
            rec.follow_screen(hmon)

    def popup_screen(self):
        """Where pop-ups go: the game's screen when we know it, else the screen picked in Settings."""
        rec = self.rec
        if rec and rec.screen:
            r = screen_rect(rec.screen)
            if r:
                return r
        return self.cfg.get("monitor", 0)

    def buffered_seconds(self):
        rec = self.rec
        if not rec:
            return 0
        n = sum(1 for s in rec.segments() if _size(s) > 4096)
        return min(self.cfg["buffer_seconds"], n * SEGMENT_SECONDS)

    # ------------------------------------------------------------ window events
    def on_loaded(self):
        """Every page load: add the Clips tab to Verse pages."""
        url = self.current_url()
        if self.on_verse(url):
            try:
                self.window.evaluate_js(DOCK_JS)
            except Exception:
                log.debug("dock inject failed", exc_info=True)
        if self.on_verse(url) or self.on_library(url):
            try:
                self.window.evaluate_js(RECOVER_JS)
            except Exception:
                log.debug("recovery inject failed", exc_info=True)

    # ------------------------------------------------------------ startup / shutdown
    def boot(self):
        """Slow startup work, off the UI thread."""
        if self.background:   # started in the tray (Start with Windows): make the hidden window lean too
            threading.Timer(8.0, self._park_at_start).start()
        self.recovery.set_aside_own()
        try:
            self.start_recorder()
        except Exception as e:
            log.exception("Could not start recording")
            self.title, self.subtitle = "Not recording", "Capture couldn't start. The log has details"
            message_box(f"Recording couldn't start:\n{e}\n\nDetails are in {LOG_PATH}", error=True)
        threading.Thread(target=self.watch_loop, daemon=True).start()
        threading.Thread(target=self._scan_library, daemon=True).start()
        threading.Thread(target=self._look_for_crash, daemon=True, name="recovery").start()
        self.mics = list_mics(self.ff) if IS_WINDOWS else []
        if self.updater.use_pending():   # left over and already tried once at launch: just offer the button
            self.on_update_ready(self.updater.version, allow_auto=False)
        self.updater.start()
        self.highlights.start()
        self.item_ideas.start()
        try:
            token = (self.cfg.get("device_id") or "verse")[:20]
            port = GSIServer(int(self.cfg.get("gsi_port") or 3517), token, self.gsi_games).start()
            if port and IS_WINDOWS:
                self.gsi_setup = install_cfgs(port, token)
        except Exception:
            log.exception("CS2 / Dota 2 highlights setup failed")
        if self.cfg.get("apex_tournament_mode"):
            self.apex.start()
        self.squad.start()
        self.pad.start()
        if self.cfg.get("voice_command"):
            self.voice.start()
        threading.Thread(target=self._auto_clean_loop, daemon=True, name="autoclean").start()
        threading.Thread(target=self._usage_loop, daemon=True, name="usage").start()

    # ------------------------------------------------------------ updates
    def on_update_ready(self, version, allow_auto=True):
        idle = allow_auto and not (self.rec and self.rec.capturing) and self.win_hidden
        if idle:
            # nobody is playing or looking at the window (e.g. just after Windows started): update now
            self.update_now(relaunch_hidden=True)
            return
        if self.icon:
            try:
                self.icon.update_menu()
            except Exception:
                pass
        self.notify(f"Update {version} is ready", "Click Update now in the tray or My clips. It also installs when you quit.")
        self.bump()

    def update_now(self, relaunch_hidden=False):
        if self.rec and self.rec.capturing and not relaunch_hidden:
            self.notices.append("Finish your game first. The update installs when you quit, or try again later.")
            return False
        if self.updater.install(relaunch=True, background=relaunch_hidden):
            self.quit()
            return True
        return False

    def _look_for_crash(self):
        """Did Verse go down in the middle of a game last time? The page asks what to do with the footage."""
        self.recovery.scan()
        r = self.recovery.info()
        if r and r["state"] == "offer" and self.win_hidden:
            self.notify("Want your last clip back?",
                        f"Verse closed suddenly while you were playing {r['game']}. Open Verse to save it.")

    def save_recovered(self):
        def make(chunks, game, when):
            if not self.rec:
                return ""
            path = self.rec.recover(chunks, game, when)
            if not path:
                return ""
            clip = self.library.add(path, game=game, extra={"title": f"{game} (recovered)"})
            self.bump()
            if clip and self.cfg.get("clip_watermark", True):
                self.queue_watermark(clip["id"])
            return clip["id"] if clip else ""
        return self.recovery.save(make)

    def _scan_library(self):
        try:
            self.library.scan()
            self.bump()
        except Exception:
            log.exception("Library scan failed")

    def quit(self, *_):
        if self.quitting:
            return
        self.quitting = True
        log.info("Quitting")
        if self.updater.version and not self.updater.installing:
            self.updater.install(relaunch=False)  # pending update goes in quietly on the way out
        try:
            import keyboard
            keyboard.unhook_all()
        except Exception:
            pass
        if self.rec:
            self.rec.stop()
        try:
            os.remove(INSTANCE_FILE)
        except OSError:
            pass
        if self.icon:
            try:
                self.icon.stop()
            except Exception:
                pass
        if self.window:
            try:
                self.window.destroy()
            except Exception:
                pass


class Api:
    """Everything JavaScript in the window can call (window.pywebview.api.*).

    Two kinds of page live in the window:
      * the clip library and settings (served by the app itself on 127.0.0.1)
      * verseplatform.gg, which can ask for a clip the player chose to publish
    Calls from any other website are refused.
    """

    def __init__(self, app):
        self._app = app

    def _from_library(self):
        return self._app.on_library()

    def _from_trusted(self):
        return self._app.on_library() or self._app.on_verse()

    # ================================================================ called by Verse pages
    def desktop_info(self):
        """Lets Verse know it's running inside the desktop app."""
        if not self._from_trusted():
            return None
        a = self._app
        return {"app": APP_NAME, "version": APP_VERSION, "platform": "windows",
                "hotkey": a.cfg["hotkey"], "capturing": bool(a.rec and a.rec.capturing)}

    def open_sign_in(self, url):
        """Verse's Link Xbox button: Microsoft's sign-in opens in a pop-up inside the app,
        then the profile refreshes when it's done. Returns False if it can't, so Verse
        falls back to its normal way."""
        if not self._app.on_verse():
            return False
        return bool(self._app.open_sign_in(url))

    def dock_state(self):
        if not self._from_trusted():
            return None
        a = self._app
        return {"capturing": bool(a.rec and a.rec.capturing), "title": a.title,
                "clips": sum(1 for _ in a.library.list())}

    def whats_new(self):
        """Patch notes to show once after an update, or None."""
        if not (self._from_trusted() or self._from_library()):
            return None
        a = self._app
        seen = a.cfg.get("last_seen_version", "")
        if seen == APP_VERSION:
            return None
        if not seen and not a.library.list():
            a.cfg["last_seen_version"] = APP_VERSION   # brand new install: nothing to catch up on
            save_config(a.cfg)
            return None
        import whatsnew
        notes = whatsnew.unseen(seen or "1.0.0")
        if not notes:
            return None
        return {"version": APP_VERSION, "notes": [{"version": v, "html": h} for v, h in notes]}

    def whats_new_seen(self):
        if self._from_trusted() or self._from_library():
            self._app.cfg["last_seen_version"] = APP_VERSION
            save_config(self._app.cfg)

    # footage from before a crash (RECOVER_JS)
    def recovery_info(self):
        if not self._from_trusted() or self._app.game_paused:
            return None
        return self._app.recovery.info()

    def recovery_save(self):
        return bool(self._from_trusted() and self._app.save_recovered())

    def recovery_delete(self):
        return bool(self._from_trusted() and self._app.recovery.drop())

    def recovery_done(self):
        if self._from_trusted():
            self._app.recovery.done()

    def open_library(self):
        if not self._from_trusted():
            return None
        threading.Timer(0.05, self._app.open_library).start()
        return True

    def get_clip(self, clip_id):
        """Verse's Upload screen calls this with the id from ?desktopClip=... and gets back
        a URL it can fetch the video from (only verseplatform.gg is allowed to read it)."""
        if not self._from_trusted():
            return None
        a = self._app
        clip = a.library.get(str(clip_id))
        if not clip:
            return {"error": "That clip isn't on this PC any more"}
        path = a.library.export_path(clip["id"])
        kind = "export" if os.path.exists(path) else "clip"
        if kind == "clip":
            path = a.library.abs_path(clip)
        return {
            "id": clip["id"],
            "url": a.media.url(kind, clip["id"]) + ".mp4",
            "file_name": f"{clip.get('title') or 'Clip'}.mp4".replace("/", "-").replace("\\", "-"),
            "mime_type": "video/mp4",
            "size": os.path.getsize(path) if os.path.exists(path) else 0,
            "duration_seconds": clip.get("export_duration") or clip.get("duration", 0),
            "title": clip.get("title", ""),
            "game": clip.get("game", ""),
            "recorded_at": clip.get("created", ""),
            "thumbnail_url": a.media.url("thumb", clip["id"]) if clip.get("thumb") else "",
            **caption_info(clip, a.library.matches.get(clip.get("match") or "")),
        }

    def clip_published(self, clip_id, url=""):
        """Verse calls this after the post is live, so the library can show it as posted."""
        if not self._from_trusted():
            return None
        a = self._app
        a.library.mark_posted(str(clip_id), str(url or ""))
        a.library.bump_stat("posts")
        try:
            os.remove(a.library.export_path(str(clip_id)))
        except OSError:
            pass
        a.bump()
        a.notify("Posted to Verse", "Your clip is live")
        return True

    def save_clip(self):
        if not self._from_trusted():
            return None
        a = self._app
        if not a.rec:
            return {"message": "Capture isn't running"}
        if not a.rec.capturing and not a.rec.segments():
            return {"message": "Nothing to save yet. Recording starts when a game opens"}
        a.save_clip_async()
        return {"message": "Saving clip..."}

    # ================================================================ called by the clip library
    def get_state(self):
        if not self._from_library():
            return None
        a = self._app
        return {
            "title": a.title,
            "subtitle": a.subtitle,
            "capturing": bool(a.rec and a.rec.capturing),
            "game": (a.rec.label if a.rec and a.rec.capturing else "") or "",
            "buffer_seconds": a.cfg["buffer_seconds"],
            "buffered_seconds": a.buffered_seconds(),
            "hotkey": a.cfg["hotkey"],
            "max_post_seconds": a.cfg.get("max_post_seconds", 60),
            "clips_rev": a.clips_rev,
            "notice": a.notices.pop(0) if a.notices else "",
            "update": a.updater.version,
        }

    def open_anyway(self):
        """The paused page's button: show the page they were on, even though a game is on."""
        if not self._from_library():
            return None
        threading.Timer(0.05, self._app.resume_after_game, kwargs={"opened": True}).start()
        return True

    def pause_info(self):
        """What the paused page shows: the game and the save shortcut."""
        if not self._from_library():
            return None
        a = self._app
        return {"game": (a.rec.label if a.rec and a.rec.capturing else "") or "your game",
                "hotkey": pretty_hotkey(a.cfg["hotkey"])}

    def update_now(self):
        if not self._from_library():
            return None
        return {"ok": self._app.update_now()}

    def check_updates(self):
        if not self._from_library():
            return None
        u = self._app.updater
        if not u.enabled:
            return {"message": "Updates aren't set up in this build"}
        if u.busy:
            return {"message": "Getting the newest version now, it'll be ready to install in a minute"}
        try:
            u.check()      # also finds a newer one than an update that's already downloaded
        except Exception as e:
            log.warning("Manual update check failed: %s", e)
            if not u.version:
                return {"message": "Couldn't reach the update server, try again soon"}
        if u.busy:
            return {"message": "Getting the newest version now, it'll be ready to install in a minute"}
        if u.version:
            return {"message": f"Version {u.version} is ready. Click Update at the top to install it"}
        return {"message": f"You're on the latest version ({APP_VERSION})"}

    def list_matches(self):
        if not self._from_library():
            return None
        return self._app.library.list_matches()

    def list_clips(self):
        if not self._from_library():
            return None
        a = self._app
        out = []
        for c in a.library.list():
            c["thumb_url"] = a.media.url("thumb", c["id"]) if c.get("thumb") else ""
            c["strip_url"] = a.media.url("strip", c["id"])
            c["wave_url"] = a.media.url("wave", c["id"])
            c["video_url"] = a.media.url("clip", c["id"])
            out.append(c)
        return out

    def rename_clip(self, clip_id, title):
        if self._from_library():
            self._app.library.rename(clip_id, title)
            self._app.bump()

    def delete_clip(self, clip_id):
        return self.delete_clips([clip_id])

    def delete_clips(self, clip_ids):
        if not self._from_library():
            return None
        deleted, failed = self._app.library.delete_many(list(clip_ids or []))
        self._app.bump()
        return {"deleted": deleted, "failed": failed}

    def show_in_folder(self, clip_id):
        if not self._from_library():
            return
        c = self._app.library.get(clip_id)
        if c and IS_WINDOWS:
            subprocess.Popen(["explorer", "/select,", os.path.normpath(self._app.library.abs_path(c))])

    def open_clips_folder(self):
        if self._from_library():
            os.makedirs(self._app.cfg["clips_folder"], exist_ok=True)
            open_path(self._app.cfg["clips_folder"])

    def go_verse(self, path="/Home"):
        if self._from_library():
            threading.Timer(0.05, self._app.open_verse, args=(path,)).start()

    def publish_clip(self, clip_id, start, end, remove_voice=False):
        """Makes the trimmed copy, then opens Verse's Upload screen with the clip handed over."""
        if not self._from_library():
            return None
        a = self._app
        try:
            info = a.library.export(clip_id, start, end, a.rec.encoder if a.rec else "libx264",
                                    a.cfg.get("max_post_seconds", 60), watermark=a.cfg.get("clip_watermark", True),
                                    remove_voice=bool(remove_voice))
        except ExportError as e:
            return {"error": str(e)}
        except Exception as e:
            log.exception("Export failed")
            return {"error": f"Couldn't prepare the clip ({e})"}
        with a.library.lock:
            if clip_id in a.library.clips:
                a.library.clips[clip_id]["export_duration"] = info["duration"]
        threading.Timer(0.05, a.open_verse, args=(f"/Upload?desktopClip={urllib.parse.quote(clip_id)}",)).start()
        return {"ok": True}

    # ---- settings
    def get_settings(self):
        if not self._from_library():
            return None
        a = self._app
        known = set(a.watcher.games())
        custom = {k.lower() for k in a.cfg.get("custom_games", {})}
        running, seen = [], set()
        for w in (visible_windows() if IS_WINDOWS else []):
            if not w.exe or w.exe in NOT_GAMES or w.exe in known or w.exe in custom or w.exe in seen:
                continue
            seen.add(w.exe)
            running.append({"exe": w.exe, "name": w.title.strip()[:40] or os.path.splitext(w.exe)[0]})
        return {
            "config": {k: v for k, v in a.cfg.items() if k != "apex_results_key"},   # the key stays in Python
            "mics": a.mics,
            "autostart": get_autostart(),
            "known_games": sorted(set(KNOWN_GAMES.values())),
            "running_apps": running,
            "version": APP_VERSION,
            "highlight_defaults": DEFAULT_EVENTS,
            # each game's own switches, already merged with the defaults (and old shared settings)
            "highlight_by_game": {g: events_config(a.cfg, g) for g in GAME_EVENTS},
            "controller_combos": {k: v[0] for k, v in COMBOS.items()},
            "gsi_games": {g: bool(p) for g, p in a.gsi_setup.items()},
            "squad_error": a.squad.error,
        }

    def set_setting(self, key, value):
        if not self._from_library():
            return None
        a = self._app
        if key not in RESTART_KEYS and key not in LIVE_KEYS:
            return {"message": "Unknown setting"}
        if key == "squad_code":
            import re as _re
            value = _re.sub(r"[^A-Za-z0-9]", "", str(value or "")).upper()[:12]
        if key == "squad_name":
            value = str(value or "").strip()[:24]
        old = a.cfg.get(key)
        a.cfg[key] = value
        shortcuts = a.game_shortcuts()
        if key == "hotkey" or key in shortcuts:
            # the save shortcut can't match anything; a game's shortcuts can't match each other (other games may)
            game = shortcuts[key][0] if key in shortcuts else None
            others = ["hotkey"] + [k for k, (g, _) in shortcuts.items() if k != key and (game is None or g == game)]
            if value and any(str(value).lower() == str(a.cfg.get(o, "")).lower() for o in others):
                a.cfg[key] = old
                return {"message": "That's already one of your other shortcuts, pick a different one"}
            if (key != "hotkey" and not a.register_items_hotkey_ok(key)) or not a.register_hotkey():
                a.cfg[key] = old
                a.register_hotkey()
                return {"message": "That shortcut can't be used, try another"}
        save_config(a.cfg)
        if key in RESTART_KEYS:
            threading.Thread(target=a.start_recorder, daemon=True).start()
            return {"message": "Saved. Recording restarted with the new setting"}
        if key == "hotkey":
            return {"message": f"Shortcut is now {pretty_hotkey(value)}"}
        if key == "item_ideas_hotkey":
            return {"message": f"Stats and item ideas shortcut is now {pretty_hotkey(value)}"}
        if key == "lol_box_hotkey":
            return {"message": f"Hide or show the stats box with {pretty_hotkey(value)}"}
        if key == "overlay_move_hotkey":
            return {"message": f"Move League's overlays with {pretty_hotkey(value)}"}
        if key == "finals_box_hotkey":
            return {"message": f"Hide or show The Finals box with {pretty_hotkey(value)}"}
        if key == "finals_move_hotkey":
            return {"message": f"Move The Finals' overlays with {pretty_hotkey(value)}"}
        if key == "wow_move_hotkey":
            return {"message": f"Move WoW's save pop-up with {pretty_hotkey(value)}"}
        if key == "voice_command":
            if value and not a.voice.start():
                a.cfg[key] = False
                save_config(a.cfg)
                return {"message": a.voice.error or "Voice command couldn't start"}
            if not value:
                a.voice.stop()
            return {"message": 'Say "clip that" to save a clip' if value else "Voice command off"}
        if key == "squad_code":
            return {"message": f"You're in squad {value}" if value else "Squad POV is off"}
        if key == "apex_tournament_mode":
            if value:
                ok = a.apex.start()
                return {"message": "Apex tournament mode on. Add the launch options to Apex, then join the lobby as observer"
                        if ok else (a.apex.error or "Tournament mode couldn't start")}
            a.apex.stop()
            return {"message": "Apex tournament mode off"}
        if key == "wow_auto_combatlog":
            threading.Thread(target=sync_addon, args=(bool(value),), daemon=True).start()
            return {"message": "WoW combat log turns on by itself from your next login" if value
                    else "Verse add-on removed. Type /combatlog in WoW to get highlights"}
        return {}

    def reset_overlay_positions(self, game=None):
        """Settings: put a game's overlays (or every overlay) back in their normal spots."""
        if not self._from_library():
            return None
        a = self._app
        from overlay import MoveMode
        keys = MoveMode.GAME_ITEMS.get(game)
        if keys:   # the save pop-up spot is shared, so it stays
            a.cfg["overlay_positions"] = {k: v for k, v in (a.cfg.get("overlay_positions") or {}).items()
                                          if k not in keys or k == "popup"}
        else:
            a.cfg["overlay_positions"] = {}
        save_config(a.cfg)
        a.item_ideas.strip_shown = ""
        a.finals_stats()
        return {"message": f"{game + chr(39) + 's overlays are' if game else 'Overlays are'} back in their normal spots"}

    def squad_new_code(self):
        if not self._from_library():
            return None
        a = self._app
        a.cfg["squad_code"] = make_code()
        save_config(a.cfg)
        return {"code": a.cfg["squad_code"]}

    def squad_status(self):
        if not self._from_library():
            return None
        sq = self._app.squad
        return {"code": sq.code, "name": sq.name(), "error": sq.error,
                "connected": bool(sq.last_ok and time.time() - sq.last_ok < 30)}

    def apex_status(self):
        if not self._from_library():
            return None
        return self._app.apex.status()

    def apex_set_key(self, key):
        """Settings: the observer pasted (or cleared) the results key from the Verse tournament page."""
        if not self._from_library():
            return None
        a = self._app
        key = (key or "").strip()
        if key and (len(key) < 16 or len(key) > 300 or any(c.isspace() for c in key)):
            return {"ok": False, "message": "That doesn't look like a results key. Copy it again from the tournament page"}
        a.cfg["apex_results_key"] = key
        save_config(a.cfg)
        a.apex.key, a.apex.link, a.apex.link_error = key, None, ""
        if not key:
            return {"ok": True, "message": "Results key removed. Games stay on this PC"}
        r = a.apex.check() or {}
        a.apex.ensure_retry()
        if r.get("ok"):
            name = r.get("tournament") or r.get("tournament_name") or "the tournament"
            return {"ok": True, "message": f"Linked to {name}. Finished games will be sent to Verse for the host to confirm"}
        return {"ok": False, "message": a.apex.link_error or "That key didn't work"}

    def apex_send(self, game):
        if not self._from_library():
            return None
        return self._app.apex.send_game(str(game))

    def apex_lobby(self, action="status", plan=None):
        """Settings: read the private lobby, or fill in its team names and landing spots."""
        if not self._from_library():
            return None
        lobby = self._app.apex.lobby
        if action == "read":
            return lobby.read()
        if action == "apply":
            return lobby.apply(plan)
        if action == "save":
            lobby.save_plan(plan)
        if action == "verse":
            why = lobby.from_verse(plan)
            return lobby.answer(not why, f"Couldn't get the teams from Verse. {why}" if why else "Teams and landing spots are from the tournament page")
        return lobby.status()

    def apex_open_folder(self):
        if not self._from_library():
            return None
        folder = self._app.apex.dir
        os.makedirs(folder, exist_ok=True)
        if IS_WINDOWS:
            os.startfile(folder)
        return {"ok": True}

    # ---- clip tools
    def clip_tracks(self, clip_id):
        """How many sound tracks a clip has (2 = it was recorded with a mic, so the voice can be removed)."""
        if not self._from_library():
            return None
        from library import probe_audio_tracks
        c = self._app.library.get(clip_id)
        return probe_audio_tracks(self._app.ff, self._app.library.abs_path(c)) if c else 0

    def export_vertical(self, clip_id, start, end, mode="blur", remove_voice=False):
        if not self._from_library():
            return None
        a = self._app
        try:
            c = a.library.export_vertical(clip_id, start, end, mode if mode in ("blur", "crop") else "blur",
                                          a.rec.encoder if a.rec else "libx264",
                                          watermark=a.cfg.get("clip_watermark", True), remove_voice=bool(remove_voice))
        except ExportError as e:
            return {"error": str(e)}
        except Exception as e:
            log.exception("Vertical export failed")
            return {"error": f"Couldn't make the vertical clip ({e})"}
        a.bump()
        return {"ok": True, "id": c["id"], "title": c["title"]}

    def import_videos(self):
        """Editor: pick videos on the PC and bring them into My clips so Quick edits can work on them."""
        if not self._from_library():
            return None
        import webview
        a = self._app
        from library import VIDEO_TYPES
        types = ("Videos (" + ";".join("*" + e for e in VIDEO_TYPES) + ")",)
        try:
            res = a.window.create_file_dialog(webview.OPEN_DIALOG, allow_multiple=True, file_types=types)
        except Exception:
            log.exception("Video picker failed")
            return {"error": "Couldn't open the file picker"}
        if not res:
            return {"ids": []}
        paths = list(res if isinstance(res, (list, tuple)) else [res])[:20]
        job = uuid.uuid4().hex[:8]
        items = [{"name": os.path.basename(p), "state": "waiting", "pct": 0, "id": "", "error": ""} for p in paths]
        self._imports = getattr(self, "_imports", {})
        self._imports[job] = items

        def run():
            enc = a.rec.encoder if a.rec else "libx264"
            for item, path in zip(items, paths):
                item["state"] = "adding"

                def tick(f, item=item):
                    item["pct"] = int(f * 100)
                try:
                    c = a.library.import_video(path, enc, progress=tick)
                    item.update(state="done", pct=100, id=c["id"])
                    log.info("Video added to the editor: %s (%.1fs)", item["name"], c.get("duration") or 0)
                except ExportError as e:
                    item.update(state="error", error=str(e))
                except Exception as e:
                    log.exception("Adding a video failed")
                    item.update(state="error", error=f"Couldn't bring in {item['name']} ({e})")
                a.bump()
        threading.Thread(target=run, daemon=True, name="import-videos").start()
        return {"job": job, "items": items}

    def import_progress(self, job):
        """Where each video of an Add videos pick has got to: waiting, adding (with pct), done (with id) or error."""
        if not self._from_library():
            return None
        return {"items": getattr(self, "_imports", {}).get(job, [])}

    def quick_edit_options(self, clip_id=None):
        """What the Quick edits panel can offer: colour controls, looks, fades and word spots. With a clip,
        also how its colours are stored ("luma"), so the live preview matches the finished edit."""
        if not self._from_library():
            return None
        import finishes
        out = finishes.options()
        c = self._app.library.get(clip_id) if clip_id else None
        if c:
            from library import probe_matrix
            out["luma"] = probe_matrix(self._app.ff, self._app.library.abs_path(c))
        out["my_looks"] = self._my_looks()
        return out

    def look_lut(self, key):
        """The colour table of a LUT look, for the live preview: {"size", "data"} (red, green, blue, red, ...)."""
        if not self._from_library():
            return None
        import finishes
        try:
            size, rows = finishes.load_lut(str(key))
        except (OSError, ValueError):
            log.exception("Couldn't read the colour look %r", key)
            return {"error": "That preset couldn't be loaded"}
        return {"size": size, "data": [round(x, 5) for row in rows for x in row]}

    MY_LOOKS_MAX = 24

    def _my_looks(self):
        import finishes
        out = []
        for x in self._app.cfg.get("my_looks") or []:
            if isinstance(x, dict) and str(x.get("name", "")).strip():
                out.append({"name": str(x["name"]).strip()[:24], "values": finishes.clean_look(x.get("values"))})
        return out

    def save_my_look(self, name, values):
        """Keeps the player's own colour look (a name and the slider values) in config.json. Same name replaces."""
        if not self._from_library():
            return None
        import finishes
        name = " ".join(str(name or "").split())[:24]
        vals = finishes.clean_look(values)
        if not name:
            return {"error": "Give your preset a name first"}
        if not vals:
            return {"error": "Move a colour slider or pick a preset first, there's nothing to save yet"}
        looks = [x for x in self._my_looks() if x["name"].lower() != name.lower()]
        if len(looks) >= self.MY_LOOKS_MAX:
            return {"error": f"You can keep up to {self.MY_LOOKS_MAX} presets. Remove one first"}
        looks.append({"name": name, "values": vals})
        self._app.cfg["my_looks"] = looks
        save_config(self._app.cfg)
        log.info("Saved colour look %r", name)
        return {"ok": True, "my_looks": looks}

    def delete_my_look(self, name):
        if not self._from_library():
            return None
        looks = [x for x in self._my_looks() if x["name"].lower() != str(name or "").strip().lower()]
        self._app.cfg["my_looks"] = looks
        save_config(self._app.cfg)
        return {"ok": True, "my_looks": looks}

    def clip_cards(self, clip_id):
        """Verse's cards for the live preview: "kept" are already in the clip (a preset leaves them alone), "new"
        are the ones an edit can add."""
        if not self._from_library():
            return None
        a = self._app
        c = a.library.get(clip_id)
        if not c:
            return None
        try:
            return {"kept": a.library.cards_in(c), "new": a.library.new_cards(c, a.cfg.get("clip_watermark", True))}
        except Exception:
            log.exception("Couldn't look for the cards in a clip")
            return None

    def quick_edit(self, clip_id, recipe):
        """One-click finish (finishes.py): slow-mo and zoom on the big moment, words on the clip, vertical,
        colour correction and fades.
        Makes a new clip and leaves the one it came from alone."""
        if not self._from_library():
            return None
        a = self._app
        r = recipe if isinstance(recipe, dict) else {}
        self._edit_pct = 0.0
        t = time.time()

        def progress(p):
            self._edit_pct = p
        try:
            c = a.library.quick_edit(clip_id, r, a.rec.encoder if a.rec else "libx264",
                                     watermark=a.cfg.get("clip_watermark", True), remove_voice=bool(r.get("remove_voice")),
                                     progress=progress)
        except ExportError as e:
            return {"error": str(e)}
        except Exception as e:
            log.exception("Quick edit failed")
            return {"error": f"Couldn't make the edit ({e})"}
        log.info("Quick edit made: %s (%.1fs long, took %.1fs)", c.get("edited"), c.get("duration") or 0, time.time() - t)
        a.bump()
        return {"ok": True, "id": c["id"], "title": c["title"]}

    def quick_edit_progress(self):
        """How far the clip that's being made has got, 0 to 1."""
        if not self._from_library():
            return None
        return getattr(self, "_edit_pct", 0.0)

    def recap_preview(self):
        if not self._from_library():
            return None
        parts = self._app.library.recap_candidates()
        return {"count": len(parts), "seconds": round(sum(p["length"] for p in parts)),
                "titles": [p["clip"].get("title") for p in parts]}

    def make_recap(self):
        if not self._from_library():
            return None
        a = self._app
        try:
            c = a.library.make_recap(a.rec.encoder if a.rec else "libx264")
        except ExportError as e:
            return {"error": str(e)}
        except Exception as e:
            log.exception("Recap failed")
            return {"error": f"Couldn't make the recap ({e})"}
        if a.cfg.get("clip_watermark", True):
            a.queue_watermark(c["id"])
        a.bump()
        return {"ok": True, "id": c["id"], "title": c["title"]}

    def set_star(self, clip_id, on):
        if self._from_library():
            self._app.library.set_star(clip_id, on)
            self._app.bump()
            return True

    def storage_info(self):
        if not self._from_library():
            return None
        a = self._app
        info = a.library.storage_info(int(a.cfg.get("auto_clean_days") or 0))
        info["folder"] = a.cfg["clips_folder"]
        return info

    def clean_now(self):
        if not self._from_library():
            return None
        a = self._app
        days = int(a.cfg.get("auto_clean_days") or 0)
        if not days:
            return {"message": "Pick how old clips should be first"}
        old = a.library.old_clips(days)
        n, failed = a.library.delete_many([c["id"] for c in old], permanent=bool(a.cfg.get("auto_clean_permanent")))
        a.bump()
        return {"message": f"Removed {n} old clip{'s' if n != 1 else ''}" + (f", {failed} were in use" if failed else "")}

    def set_autostart(self, on):
        if self._from_library():
            set_autostart(bool(on))

    def add_game(self, exe, name):
        if not self._from_library():
            return None
        games = dict(self._app.cfg.get("custom_games", {}))
        games[exe] = name
        self._app.cfg["ignored_apps"] = [x for x in self._app.cfg.get("ignored_apps", []) if x.lower() != exe.lower()]
        return self.set_setting("custom_games", games)

    def remove_game(self, exe):
        if not self._from_library():
            return None
        games = {k: v for k, v in self._app.cfg.get("custom_games", {}).items() if k != exe}
        return self.set_setting("custom_games", games)

    def choose_clips_folder(self):
        if not self._from_library():
            return None
        import webview
        a = self._app
        res = a.window.create_file_dialog(webview.FOLDER_DIALOG, directory=a.cfg["clips_folder"])
        if not res:
            return {}
        folder = res[0] if isinstance(res, (list, tuple)) else res
        a.cfg["clips_folder"] = folder
        save_config(a.cfg)
        a.library.set_folder(folder)
        threading.Thread(target=a._scan_library, daemon=True).start()
        threading.Thread(target=a.start_recorder, daemon=True).start()
        return {"message": "Clips folder changed"}


# ------------------------------------------------------------------ tray + window

def main():
    # the log starts a new file at 2 MB and keeps the last 3 old ones (verse_platform.log.1 to .3),
    # so it can't grow without end. verse_platform.log is always the newest
    handlers = [logging.handlers.RotatingFileHandler(LOG_PATH, maxBytes=2_000_000, backupCount=3, encoding="utf-8")]
    if sys.stderr:  # the windowed .exe has no console to print to
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", handlers=handlers)
    log.info("%s %s starting", APP_NAME, APP_VERSION)
    if wait_for_installer(sys.argv):
        log.info("Opened while an update is installing: closing, the installer opens Verse when it's done")
        return
    if half_installed():
        log.warning("The last update didn't finish, some files are still the old ones. Installing it again")
    try:  # if the app ever crashes hard, write down where
        import faulthandler
        global _crash_file
        _crash_file = open(os.path.join(DATA_DIR, "crash.log"), "a", encoding="utf-8")
        faulthandler.enable(_crash_file)
    except Exception:
        pass
    threading.excepthook = lambda a: log.error("Thread %s crashed", a.thread.name if a.thread else "?",
                                               exc_info=(a.exc_type, a.exc_value, a.exc_traceback))
    background = "--background" in sys.argv

    if already_running():
        # bring the running copy's window to the front instead of starting a second one
        try:
            import urllib.request
            with open(INSTANCE_FILE, encoding="utf-8") as f:
                inst = json.load(f)
            urllib.request.urlopen(f"http://127.0.0.1:{inst['port']}/{inst['secret']}/show", timeout=3)
        except Exception:
            if not background:
                message_box(f"{APP_NAME} is already running. Look for its icon in the system tray.")
        return
    # an update downloaded last time but never installed (the app was closed suddenly): install it now
    upd = Updater(lambda v: None)
    found = upd.pending_on_disk() if upd.enabled else None
    if found:
        marker = os.path.join(DATA_DIR, "update_attempt.txt")
        try:
            with open(marker, encoding="utf-8") as f:
                tried = f.read().strip()
        except OSError:
            tried = ""
        if tried != found[0]:  # only try once per version, so a broken installer can't loop
            try:
                with open(marker, "w", encoding="utf-8") as f:
                    f.write(found[0])
            except OSError:
                pass
            upd.version, upd.path = found
            log.info("Installing update %s left over from last time", found[0])
            if upd.install(relaunch=True, background=background):
                return
    if IS_WINDOWS:
        try:  # real pixel sizes, so fullscreen detection works with display scaling
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass

    cfg = load_config()
    try:
        ff = find_ffmpeg(cfg)
    except RuntimeError as e:
        log.error(str(e))
        message_box(str(e), error=True)
        sys.exit(1)

    import pystray
    import webview

    app = App(ff, background)
    api = Api(app)

    app.icon = pystray.Icon("VersePlatform", load_icon_image(), APP_NAME, menu=pystray.Menu(
        pystray.MenuItem("Open Verse", lambda *_: app.open_verse("/Home"), default=True),
        pystray.MenuItem("My clips", app.open_library),
        pystray.MenuItem(lambda i: f"Save clip  ({pretty_hotkey(app.cfg['hotkey'])})", lambda *_: app.save_clip_async()),
        pystray.MenuItem(lambda i: f"Update now  (to {app.updater.version})", lambda *_: app.update_now(),
                         visible=lambda i: bool(app.updater.version)),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem(f"Quit {APP_NAME}", app.quit),
    ))
    threading.Thread(target=app.icon.run, daemon=True).start()

    # links that leave Verse (Discord, YouTube...) open in the normal browser
    webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True
    app.park_url = app.verse + "/Home"
    app.window = webview.create_window(
        APP_NAME, None if background else app.verse + "/Home", html=PARKED_HTML if background else None, js_api=api,
        width=1360, height=860, min_size=(960, 640), background_color="#0A0A0A", hidden=background)

    def on_closing():
        if app.quitting:
            return True
        app.win_hidden = True
        threading.Timer(0.05, app.window.hide).start()  # closing the window keeps recording in the tray
        threading.Timer(0.3, app.park).start()
        if not getattr(app, "_told_tray", False):
            app._told_tray = True
            app.notify(APP_NAME, "Still recording in the background. Find Verse in the system tray.")
        return False

    app.window.events.closing += on_closing
    app.window.events.loaded += app.on_loaded

    def on_minimized():
        app.win_minimized = True
        threading.Timer(0.3, app.park, args=("minimized",)).start()

    def on_restored():
        app.win_minimized = False
        threading.Timer(0.05, app.on_restored_window).start()

    app.window.events.minimized += on_minimized
    app.window.events.restored += on_restored
    app.window.events.maximized += on_restored
    app.window.events.shown += lambda: setattr(app, "win_hidden", False)
    app.window.events.shown += lambda: dark_title_bar(app.window)
    app.window.events.loaded += lambda: dark_title_bar(app.window)
    threading.Thread(target=app.boot, daemon=True).start()
    webview.start(gui="edgechromium" if IS_WINDOWS else None, private_mode=False,
                  storage_path=os.path.join(DATA_DIR, "webview"))
    app.quit()


def _hwnd(window):
    try:
        return int(window.native.Handle.ToInt64())
    except Exception:
        pass
    try:  # fallback: our own top level window with this title
        import ctypes
        from ctypes import wintypes
        u32 = ctypes.windll.user32
        u32.FindWindowW.restype = wintypes.HWND
        return u32.FindWindowW(None, APP_NAME) or 0
    except Exception:
        return 0


def dark_title_bar(window):
    """Black title bar with white text instead of Windows' default white one, so it matches
    the app and the logo stands out. Windows 11 takes the exact colour; Windows 10 gets dark mode."""
    if not IS_WINDOWS:
        return
    try:
        import ctypes
        from ctypes import wintypes
        hwnd = _hwnd(window)
        if not hwnd:
            return
        dwm = ctypes.windll.dwmapi
        dwm.DwmSetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]

        def put(attr, value):
            v = ctypes.c_int(value)
            return dwm.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(v), ctypes.sizeof(v))

        if put(20, 1) != 0:   # DWMWA_USE_IMMERSIVE_DARK_MODE (older Windows 10 builds used 19)
            put(19, 1)
        bgr = lambda r, g, b: r | (g << 8) | (b << 16)  # COLORREF
        put(35, bgr(0x0A, 0x0A, 0x0A))   # DWMWA_CAPTION_COLOR, same black as the app
        put(36, bgr(0xFF, 0xFF, 0xFF))   # DWMWA_TEXT_COLOR
        put(34, bgr(0x1A, 0x1A, 0x1A))   # DWMWA_BORDER_COLOR, a soft edge instead of a bright line
    except Exception:
        log.debug("dark title bar", exc_info=True)


if __name__ == "__main__":
    main()
