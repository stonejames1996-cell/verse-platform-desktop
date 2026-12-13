"""
Apex Legends tournament mode (beta): reads Respawn's official LiveAPI on the lobby observer's PC.

How it works: Apex is started with these launch options
    +cl_liveapi_enabled 1 +cl_liveapi_use_protobuf 0 +cl_liveapi_ws_servers "ws://127.0.0.1:7777"
and connects to the small WebSocket server below (this PC only). In a private match the observer's game sends every
match event: match setup (map), kills (with who the kill is awarded to), squads being eliminated and the match end.

This first version only RECORDS and COUNTS:
* every message is written as it arrives to  <data>/apex_tournament/<date>.jsonl  (nothing is thrown away, so a real
  lobby gives us a recording to check against Overstat),
* each game's placements and kills per team are worked out and saved to apex_tournament/games.json, and shown in
  Settings. Nothing is sent anywhere yet. Sending results to Verse Brackets comes later, behind the event's
  "Results observers" list on the website.

The game sends JSON when cl_liveapi_use_protobuf is 0. The exact JSON shape isn't documented, so the reader is lenient:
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
import socket
import struct
import threading
import time

log = logging.getLogger("verse.apex")

DEFAULT_PORT = 7777
GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def launch_options(port=DEFAULT_PORT):
    return f'+cl_liveapi_enabled 1 +cl_liveapi_use_protobuf 0 +cl_liveapi_ws_servers "ws://127.0.0.1:{port}"'


# ------------------------------------------------------------------------------------------- tiny WebSocket server
# Apex is the client and we only need: the opening handshake, reading (masked) frames, answering pings and closes,
# and sending text (for lobby requests later). Written here so the app needs no extra package.

class _Conn:
    def __init__(self, sock, addr):
        self.sock, self.addr = sock, addr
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
        key = ""
        for line in head.split("\r\n")[1:]:
            k, _, v = line.partition(":")
            if k.strip().lower() == "sec-websocket-key":
                key = v.strip()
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
    return cat[:1].upper() + cat[1:], inner


def _player(p):
    if not isinstance(p, dict):
        return None
    return {
        "name": str(p.get("name") or ""),
        "team": int(p.get("teamId") or p.get("team_id") or 0),
        "team_name": str(p.get("teamName") or p.get("team_name") or ""),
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
        self.winner = None
        self.ended = None

    def _team(self, pl):
        t = self.teams.setdefault(pl["team"], {"name": "", "players": {}, "kills": 0})
        if pl["team_name"]:
            t["name"] = pl["team_name"]
        if pl["name"]:
            t["players"][pl["id"] or pl["name"]] = pl["name"]
        return t

    def see(self, pl):
        if pl and (pl["name"] or pl["team"]):
            self._team(pl)

    def kill(self, attacker, victim, awarded):
        who = awarded if awarded and (awarded["name"] or awarded["team"]) else attacker
        self.see(victim)
        if not who or not (who["name"] or who["team"]):
            return
        if victim and victim["team"] == who["team"]:
            return                      # no points for downing your own team
        self._team(who)["kills"] += 1

    def squad_out(self, players):
        team = None
        for p in players:
            self.see(p)
            if team is None and p:
                team = p["team"]
        if team is not None and team not in self.out_order:
            self.out_order.append(team)

    def end(self, winners):
        for p in winners:
            self.see(p)
            if p and self.winner is None:
                self.winner = p["team"]
        self.ended = time.time()

    def placements(self):
        """[(place, team id, name, kills, players)] best first. Teams still alive at the end share the places
        just below the winner in id order (only happens if the match was ended early)."""
        order = list(reversed(self.out_order))
        alive = [t for t in self.teams if t not in self.out_order and t != self.winner]
        ranked = ([self.winner] if self.winner is not None and self.winner not in order else []) + sorted(alive) + order
        out = []
        for i, tid in enumerate(ranked, 1):
            t = self.teams.get(tid, {"name": "", "players": {}, "kills": 0})
            out.append({"place": i, "team": tid, "name": t["name"] or f"Team {tid}", "kills": t["kills"],
                        "players": sorted(t["players"].values())})
        return out

    def summary(self):
        return {"game": self.number, "map": self.map, "server": self.server_id,
                "started": datetime.datetime.fromtimestamp(self.started).isoformat(timespec="seconds"),
                "ended": datetime.datetime.fromtimestamp(self.ended).isoformat(timespec="seconds") if self.ended else "",
                "finished": bool(self.ended), "teams": self.placements()}


class ApexTournament:
    def __init__(self, data_dir, port=DEFAULT_PORT):
        self.dir = os.path.join(data_dir, "apex_tournament")
        self.port = port
        self.games = []
        self.current = None
        self.connected = False
        self.last_event = 0.0
        self.events_seen = 0
        self.error = ""
        self._srv = None
        self._conns = []
        self._lock = threading.Lock()
        self._load()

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
        c = _Conn(sock, addr)
        try:
            sock.settimeout(None)
            c.handshake()
            self._conns.append(c)
            self.connected = True
            log.info("Apex connected to tournament mode")
            for is_text, data in c.messages():
                self.last_event = time.time()
                self.events_seen += 1
                self._record(is_text, data)
                if is_text:
                    try:
                        self._handle(json.loads(data.decode("utf-8", "replace")))
                    except ValueError:
                        pass
                    except Exception:
                        log.exception("Apex tournament: couldn't read an event")
        except (ConnectionError, OSError):
            pass
        finally:
            if c in self._conns:
                self._conns.remove(c)
            self.connected = bool(self._conns)
            try:
                sock.close()
            except OSError:
                pass
            log.info("Apex disconnected from tournament mode")

    # ---- events
    def _handle(self, msg):
        kind, ev = _event_type(msg)
        with self._lock:
            if kind == "Init":
                log.info("Apex LiveAPI: game %s", ev.get("gameVersion") or ev.get("game_version") or "?")
            elif kind == "MatchSetup":
                self._close_current()
                self.current = GameTally(len(self.games) + 1, str(ev.get("map") or ""),
                                         str(ev.get("serverId") or ev.get("server_id") or ""))
                log.info("Apex tournament: game %s starting on %s", self.current.number, self.current.map or "?")
            elif self.current is None:
                return
            elif kind == "PlayerKilled":
                self.current.kill(_player(ev.get("attacker")), _player(ev.get("victim")),
                                  _player(ev.get("awardedTo") or ev.get("awarded_to")))
            elif kind == "SquadEliminated":
                self.current.squad_out([_player(p) for p in ev.get("players") or []])
            elif kind == "MatchStateEnd":
                self.current.end([_player(p) for p in ev.get("winners") or []])
                self._close_current()

    def _close_current(self):
        g, self.current = self.current, None
        if not g or not g.teams:
            return
        if not g.ended:
            g.ended = time.time()
        s = g.summary()
        self.games.append(s)
        self._save()
        top = ", ".join(f"{t['place']}. {t['name']} ({t['kills']} kills)" for t in s["teams"][:3])
        log.info("Apex tournament: game %s done on %s, %s teams: %s", s["game"], s["map"] or "?", len(s["teams"]), top)

    # ---- for Settings
    def status(self):
        with self._lock:
            live = self.current.summary() if self.current else None
        return {"on": bool(self._srv), "connected": self.connected, "error": self.error,
                "events": self.events_seen,
                "last_event": datetime.datetime.fromtimestamp(self.last_event).strftime("%H:%M:%S") if self.last_event else "",
                "launch_options": launch_options(self.port), "folder": self.dir,
                "live": live, "games": self.games[-6:]}

    def clear(self):
        with self._lock:
            self.games, self.current = [], None
            self._save()
