"""Setting up an Apex lobby (team names, landing spots) against a pretend Apex that takes requests.

Checks: the lobby is read, names and spots go in and are read back, what Apex skipped is sent again, a lobby without
an admin code says so in plain words, nothing is sent during a match or without Apex, two teams can't share a spot,
the join code never reaches a file, and "@12" on the end of a team name doesn't get in the results."""
import json
import os
import struct
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import apex_check
from apex_check import Game, bad, check, wait
import apex_live
import apex_lobby

CODE = "secret-join-code"


class Lobby(Game):
    """Apex sitting in a private lobby."""

    def __init__(self, port, admin=True, skip=0, old=False, wrap=False, mute=False):
        super().__init__(port)
        self.admin, self.skip, self.old, self.wrap, self.mute = admin, skip, old, wrap, mute
        self.names, self.spots, self.asked = {}, {4: 9}, []
        threading.Thread(target=self.listen, daemon=True).start()

    def reply(self, d):
        d = {"gameMessage": d} if self.wrap else d
        data = json.dumps(d).encode()
        self.s.sendall(bytes([0x81, 0xFE]) + struct.pack(">H", len(data)) + bytes(4) + data if len(data) > 125
                       else bytes([0x81, 0x80 | len(data)]) + bytes(4) + data)

    def exact(self, n):
        b = b""
        while len(b) < n:
            x = self.s.recv(n - len(b))
            if not x:
                raise OSError
            b += x
        return b

    def listen(self):
        self.s.settimeout(None)
        try:
            while True:
                n = self.exact(2)[1] & 127
                n = struct.unpack(">H", self.exact(2))[0] if n == 126 else n
                self.took(json.loads(self.exact(n)))
        except (OSError, ValueError):
            pass

    def took(self, m):
        self.asked.append(m)
        name = next(k for k in m if k != "withAck")
        if self.mute or name.startswith("customMatch_") != self.old:
            return
        what, f = name.replace("_", "")[11:], m[name]
        self.reply({"success": True})
        if what == "GetLobbyPlayers":
            players = [{"name": "Watcher", "nucleusHash": "w"}] + [{"name": f"P{t}{i}", "teamId": t, "nucleusHash": f"{t}{i}"}
                                                                   for t in (2, 3, 4) for i in (1, 2, 3)]
            teams = [{"id": t, "name": self.names.get(t, f"Team {t}"), "spawnPoint": self.spots.get(t, -1)} for t in range(2, 22)]
            self.reply({"playerToken": CODE, "players": players, "teams": teams})
        elif what == "GetSettings":
            self.reply({"playlistName": "algs_we", "adminChat": True})
        elif not self.admin:
            self.reply({"status": "Not allowed"})
        elif self.skip:
            self.skip -= 1
        elif what == "SetTeamName":
            self.names[f["teamId"]] = f["teamName"]
        elif what == "SetSpawnPoint":
            self.spots[f["teamId"]] = f["spawnPoint"]


