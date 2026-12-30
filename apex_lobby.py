"""
Apex Legends tournament mode: setting up the private lobby from the app (team names and landing spots).

Apex already connects to us (apex_live.py). The same connection takes requests, as JSON:
    {"withAck": true, "customMatchSetTeamName": {"teamId": 2, "teamName": "Elevation"}}
Apex's own event list says team names and landing spots need "special access", which is the admin code EA gives to
tournament organisers. The host types that code into Apex. This app never asks for it, sees it or sends it.

Where the names and spots come from: the tournament page on Verse. Asking apexResults for "lobby" answers
    {"ok": true, "game": 3, "map": "Storm Point",
     "lobbies": [{"id": "A", "label": "Lobby A", "teams": [{"name": "Elevation", "spots": {"World's Edge": 8, "Storm Point": 6}}]}]}
A lobby can have its own game and map when the two aren't level. Teams are in lobby order, the first one is team 2. It's asked again every time the button is pressed, so a change on the
page is never missed. The host can also type everything in by hand (source "hand").

What to know:
* A reply comes back flat and without a "category", e.g. {"status": "Could not join lobby - #PRIVATEMATCH_NOT_CREATED"}
  (seen from a real game, 29 Dec 2026). So replies are told apart by the fields they have. Empty fields can be left out.
* An "ok" from Apex only means it understood us. So after every change the lobby is read again and compared, and
  whatever didn't stick is sent once more.
* Reading the lobby also gives us its join code (playerToken). scrub() blanks it before anything is saved or sent.
* A landing spot is a number that only means something on one map. SPOTS has the names. They start at 1, -1 is none.
  Landing spots only do something in the ALGS modes, and Apex never shows them on screen.
* Observers are team 0 or 1, squads start at team 2.
"""

import json
import logging
import os
import re
import threading
import time

log = logging.getLogger("verse.apex")

FIRST_TEAM, MAX_TEAMS = 2, 20
REPLY_SECONDS = 4
GAP_SECONDS = 0.12          # between requests: sent all at once, Apex skips some
NAME_MAX = 60

SPOTS = {
    "World's Edge": ["East Skyhook", "West Skyhook", "Countdown", "Fissure", "Big Maude", "Mirage", "Staging", "Thermal",
                     "Harvester", "Tree Settlement", "Sorting Factory", "Launch Site", "Dome", "Stacks", "Geyser",
                     "Frag East", "Monument", "War Camp", "Epicenter", "East Village", "Overlook"],
    "Storm Point": ["Checkpoint", "Ferrari", "North Pad", "Downed Beast", "Mills", "Bean", "Cenote", "Barometer",
                    "Ceto Station", "Cascades", "Command Center", "Wall", "Zeus Station", "Lightning Rod", "Cliffside",
                    "Storm Catcher", "Launch Pad", "Devastated Coast", "Echo HQ", "Coastal Camp", "Pylon", "Jurassic",
                    "Mountain Lift"],
    "E-District": ["Resort", "Lotus", "Dam", "Boardwalk", "City Hall", "Riverside", "Galleria", "Angel's Atrium",
                   "Heights", "Blossom", "Neon Square", "E-Bank", "Slums", "Stadium", "Street Market", "Viaduct",
                   "Draft Point", "Shipyard", "Old Town", "Humbert Labs"],
}

_TOKEN = re.compile(rb'("(?:player_?token|role_?token)"\s*:\s*")(?:[^"\\]|\\.)*"', re.I)


def scrub(data):
    """The message without the lobby's join code, so it never ends up in a recording or on Verse."""
    return _TOKEN.sub(rb'\1"', data)


def plain_name(name):
    """A team name without the "@12" some hosts put on the end to pick a landing spot."""
    return re.sub(r"\s*@\s*\d{1,2}\s*$", "", name or "") or (name or "")


def _same(a, b):
    return " ".join(plain_name(a).split()).casefold() == " ".join(plain_name(b).split()).casefold()


def _int(v, default=0):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return default


def _get(d, *keys):
    return next((d[k] for k in keys if d.get(k) is not None), None)


