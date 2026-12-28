"""Apex tournament mode against a pretend Apex and a pretend Verse. Needs neither the game nor the internet.

The pretend match follows the order a real lobby had (29 Dec 2026): players connect before matchSetup, the observer is
team 1, the winner is announced just before the last kill, and the winner is "killed" when the lobby closes.

Checks: a full game is sent by itself with the last kill and the runner-up in it, a restarted match is held and its replay takes the same number, a game that
stops with squads still alive is held, a squad that vanishes or a dropped connection holds the game, ring deaths give
nobody a point, a match stopped before anyone went out is shown but can't be sent, the raw log matches the hash that was sent, a web page is turned away, another program can't get a game sent, and the
Send button still works on a held game."""
import base64
import hashlib
import http.server
import json
import os
import socket
import struct
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import apex_live

got, bad = [], []


class Verse(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if body["action"] == "game":
            got.append(body["game"])
        out = json.dumps({"ok": True, "status": "waiting for the host", "tournament": "Test"}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a):
        pass


class Game:
    """The bit of Apex that talks to us."""

    def __init__(self, port, origin=None):
        self.s = socket.create_connection(("127.0.0.1", port), timeout=5)
        extra = f"Origin: {origin}\r\n" if origin else ""
        self.s.sendall((f"GET / HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n{extra}"
                        f"Sec-WebSocket-Key: {base64.b64encode(os.urandom(16)).decode()}\r\n"
                        "Sec-WebSocket-Version: 13\r\n\r\n").encode())
        self.answer = self.s.recv(4096).split(b"\r\n")[0].decode()

    def send(self, category, **fields):
        data = json.dumps({"timestamp": str(int(time.time())), "category": category, **fields}).encode()
        mask = os.urandom(4)
        n = len(data)
        head = bytes([0x81, 0x80 | n]) if n < 126 else bytes([0x81, 0xFE]) + struct.pack(">H", n)
        self.s.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def match(self, teams=4, out=None, end=True, winner=True):
        """Squad 2 wins. The others go out from the highest number down, each to a kill by squad 2. In a full game the
        last of them goes out just after Apex has named the winner, like in a real match."""
        def pl(t, i=1):
            return {"name": f"P{t}{i}", "teamId": t, "teamName": f"Team {t}", "nucleusHash": f"h{t}{i}"}
        losers = [t for t in range(teams + 1, 2, -1)]
        kills = [0]

        def wipe(t):
            kills[0] += 1
            self.send("playerDamaged", attacker=pl(2), victim=pl(t), weapon="R-301", damageInflicted=100)
            self.send("playerDamaged", attacker=pl(2, 2), victim=pl(t), weapon="R-301", damageInflicted=50)
            self.send("playerDamaged", attacker=pl(t), victim=pl(2), weapon="R-301", damageInflicted=t)
            self.send("playerDamaged", attacker=pl(t), victim=pl(t, 2), weapon="Frag", damageInflicted=40)   # own team
            self.send("playerDamaged", attacker={"name": "Ring"}, victim=pl(t), weapon="Ring", damageInflicted=5)
            self.send("playerKilled", attacker=pl(2), victim=pl(t), awardedTo=pl(2), weapon="R-301")
            self.send("playerStatChanged", player=pl(2), statName="kills", newValue=kills[0])
            self.send("squadEliminated", players=[pl(t), pl(t, 2)], placement=t - 1)
        self.send("init", gameVersion="test")
        self.send("playerConnected", player={"name": "Watcher", "teamId": 1, "teamName": "Spectator", "nucleusHash": "w"})
        for t in [2] + losers:
            self.send("playerConnected", player=pl(t))
        self.send("matchSetup", map="mp_rr_desertlands_hu", serverId="srv")
        full = out is None and end
        for t in losers[:-1] if full else losers if out is None else losers[:out]:
            wipe(t)
        for t in losers:
            self.send("playerKilled", attacker=pl(t), victim=pl(t), awardedTo=pl(t))     # own team: no points
        if end:
            self.send("matchStateEnd", state="WinnerDetermined", winners=[pl(2)] if winner else [])
            if full:
                wipe(losers[-1])
            self.send("gameStateChanged", state="Resolution")
            self.send("playerKilled", attacker=pl(3), victim=pl(2), awardedTo=pl(3))     # the lobby closing
            self.send("playerDamaged", attacker=pl(3), victim=pl(2), weapon="R-301", damageInflicted=100)
            self.send("squadEliminated", players=[pl(2)], placement=1)
            self.send("gameStateChanged", state="Postmatch")


def check(name, ok, detail=""):
    print(f"  {'ok ' if ok else 'BAD'} {name}" + (f" ({detail})" if detail and not ok else ""))
    if not ok:
        bad.append(name)


def wait(what, secs=6):
    end = time.time() + secs
    while time.time() < end:
        if what():
            return True
        time.sleep(0.05)
    return False


def main():
    web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Verse)
    threading.Thread(target=web.serve_forever, daemon=True).start()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    apex_live.SETTLE_SECONDS = 0.5
    t = apex_live.ApexTournament(tempfile.mkdtemp(), port=port, version="test",
                                 url=f"http://127.0.0.1:{web.server_address[1]}/")
    seen = []
    real_lookup = apex_live.program_behind
    who = ["r5apex_dx12.exe"]

    def lookup(addr, p):
        seen.append(real_lookup(addr, p))
        return who[0]
    apex_live.program_behind = lookup
    t.start()
    t.set_key("test-key")

    a = Game(port)
    check("Apex gets in", "101" in a.answer, a.answer)
    check("the program behind a connection can be found", seen and "python" in seen[0].lower(), str(seen))
    a.match()
    check("a finished game is sent by itself", wait(lambda: len(got) == 1), str(t.games))
    if got:
        places = [(x["place"], x["name"], x["kills"]) for x in got[0]["teams"]]
        check("places and kills are right", places == [(1, "Team 2", 3), (2, "Team 3", 0), (3, "Team 4", 0), (4, "Team 5", 0)], str(places))
        check("damage is added up", [x["damage"] for x in got[0]["teams"]] == [450, 0, 4, 5]     # hits on a winner already named don't count
             
              and got[0]["teams"][0]["player_damage"] == {"P21": 300, "P22": 150}, str(got[0]["teams"]))
        check("the map has its real name", got[0]["map"] == "World's Edge", got[0]["map"])
        check("the time says which time zone it's in", got[0]["started"][-6] in "+-", got[0]["started"])
        check("nothing to look at in a clean game", not got[0]["note"] and not got[0]["problem"], str(got[0]))

    a.match(out=1, end=False)               # the host stops it...
    a.match()                               # ...and plays it again
    check("only the replay is sent", wait(lambda: len(got) == 2) and not wait(lambda: len(got) > 2, 1), f"{len(got)} sent")
    check("the restarted match is held", [g.get("sent") == "held" for g in t.games] == [False, True, False], str([g.get("sent") for g in t.games]))
    check("the replay keeps the same number", [g["game"] for g in t.games] == [1, 2, 2], str([g["game"] for g in t.games]))

    a.match(out=1)                          # Apex says it ended, two losing squads still alive
    a.match(out=1, winner=False)
    wait(lambda: len(t.games) == 5)
    check("games that end early are held", [g["sent"] for g in t.games[3:]] == ["held", "held"], str(t.games[3:]))
    check("it says how many places are a guess", "3 squads still in, so places 1 to 3" in t.games[4]["problem"], t.games[4]["problem"])
    a.match(out=0, winner=False)            # stopped before anyone went out (W's lobby, 29 Dec): kept, but never sendable
    wait(lambda: len(t.games) == 6)
    v = t.games[-1]
    check("a match nobody went out of is shown, not dropped", v.get("void") and v["sent"] == "void"
          and [(x["place"], x["name"]) for x in v["teams"]] == [(0, f"Team {i}") for i in (2, 3, 4, 5)], str(v))
    check("and it can't be sent", not t.send_game(v["id"])["ok"] and len(got) == 2, str(len(got)))
    r = t.send_game(t.games[1]["id"])
    check("Send anyway sends the one that was picked", r["ok"] and wait(lambda: len(got) == 3)
          and got[2]["started"] == t.games[1]["started"] and got[2]["finished"], str(r))

    for origin, name in (("https://example.com", "a web page"), ("null", "a page with no address"),
                         ("https://127.0.0.1.example.com", "a look-alike address")):
        check(f"{name} is turned away", "403" in Game(port, origin).answer)

    n, sent = len(t.games), len(got)
    who[0] = "something.exe"
    x = Game(port)
    x.match()
    time.sleep(0.5)
    check("another program is ignored while Apex is connected", len(t.games) == n)
    a.s.close()
    wait(lambda: len(t._conns) == 1)
    x.match()
    wait(lambda: len(t.games) == n + 1)
    check("another program's game is held", len(t.games) == n + 1 and t.games[-1]["sent"] == "held"
          and "something.exe" in t.games[-1]["problem"] and len(got) == sent, str(t.games[-1:]))
    who[0] = "r5apex.exe"
    p = lambda t, i=1: {"name": f"P{t}{i}", "teamId": t, "teamName": f"Team {t}"}
    n = len(t.games)
    z = Game(port)
    z.send("matchSetup", map="m")
    for i in (2, 3, 4, 5):
        z.send("playerConnected", player=p(i))
    z.send("playerConnected", player={"name": "Observer", "teamId": 0})
    z.send("playerConnected", player={"name": "Watcher", "teamId": 1, "teamName": "Spectator"})
    z.send("playerKilled", attacker={"name": "Ring"}, victim=p(3), awardedTo={})
    z.send("squadEliminated", players=[p(3)])
    z.send("playerKilled", attacker=p(2), victim=p(4), awardedTo=p(2))
    z.send("squadEliminated", players=[p(4)])
    z.send("matchStateEnd", winners=[p(2)])
    wait(lambda: len(t.games) == n + 1)
    g = t.games[-1]
    check("a squad that left unseen holds the game", g["sent"] == "held" and "Team 5" in g["problem"], str(g))
    check("the ring and observers don't get in the results", [(x["name"], x["kills"]) for x in g["teams"]]
          == [("Team 2", 1), ("Team 4", 0), ("Team 3", 0)], str(g["teams"]))
    check("squads out in the same second are pointed out", "same second" in g["note"], str(g))
    lines = [json.loads(x)["json"] for f in os.listdir(t.dir) if f.endswith(".jsonl") for x in open(os.path.join(t.dir, f), encoding="utf-8")]
    raw = "".join(x + "\n" for x in lines[-g["events"]:]).encode()
    check("the raw log matches the hash", hashlib.sha256(raw).hexdigest() == g["log_sha256"])
    # Apex never says the match is over: the game closes by itself, and what came after the winner still counts
    n = len(t.games) - 2
    z.send("matchSetup", map="m")
    z.send("squadEliminated", players=[p(4)], placement=4)
    z.send("matchStateEnd", winners=[p(2)])
    z.send("playerKilled", attacker=p(3), victim=p(2), awardedTo=p(3))
    z.send("playerKilled", attacker=p(2), victim=p(3), awardedTo=p(2))
    z.send("playerStatChanged", player=p(2), statName="kills", newValue=2)
    z.send("squadEliminated", players=[p(3)], placement=2)
    wait(lambda: len(t.games) == n + 3)
    g = t.games[-1]
    check("a game with no closing message still ends", [(x["place"], x["name"], x["kills"]) for x in g["teams"]]
          == [(1, "Team 2", 1), (2, "Team 3", 0), (4, "Team 4", 0)], str(g["teams"]))
    check("a missing place holds the game", g["sent"] == "held" and "place 3" in g["problem"], str(g))
    check("a different kill count is pointed out", "Apex counted 2 kills for P21, we counted 1" in g["note"], g["note"])
    n = len(t.games) - 1
    z.send("matchSetup", map="m")
    z.send("squadEliminated", players=[p(3)])
    z.s.close()
    wait(lambda: t.current and t.current.problem)
    z = Game(port)
    z.send("matchStateEnd", winners=[p(2)])
    wait(lambda: len(t.games) == n + 2)
    check("a dropped connection holds the game", t.games[-1]["sent"] == "held" and "connection" in t.games[-1]["problem"], str(t.games[-1]))
    z.s.close()
    check("every sent game has its own id", len({x["id"] for x in got}) == len(got) and all(x["id"] for x in got))
    sent = len(got)
    who[0] = ""                             # Windows wouldn't say: let it in, the host still checks
    y = Game(port)
    y.match()
    check("an unknown program still counts", wait(lambda: len(got) == sent + 1), str(t.games[-1:]))
    t.stop()
    print("RESULT", "ok" if not bad else "PROBLEMS: " + ", ".join(bad))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