def main():
    port = 0
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    apex_live.SETTLE_SECONDS, apex_lobby.REPLY_SECONDS = 0.5, 1
    apex_live.program_behind = lambda addr, p: "r5apex_dx12.exe"
    folder = tempfile.mkdtemp()
    t = apex_live.ApexTournament(folder, port=port, version="test")
    t.start()
    plan = {"source": "hand", "map": "World's Edge", "teams": [{"team": 2, "name": "Elevation", "spots": {"World's Edge": 8, "Storm Point": 1}},
                                             {"team": 3, "name": "2Girls1Gibby", "spots": {"World's Edge": 1}},
                                             {"team": 4, "name": "Dudes In Paris", "spots": {}}]}
    check("the maps have the right number of spots", {m: len(v) for m, v in apex_lobby.SPOTS.items()}
          == {"World's Edge": 21, "Storm Point": 23, "E-District": 20} and all(len(set(v)) == len(v) for v in apex_lobby.SPOTS.values()))
    check("the numbers start at 1", (apex_lobby.SPOTS["World's Edge"][7], apex_lobby.SPOTS["Storm Point"][5]) == ("Thermal", "Bean"))
    r = t.lobby.read()
    check("no Apex says so", not r["ok"] and "isn't connected" in r["message"], r["message"])

    a = Lobby(port, skip=3)
    wait(lambda: t.connected)
    r = t.lobby.read()
    check("the lobby is read", r["ok"] and "9 players" in r["message"] and r["playlist"] == "algs_we", str(r["message"]))
    check("squads are there, observers aren't", r["lobby"][0]["team"] == 2 and r["lobby"][0]["players"] == ["P21", "P22", "P23"], str(r["lobby"][:1]))
    r = t.lobby.apply(plan)
    check("names and spots go in, skipped ones again", r["ok"] and a.names == {2: "Elevation", 3: "2Girls1Gibby", 4: "Dudes In Paris"}
          and (a.spots.get(2), a.spots.get(3)) == (8, 1), f"{r['message']} {a.names} {a.spots}")
    check("a spot nobody picked is cleared", a.spots[4] == -1, str(a.spots))
    n = len(a.asked)
    r = t.lobby.apply(plan)
    check("pressing it twice changes nothing", r["ok"] and all("Get" in k for m in a.asked[n:] for k in m if k != "withAck"), str(a.asked[n:]))
    check("the list is kept for next time", apex_live.ApexTournament(folder, port=port).lobby.plan == t.lobby.plan)
    dup = {"source": "hand", "map": "World's Edge", "teams": [{"team": 2, "name": "A", "spots": {"World's Edge": 8}}, {"team": 3, "name": "B", "spots": {"World's Edge": 8}}]}
    n = len(a.asked)
    r = t.lobby.apply(dup)
    check("two teams can't have one spot", not r["ok"] and "Thermal" in r["message"] and len(a.asked) == n, r["message"])
    t.lobby.apply(plan)

    p = lambda i: {"name": f"P{i}", "teamId": i, "teamName": f"Team {i} @{i + 8}"}
    a.send("matchSetup", map="mp_rr_tropic_island_mu2_landscape")
    a.send("playerKilled", attacker=p(2), victim=p(3), awardedTo=p(2))
    wait(lambda: t.current and t.current.teams)
    n = len(a.asked)
    r = t.lobby.apply(plan)
    check("nothing is sent during a match", not r["ok"] and "match is on" in r["message"] and len(a.asked) == n, r["message"])
    a.send("squadEliminated", players=[p(3)], placement=2)
    a.send("matchStateEnd", winners=[p(2)])
    wait(lambda: t.games)
    g = t.games[-1]
    check("results leave out the @ number", [x["name"] for x in g["teams"]] == ["Team 2", "Team 3"], str(g["teams"]))
    check("spots for another map are pointed out", "picked for World's Edge, but this game was on Storm Point" in g["note"], g["note"])
    kept = "".join(open(os.path.join(d, f), encoding="utf-8").read() for d, _, fs in os.walk(folder) for f in fs)
    check("the join code is never kept", "playerToken" in kept and CODE not in kept)
    a.s.close()
    wait(lambda: not t.connected)

    for label, kw in (("the other spelling works too", {"old": True}), ("wrapped answers are read", {"wrap": True})):
        t.lobby._spelling = None
        b = Lobby(port, **kw)
        wait(lambda: t.connected)
        r = t.lobby.apply(plan)
        check(label, r["ok"] and b.names.get(2) == "Elevation", r["message"])
        b.s.close()
        wait(lambda: not t.connected)
    t.lobby._spelling = None
    b = Lobby(port, admin=False)
    wait(lambda: t.connected)
    r = t.lobby.apply(plan)
    check("no admin code is said in plain words", not r["ok"] and "3 team names and 3 landing spots" in r["message"] and "Not allowed" in r["message"]
          and "admin code" in r["message"] and not r["lobby"][0]["name_ok"], r["message"])
    b.s.close()
    wait(lambda: not t.connected)
    b = Lobby(port, mute=True)
    wait(lambda: t.connected)
    r = t.lobby.read()
    check("not in a lobby is said in plain words", not r["ok"] and "private lobby" in r["message"], r["message"])
    b.s.close()
    wait(lambda: not t.connected)

    # the normal way: everything comes from the tournament page
    b = Lobby(port)
    wait(lambda: t.connected)
    auto = {"source": "verse", "teams": []}
    r = t.lobby.apply(auto)
    check("no results key is said in plain words", not r["ok"] and "results key" in r["message"], r["message"])
    page = {"ok": True, "game": 1, "map": "World's Edge", "lobbies": [
        {"id": "A", "label": "Lobby A", "teams": [{"name": "Alpha", "spots": {"World's Edge": 3, "Storm Point": 6}}, {"name": "Bravo", "spots": {}}]},
        {"id": "B", "label": "Lobby B", "teams": [{"name": "Charlie", "spots": {"World's Edge": 5}}]}]}
    t.key, t.ask = "k", lambda action: page if action == "lobby" else {}
    r = t.lobby.apply(auto)
    check("teams and spots come from the page", r["ok"] and (b.names[2], b.spots[2], b.names[3]) == ("Alpha", 3, "Bravo"), f"{r['message']} {b.names}")
    page["lobbies"][0]["teams"][0]["name"] = "Alpha Two"
    page.update(game=2, map="Storm Point")
    r = t.lobby.apply(r["plan"])
    check("a change on the page and the next map are picked up", r["ok"] and (b.names[2], b.spots[2], r["plan"]["map"]) == ("Alpha Two", 6, "Storm Point"), str(b.spots))
    r = t.lobby.apply({**r["plan"], "map": "World's Edge"})
    check("the host can pick another map for the same game", r["ok"] and b.spots[2] == 3, f"{r['message']} {b.spots}")
    page["lobbies"][1].update(game=1, map="World's Edge")
    r = t.lobby.apply({**r["plan"], "map": "Storm Point", "lobby": "B"})
    check("the other lobby has its own game and map", r["ok"] and (b.names[2], b.spots[2], r["verse"]["game"]) == ("Charlie", 5, 1), f"{r['message']} {b.names} {b.spots}")
    t.ask = lambda action: {"ok": False, "reason": "Verse answered 400"}
    n = len(b.asked)
    r = t.lobby.apply(r["plan"])
    check("if Verse can't answer nothing is changed", not r["ok"] and "400" in r["message"] and len(b.asked) == n, r["message"])
    t.stop()
    print("RESULT", "ok" if not bad else "PROBLEMS: " + ", ".join(bad))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
