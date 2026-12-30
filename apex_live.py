"""
Apex Legends tournament mode (beta): reads Respawn's official LiveAPI on the lobby observer's PC.

How it works: Apex is started with these launch options
    +cl_liveapi_enabled 1 +cl_liveapi_use_protobuf 0 +cl_liveapi_ws_servers "ws://127.0.0.1:7777"
and connects to the small WebSocket server below (this PC only). In a private match the observer's game sends every
match event: match setup (map), kills (with who the kill is awarded to), squads being eliminated and the match end.

What it does:
* every message is written as it arrives to  <data>/apex_tournament/<date>.jsonl  (nothing is thrown away, so a real
  lobby gives us a recording to check against Overstat),
* each game's placements and kills per team are worked out and saved to apex_tournament/games.json, and shown in
  Settings,
* if the observer pasted a results key from the Verse tournament page (only the event's "Results observers" get one),
  each finished game is sent to Verse Brackets (functions/apexResults). The host checks and confirms it there before
  the leaderboard changes. The key lives only in this PC's config; it is never logged.

Only a game that ran to its end is sent by itself. One that was cut short (the host restarted the match), or that came
from a program other than Apex, is kept with "held" and a reason, and the observer decides with the Send button.

The game sends JSON when cl_liveapi_use_protobuf is 0: flat, category "playerKilled", awardedTo, teamId ... Seen from a
real lobby on 29 Dec 2026, which also showed the order things really come in:
* playerConnected for everyone comes BEFORE matchSetup. Observers are team 1, "Spectator". Real teams start at 2.
* matchStateEnd comes a moment BEFORE the last playerKilled and the runner-up's squadEliminated, so a game stays open
  until gameStateChanged Resolution (about 12 seconds later), or SETTLE_SECONDS if that never comes.
* when the lobby closes, the winner is "killed" too, by whoever was around. That's nobody's point.
* squadEliminated has Apex's own "placement".
The reader is still lenient:
it looks for the event's type in "@type" / "category" and reads players by their field names (name, teamId, teamName,
nucleusHash). Field names are from the LiveAPI event list (package rtech.liveapi); no third party code is used.
If the game sends protobuf anyway, the raw bytes are still saved so nothing is lost.
"""

import base64
import datetime
import hashlib
import json
import logging
import os
import re
import socket
import struct
import threading
import time
import urllib.error
import urllib.request
import uuid

from apex_lobby import LobbySetup, plain_name, scrub

log = logging.getLogger("verse.apex")

DEFAULT_PORT = 7777
RESULTS_URL = "https://verseplatform.gg/functions/apexResults"
RETRY_SECONDS = 60
SETTLE_SECONDS = 20         # how long to wait for the last kill after the winner is known, if Apex never says it's over
MAPS = {"mp_rr_desertlands": "World's Edge", "mp_rr_tropic_island": "Storm Point", "mp_rr_district": "E-District",
        "mp_rr_canyonlands": "Kings Canyon", "mp_rr_olympus": "Olympus", "mp_rr_divided_moon": "Broken Moon"}
GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def launch_options(port=DEFAULT_PORT):
    return f'+cl_liveapi_enabled 1 +cl_liveapi_use_protobuf 0 +cl_liveapi_ws_servers "ws://127.0.0.1:{port}"'


# ------------------------------------------------------------------------------------------- tiny WebSocket server
# Apex is the client and we only need: the opening handshake, reading (masked) frames, answering pings and closes,
# and sending text (lobby requests, apex_lobby.py). Written here so the app needs no extra package.

def program_behind(addr, port):
    """Name of the program on this PC at the other end of a connection to our port ("" = couldn't tell)."""
    try:
        import psutil
        for c in psutil.net_connections("tcp4"):
            if c.pid and c.laddr and tuple(c.laddr) == tuple(addr[:2]) and c.raddr and c.raddr[1] == port:
                return psutil.Process(c.pid).name()
    except Exception as e:
        log.info("Apex tournament: couldn't look up the program behind the connection: %s", e)
    return ""


def is_apex(program):
    return program.lower().startswith("r5apex")