def reply_kind(msg, depth=0):
    """("lobby" | "settings" | "status" | "ack", the part that holds it), or ("", {}) when it isn't a reply to us."""
    if not isinstance(msg, dict) or depth > 3:
        return "", {}
    cat = str(msg.get("category") or "").replace("_", "").lower()
    if cat and not cat.startswith("custommatch"):
        return "", {}
    if any(k in msg for k in ("playerToken", "player_token", "teams")) or isinstance(msg.get("players"), list):
        return "lobby", msg
    if "playlistName" in msg or "playlist_name" in msg:
        return "settings", msg
    if isinstance(msg.get("status"), str):
        return "status", msg
    for k, v in msg.items():                    # a wrapper around the real one
        kind, part = reply_kind(v, depth + 1)
        if kind:
            return kind, part
    return ("ack", msg) if "success" in msg else ("", {})


def read_lobby(d):
    """{"teams": {2: {"name", "spot"}}, "players": {2: ["name", ...]}} from Apex's answer."""
    teams, players = {}, {}
    for t in d.get("teams") or []:
        if isinstance(t, dict):
            teams[_int(t.get("id"))] = {"name": str(t.get("name") or ""),
                                        "spot": max(0, _int(_get(t, "spawnPoint", "spawn_point")))}
    for p in d.get("players") or []:
        if isinstance(p, dict):
            players.setdefault(_int(_get(p, "teamId", "team_id")), []).append(str(p.get("name") or "?"))
    return {"teams": teams, "players": players}


