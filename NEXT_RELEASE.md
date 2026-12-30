# Next release (held changes)

Changes that are in `main` but not released yet. When it's time to release, bump `APP_VERSION`,
turn these into `release-notes/<version>.md`, then clear this list.

In `main`, held:

* Apex tournament mode: each player's and team's damage is added up and sent with the results (for the Elite Queue tie breaker). Not shown in Settings yet. Waiting on W's OK, and the website has to use it.
* Apex tournament mode: a match that was ended before anyone went out now shows in Settings as "Doesn't count" (it was left out without a word), can't be sent, and the next match takes its number. One that ended early with squads still in says which places are only a guess.

* Apex tournament mode: Set up lobby (Settings > Apex Legends). Teams and landing spots come from the tournament page on Verse (needs the website part), or are typed in by hand. Reads the private lobby, fills in team names and landing spots (World's Edge, Storm Point, E-District), reads the lobby again to check, and says so if Apex didn't take something. The lobby's join code is never saved. NOT tried with a real Apex yet, W tests it first (see below).

Not in `main` yet (each needs a real game on a real PC first):

* Recorder input queue 128 instead of 1024 (commit 5a4096a on the `recorder-memory` branch, taken back out of main for 1.5.9). Check for choppy clips or "Sound was held up" with a heavy game or Discord sharing before it goes in.
* Clean FFmpeg stop (`recorder-clean-stop` branch): keeps the last 2 seconds when recording stops or restarts. Works on the build machine, not yet tried inside the installed app.


## Still to confirm on a real PC
* Apex Set up lobby, in this order: (1) a normal Create Match lobby, Read lobby shows who is in it. (2) Same lobby, set one team name: does it need the admin code? (3) A lobby opened with an EA admin code: names, then spots. (4) Play one short ALGS match with 2 or 3 teams on known spots and send the recording: the players' positions prove the spot numbers, and that lobby team numbers match the match's. (5) Do names and spots stay for the next game?
* 1.6.11 Apex tournament mode: the next real lobby sends the last kill and the runner-up, the host screen says World's Edge (or the right map) and the right time. Ask for the recording and an end of match screenshot.
* 1.6.10 Apex tournament mode in a real lobby (Michelle, Tuesday 29 Dec morning Sydney): Settings says Apex is connected, a finished game sends by itself, the host screen shows it, a restarted match is held. Ask for the recording (Open recordings) either way: it's our first real Apex data.
* 1.6.8 TFT on its own app, full screen: a real match shows the board in the clip. Log: "Capture started for Teamfight Tactics", then maybe "Capture froze", "Switching from gfxcapture to ddagrab"; no switching in a normal League game or while tabbed out. If it's still black in full screen, Windowed in TFT's settings is the way round.
* 1.6.7 zoom: a slow-mo edit with Zoom in on a real clip where a card shows: the card stays whole, the zoom still feels centred.
* Crash recovery: in a League game, end "Verse Platform.exe" in Task Manager. No ffmpeg.exe left running. Open Verse: the card in the bottom corner offers the footage, Save clip puts "League of Legends (recovered)" in My clips with sound. Log "Found ...s of ... from before a crash". No "couldn't be tied to the app" warning.
* 1.6.6 Words tab: captions at set times on a real 1440p clip land where and when the viewer showed them, also with slow-mo on and in a vertical clip; the words in the viewer use the same font as the finished clip.
* 1.6.6 minimise when a game starts: leave Verse open, start League: the window drops to the taskbar once, the game keeps the keyboard, log says "Window minimised while ... is on" then "page unloaded", "Resource use while recording" shows window well under 111 MB. Opening it mid-game stays open.
* 1.6.5: cards stay clean with a preset on a real The Finals clip (log "Cards found in ..."), sound fades heard in the viewer, time an edit takes. Memory while recording: "Resource use" lines from a full game.
* 1.6.4 Verse Presets + effects: preview plays smoothly with Refraction or Deep picked, the finished clip matches the preview, 80s grain looks right, time an edit takes with effects on.
* 1.6.1 Video editor: add a few of your own videos (one long, one not mp4): progress bars move, the first opens by itself, sliding the blue box works, a plain edit gets the Clipped by card. Log "Video added to the editor".
* 1.6.0 Quick edits: make a slow-mo edit of a League and a Finals auto highlight (is the slow part on the kill, does the zoom look good), a vertical copy of each shape, a look at 50% and a fade; check the time an edit takes with the graphics card and that the colour in the finished clip matches what the viewer showed. Known: cards already in the saved clip (the "Double kill" card, and the Clipped by card if the slow part reaches the first 3 seconds) slow down with the footage (W: leave for now).
* 1.5.9: run `python tools/watch_mem.py <app pid> 120` while idle in the tray, while recording a game, and while saving 60s and 120s clips. The app's own memory should rise only a few MB during a save and FFmpeg's should stay flat. Clips must still have sound; a log line "Clip needed the full read" is fine now and then but shouldn't be on every save. Leave a long session running (6 hours) and check neither process creeps up.
* Apex results: Settings key box says "Linked to <event> as <observer>"; after a lobby game the log says
  "Apex results: game N sent to Verse"; the report shows up in the event's host tools and confirming it fills the leaderboard.
* 1.5.6: log says "Sound lined up with the picture" at capture start, and a clip's sound matches the action (League gold pop / kill sound).
* 1.5.5: a game records again (no "Capture stopped (exit code 4294967274)"), F1 saves, log may say "This FFmpeg doesn't take thread_queue_size on inputs".
* 1.5.4 Apex tournament mode: in a private lobby as observer with the launch options, log "Apex connected to tournament mode", "game N starting on ...", "game N done ...", and the Settings tally matches the game. Check the recording in apex_tournament\\<date>.jsonl: is it JSON (and what shape) or b64 (protobuf, then the launch option was ignored).
* 1.5.4: after Start with Windows, "Resource use" lines say page unloaded with window well under 150 MB; a League game stays on gfxcapture through the loading screen (no "Switching from" in the first 3 minutes).
* 1.5.2: the NEXT update after it arrives from the website (log has no "asking GitHub" line before "Update ... downloaded").
* 1.5.1: close to the tray, wait 5 min, "Resource use" line should say page unloaded with window well under 150 MB;
  opening the window brings the same page back with no white flash or blank page; log line "Game over, memory used
  for it handed back" about 45s after a game; taking a screenshot no longer starts a recording; League/WoW still detected
  within a couple of seconds of starting.
* 1.5.0 look: My clips, clip viewer (frame strip appears behind the trim bar), Settings jump list, paused screen, What's new pop-up on Verse, save pop-up and Clipped by card in Verse blue.
* 1.4.6: a League game keeps "Capture=gfxcapture" all match (no "Switching from" after the loading screen); "Back to gfxcapture capture for this game" when a later game starts after a fallback.
* 1.4.5: CONFIRMED on W's PC 5 Nov: Clipped by card on WoW clips and the save pop-up showing in the next clip. Still to see: no "Switching from gfxcapture" in WoW, no certificate errors on update checks.
* 1.4.4: WoW save pop-up top middle, Alt+Shift+M in WoW shows only the save pop-up box, League/Finals spots kept after moving WoW's.
* 1.4.3: new dark square icon on desktop/taskbar/tray and installer; Check for updates while downloading says so.
* 1.4.2: the Verse add-on lands in _forever_\Interface\AddOns\VersePlatform (log "WoW: Verse add-on installed"), loads after /reload (chat "Verse Platform: combat log on"), and the Settings switch removes it.
* 1.4.1 WoW highlights: a real boss kill, big pull and PvP kill (only seen in test logs so far), plus a real Forever combat log (log lines "WoW highlights: reading ...", "WoW: boss down ...",
  "World of Warcraft highlight moment: ..."), and that crits are read right (biggest hit numbers match the game).
* WoW: Forever clips are tagged "WoW: Forever" (log: "Recording WoW: Forever" or similar when the game starts).
* 1.4.0 (CONFIRMED on W's PC 5 Nov with WoW: Forever: paused page, back to the same page, Open anyway): window swaps to the paused page when a game starts (log "Window paused while ... is on"), goes back to the
  same page when it ends ("Window back from pause"), Open anyway sticks for that game, minimising unloads the page
  ("Window minimized, page unloaded"). Resource use lines should say "paused for the game" with tiny window numbers.
* 1.3.9: League FPS steadier with the stats box up; window reopens on the right page after closing to tray;
  "Resource use" lines in the log (window MB should drop to near nothing once closed to the tray).
* 1.3.8: The Finals elimination card shows top left in game and in clips, no second card burned on auto clips.
* Link Xbox pop-up end to end (log lines: "Sign-in pop-up opened", "Sign-in finished, refreshing Verse").
* New "Clipped by" tag and save pop-up look right in real clips and games (1.2.7).
* Highlight card lands at the right moment in real CS2, Dota 2 and League highlights.
* League item ideas pop-up in a real match (log: "Item ideas shown: ..."), in borderless mode.
* Recording follows the game to a second screen (log: "Recording the game's screen (DISPLAY2 ...)").
* Objective timers line up with the in-game times (Dragon 5:00, Elder/Baron 6:00, inhibitors 5:00 on patch 16.21).
* Match summary card and the My clips match summary after a real League game.
* Live benchmarks box and objective timers in a real League match (borderless), timings vs the game's own.
* OP.GG: the server is read from League's settings file (log "OP.GG: region OCE, rank ..."), and gold/damage
  arrive a few minutes after the game ("OP.GG has the match").
* Match analysis in My clips after a real game (needs games played on 1.3.0; "your usual" needs 3).
* 1.3.1 icons: objective icons and dragon element in a real match, lane opponent picture, game logos in My clips.
* 1.3.2: changing the stats and item ideas shortcut in Settings, and that it works in game.
* The Finals highlights in real matches (log: "Reading The Finals's on-screen pop-ups", "The Finals: elimination",
  "The Finals banner not understood: ..." shows cashout wording we don't know yet). Try 1080p and 1440p.
* The Finals elimination pop-ups, box and session summary in a real game; pop-ups show in clips, box doesn't.
* Per-game highlight switches: turning one off in one game leaves the others alone.
* Per-game shortcuts in real games: The Finals' keys only act in The Finals, League's in League.
* 1.3.6: the save pop-up appears in a clip saved within 60s of another one, and Settings groups open and close.
* 1.3.4: dragging overlays in move mode in a real game, the new chart and closed analysis in My clips.