class _Conn:
    def __init__(self, sock, addr, program=""):
        self.sock, self.addr = sock, addr
        self.program = program      # who is connecting. Unknown is let through, the host still checks every game
        self.trusted = not program or is_apex(program)
        self.lock = threading.Lock()

    def _read_exact(self, n):
        buf = b""
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("closed")
            buf += chunk
        return buf

    def handshake(self):
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("closed during handshake")
            data += chunk
            if len(data) > 65536:
                raise ConnectionError("handshake too big")
        head = data.split(b"\r\n\r\n", 1)[0].decode("latin-1")
        key = origin = ""
        for line in head.split("\r\n")[1:]:
            k, _, v = line.partition(":")
            if k.strip().lower() == "sec-websocket-key":
                key = v.strip()
            elif k.strip().lower() == "origin":
                origin = v.strip()
        # Any web page can try to connect to this PC. Browsers always say which site is asking, so turn those away
        if origin and not re.fullmatch(r"\w+://(127\.0\.0\.1|localhost)(:\d+)?/?", origin, re.I):
            self.sock.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
            raise ConnectionError("turned away: a web page tried to connect")
        if not key:
            self.sock.sendall(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n\r\n")
            raise ConnectionError("not a websocket request")
        accept = base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()
        self.sock.sendall(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                           f"Sec-WebSocket-Accept: {accept}\r\n\r\n").encode())

    def _send_frame(self, opcode, payload=b""):
        n = len(payload)
        if n < 126:
            head = struct.pack("!BB", 0x80 | opcode, n)
        elif n < 65536:
            head = struct.pack("!BBH", 0x80 | opcode, 126, n)
        else:
            head = struct.pack("!BBQ", 0x80 | opcode, 127, n)
        with self.lock:
            self.sock.sendall(head + payload)

    def send_text(self, text):
        self._send_frame(0x1, text.encode("utf-8"))

    def messages(self):
        """Yields (is_text, bytes) for each whole message until the connection closes."""
        parts, first_op = [], None
        while True:
            b1, b2 = self._read_exact(2)
            fin, opcode = b1 & 0x80, b1 & 0x0F
            masked, n = b2 & 0x80, b2 & 0x7F
            if n == 126:
                n = struct.unpack("!H", self._read_exact(2))[0]
            elif n == 127:
                n = struct.unpack("!Q", self._read_exact(8))[0]
            if n > 64 * 1024 * 1024:
                raise ConnectionError("frame too big")
            mask = self._read_exact(4) if masked else None
            payload = self._read_exact(n) if n else b""
            if mask:
                payload = bytes(c ^ mask[i % 4] for i, c in enumerate(payload))
            if opcode == 0x8:                       # close
                try:
                    self._send_frame(0x8, payload[:2])
                except OSError:
                    pass
                return
            if opcode == 0x9:                       # ping
                self._send_frame(0xA, payload)
                continue
            if opcode == 0xA:                       # pong
                continue
            if opcode in (0x1, 0x2):
                first_op, parts = opcode, [payload]
            elif opcode == 0x0:
                parts.append(payload)
            if fin and first_op is not None:
                yield first_op == 0x1, b"".join(parts)
                parts, first_op = [], None


# ------------------------------------------------------------------------------------------- reading the events

def _event_type(msg):
    """'PlayerKilled', 'SquadEliminated', ... from a JSON message (lenient about the wrapper)."""
    if not isinstance(msg, dict):
        return "", {}
    inner = msg
    for k in ("gameMessage", "game_message"):
        if isinstance(msg.get(k), dict):
            inner = msg[k]
    t = inner.get("@type") or msg.get("@type") or ""
    if t:
        return t.rsplit(".", 1)[-1], inner
    cat = str(inner.get("category") or msg.get("category") or "")
    return "".join(w[:1].upper() + w[1:] for w in cat.split("_")), inner      # playerKilled or player_killed


def map_name(code):
    """"World's Edge" from "mp_rr_desertlands_mu5". A map we don't know keeps Apex's own name."""
    return next((n for k, n in MAPS.items() if (code or "").startswith(k)), code or "")


def _when(t):
    """A time with its time zone, so the website doesn't read this PC's clock as UTC."""
    return datetime.datetime.fromtimestamp(t).astimezone().isoformat(timespec="seconds")


def _number(v):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return 0


def _player(p):
    if not isinstance(p, dict):
        return None
    team = _number(p.get("teamId") or p.get("team_id"))
    return {
        "name": str(p.get("name") or ""),
        "team": team if team > 1 else 0,        # 1 is the observers, 0 is nobody
        "team_name": plain_name(str(p.get("teamName") or p.get("team_name") or "")),
        "id": str(p.get("nucleusHash") or p.get("nucleus_hash") or ""),
        "platform": str(p.get("hardwareName") or p.get("hardware_name") or ""),
    }