class LobbySetup:
    def __init__(self, apex):
        self.apex = apex
        self.lobby = None           # what Apex said last time
        self.settings = {}
        self.said = []              # Apex's own words when it didn't like something
        self.sent_map = ""          # the map the spots in the lobby were picked for
        self.verse = None           # what the tournament page says: game, lobbies
        self.plan = self.clean({})
        self._busy = threading.Lock()
        self._news = threading.Condition()
        self._count = {"lobby": 0, "settings": 0}
        self._spelling = None       # which of the two ways to write a request this Apex answers to
        self._path = os.path.join(apex.dir, "lobby.json")
        try:
            with open(self._path, encoding="utf-8") as f:
                self.plan = self.clean(json.load(f))
        except (OSError, ValueError):
            pass

    # ---- the plan: what the host wants
    @staticmethod
    def clean(plan):
        """{"source": "verse" | "hand", "lobby": "A", "game": "A-3", "map", "teams": [{"team", "name", "spots": {map: number}}]}"""
        plan = plan if isinstance(plan, dict) else {}
        rows, seen = [], set()
        for t in plan.get("teams") or []:
            if not isinstance(t, dict):
                continue
            i = _int(t.get("team"))
            if i in seen or not FIRST_TEAM <= i < FIRST_TEAM + MAX_TEAMS:
                continue
            seen.add(i)
            spots = t.get("spots") if isinstance(t.get("spots"), dict) else {}
            rows.append({"team": i, "name": " ".join(str(t.get("name") or "").split())[:NAME_MAX],
                         "spots": {m: _int(n) for m, n in spots.items() if m in SPOTS and 1 <= _int(n) <= len(SPOTS[m])}})
        m = plan.get("map")
        return {"source": "hand" if plan.get("source") == "hand" else "verse", "lobby": str(plan.get("lobby") or "")[:20],
                "game": str(plan.get("game") or "")[:30], "map": m if m in SPOTS else "World's Edge", "teams": sorted(rows, key=lambda r: r["team"])}

    def from_verse(self, plan=None):
        """Fill the plan in from the tournament page. "" when it worked, otherwise why not."""
        plan = self.clean(plan or self.plan)
        r = self.apex.ask("lobby")
        lobbies = [x for x in r.get("lobbies") or [] if isinstance(x, dict) and isinstance(x.get("teams"), list)]
        if not r.get("ok") or not lobbies:
            self.verse = None
            self.save_plan(plan)
            return r.get("reason") or "That tournament has no teams yet"
        self.verse = {"lobbies": [{"id": str(x.get("id") or i), "label": str(x.get("label") or f"Lobby {i}")[:40]} for i, x in enumerate(lobbies, 1)]}
        ids = [x["id"] for x in self.verse["lobbies"]]
        if plan["lobby"] not in ids:
            plan["lobby"] = ids[0]
        mine = lobbies[ids.index(plan["lobby"])]         # each lobby can be on its own game
        self.verse.update(game=_int(mine.get("game") or r.get("game")), map=str(mine.get("map") or r.get("map") or ""))
        now = f"{plan['lobby']}-{self.verse['game']}"
        if self.verse["map"] in SPOTS and (now != plan["game"] or not plan["teams"]):
            plan["map"] = self.verse["map"]             # a new game brings its own map, after that the host can change it
        plan["game"] = now
        teams = mine["teams"]
        plan["teams"] = [{"team": i, "name": t.get("name"), "spots": t.get("spots")}
                         for i, t in enumerate((t for t in teams if isinstance(t, dict)), FIRST_TEAM)]
        self.save_plan(plan)
        return ""

    def save_plan(self, plan):
        self.plan = self.clean(plan)
        try:
            os.makedirs(self.apex.dir, exist_ok=True)
            with open(self._path + ".tmp", "w", encoding="utf-8") as f:
                json.dump(self.plan, f, indent=1)
            os.replace(self._path + ".tmp", self._path)
        except OSError as e:
            log.warning("Apex lobby: couldn't save the team list: %s", e)
        return self.plan

    # ---- talking to Apex
    def on_message(self, msg):
        """Called for every message from Apex. True when it was an answer to one of our requests."""
        kind, d = reply_kind(msg)
        if not kind:
            return False
        with self._news:
            if kind == "lobby":
                self.lobby = read_lobby(d)
            elif kind == "settings":
                self.settings = {"playlist": str(_get(d, "playlistName", "playlist_name") or "")}
            elif kind == "status" and d["status"]:
                self.said = (self.said + [d["status"][:200]])[-5:]
                log.info("Apex lobby: Apex says %s", d["status"][:200])
            if kind in self._count:
                self._count[kind] += 1
            self._news.notify_all()
        return True

    def _send(self, action, fields=None, spelling=None):
        c = next((c for c in reversed(self.apex._conns) if c.trusted), None)
        if not c:
            raise ConnectionError("Apex isn't connected")
        name = ("customMatch_" if (spelling or self._spelling) == "old" else "customMatch") + action
        c.send_text(json.dumps({"withAck": True, name: fields or {}}))

    def _ask(self, kind, action, seconds=REPLY_SECONDS, spelling=None):
        with self._news:
            before = self._count[kind]
            self._send(action, spelling=spelling)
            return self._news.wait_for(lambda: self._count[kind] > before, timeout=seconds)

    def _read(self):
        for s in [self._spelling] if self._spelling else ["new", "old"]:
            if self._ask("lobby", "GetLobbyPlayers", spelling=s):
                self._spelling = s
                return True
        return False

    def _blocked(self):
        if not self.apex.connected:
            return "Apex isn't connected. Turn on Tournament mode, then start Apex with the launch options"
        g = self.apex.current
        if g is not None and not g.ended and time.time() - self.apex.last_event < 60:   # a stopped match goes quiet
            return "A match is on. Do this in the lobby, between games"
        return ""

    # ---- the two buttons
    def read(self):
        why = self._blocked()
        if why:
            return self.answer(False, why)
        if not self._busy.acquire(blocking=False):
            return self.answer(False, "Still busy with the last one, give it a few seconds")
        try:
            self.said = []
            if not self._read():
                return self.answer(False, "Apex didn't answer. Make sure you're in the private lobby, then try again")
            self._ask("settings", "GetSettings", 2)
            n = sum(len(v) for i, v in self.lobby["players"].items() if i >= FIRST_TEAM)
            log.info("Apex lobby: read, %s players in %s squads", n, len([i for i in self.lobby["players"] if i >= FIRST_TEAM]))
            return self.answer(True, f"Lobby read. {n} player{'' if n == 1 else 's'} in squads right now")
        except (ConnectionError, OSError):
            return self.answer(False, "Lost the connection to Apex. Check it's still open, then try again")
        finally:
            self._busy.release()

    def wrong(self, rows, map_name):
        """[(row, name is wrong, spot is wrong)] for everything the lobby doesn't have yet."""
        out = []
        for r in rows:
            now = self.lobby["teams"].get(r["team"]) or {"name": "", "spot": 0}
            name = bool(r["name"]) and not _same(r["name"], now["name"])
            spot = r["spots"].get(map_name, 0) != now["spot"]
            if name or spot:
                out.append((r, name, spot))
        return out

    def apply(self, plan):
        plan = self.save_plan(plan)
        if plan["source"] == "verse":
            why = self.from_verse(plan)
            if why:
                return self.answer(False, f"Couldn't get the teams from Verse. {why}")
            plan = self.plan
        rows, m = plan["teams"], plan["map"]
        if not rows:
            return self.answer(False, "Add your teams first")
        for what, vals in (("spot", [(r["spots"].get(m), SPOTS[m][r["spots"][m] - 1]) for r in rows if r["spots"].get(m)]),
                           ("name", [(r["name"].casefold(), r["name"]) for r in rows if r["name"]])):
            keys = [k for k, _ in vals]
            twice = next((label for k, label in vals if keys.count(k) > 1), None)
            if twice:
                return self.answer(False, f"Two teams have {twice}. Give one of them a different {what}")
        why = self._blocked()
        if why:
            return self.answer(False, why)
        if not self._busy.acquire(blocking=False):
            return self.answer(False, "Still busy with the last one, give it a few seconds")
        try:
            self.said = []
            if not self._read():
                return self.answer(False, "Apex didn't answer. Make sure you're in the private lobby, then try again")
            for _ in range(2):
                todo = self.wrong(rows, m)
                if not todo:
                    break
                for r, name, spot in todo:
                    if name:
                        self._send("SetTeamName", {"teamId": r["team"], "teamName": r["name"]})
                        time.sleep(GAP_SECONDS)
                    if spot:
                        self._send("SetSpawnPoint", {"teamId": r["team"], "spawnPoint": r["spots"].get(m) or -1})
                        time.sleep(GAP_SECONDS)
                time.sleep(GAP_SECONDS * 4)
                if not self._read():
                    return self.answer(False, "Apex stopped answering part way. Press Set up lobby again")
            left = self.wrong(rows, m)
            names, spots = sum(n for _, n, _ in left), sum(s for _, _, s in left)
            self.sent_map = m if any(r["spots"].get(m) for r in rows) and not spots else ""
            log.info("Apex lobby: set up %s teams for %s, %s names and %s spots didn't stick", len(rows), m, names, spots)
            if not left:
                return self.answer(True, f"Done and checked. {len(rows)} team{'' if len(rows) == 1 else 's'} set up")
            what = " and ".join(x for x in (f"{names} team name{'' if names == 1 else 's'}" if names else "",
                                            f"{spots} landing spot{'' if spots == 1 else 's'}" if spots else "") if x)
            tip = f" Apex said: {self.said[-1]}." if self.said else ""
            return self.answer(False, f"Apex didn't take {what}.{tip} Check the lobby was opened with your EA admin code, then try again")
        except (ConnectionError, OSError):
            return self.answer(False, "Lost the connection to Apex. Check it's still open, then try again")
        finally:
            self._busy.release()

    def map_warning(self, map_name):
        """For the game's note: the spots were picked for another map."""
        if self.sent_map and map_name and self.sent_map != map_name:
            return f"The landing spots were picked for {self.sent_map}, but this game was on {map_name}"
        return ""

    # ---- for Settings
    def answer(self, ok, message):
        return {"ok": ok, "message": message, **self.status()}

    def status(self):
        rows = []
        if self.lobby:
            wrong = {r["team"]: (n, s) for r, n, s in self.wrong(self.plan["teams"], self.plan["map"])}
            for i in sorted({*self.lobby["teams"], *self.lobby["players"]}):
                if i < FIRST_TEAM:
                    continue
                t = self.lobby["teams"].get(i) or {"name": "", "spot": 0}
                rows.append({"team": i, "name": t["name"], "spot": t["spot"], "players": self.lobby["players"].get(i, []),
                             "name_ok": not wrong.get(i, (0, 0))[0], "spot_ok": not wrong.get(i, (0, 0))[1]})
        return {"plan": self.plan, "verse": self.verse, "linked": bool(self.apex.key), "lobby": rows, "read": self.lobby is not None, "spots": SPOTS,
                "playlist": self.settings.get("playlist", ""), "first_team": FIRST_TEAM, "max_teams": MAX_TEAMS}