class GameTally:
    """One game: who went out in what order and how many kills each team got."""

    def __init__(self, number, map_name="", server_id=""):
        self.number, self.map, self.server_id = number, map_name, server_id
        self.started = time.time()
        self.teams = {}            # team id -> {"name", "players": {id/name: name}, "kills"}
        self.out_order = []        # team ids in the order they were eliminated
        self.placed = {}           # team id -> the place Apex itself gave them
        self.apex_kills = {}       # player name -> Apex's own kill counter, to check ours against
        self.player_kills = {}     # player name -> kills (for leagues that score players, not just teams)
        self.damage = {}           # player name -> damage dealt to other teams (a tie breaker in some leagues)
        self.winner = None
        self.ended = None
        self.id = uuid.uuid4().hex  # stays the same however often this game is sent, so Verse can spot a repeat
        self.joined = {}           # team id -> name, everyone Apex said was in the match
        self.out_at = {}           # team id -> Apex's own time (whole seconds) for when they went out
        self.events = 0
        self.log_hash = hashlib.sha256()   # of the raw messages from matchSetup until the game is closed, for disputes
        self.problem = ""          # why this game shouldn't be sent without someone looking at it

    def _team(self, pl):
        t = self.teams.setdefault(pl["team"], {"name": "", "players": {}, "kills": 0})
        if pl["team_name"]:
            t["name"] = pl["team_name"]
        if pl["name"]:
            t["players"][pl["id"] or pl["name"]] = pl["name"]
        return t

    def see(self, pl):
        if pl and pl["team"]:              # team 0 = observers, and the ring or a fall as an "attacker"
            self._team(pl)

    def join(self, pl):
        if pl and pl["team"] and pl["name"]:
            self.joined[pl["team"]] = pl["team_name"] or self.joined.get(pl["team"]) or f"Team {pl['team']}"

    def message(self, raw):
        self.events += 1
        self.log_hash.update(raw + b"\n")

    def kill(self, attacker, victim, awarded):
        who = awarded if awarded and awarded["team"] else attacker
        self.see(victim)
        if not who or not who["team"]:
            return                      # the ring, a fall: nobody gets the point
        if victim and victim["team"] == who["team"]:
            return                      # no points for downing your own team
        if self.ended and victim and victim["team"] == self.winner:
            return                      # the winner is "killed" when the lobby closes, that's nobody's point
        self._team(who)["kills"] += 1
        if who["name"]:
            self.player_kills[who["name"]] = self.player_kills.get(who["name"], 0) + 1

    def hit(self, attacker, victim, amount):
        if not (attacker and victim and attacker["team"] and victim["team"] and attacker["name"] and amount > 0):
            return                      # the ring, a fall, a door: nobody dealt it, or nobody took it
        if victim["team"] == attacker["team"] or (self.ended and victim["team"] == self.winner):
            return                      # your own team, or the lobby closing
        self._team(attacker)
        self.damage[attacker["name"]] = self.damage.get(attacker["name"], 0) + amount

    def squad_out(self, players, at="", place=0):
        team = next((p["team"] for p in players if p and p["team"]), None)
        if self.ended and team == self.winner:
            return                      # the lobby closing, see kill()
        for p in players:
            self.see(p)
        if team and team not in self.out_order:
            self.out_order.append(team)
            self.out_at[team] = str(at or "")
            if place:
                self.placed[team] = place

    def counter(self, pl, name, value):
        if pl and pl["team"] and pl["name"] and name == "kills":
            self.apex_kills[pl["name"]] = _number(value)

    def end(self, winners):
        for p in winners:
            self.see(p)
            if p and self.winner is None:
                self.winner = p["team"]
        self.ended = time.time()

    def name(self, team):
        return self.teams.get(team, {}).get("name") or self.joined.get(team) or f"Team {team}"

    def missing(self):
        """Squads that joined, but Apex never mentioned again (left before anything happened to them)."""
        return [self.name(t) for t in self.joined if t not in self.teams]

    def apex_places(self):
        """True when Apex gave every squad that went out a place of its own. Then those are used as they are."""
        return bool(self.out_order) and len(set(self.placed.values())) == len(self.placed) == len(self.out_order)

    def gaps(self):
        """Places nobody has, e.g. a 1st and a 3rd but no 2nd: a squad is missing from what we were told."""
        if not self.apex_places():
            return []
        have = set(self.placed.values()) | {1}
        return [n for n in range(1, max(have) + 1) if n not in have]

    def note(self):
        """Things worth a look: squads out in the same second (when Apex gave no places), kill counts that differ."""
        out = []
        pairs = [] if self.apex_places() else [
            f"{self.name(a)} and {self.name(b)}" for a, b in zip(self.out_order, self.out_order[1:])
            if self.out_at.get(a) and self.out_at[a] == self.out_at.get(b)]
        if pairs:
            out.append(f"{', '.join(pairs)} went out in the same second, check their order")
        out += [f"Apex counted {n} kills for {p}, we counted {self.player_kills.get(p, 0)}"
                for p, n in self.apex_kills.items() if n != self.player_kills.get(p, 0)]
        return ". ".join(out)

    def alive(self):
        return [t for t in self.teams if t not in self.out_order and t != self.winner]

    def placements(self):
        """[(place, team id, name, kills, players)] best first. Teams still alive at the end get the places
        just below the winner in id order (only happens if the match was ended early, and then it's held)."""
        order = list(reversed(self.out_order))
        official = self.apex_places()
        if official:
            order.sort(key=self.placed.get)
        alive = self.alive()
        ranked = ([self.winner] if self.winner is not None and self.winner not in order else []) + sorted(alive) + order
        out = []
        for i, tid in enumerate(ranked, 1):
            t = self.teams.get(tid, {"name": "", "players": {}, "kills": 0})
            players = sorted(t["players"].values())
            out.append({"place": self.placed.get(tid, i) if official else i, "team": tid, "name": t["name"] or f"Team {tid}", "kills": t["kills"],
                        "players": players, "player_kills": {p: self.player_kills.get(p, 0) for p in players},
                        "damage": sum(self.damage.get(p, 0) for p in players),
                        "player_damage": {p: self.damage.get(p, 0) for p in players}})
        return out

    def summary(self):
        return {"game": self.number, "map": map_name(self.map), "server": self.server_id,
                "started": _when(self.started),
                "ended": _when(self.ended) if self.ended else "",
                "finished": bool(self.ended) and not self.problem, "problem": self.problem, "note": self.note(),
                "id": self.id, "events": self.events, "log_sha256": self.log_hash.hexdigest(), "teams": self.placements()}


def _post(body, url=None, timeout=20):
    """POST JSON to Verse. Always answers a dict with ok, and reason + retry when it didn't work."""
    data = json.dumps(body).encode()
    req = urllib.request.Request(url or RESULTS_URL, data=data, method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": "VersePlatform"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            ans = json.loads(r.read().decode("utf-8", "replace") or "{}")
    except urllib.error.HTTPError as e:
        try:
            ans = json.loads(e.read().decode("utf-8", "replace") or "{}")
        except ValueError:
            ans = {}
        ans.setdefault("ok", False)
        ans.setdefault("reason", f"Verse answered {e.code}")
        ans["retry"] = e.code >= 500 or e.code == 429
        return ans
    except (urllib.error.URLError, OSError, ValueError) as e:
        return {"ok": False, "reason": "Couldn't reach Verse", "retry": True, "detail": str(e)[:120]}
    if not isinstance(ans, dict):
        return {"ok": False, "reason": "Verse gave an answer we couldn't read", "retry": True}
    ans.setdefault("ok", False)
    if not ans["ok"]:
        ans.setdefault("reason", "Verse said no")
        ans.setdefault("retry", False)
    return ans


class ApexTournament:
    def __init__(self, data_dir, port=DEFAULT_PORT, version="", url=None):
        self.dir = os.path.join(data_dir, "apex_tournament")
        self.port = port
        self.version = version
        self.url = url or RESULTS_URL
        self.key = ""              # results key from the Verse tournament page (never logged)
        self.link = None           # what Verse says the key is for: tournament, observer, games so far
        self.link_error = ""
        self._retrying = False
        self.games = []
        self.current = None
        self._lobby = {}           # player -> their connect event, everyone who joined since the last match
        self.connected = False
        self.last_event = 0.0
        self.events_seen = 0
        self.error = ""
        self._srv = None
        self._conns = []
        self._lock = threading.Lock()
        self._load()
        self.lobby = LobbySetup(self)      # filling in the lobby's team names and landing spots

    # ---- files
    def _load(self):
        try:
            with open(os.path.join(self.dir, "games.json"), encoding="utf-8") as f:
                self.games = json.load(f).get("games", [])
        except (OSError, ValueError):
            self.games = []

    def _save(self):
        try:
            os.makedirs(self.dir, exist_ok=True)
            tmp = os.path.join(self.dir, "games.json.tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"games": self.games}, f, indent=1)
            os.replace(tmp, os.path.join(self.dir, "games.json"))
        except OSError as e:
            log.warning("Apex tournament: couldn't save games: %s", e)

    def _record(self, is_text, data):
        try:
            os.makedirs(self.dir, exist_ok=True)
            path = os.path.join(self.dir, datetime.date.today().isoformat() + ".jsonl")
            line = {"t": round(time.time(), 3)}
            if is_text:
                line["json"] = data.decode("utf-8", "replace")
            else:
                line["b64"] = base64.b64encode(data).decode()
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps(line) + "\n")
        except OSError as e:
            log.warning("Apex tournament: couldn't write the recording: %s", e)

    # ---- server
    def start(self):
        if self._srv:
            return True
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("127.0.0.1", self.port))
            s.listen(4)
        except OSError as e:
            self.error = f"Port {self.port} is busy, close the other app using it"
            log.warning("Apex tournament mode couldn't listen on %s: %s", self.port, e)
            return False
        self._srv, self.error = s, ""
        threading.Thread(target=self._accept_loop, daemon=True, name="apex-live").start()
        log.info("Apex tournament mode on: waiting for Apex on ws://127.0.0.1:%s", self.port)
        return True

    def stop(self):
        srv, self._srv = self._srv, None
        if srv:
            try:
                srv.close()
            except OSError:
                pass
        for c in list(self._conns):
            try:
                c.sock.close()
            except OSError:
                pass
        self.connected = False
        log.info("Apex tournament mode off")

    def _accept_loop(self):
        srv = self._srv
        while srv and self._srv is srv:
            try:
                sock, addr = srv.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(sock, addr), daemon=True, name="apex-conn").start()

    def _serve(self, sock, addr):
        c = _Conn(sock, addr, program_behind(addr, self.port))
        try:
            sock.settimeout(None)
            c.handshake()
            self._conns.append(c)
            self.connected = True
            log.info("Apex connected to tournament mode")
            if not c.trusted:
                log.warning("Apex tournament: %s connected, not Apex. Its games won't be sent by themselves", c.program)
            for is_text, data in c.messages():
                self.last_event = time.time()
                self.events_seen += 1
                data = scrub(data)          # the lobby's join code is never kept
                self._record(is_text, data)
                if is_text:
                    try:
                        if c.trusted or not any(x.trusted for x in self._conns):   # Apex itself always wins
                            msg = json.loads(data.decode("utf-8", "replace"))
                            if c.trusted:
                                self.lobby.on_message(msg)
                            self._handle(msg, c, data)
                    except ValueError:
                        pass
                    except Exception:
                        log.exception("Apex tournament: couldn't read an event")
        except (ConnectionError, OSError) as e:
            if "turned away" in str(e):
                log.warning("Apex tournament: %s", e)
        finally:
            if c in self._conns:
                self._conns.remove(c)
                with self._lock:
                    g = self.current
                    if c.trusted and g and not (g.ended and not g.alive() and not g.missing()):
                        # whatever happened until Apex is back is gone for good
                        self.current.problem = self.current.problem or "Apex lost its connection to Verse during the match, so something may be missing"
            self.connected = bool(self._conns)
            try:
                sock.close()
            except OSError:
                pass
            log.info("Apex disconnected from tournament mode")

    # ---- events
    def _handle(self, msg, conn=None, raw=b""):
        kind, ev = _event_type(msg)
        with self._lock:
            if kind == "Init":
                self._lobby = {}
                log.info("Apex LiveAPI: game %s", ev.get("gameVersion") or ev.get("game_version") or "?")
            elif kind == "MatchSetup":
                self._close_current()
                self.current = GameTally(self._next_number(), str(ev.get("map") or ""),
                                         str(ev.get("serverId") or ev.get("server_id") or ""))
                for pl in self._lobby.values():
                    self.current.join(pl)
                self._lobby = {}
                log.info("Apex tournament: game %s starting on %s", self.current.number, self.current.map or "?")
            elif kind in ("PlayerConnected", "PlayerDisconnected"):
                pl = _player(ev.get("player"))
                if pl and kind == "PlayerConnected":
                    self._lobby[pl["id"] or pl["name"]] = pl
                elif pl:
                    self._lobby.pop(pl["id"] or pl["name"], None)
            if self.current is not None and conn is not None and not conn.trusted:
                self.current.problem = f"it came from {conn.program}, not Apex"
            if self.current is None:
                return
            self.current.message(raw)
            if kind == "MatchSetup":
                return
            if kind == "PlayerKilled":
                self.current.kill(_player(ev.get("attacker")), _player(ev.get("victim")),
                                  _player(ev.get("awardedTo") or ev.get("awarded_to")))
            elif kind == "PlayerDamaged":
                self.current.hit(_player(ev.get("attacker")), _player(ev.get("victim")),
                                 _number(ev.get("damageInflicted") or ev.get("damage_inflicted")))
            elif kind == "PlayerConnected":
                if not self.current.ended:
                    self.current.join(_player(ev.get("player")))
            elif kind == "PlayerStatChanged":
                self.current.counter(_player(ev.get("player")), ev.get("statName") or ev.get("stat_name"),
                                     ev.get("newValue") or ev.get("new_value"))
            elif kind == "SquadEliminated":
                self.current.squad_out([_player(p) for p in ev.get("players") or []], ev.get("timestamp"),
                                       _number(ev.get("placement")))
            elif kind == "MatchStateEnd" and not self.current.ended:
                self.current.end([_player(p) for p in ev.get("winners") or []])
                # the last kill comes just after this, so don't close the game yet
                t = threading.Timer(SETTLE_SECONDS, self._settled, args=(self.current,))
                t.daemon = True
                t.start()
            elif kind == "GameStateChanged" and self.current.ended and ev.get("state") in ("Resolution", "Postmatch"):
                self._finish()

    def _settled(self, game):
        with self._lock:
            if self.current is game:
                self._finish()

    def _finish(self):
        self._close_current()
        self._lobby = {}            # whoever plays the next match connects again

    def _next_number(self):
        """A restarted match gets the number of the one that was cut short, so game 2 stays game 2."""
        if self.games and self.games[-1].get("problem") and self.games[-1].get("sent") != "ok":
            return self.games[-1]["game"]
        return max([g.get("game") or 0 for g in self.games], default=0) + 1

    def _close_current(self):
        g, self.current = self.current, None
        if not g or not (g.teams or (g.ended and g.joined)):
            return
        void = bool(g.ended) and g.winner is None and not g.out_order    # stopped before anybody went out
        if not g.ended:
            g.ended = time.time()
            g.problem = g.problem or "the match was restarted or stopped before it finished"
        elif void:
            g.problem = g.problem or "it was ended before anyone went out, so there are no places to give"
        elif g.winner is None and len(g.alive()) > 1:
            n = len(g.alive())
            g.problem = g.problem or f"it was ended early with {n} squads still in, so places 1 to {n} are only a guess"
        elif len(g.alive()) + (g.winner is not None) != 1:
            # a finished match leaves one squad standing. Anything else and the places can't be trusted
            g.problem = g.problem or "it ended with more than one squad left, or Apex didn't say who won"
        elif g.missing():
            g.problem = g.problem or f"{', '.join(g.missing())} joined but Apex never said how they finished"
        elif g.gaps():
            g.problem = g.problem or f"nobody has place {', '.join(map(str, g.gaps()))}, so a squad may be missing"
        s = g.summary()
        warn = self.lobby.map_warning(s["map"])
        if warn:
            s["note"] = ". ".join(x for x in (s.get("note"), warn) if x)
        if void:
            s.update(void=True, teams=[{"place": 0, "team": i, "name": g.name(i), "kills": g.teams.get(i, {}).get("kills", 0)}
                                       for i in sorted({*g.joined, *g.teams})])
        if self.key:
            s["sent"] = "void" if void else "held" if g.problem else "waiting"
        self.games.append(s)
        self._save()
        top = ", ".join(f"{t['place']}. {t['name']} ({t['kills']} kills)" for t in s["teams"][:3])
        log.info("Apex tournament: game %s done on %s, %s teams: %s", s["game"], s["map"] or "?", len(s["teams"]), top)
        if g.problem:
            log.warning("Apex tournament: game %s kept but not sent, %s", s["game"], g.problem)
        elif self.key:
            threading.Thread(target=self._send, args=(s,), daemon=True, name="apex-send").start()

    # ---- sending results to Verse Brackets
    def set_key(self, key):
        """The observer pasted (or cleared) the results key. Checks it with Verse in the background."""
        self.key = (key or "").strip()
        self.link, self.link_error = None, ""
        if not self.key:
            return
        threading.Thread(target=self.check, daemon=True, name="apex-check").start()
        self.ensure_retry()

    def ensure_retry(self):
        """Keep trying games that didn't get through (Verse down, no internet) once a minute."""
        if self.key and not self._retrying:
            self._retrying = True
            threading.Thread(target=self._retry_loop, daemon=True, name="apex-retry").start()

    def check(self):
        key = self.key
        if not key:
            return None
        r = _post({"key": key, "action": "check", "app_version": self.version}, self.url)
        if key != self.key:
            return None
        if r.get("ok"):
            self.link = {k: v for k, v in r.items() if k not in ("ok", "retry", "key")}
            self.link_error = ""
            log.info("Apex results: key works for %s", r.get("tournament") or r.get("tournament_name") or "the event")
        else:
            self.link = None
            self.link_error = r.get("reason") or "That key didn't work"
            log.info("Apex results: key check failed (%s)", self.link_error)
        return r

    def ask(self, action):
        """Ask Verse something about the event the results key is for."""
        if not self.key:
            return {"ok": False, "reason": "Link the tournament with your results key first"}
        return _post({"key": self.key, "action": action, "app_version": self.version}, self.url)

    def _send(self, g):
        if not self.key:
            return
        body = {"key": self.key, "action": "game", "app_version": self.version,
                "game": {k: g.get(k) for k in ("game", "map", "server", "started", "ended", "finished", "teams", "problem", "note",
                                               "id", "events", "log_sha256")}}
        r = _post(body, self.url)
        with self._lock:
            if r.get("ok"):
                g["sent"] = "ok"
                g["send_status"] = r.get("status") or "waiting for the host"
                g["report"] = r.get("report_id") or r.get("id") or ""
                g.pop("send_error", None)
                log.info("Apex results: game %s sent to Verse (%s)", g.get("game"), g["send_status"])
            else:
                g["sent"] = "retry" if r.get("retry") else "failed"
                g["send_error"] = r.get("reason") or "Couldn't send"
                log.info("Apex results: game %s not sent: %s", g.get("game"), g["send_error"])
            self._save()

    def send_game(self, game_id):
        """Settings: send (or send again) one game, by its id (games from before 1.6.10 only have a number)."""
        if not self.key:
            return {"ok": False, "message": "Paste your results key from the tournament page first"}
        with self._lock:
            g = next((x for x in self.games if (x.get("id") or str(x.get("game"))) == str(game_id)), None)
            if not g:
                return {"ok": False, "message": "That game isn't here any more"}
            if g.get("void"):
                return {"ok": False, "message": "That match was ended before anyone went out, so there's nothing to send"}
            if g.get("problem"):
                g["finished"] = True        # the observer looked at it and says it counts
                g["checked_by_observer"] = True
            g["sent"] = "waiting"
        threading.Thread(target=self._send, args=(g,), daemon=True, name="apex-send").start()
        return {"ok": True, "message": f"Sending game {g.get('game')} to Verse"}

    def _retry_loop(self):
        while self.key:
            time.sleep(RETRY_SECONDS)
            with self._lock:
                todo = [g for g in self.games if g.get("sent") in ("waiting", "retry")]
            for g in todo:
                self._send(g)
        self._retrying = False

    # ---- for Settings
    def status(self):
        with self._lock:
            live = self.current.summary() if self.current else None
        return {"on": bool(self._srv), "connected": self.connected, "error": self.error,
                "events": self.events_seen,
                "last_event": datetime.datetime.fromtimestamp(self.last_event).strftime("%H:%M:%S") if self.last_event else "",
                "launch_options": launch_options(self.port), "folder": self.dir,
                "live": live, "games": self.games[-6:],
                "results": {"has_key": bool(self.key), "link": self.link, "error": self.link_error}}

    def clear(self):
        with self._lock:
            self.games, self.current = [], None
            self._save()
