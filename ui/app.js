/* Verse Platform desktop: clip library + settings. Talks to the app through window.pywebview.api */
"use strict";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
let api = null;
let S = {};               // last state from Python
let settings = {};
let clips = [];
let selecting = false;      // select mode for deleting several clips
const selected = new Set();
let lastPicked = null;      // for shift-click ranges
let order = [];             // clip ids in the order they're shown
let matches = {};           // League match details by id
const openMatches = new Set();
const closedMatches = new Set();
let ddVersion = "";         // League icon version from Riot's Data Dragon
let clipsRev = -1;
let filter = "All";
let openClipId = null;
let view = "clips";

const LENGTHS = [[15, "15s"], [30, "30s"], [60, "1m"], [90, "90s"], [120, "2m"], [180, "3m"], [300, "5m"]];
const SEG = 2;            // seconds per recorded chunk

// ---------------------------------------------------------------- helpers
function el(tag, attrs = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") e.className = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (v !== false && v != null) e.setAttribute(k, v === true ? "" : v);
  }
  for (const k of kids.flat()) if (k != null) e.append(k.nodeType ? k : document.createTextNode(k));
  return e;
}
function icon(id) {
  const s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  const u = document.createElementNS("http://www.w3.org/2000/svg", "use");
  u.setAttribute("href", "#" + id);
  s.append(u);
  return s;
}
function fmtDur(sec) {
  sec = Math.round(sec || 0);
  return `${Math.floor(sec / 60)}:${String(sec % 60).padStart(2, "0")}`;
}
function fmtBytes(b) {
  if (!b) return "0 MB";
  const gb = b / 1024 ** 3;
  return gb >= 1 ? `${gb.toFixed(gb >= 10 ? 0 : 1)} GB` : `${Math.max(1, Math.round(b / 1024 ** 2))} MB`;
}
function fmtWhen(iso) {
  const d = new Date(iso);
  if (isNaN(d)) return "";
  const today = new Date();
  const y = new Date(); y.setDate(today.getDate() - 1);
  const t = d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  if (d.toDateString() === today.toDateString()) return `Today, ${t}`;
  if (d.toDateString() === y.toDateString()) return `Yesterday, ${t}`;
  return d.toLocaleDateString([], { day: "numeric", month: "short" }) + `, ${t}`;
}
function fmtLen(sec) {
  return sec % 60 === 0 ? `${sec / 60} min` : `${sec} seconds`;
}
let toastTimer;
function toast(msg) {
  const t = $("#toast");
  t.textContent = msg;
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (t.hidden = true), 3200);
}
async function call(name, ...args) {
  try {
    return await api[name](...args);
  } catch (e) {
    console.error(name, e);
    toast("Something went wrong. Details are in the log.");
    return null;
  }
}

// ---------------------------------------------------------------- navigation
function show(v) {
  view = v;
  for (const b of $$(".rail-btn")) {
    if (b.dataset.view === v) b.setAttribute("aria-current", "page");
    else b.removeAttribute("aria-current");
  }
  for (const s of $$(".view")) s.hidden = s.id !== "view-" + v;
  if (v === "settings") loadSettings();
  if (v === "editor") renderEditor();
  if (v !== "clips" && selecting) setSelecting(false);
}

// ---------------------------------------------------------------- deck (live status + tape)
function buildTape(seconds) {
  const tape = $("#tape");
  const n = Math.max(8, Math.min(60, Math.ceil(seconds / SEG)));
  if (tape.children.length !== n) {
    tape.replaceChildren(...Array.from({ length: n }, () => el("i")));
  }
  return [...tape.children];
}
function renderDeck() {
  const deck = $("#deck");
  deck.classList.toggle("recording", !!S.capturing);
  $("#deck-title").textContent = S.title || "Verse Platform";
  const gsrc = S.capturing ? logoSrc(S.game) : "";
  const gimg = $("#deck-game-img");
  if (gimg.getAttribute("src") !== gsrc) { if (gsrc) gimg.src = gsrc; else gimg.removeAttribute("src"); }
  gimg.hidden = !gsrc;
  $("#deck-sub").textContent = S.subtitle || "";
  const hk = (S.hotkey || "alt+f10").toUpperCase().replace(/\+/g, " + ");
  $("#deck-hotkey").textContent = hk;
  for (const k of $$("[data-hotkey]")) k.textContent = hk;
  const ticks = buildTape(S.buffer_seconds || 60);
  const filled = Math.min(ticks.length, Math.round(((S.buffered_seconds || 0) / (S.buffer_seconds || 60)) * ticks.length));
  ticks.forEach((t, i) => {
    t.className = i < filled ? (S.capturing && i === filled - 1 ? "on head" : "on") : "";
  });
  const ub = $("#update-btn");
  ub.hidden = !S.update;
  if (S.update) $("#update-ver").textContent = S.update;
  $("#tape").setAttribute("aria-label", `${Math.round(S.buffered_seconds || 0)} of ${S.buffer_seconds} seconds ready to save`);
}

// ---------------------------------------------------------------- clips
function isPosted(c) {
  return !!(c.posted && c.posted.at);
}

async function loadClips() {
  const [r, m] = await Promise.all([call("list_clips"), call("list_matches")]);
  if (!r) return;
  clips = r;
  matches = Object.fromEntries((m || []).map((x) => [x.id, x]));
  if (!ddVersion && Object.keys(matches).length) loadDD();
  renderClips();
  if (view === "editor") renderEditor();
  if (openClipId) renderPlayerBar();
}
// ---------------------------------------------------------------- video editor page
let edTab = "all", edShown = 24;
function renderEditor() {
  const list = clips.filter((c) => !c.review && !c.squad && (edTab === "all" || (edTab === "added" ? c.imported : c.edited)));
  const grid = $("#ed-grid");
  grid.replaceChildren(...list.slice(0, edShown).map((c) => {
    const logo = logoSrc(c.game);
    return el("button", { class: "ed-card", type: "button", title: "Open in the editor", onclick: () => openEditor(c.id) },
      el("div", { class: "ed-thumb" },
        c.thumb_url ? el("img", { src: c.thumb_url, alt: "", loading: "lazy" }) : null,
        el("span", { class: "ed-dur" }, fmtDur(c.duration || 0)),
        c.imported ? el("span", { class: "ed-badge" }, "Added") : c.edited ? el("span", { class: "ed-badge" }, "Edit") : null),
      el("div", { class: "ed-meta" },
        logo ? el("img", { class: "ed-logo", src: logo, alt: "" }) : null,
        el("span", { class: "ed-title" }, c.title || "Clip")));
  }));
  $("#ed-empty").hidden = list.length > 0;
  $("#ed-more").hidden = list.length <= edShown;
  for (const t of $$(".ed-tab")) t.setAttribute("aria-selected", String(t.dataset.ed === edTab));
}
function renderJobs(items) {   // a progress bar for each video being brought in
  const box = $("#ed-jobs");
  box.hidden = !items.length;
  box.replaceChildren(...items.map((x) => el("div", { class: "ed-job " + x.state },
    el("span", { class: "ed-job-name" }, x.name),
    el("div", { class: "ed-job-bar" }, el("i", { style: `width:${x.state === "done" ? 100 : x.pct || 0}%` })),
    el("span", { class: "ed-job-state" }, x.state === "waiting" ? "Waiting" : x.state === "adding" ? `${x.pct || 0}%`
      : x.state === "done" ? "Added" : "Couldn't add"))));
}
function openEditor(id) {
  setQuickOpen(true);   // the editor is the clip viewer with Quick edits open
  openPlayer(id);
}
// game logos for the filter tabs and headings (ui/games), or a letter badge for games without one
const GAME_LOGOS = new Set(["apex-legends", "counter-strike-2", "dead-by-daylight", "destiny-2", "dota-2", "escape-from-tarkov", "fortnite", "gta-v", "league-of-legends", "marvel-rivals", "minecraft", "old-school-runescape", "overwatch-2", "pubg", "rainbow-six-siege", "roblox", "rust", "teamfight-tactics", "the-finals", "valorant", "world-of-warcraft"]);
// Games that share another game's logo (WoW flavours are named from the install folder)
const LOGO_ALIASES = { "tft": "teamfight-tactics", "wow-forever": "world-of-warcraft", "wow-classic": "world-of-warcraft", "wow-classic-era": "world-of-warcraft" };
function logoSrc(name) {   // the game's logo picture, or "" when we don't have one
  let slug = String(name || "").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
  slug = LOGO_ALIASES[slug] || slug;
  return GAME_LOGOS.has(slug) ? `games/${slug}.png` : "";
}
function gameLogo(name) {
  if (!name || name === "All") return null;
  let slug = name.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
  slug = LOGO_ALIASES[slug] || slug;
  if (GAME_LOGOS.has(slug)) return el("img", { class: "g-logo", src: `games/${slug}.png`, alt: "" });
  const letters = name.split(/\s+/).filter((w) => /[A-Za-z0-9]/.test(w[0])).map((w) => w[0]).join("").slice(0, 2).toUpperCase();
  return el("span", { class: "g-logo g-letter", "aria-hidden": "true" }, letters || "?");
}
function renderClips() {
  const games = [...new Set(clips.map((c) => c.game || "Other"))];
  if (filter !== "All" && !games.includes(filter)) filter = "All";
  $("#filters").replaceChildren(
    ...(games.length > 1 ? ["All", ...games] : []).map((g) =>
      el("button", { role: "tab", "aria-selected": String(g === filter), onclick: () => { filter = g; renderClips(); } }, gameLogo(g), g)
    )
  );
  const shown = clips.filter((c) => filter === "All" || (c.game || "Other") === filter);
  order = [];
  document.body.classList.toggle("selecting", selecting);
  $("#clips-empty").hidden = clips.length > 0;
  const groups = new Map();
  for (const c of shown) {
    const g = c.game || "Other";
    if (!groups.has(g)) groups.set(g, []);
    groups.get(g).push(c);
  }
  $("#clip-groups").replaceChildren(
    ...[...groups].map(([g, list]) => {
      // clips from a League match go into that match's folder card
      const byMatch = new Map(), loose = [];
      for (const c of list) {
        if (c.match && matches[c.match]) {
          if (!byMatch.has(c.match)) byMatch.set(c.match, []);
          byMatch.get(c.match).push(c);
        } else loose.push(c);
      }
      const mOrder = [...byMatch.keys()].sort((a, b) => (matches[b].started || "").localeCompare(matches[a].started || ""));
      for (const id of mOrder) byMatch.get(id).sort((a, b) => (a.created || "").localeCompare(b.created || ""));
      for (const id of mOrder) order.push(...byMatch.get(id).map((c) => c.id));
      order.push(...loose.map((c) => c.id));
      const n = byMatch.size;
      const ids = list.map((c) => c.id);
      return el("section", { class: "group" },
        el("div", { class: "group-head" }, el("h3", {}, gameLogo(g), g),
          el("span", {}, (n ? `${n} game${n > 1 ? "s" : ""} · ` : "") + `${list.length} clip${list.length > 1 ? "s" : ""}`),
          selecting ? el("button", { class: "link-btn", onclick: () => selectMany(ids) },
            ids.every((i) => selected.has(i)) ? "Unselect all" : `Select all ${list.length}`) : null),
        ...mOrder.map((id, i) => matchCard(matches[id], byMatch.get(id), i === 0)),
        loose.length && n ? el("div", { class: "loose-head" }, "Other clips") : null,
        loose.length ? el("div", { class: "grid" }, loose.map(clipCard)) : null
      );
    })
  );
}

function loadDD() {
  ddVersion = "pending";
  fetch("https://ddragon.leagueoflegends.com/api/versions.json").then((r) => r.json())
    .then((v) => { ddVersion = v[0]; renderClips(); }).catch(() => { ddVersion = ""; });
}
function fmtLen(sec) {
  return sec ? `${Math.max(1, Math.round(sec / 60))} min` : "";
}
function matchCard(m, list, latest) {
  const open = openMatches.has(m.id) || (latest && !closedMatches.has(m.id));
  const deaths = list.filter((c) => c.review), plays = list.filter((c) => !c.review);
  const icon = el("span", { class: "m-champ" }, (m.champion || "?")[0]);
  const iconUrl = m.icon_url || (m.champion_key ? "" : logoSrc(m.game || m.mode));   // sessions without a picture get the game's logo
  if (iconUrl) {
    const img = el("img", { src: iconUrl, alt: "" });
    img.onerror = () => img.remove();
    icon.append(img);
  } else if (m.champion_key && ddVersion && ddVersion !== "pending") {
    const img = el("img", { src: `https://ddragon.leagueoflegends.com/cdn/${ddVersion}/img/champion/${m.champion_key}.png`, alt: "" });
    img.onerror = () => img.remove();
    icon.append(img);
  }
  const meta = [];
  if (m.result) meta.push(el("b", { class: m.result === "Win" ? "win" : "loss" }, m.result));
  if (m.kills != null) meta.push(`${m.kills} / ${m.deaths} / ${m.assists}`);
  if (m.length) meta.push(fmtLen(m.length));
  if (m.started) meta.push(fmtWhen(m.started));
  const metaEl = el("span", { class: "m-meta" });
  meta.forEach((x, i) => { if (i) metaEl.append(" · "); metaEl.append(x); });
  const head = el("button", { class: "m-head", "aria-expanded": String(open), onclick: () => {
      if (open) { openMatches.delete(m.id); closedMatches.add(m.id); }
      else { closedMatches.delete(m.id); openMatches.add(m.id); }
      renderClips();
    } },
    icon,
    el("span", { class: "m-title" },
      el("strong", {}, m.mode || "Match", el("i", {}, m.joiner || " as "), m.champion || ""),
      metaEl),
    el("span", { class: "m-count" }, `${plays.length} clip${plays.length !== 1 ? "s" : ""}` + (deaths.length ? ` · ${deaths.length} death${deaths.length > 1 ? "s" : ""}` : "")),
    open ? null : el("span", { class: "m-thumbs" }, plays.slice(0, 4).map((c) =>
      c.thumb_url ? el("img", { src: c.thumb_url, alt: "", loading: "lazy" }) : el("span"))),
    el("span", { class: "m-chev", "aria-hidden": "true" })
  );
  const ids = list.map((c) => c.id);
  const all = ids.every((i) => selected.has(i));
  const pick = selecting ? el("button", { class: "m-sel" + (all ? " on" : ""), "aria-pressed": String(all),
    title: all ? "Unselect this game's clips" : "Select this game's clips", onclick: () => selectMany(ids) },
    el("span", { class: "tick" }), all ? "Selected" : "Select game") : null;
  return el("div", { class: "match" + (open ? " open" : "") + (all && selecting ? " picked" : "") },
    el("div", { class: "m-top" }, head, pick),
    open && m.summary ? matchSummary(m.summary, plays) : null,
    open && plays.length ? el("div", { class: "grid m-grid" }, plays.map(clipCard)) : null,
    open && m.summary && m.summary.analysis ? matchAnalysis(m.summary.analysis, m.summary.champion, m.id, m.summary.champion_key || m.champion_key) : null,
    open && deaths.length ? el("details", { class: "m-deaths" },
      el("summary", {}, `Death review · ${deaths.length}`, el("small", {}, " only on this PC, never posted unless you choose to")),
      el("div", { class: "grid m-grid" }, deaths.map(clipCard))) : null);
}
// the best auto clip of a game: the rarest moment wins
const CLIP_RANK = ["penta", "multi-kill", "team wipe", "steal", "quadra", "quad", "ace", "elder", "baron", "cashout", "triple", "teamfight", "double", "first blood", "victory", "dragon", "kill"];
function bestClip(plays) {
  const rank = (c) => {
    const t = (c.title || "").toLowerCase();
    const i = CLIP_RANK.findIndex((k) => t.includes(k));
    return c.highlight ? (i < 0 ? CLIP_RANK.length : i) : CLIP_RANK.length + 1;
  };
  return [...plays].filter((c) => !isPosted(c)).sort((a, b) => rank(a) - rank(b))[0];
}
// the lobby's average rank with its rank icon (OP.GG's medal for that tier)
function lobbyStat(r) {
  const tier = (r.lobby || "").split(" ")[0].toLowerCase();
  const src = r.lobby_image || (tier ? `https://opgg-static.akamaized.net/images/medals_new/${tier}.png` : "");
  return el("div", { class: "ms-stat ms-rank" },
    src ? el("img", { src, alt: "", onerror: (e) => e.target.remove() }) : null,
    el("div", {}, el("strong", {}, r.lobby), el("span", {}, "Lobby's average rank")));
}
// end of game numbers for a League match, vs the player's own average from past games
function matchSummary(s, plays) {
  if (s.game === "The Finals") return finalsSummary(s, plays);
  const avg = s.avg || {};
  const stat = (value, label, now, base, fmt) => {
    let vs = "", cls = "";
    if (base != null && now != null) {
      const up = now > base * 1.04, down = now < base * 0.96;
      vs = `avg ${fmt(base)}` + (up ? " \u25b2" : down ? " \u25bc" : "");
      cls = up ? "s-up" : down ? "s-down" : "";
    }
    return el("div", { class: "ms-stat" }, el("strong", {}, value), el("span", {}, label), vs ? el("small", { class: cls }, vs) : null);
  };
  const best = bestClip(plays);
  return el("div", { class: "m-summary" },
    stat(`${s.kills}/${s.deaths}/${s.assists}`, "K / D / A"),
    stat((s.cs_min || 0).toFixed(1), `CS per min (${s.cs} CS)`, s.cs_min, avg.cs_min, (v) => v.toFixed(1)),
    s.kp != null ? stat(`${Math.round(s.kp * 100)}%`, "Kill share", s.kp, avg.kp, (v) => `${Math.round(v * 100)}%`) : null,
    stat((s.vision_min || 0).toFixed(2), `Vision per min (${Math.round(s.vision || 0)})`, s.vision_min, avg.vision_min, (v) => v.toFixed(2)),
    s.real && s.real.damage != null ? stat(Number(s.real.damage).toLocaleString(), `Damage to champions (${Math.round(s.real.dpm || 0)} a min)`) : null,
    s.real && s.real.gold != null ? stat(Number(s.real.gold).toLocaleString(), `Gold earned (${Math.round(s.real.gpm || 0)} a min)`) : null,
    s.real && s.real.lobby ? lobbyStat(s.real) : null,
    best ? el("button", { class: "btn btn-primary ms-post", onclick: () => openPlayer(best.id) }, `Post ${best.title}`) : null);
}
// end of a The Finals session: your numbers vs your usual (after 3 sessions of 5+ minutes)
const FINALS_STATS = [["elims", "Eliminations", "i-target"], ["wipes", "Team wipes", "i-squad"], ["cashouts", "Cashouts", "i-vault"],
  ["steals", "Steals", "i-swap"], ["best", "Best multi kill", "i-bolt"], ["cash", "Cash earned", "i-coin"]];
function finalsSummary(s, plays) {
  const avg = s.avg || {};
  const money = (v) => "$" + Math.round(v).toLocaleString();
  const best = bestClip(plays);
  const mins = s.minutes || 0;
  return el("div", { class: "m-summary" },
    ...FINALS_STATS.map(([k, label, ic]) => {
      const now = s[k] || 0, base = avg[k];
      let vs = "", cls = "";
      if (base != null) {
        const up = now > base * 1.04, down = now < base * 0.96;
        vs = `usual ${k === "cash" ? money(base) : Number(base.toFixed(1))}` + (up ? " \u25b2" : down ? " \u25bc" : "");
        cls = up ? "s-up" : down ? "s-down" : "";
      }
      const i = icon(ic);
      i.setAttribute("class", "ms-ico" + (k === "cash" ? " gold" : ""));
      return el("div", { class: "ms-stat" }, el("strong", {}, k === "cash" ? money(now) : String(now)),
        el("span", {}, i, label), vs ? el("small", { class: cls }, vs) : null);
    }),
    el("div", { class: "ms-stat" }, el("strong", {}, mins >= 60 ? `${Math.floor(mins / 60)}h ${mins % 60}m` : `${mins} min`), el("span", {}, "Session length")),
    best ? el("button", { class: "btn btn-primary ms-post", onclick: () => openPlayer(best.id) }, `Post ${best.title}`) : null);
}
// post match analysis: a few plain sentences, CS over the game (you, your lane opponent, your usual) and CS by phase
function svgEl(tag, attrs = {}, ...kids) {
  const e = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(attrs)) if (v != null) e.setAttribute(k, v);
  for (const k of kids.flat()) if (k != null) e.append(k.nodeType ? k : document.createTextNode(k));
  return e;
}
const analysisTab = new Map();   // which tab (farming / combat / vision) is open for each match
// ---------------------------------------------------------------- the match analysis chart
// Drawn at the real pixel width of its box (redrawn when the window resizes), so text stays the same size
// however wide the window is. Smooth lines, a glow and soft fill under yours, the game's phases as bands,
// champion pictures at the end of each line, and a hover line that reads out every value at that minute.
const PHASE_BANDS = [["Lane", 0, 14], ["Mid", 14, 25], ["Late", 25, 999]];
function smoothPath(pts) {
  // monotone curve through the points (never overshoots, so CS never looks like it went down)
  const n = pts.length;
  if (n < 3) return pts.map((p, i) => `${i ? "L" : "M"}${p[0].toFixed(1)},${p[1].toFixed(1)}`).join("");
  const dx = [], dy = [], m = [], t = [];
  for (let i = 0; i < n - 1; i++) { dx[i] = pts[i + 1][0] - pts[i][0]; dy[i] = pts[i + 1][1] - pts[i][1]; m[i] = dy[i] / dx[i]; }
  t[0] = m[0]; t[n - 1] = m[n - 2];
  for (let i = 1; i < n - 1; i++) t[i] = m[i - 1] * m[i] <= 0 ? 0 : (3 * (dx[i - 1] + dx[i])) / ((2 * dx[i] + dx[i - 1]) / m[i - 1] + (dx[i] + 2 * dx[i - 1]) / m[i]);
  let d = `M${pts[0][0].toFixed(1)},${pts[0][1].toFixed(1)}`;
  for (let i = 0; i < n - 1; i++) {
    const h = dx[i] / 3;
    d += `C${(pts[i][0] + h).toFixed(1)},${(pts[i][1] + h * t[i]).toFixed(1)} ${(pts[i + 1][0] - h).toFixed(1)},${(pts[i + 1][1] - h * t[i + 1]).toFixed(1)} ${pts[i + 1][0].toFixed(1)},${pts[i + 1][1].toFixed(1)}`;
  }
  return d;
}
let chartId = 0;
function lineChart(c, deaths, keys) {
  const box = el("div", { class: "ma-chart-box" });
  const draw = () => {
    const W = Math.max(320, Math.round(box.clientWidth || 640)), H = 270, L = 40, R = 64, T = 30, B = 30;
    const id = "ch" + (++chartId);
    const lines = (c.lines || []).filter((l) => (l.pts || []).length > 1);
    const n = Math.max(2, ...lines.map((l) => l.pts.length));
    const rawTop = Math.max(5, ...lines.flatMap((l) => l.pts));
    const step = Math.pow(10, Math.floor(Math.log10(rawTop))) / 2;
    const top = Math.ceil((rawTop * 1.08) / step) * step;
    const x = (i) => L + (i / (n - 1)) * (W - L - R);
    const y = (v) => T + (1 - v / top) * (H - T - B);
    const kids = [svgEl("defs", {},
      svgEl("linearGradient", { id: id + "fill", x1: 0, y1: 0, x2: 0, y2: 1 },
        svgEl("stop", { offset: "0%", "stop-color": "#3DB5EE", "stop-opacity": ".28" }),
        svgEl("stop", { offset: "100%", "stop-color": "#3DB5EE", "stop-opacity": "0" })),
      svgEl("linearGradient", { id: id + "stroke", x1: 0, y1: 0, x2: 1, y2: 0 },
        svgEl("stop", { offset: "0%", "stop-color": "#0B7DB4" }), svgEl("stop", { offset: "100%", "stop-color": "#7CCBF3" })),
      svgEl("filter", { id: id + "glow", x: "-10%", y: "-30%", width: "120%", height: "160%" },
        svgEl("feGaussianBlur", { stdDeviation: 4, result: "b" }),
        svgEl("feMerge", {}, svgEl("feMergeNode", { in: "b" }), svgEl("feMergeNode", { in: "SourceGraphic" }))),
      svgEl("pattern", { id: id + "hatch", width: 6, height: 6, patternUnits: "userSpaceOnUse", patternTransform: "rotate(45)" },
        svgEl("line", { x1: 0, y1: 0, x2: 0, y2: 6, class: "ch-hatch" })),
      svgEl("clipPath", { id: id + "round" }, svgEl("circle", { cx: 11, cy: 11, r: 11 })))];
    // the game's phases as soft bands with a label on top
    PHASE_BANDS.forEach(([name, a, b], i) => {
      if (a > n - 1) return;
      const x1 = x(a), x2 = x(Math.min(b, n - 1));
      kids.push(svgEl("rect", { x: x1, y: T, width: Math.max(0, x2 - x1), height: H - T - B, class: i % 2 ? "ch-band alt" : "ch-band" }),
        svgEl("text", { x: (x1 + x2) / 2, y: T - 10, class: "ch-phase", "text-anchor": "middle" }, name.toUpperCase()));
    });
    if (c.weak) kids.push(svgEl("rect", { x: x(c.weak[0]), y: T, width: Math.max(2, x(c.weak[1]) - x(c.weak[0])), height: H - T - B, fill: `url(#${id}hatch)` }));
    for (let k = 0; k <= 4; k++) {
      const v = (top * k) / 4;
      kids.push(svgEl("line", { x1: L, x2: W - R, y1: y(v), y2: y(v), class: k ? "ch-grid" : "ch-axis" }),
        svgEl("text", { x: L - 10, y: y(v) + 4, class: "ch-tick", "text-anchor": "end" }, String(Math.round(v))));
    }
    const every = n > 40 ? 10 : 5;
    for (let m = 0; m < n; m += every) kids.push(svgEl("text", { x: x(m), y: H - 10, class: "ch-tick", "text-anchor": "middle" }, m ? `${m}m` : "0"));
    for (const d of deaths || []) if (d <= n - 1) kids.push(
      svgEl("line", { x1: x(d), x2: x(d), y1: T, y2: H - B, class: "ch-death" }),
      svgEl("circle", { cx: x(d), cy: H - B, r: 4, class: "ch-death-dot" }));
    // lines: others first, yours on top with a glow and a fill
    const order = [...lines].sort((p, q) => (p.style === "you") - (q.style === "you"));
    for (const l of order) {
      const pts = l.pts.map((v, i) => [x(i), y(v)]);
      const d = smoothPath(pts);
      if (l.style === "you") {
        kids.push(svgEl("path", { d: d + `L${x(l.pts.length - 1)},${y(0)}L${x(0)},${y(0)}Z`, fill: `url(#${id}fill)` }),
          svgEl("path", { d, class: "ch-you", stroke: `url(#${id}stroke)`, filter: `url(#${id}glow)` }));
      } else kids.push(svgEl("path", { d, class: "ch-" + l.style }));
    }
    // the end of each line: a dot, its value and the champion's picture
    const ends = lines.map((l) => ({ l, v: l.pts[l.pts.length - 1], i: l.pts.length - 1 })).sort((p, q) => q.v - p.v);
    let lastY = -99;
    for (const e of ends) {
      const ex = x(e.i), ey = y(e.v);
      const ly = Math.max(ey, lastY + 26); lastY = ly;
      kids.push(svgEl("circle", { cx: ex, cy: ey, r: e.l.style === "you" ? 5 : 4, class: "ch-end " + e.l.style }));
      const key = (keys || {})[e.l.style];
      const url = key && ddVersion && ddVersion !== "pending" ? `https://ddragon.leagueoflegends.com/cdn/${ddVersion}/img/champion/${key}.png` : "";
      const g = svgEl("g", { transform: `translate(${ex + 10},${ly - 11})` });
      if (url) g.append(svgEl("image", { href: url, width: 22, height: 22, "clip-path": `url(#${id}round)` }), svgEl("circle", { cx: 11, cy: 11, r: 11, class: "ch-ring " + e.l.style }));
      g.append(svgEl("text", { x: url ? 27 : 0, y: 15, class: "ch-endval " + e.l.style }, String(Math.round(e.v))));
      kids.push(g);
    }
    // hover: a line and a little card with every value at that minute
    const hover = svgEl("g", { class: "ch-hover", style: "display:none" });
    const hLine = svgEl("line", { y1: T, y2: H - B, class: "ch-hline" });
    const hBox = svgEl("rect", { rx: 8, class: "ch-hbox" });
    const hText = svgEl("text", { class: "ch-htext" });
    const hDots = lines.map((l) => svgEl("circle", { r: 4, class: "ch-hdot " + l.style }));
    hover.append(hLine, ...hDots, hBox, hText);
    kids.push(hover);
    const hit = svgEl("rect", { x: L, y: T, width: W - L - R, height: H - T - B, fill: "transparent" });
    hit.addEventListener("mousemove", (ev) => {
      const r = svg.getBoundingClientRect();
      const i = Math.max(0, Math.min(n - 1, Math.round(((ev.clientX - r.left - L) / (W - L - R)) * (n - 1))));
      hover.style.display = "";
      hLine.setAttribute("x1", x(i)); hLine.setAttribute("x2", x(i));
      lines.forEach((l, k) => {
        const v = l.pts[Math.min(i, l.pts.length - 1)];
        hDots[k].setAttribute("cx", x(Math.min(i, l.pts.length - 1))); hDots[k].setAttribute("cy", y(v));
      });
      hText.replaceChildren(svgEl("tspan", { x: 0, dy: 0, class: "ch-hmin" }, `${i} min`),
        ...lines.map((l) => svgEl("tspan", { x: 0, dy: 17, class: "ch-hrow " + l.style }, `${l.name}: ${Math.round(l.pts[Math.min(i, l.pts.length - 1)])}`)));
      const bw = 18 + Math.max(60, ...lines.map((l) => (l.name.length + 6) * 7)), bh = 26 + lines.length * 17;
      const bx = x(i) + 12 + bw > W - R ? x(i) - 12 - bw : x(i) + 12, by = T + 6;
      hBox.setAttribute("x", bx); hBox.setAttribute("y", by); hBox.setAttribute("width", bw); hBox.setAttribute("height", bh);
      hText.setAttribute("transform", `translate(${bx + 10},${by + 18})`);
    });
    hit.addEventListener("mouseleave", () => { hover.style.display = "none"; });
    kids.push(hit);
    const svg = svgEl("svg", { width: W, height: H, viewBox: `0 0 ${W} ${H}`, class: "ma-chart", role: "img",
      "aria-label": c.chart + ": " + lines.map((l) => `${l.name} ${Math.round(l.pts[l.pts.length - 1])}`).join(", ") }, kids);
    box.replaceChildren(svg);
  };
  let lastW = 0;
  new ResizeObserver(() => { if (Math.abs(box.clientWidth - lastW) > 4) { lastW = box.clientWidth; draw(); } }).observe(box);
  requestAnimationFrame(draw);
  return box;
}
function gauge(score) {
  // a 240 degree arc like a speedo, filled to the score
  const r = 42, cx = 50, cy = 52, start = 150, sweep = 240;
  const pt = (deg) => [cx + r * Math.cos((deg * Math.PI) / 180), cy + r * Math.sin((deg * Math.PI) / 180)];
  const arc = (from, to) => {
    const [x1, y1] = pt(from), [x2, y2] = pt(to);
    return `M${x1.toFixed(2)},${y1.toFixed(2)}A${r},${r} 0 ${to - from > 180 ? 1 : 0} 1 ${x2.toFixed(2)},${y2.toFixed(2)}`;
  };
  const cls = score < 35 ? "g-poor" : score < 55 ? "g-fair" : "g-good";
  return svgEl("svg", { viewBox: "0 0 100 92", class: "ma-gauge", "aria-hidden": "true" },
    svgEl("path", { d: arc(start, start + sweep), class: "g-track" }),
    svgEl("path", { d: arc(start, start + Math.max(1, (sweep * score) / 100)), class: "g-fill " + cls }),
    svgEl("text", { x: 50, y: 60, "text-anchor": "middle", class: "g-num" }, String(score)));
}
function withNumbers(text) {
  // the numbers in a tip stand out, like "4.0 CS a minute"
  const out = [];
  let last = 0;
  for (const m of text.matchAll(/\d(?:[\d.,:]*\d)?%?/g)) {
    out.push(text.slice(last, m.index), el("b", {}, m[0]));
    last = m.index + m[0].length;
  }
  out.push(text.slice(last));
  return out;
}
function fmtBar(v, f) {
  return v == null ? "" : f === "%" ? `${v}%` : f === "2" ? v.toFixed(2) : f === "1" ? Number(v).toFixed(1) : String(v);
}
// small pictures: a champion from Riot's Data Dragon, a rank crest from OP.GG
function champPic(key, cls = "pic") {
  if (!key || !ddVersion || ddVersion === "pending") return null;
  return el("img", { class: cls, alt: "", src: `https://ddragon.leagueoflegends.com/cdn/${ddVersion}/img/champion/${key}.png`,
    onerror: (e) => e.target.remove() });
}
function rankPic(tier, cls = "pic") {
  const t = String(tier || "").split(" ")[0].toLowerCase();
  if (!t || t === "all") return null;
  return el("img", { class: cls + " crest", alt: "", src: `https://opgg-static.akamaized.net/images/medals_new/${t}.png`, onerror: (e) => e.target.remove() });
}
const analysisOpen = new Set();   // matches whose analysis is open (closed by default)
function oppKey(a) {
  // the lane opponent's Data Dragon name; older games only kept the display name ("Kai'Sa" -> "Kaisa")
  if (a.opp_key) return a.opp_key;
  const n = (a.opp_name || "").replace(/[^A-Za-z0-9]/g, "");
  const odd = { KaiSa: "Kaisa", KhaZix: "Khazix", ChoGath: "Chogath", VelKoz: "Velkoz", LeBlanc: "Leblanc", BelVeth: "Belveth",
    Wukong: "MonkeyKing", RenataGlasc: "Renata", NunuWillump: "Nunu", KogMaw: "KogMaw", RekSai: "RekSai" };
  return odd[n] || n;
}
function matchAnalysis(a, champ, id, champKey) {
  if (!a.cats) return null;    // from an older version of the app
  if (!analysisOpen.has(id)) {
    // closed: one row with the three scores, click to open
    const chip = (k) => {
      const sc = a.cats[k].score;
      return el("span", { class: "mac-chip " + (sc < 35 ? "g-poor" : sc < 55 ? "g-fair" : "g-good") },
        el("b", {}, String(sc)), a.cats[k].title);
    };
    return el("button", { class: "m-analysis-closed", "aria-expanded": "false",
        onclick: () => { analysisOpen.add(id); renderClips(); } },
      el("span", { class: "mac-title" }, "Match analysis"),
      el("span", { class: "mac-chips" }, ["farming", "combat", "vision"].map(chip)),
      el("span", { class: "mac-open" }, "Show", el("span", { class: "mac-chev", "aria-hidden": "true" })));
  }
  const keys = ["farming", "combat", "vision"];
  const tab = analysisTab.get(id) || "farming";
  const c = a.cats[tab];
  const bars = c.bars || [];
  const h = c.headline;
  const okey = oppKey(a);
  const legend = el("div", { class: "ma-legend" }, (c.lines || []).filter((l) => (l.pts || []).length > 1)
    .map((l) => el("span", { class: "lg-" + l.style },
      tab === "farming" && l.style === "you" ? champPic(champKey, "lg-pic") : tab === "farming" && l.style === "opp" ? champPic(okey, "lg-pic") : null,
      l.style === "you" && tab === "farming" && champ ? `You (${champ})` : l.name)),
    tab === "combat" && (a.deaths || []).length ? el("span", { class: "lg-death" }, "Your deaths") : null,
    c.weak ? el("span", { class: "lg-weak" }, "Where it dropped") : null);
  return el("section", { class: "m-analysis", "aria-label": "Match analysis" },
    el("div", { class: "ma-head" },
      el("h4", {}, "Match analysis"),
      el("span", { class: "ma-vs" }, "Compared with ",
        c.vs === a.opp_name && okey ? champPic(okey, "vs-pic") : null,
        el("b", {}, c.vs_rank ? `${c.vs} and ${c.vs_rank} players` : c.vs)),

      a.rank ? el("span", { class: "ma-rank" },
        a.rank.image ? el("img", { src: a.rank.image, alt: "", onerror: (e) => e.target.remove() }) : null,
        a.rank.text, a.rank.lp != null ? el("small", {}, ` ${a.rank.lp} LP`) : null) : null,
      el("div", { class: "ma-tabs", role: "tablist" }, keys.map((k) => el("button", {
        role: "tab", "aria-selected": String(k === tab), class: k === tab ? "on" : "",
        onclick: () => { analysisTab.set(id, k); renderClips(); } }, a.cats[k].title))),
      el("button", { class: "ma-close", "aria-label": "Hide match analysis", title: "Hide",
        onclick: () => { analysisOpen.delete(id); renderClips(); } }, "Hide", el("span", { class: "mac-chev up", "aria-hidden": "true" }))),
    el("div", { class: "ma-body" },
      el("div", { class: "ma-score" },
        el("div", { class: "ma-score-top" },
          champ ? el("div", { class: "ma-champ" }, champPic(champKey, "ma-champ-pic"), el("span", {}, champ)) : null,
          gauge(c.score), el("strong", {}, c.title), el("span", {}, c.rating)),
        bars.map((b) => {
          const worse = b.usual != null && (b.lower ? b.you > b.usual : b.you < b.usual * 0.92);
          // each bar on its own scale: a bit past the bigger of yours and your usual (deaths: out of 10)
          const maxV = b.lower ? Math.max(10, b.you) : Math.max(0.01, b.you || 0, b.usual || 0) * 1.25;
          return el("div", { class: "ma-bar" },
            el("div", { class: "mb-row" },
              el("span", { class: "mb-name" },
                b.icon === "rank" ? rankPic(b.tier || (a.rank && a.rank.tier)) : b.icon === "champ" ? champPic(champKey) : null, b.name),
              el("b", {}, fmtBar(b.you, b.fmt) + (b.usual != null ? ` / ${fmtBar(b.usual, b.fmt)}` : ""))),
            el("span", { class: "ph-bar" },
              el("i", { class: worse ? "ph-down" : "", style: `width:${Math.min(100, ((b.you || 0) / maxV) * 100)}%` }),
              b.usual != null ? el("b", { style: `left:${(b.usual / maxV) * 100}%`, title: "Your usual" }) : null));
        })),
      el("div", { class: "ma-main" },
        el("h5", {}, c.title + " performance"),
        el("p", { class: "ma-headline" }, h ? withNumbers(h.text) : "Nothing stood out here this game."),
        lineChart(c, tab === "combat" ? a.deaths : null, tab === "farming" ? { you: champKey, opp: okey } : {}), legend,
        (a.tips || []).filter((t) => t.cat === tab && t !== h).length
          ? el("ul", { class: "ma-tips" }, a.tips.filter((t) => t.cat === tab && t.text !== (h && h.text))
            .map((t) => el("li", { class: "t-" + t.kind }, withNumbers(t.text)))) : null)));
}
function clipCard(c) {
  const posted = isPosted(c);
  const on = selected.has(c.id);
  return el("div", { class: "clip-wrap" + (on ? " sel" : "") },
    el("button", { class: "clip", onclick: (e) => (selecting ? pickClip(c.id, e.shiftKey) : openPlayer(c.id)),
        "aria-label": `${c.title}, ${fmtDur(c.duration)}`, "aria-pressed": selecting ? String(on) : null },
      el("div", { class: "clip-thumb" },
        c.thumb_url ? el("img", { src: c.thumb_url, alt: "", loading: "lazy" }) : null,
        el("span", { class: "ups" },
          c.highlight && !posted && !c.review && !c.squad && !c.edited ? el("span", { class: "up auto" }, "Auto") : null,
          c.edited ? el("span", { class: "up auto" }, "Edit") : null,
          c.recap ? el("span", { class: "up auto" }, "Recap") : null,
          c.vertical ? el("span", { class: "up auto" }, "9:16") : null,
          c.squad_combo ? el("span", { class: "up squad" }, "Squad POV") : c.squad ? el("span", { class: "up squad" }, "Squad") : null,
          posted ? el("span", { class: "up uploaded" }, icon("i-check"), "Posted") : null),
        el("span", { class: "dur" }, fmtDur(c.duration))
      ),
      el("div", { class: "clip-name" }, c.title),
      el("div", { class: "clip-when" }, c.match ? (c.highlight ? "Auto clip" : "Saved with your shortcut") : fmtWhen(c.created))
    ),
    el("button", { class: "c-check", "aria-label": on ? `Unselect ${c.title}` : `Select ${c.title}`, title: "Select",
      onclick: (e) => pickClip(c.id, e.shiftKey) }, el("span", { class: "tick" })),
    selecting ? null : el("button", { class: "c-del", "aria-label": `Delete ${c.title}`, title: "Delete",
      onclick: () => confirmDelete([c.id]) }, icon("i-trash")),
    selecting ? null : el("button", { class: "c-star" + (c.starred ? " on" : ""), "aria-pressed": String(!!c.starred),
      "aria-label": c.starred ? `Unstar ${c.title}` : `Star ${c.title}`, title: c.starred ? "Starred: never cleaned up" : "Star",
      onclick: async () => { await call("set_star", c.id, !c.starred); loadClips(); } }, icon("i-star"))
  );
}

// ---------------------------------------------------------------- selecting and deleting
function setSelecting(on) {
  selecting = on;
  if (!on) { selected.clear(); lastPicked = null; }
  renderSelectBar();
  renderClips();
}
function renderSelectBar() {
  $("#select-bar").hidden = !selecting;
  $("#select-btn").classList.toggle("on", selecting);
  $("#select-count").textContent = selected.size ? `${selected.size} selected` : "Pick clips to delete";
  $("#select-delete").disabled = !selected.size;
  const all = order.length && order.every((i) => selected.has(i));
  $("#select-all").textContent = all ? "Unselect all" : "Select all";
}
function pickClip(id, range) {
  if (!selecting) selecting = true;
  if (range && lastPicked && order.includes(lastPicked)) {
    const a = order.indexOf(lastPicked), b = order.indexOf(id);
    for (const i of order.slice(Math.min(a, b), Math.max(a, b) + 1)) selected.add(i);
  } else if (selected.has(id)) selected.delete(id);
  else selected.add(id);
  lastPicked = id;
  renderSelectBar();
  renderClips();
}
function selectMany(ids) {
  selecting = true;
  const all = ids.every((i) => selected.has(i));
  for (const i of ids) all ? selected.delete(i) : selected.add(i);
  renderSelectBar();
  renderClips();
}
function askConfirm(title, text, yes) {
  return new Promise((resolve) => {
    const box = $("#confirm");
    $("#confirm-title").textContent = title;
    $("#confirm-text").textContent = text;
    $("#confirm-yes").lastChild.textContent = yes;
    box.hidden = false;
    const done = (v) => { box.hidden = true; box.onclick = null; window.removeEventListener("keydown", key, true); resolve(v); };
    const key = (e) => {
      if (e.key === "Escape") { e.stopPropagation(); done(false); }
      if (e.key === "Enter") { e.stopPropagation(); e.preventDefault(); done(true); }
    };
    window.addEventListener("keydown", key, true);
    $("#confirm-yes").onclick = () => done(true);
    $("#confirm-no").onclick = () => done(false);
    box.onclick = (e) => { if (e.target === box) done(false); };
    $("#confirm-yes").focus();
  });
}
async function confirmDelete(ids) {
  ids = ids.filter((i) => clips.some((c) => c.id === i));
  if (!ids.length) return;
  const list = clips.filter((c) => ids.includes(c.id));
  const n = ids.length;
  const posted = list.filter(isPosted).length;
  const title = n === 1 ? `Delete "${list[0].title}"?` : `Delete ${n} clips?`;
  let text = `${n === 1 ? "It goes" : "They go"} to your Recycle Bin, so you can get ${n === 1 ? "it" : "them"} back from there if you change your mind.`;
  if (posted) text += ` ${posted === n ? (n === 1 ? "It's" : "They're") : `${posted} of them ${posted === 1 ? "is" : "are"}`} already posted on Verse and will stay there.`;
  if (!(await askConfirm(title, text, n === 1 ? "Delete" : `Delete ${n} clips`))) return;
  if (openClipId && ids.includes(openClipId)) closePlayer();
  const r = await call("delete_clips", ids);
  if (r) {
    let msg = r.deleted === 1 ? "Clip moved to the Recycle Bin" : `${r.deleted} clips moved to the Recycle Bin`;
    if (r.failed) msg += `. ${r.failed} couldn't be deleted because ${r.failed === 1 ? "it's" : "they're"} open in another app`;
    toast(msg);
  }
  for (const i of ids) selected.delete(i);
  if (selecting) setSelecting(false);
  await loadClips();
}

// ---------------------------------------------------------------- preview, trim, publish
let trim = { start: 0, end: 0, dur: 0 };
const MAX_POST = () => S.max_post_seconds || 60;

function openPlayer(id) {
  const c = clips.find((x) => x.id === id);
  if (!c) return;
  openClipId = id;
  $("#player-title").value = c.title;
  const pg = $("#player-game"), psrc = logoSrc(c.game);
  pg.hidden = !psrc;
  if (psrc) pg.src = psrc;
  const track = $("#trim-track");
  track.style.backgroundImage = "";
  track.classList.remove("has-strip");
  if (c.strip_url) {
    const im = new Image();
    im.onload = () => { if (openClipId === id) { track.style.backgroundImage = `url("${c.strip_url}")`; track.classList.add("has-strip"); } };
    im.src = c.strip_url;
  }
  wave = null;
  drawWave();
  if (c.wave_url) fetch(c.wave_url).then((r) => r.json()).then((w) => { if (openClipId === id) { wave = w; drawWave(); } }).catch(() => {});
  const v = $("#player-video");
  v.src = c.video_url;
  $("#player").hidden = false;
  setupTrim(c.duration || 0);
  v.addEventListener("loadedmetadata", () => {
    if (isFinite(v.duration) && Math.abs(v.duration - trim.dur) > 0.5) setupTrim(v.duration);
  }, { once: true });
  v.play().catch(() => {});
  renderPlayerBar();
  $("#player-star").setAttribute("aria-pressed", String(!!c.starred));
  // auto highlights know when the kill was: slow-mo starts out around it and the highlight card goes on there
  moment = c.highlight && c.moment_from_end != null && c.duration ? Math.max(0, c.duration - c.moment_from_end) : null;
  words = wordDrafts.get(id) || [];      // words typed earlier come back if you closed the clip before making it
  wordDrafts.set(id, words);
  wordSel = null;
  renderWords(true);
  $("#quick-shape").value = "";
  layoutStage();
  look = freshLook();   // every clip starts untouched
  lookOpen = lookOpenSaved();
  lookTab = "slowmo";
  call("quick_edit_options", id).then((o) => { if (o && o.luma && openClipId === id) { lookLuma = o.luma; applyLook(); } });
  renderMoment();
  loadCards(id);
  $("#remove-voice").checked = false;
  $("#voice-row").hidden = true;
  call("clip_tracks", id).then((n) => { if (openClipId === id) $("#voice-row").hidden = !(n >= 2); });
}
let moment = null;   // when the kill was in an auto highlight, seconds in (null for other clips)
function quickOpen() { return true; }   // the editing tools always show under the clip now
function setQuickOpen() { renderMoment(); }
function lookOpenSaved() {   // the Slow-mo, colour and fades panel starts open unless it was closed before
  try { return localStorage.getItem("lookOpen") !== "0"; } catch (e) { return true; }
}
function renderMoment() {
  const open = quickOpen();
  $("#quick").hidden = !open;
  $("#player").classList.toggle("quick-open", open);
  applyLook();
  renderSlowSpan();
}
const QUICK = { make: {} };
// ---- colour and fades for the next edit. The lists (controls, looks, fades) come from the app (finishes.py),
// so the panel draws itself from them.
let OPT = null;
// preset: the look chip picked (null = none or the sliders were moved by hand). strength only scales a preset;
// values are the sliders as set by hand. slow*: the slow part around the big moment.
const freshLook = () => ({ preset: null, own: false, values: {}, strength: 1, fadeIn: 0, fadeOut: 0, fadeColor: "black", soundIn: 0, soundOut: 0,
  slowOn: false, slowFrom: null, slowTo: null, slowSpeed: OPT ? OPT.slow.speed : 0.5, zoom: true });
let look = freshLook();
let lookOpen = true;
let lookTab = "slowmo";
let lookLuma = "601";   // how the open clip stores its colours (asked from the app when a clip opens)
const POS_LABEL = { auto: "Best spot", top: "Top", middle: "Middle", bottom: "Bottom", custom: "Where you put them" };
const isFx = (k) => !!OPT && OPT.effects.some((c) => c.key === k);
const sliders = () => (OPT ? [...OPT.controls, ...OPT.effects] : []);
function lookFx() {   // the effects on now: the picked look's own (at its strength), or the sliders
  if (!OPT) return {};
  const l = look.preset && OPT.looks.find((x) => x.key === look.preset), src = l ? l.fx || {} : look.preset ? {} : look.values;
  const s = l ? Math.min(1, look.strength) : 1, out = {};
  for (const c of OPT.effects) if ((src[c.key] || 0) * s > 0.004) out[c.key] = Math.round(src[c.key] * s * 1000) / 1000;
  if (out.glow && src.glow_tint) out.glow_tint = src.glow_tint;
  return out;
}
const colourOnly = (v) => Object.fromEntries(Object.entries(v).filter(([k]) => !isFx(k)));
function offDefault(values) {   // only the controls moved off their resting value
  const out = {};
  for (const c of sliders()) {
    const v = values[c.key];
    if (v != null && Math.abs(v - c.default) > 0.004) out[c.key] = Math.round(v * 1000) / 1000;
  }
  return out;
}
function shownValues() {   // what the sliders show: the preset at its strength, or the sliders as set by hand
  if (!look.preset || !OPT) return { ...look.values };
  const lk = OPT.looks.find((x) => x.key === look.preset), out = {};
  for (const c of OPT.controls) {
    if (!lk || lk.values[c.key] == null) continue;
    out[c.key] = Math.min(c.max, Math.max(c.min, c.default + (lk.values[c.key] - c.default) * look.strength));
  }
  return out;
}
function lookValues() {   // what the edit gets (same sum as finishes.with_strength for a preset)
  return offDefault(shownValues());
}
function lookFade() {
  return { in: Math.round(look.fadeIn * 100) / 100, out: Math.round(look.fadeOut * 100) / 100, color: look.fadeColor };
}
// The same sums as finishes.colour_matrix, so the video shows what the edit will look like
function colourMatrix(v) {
  const b = v.brightness || 0, k = v.contrast == null ? 1 : v.contrast, s = v.saturation == null ? 1 : v.saturation, w = v.warmth || 0;
  const L = (OPT && OPT.lumas && OPT.lumas[lookLuma]) || [0.299, 0.587, 0.114];
  let add = 0;
  if (v.brightness != null || v.contrast != null) add = (111 - 112 * k + Math.floor((Math.trunc(100 * b + 100 + 1e-9) * 511) / 200) - 255) / 219;
  const nudge = v.saturation != null && OPT && OPT.sat_nudge ? OPT.sat_nudge[lookLuma] || OPT.sat_nudge["601"] : [0, 0, 0];
  let g = [1 + 0.16 * w, 1, 1 - 0.16 * w];
  const n = 0.2126 * g[0] + 0.7152 * g[1] + 0.0722 * g[2];
  g = g.map((x) => x / n);
  return g.map((gain, i) => [...L.map((l, j) => ((i === j ? s : 0) + (k - s) * l) * gain), (add + nudge[i]) * gain]);
}
const secs = (x) => (x > 0 ? `${x.toFixed(1)}s` : "Off");
function renderFadeRamps() {   // the fades drawn on the trim bar, at the two handles
  const show = quickOpen() && OPT;
  for (const [id, len, at] of [["#trim-fade-in", look.fadeIn, trim.start], ["#trim-fade-out", look.fadeOut, trim.end]]) {
    const e = $(id);
    const part = Math.min(len, (trim.end - trim.start) / 3);
    e.hidden = !(show && part > 0);
    if (e.hidden) continue;
    e.style.width = (part / trim.dur) * 100 + "%";
    e.style.left = ((id === "#trim-fade-in" ? at : at - part) / trim.dur) * 100 + "%";
    e.classList.toggle("white", look.fadeColor === "white");
    e.title = `${id === "#trim-fade-in" ? "Fade in" : "Fade out"}: ${part.toFixed(1)}s`;
  }
}
// the slow part: picked by the player (drag it on the trim bar, or Starts here / Ends here), else around the kill of an auto highlight
function fmtTenths(t) {   // 0:04.2
  const m = Math.floor(t / 60), sec = t - m * 60;
  return `${m}:${sec < 10 ? "0" : ""}${sec.toFixed(1)}`;
}
const SLOW_MIN = 0.3, SLOW_MAX = 10;
function parseTime(text) {   // "4.2", "0:04.2", "1:05" -> seconds, or null
  const t = String(text || "").trim().replace(",", ".").replace(/s$/i, "");
  const m = t.match(/^(?:(\d+):)?(\d+(?:\.\d*)?|\.\d+)$/);
  return m ? (m[1] ? Number(m[1]) * 60 : 0) + Number(m[2]) : null;
}
function slowSpan() {
  if (look.slowFrom != null && look.slowTo != null) return [look.slowFrom, look.slowTo];
  if (moment == null || !OPT) return null;
  const span = [Math.max(0, moment - OPT.slow.before), Math.min(trim.dur || moment + OPT.slow.after, moment + OPT.slow.after)];
  return span[1] - span[0] >= SLOW_MIN ? span : null;   // a moment past the end of the clip gives no default
}
function setSlow(a, b) {
  a = Math.max(0, a); b = Math.min(trim.dur, b);
  if (b - a < SLOW_MIN) b = Math.min(trim.dur, a + SLOW_MIN), a = Math.max(0, b - SLOW_MIN);
  if (b - a > SLOW_MAX) b = a + SLOW_MAX;
  look.slowFrom = Math.round(a * 10) / 10;
  look.slowTo = Math.round(b * 10) / 10;
  applyLook();
}
function typedSlow(k, box) {   // a time typed into the Starts or Ends box
  const t = parseTime(box.value), span = slowSpan();
  if (t == null || t < 0 || t > trim.dur + 0.05) {
    box.classList.add("bad");
    return toast(t == null ? "Type a time like 4.2 or 0:04.2" : `That's past the end of the clip (${fmtTenths(trim.dur)})`);
  }
  if (k === "from") setSlow(t, span && span[1] > t + SLOW_MIN ? span[1] : t + 1.6);
  else setSlow(span && span[0] < t - SLOW_MIN ? span[0] : Math.max(0, t - 1.6), t);
  $("#player-video").currentTime = Math.max(0, slowSpan()[0] - 0.5);   // jump there to watch it
}
function setupSlowDrag() {   // drag the striped part to move it, or its ends to make it longer or shorter
  const e = $("#trim-slow"), track = $("#trim-track");
  let from = null;
  e.addEventListener("pointerdown", (ev) => {
    const span = slowSpan();
    if (!span) return;
    const end = ev.target.classList.contains("slow-grip") ? ev.target.dataset.end : "move";
    from = { x: ev.clientX, a: span[0], b: span[1], end, w: track.getBoundingClientRect().width };
    e.setPointerCapture(ev.pointerId);
    e.classList.add("dragging");
    ev.preventDefault();
    ev.stopPropagation();
  });
  e.addEventListener("pointermove", (ev) => {
    if (!from || (!from.moved && Math.abs(ev.clientX - from.x) < CLICK_PX)) return;
    from.moved = true;
    const d = ((ev.clientX - from.x) / from.w) * trim.dur;
    if (from.end === "a") setSlow(Math.min(from.a + d, from.b - SLOW_MIN), from.b);
    else if (from.end === "b") setSlow(from.a, Math.max(from.b + d, from.a + SLOW_MIN));
    else {
      const len = from.b - from.a, a = Math.min(trim.dur - len, Math.max(0, from.a + d));
      setSlow(a, a + len);
    }
  });
  const up = () => {
    if (!from) return;
    const { moved, x } = from;
    from = null;
    e.classList.remove("dragging");
    if (!moved) return scrubTo(x);
    const span = slowSpan();
    if (span) $("#player-video").currentTime = Math.max(0, span[0] - 0.5);   // jump to just before it to watch
  };
  e.addEventListener("pointerup", up);
  e.addEventListener("pointercancel", up);
}
function renderSlowSpan() {   // the slow part drawn on the trim bar
  const e = $("#trim-slow");
  if (!e) return;
  const span = OPT && look.slowOn ? slowSpan() : null;
  e.hidden = !span;
  if (e.hidden) return;
  const a = Math.max(trim.start, span[0]), b = Math.min(trim.end, span[1]);
  e.classList.toggle("outside", b <= a);
  e.style.left = (span[0] / trim.dur) * 100 + "%";
  e.style.width = ((span[1] - span[0]) / trim.dur) * 100 + "%";
  e.title = `Slow-mo: ${(b - a).toFixed(1)}s of the clip at ${Math.round(look.slowSpeed * 100)}% speed`;
}
function applyLook(show = true) {
  const v = lookValues(), on = Object.keys(colourOnly(v)).length > 0, shown = shownValues();
  const fit = applyLut(show, v);
  shownFx = show ? lookFx() : {};
  drawVignette();
  drawGrain(true);
  $("#look-matrix").setAttribute("values",
    (fit || colourMatrix(v)).map((r) => `${r[0]} ${r[1]} ${r[2]} 0 ${r[3]}`).join(" ") + " 0 0 0 1 0");
  $("#player-video").classList.toggle("look-on", (on && show) || !!fit);   // .lut-on wins over it outside full screen
  const fadeOn = look.fadeIn > 0 || look.fadeOut > 0;
  $("#look").hidden = !OPT;   // always beside the video
  $("#vert-bg").style.filter = !lutShown && ((on && show) || fit) ? "url(#look-filter)" : "";
  $("#stage").classList.toggle("with-look", !$("#look").hidden);
  renderFadeRamps();
  renderSlowSpan();
  updatePlayhead();
  renderCaption();
  if (!OPT) return;
  $("#looks-browser").hidden = !browsing;
  for (const tab of $$("#look-in .look-tab")) tab.setAttribute("aria-selected", String(tab.dataset.tab === lookTab));
  for (const page of $$("#look-in .look-page")) page.hidden = page.dataset.tab !== lookTab;
  $("#look-reset").hidden = lookTab === "words";
  for (const c of sliders()) {
    const val = shown[c.key] == null ? c.default : shown[c.key];
    const r = $(`#look-in input[data-key="${c.key}"]`);
    if (r && Math.abs(Number(r.value) - val) > 1e-6) r.value = val;
    const o = $(`#look-in output[data-key="${c.key}"]`);
    if (o) o.textContent = (val > c.default ? "+" : "") + Math.round((val - c.default) * 100);
  }
  // A preset shows only its strength; the sliders are for making your own
  $("#look-own").hidden = !look.own;
  $("#look-save-btn").hidden = !look.own;
  for (const b of $$(".look-tile.own")) b.classList.toggle("on", look.own && !myLooks.some((m) => sameValues(offDefault(look.values), m.values)));
  if (!look.own) savingLook = false;
  const sRow = $("#look-strength-row"), hasLook = !!look.preset && look.preset !== "original";
  sRow.hidden = !hasLook;
  $("#look-strength").disabled = !hasLook;
  $("#look-strength").max = lutOf() ? 1 : OPT.strength.max;   // a table look stops at 100%, past it colours flip
  if (Number($("#look-strength").value) !== look.strength) $("#look-strength").value = look.strength;
  $("#look-strength-out").textContent = hasLook ? Math.round(look.strength * 100) + "%" : "";
  for (const chip of $$(".look-tile[data-look]"))
    chip.classList.toggle("on", chip.dataset.look === (look.preset || (look.own ? "" : "original")));
  // slow-mo tab
  const span = slowSpan();
  for (const [k, i] of [["from", 0], ["to", 1]]) {
    const box = $(`#look-slow-${k}-in`);
    if (document.activeElement !== box) box.value = span ? fmtTenths(span[i]) : "";
    box.disabled = !look.slowOn;
    box.classList.remove("bad");
  }
  for (const b of $$("#look-in .look-slow-on button")) b.setAttribute("aria-pressed", String((b.dataset.on === "on") === look.slowOn));
  const body = $("#look-in .look-slow-body");
  if (body) body.classList.toggle("off", !look.slowOn);
  for (const b of $$("#look-in .look-slow-body button")) b.disabled = !look.slowOn;
  for (const b of $$("#look-in .look-speed button")) b.setAttribute("aria-pressed", String(Number(b.dataset.speed) === look.slowSpeed));
  for (const b of $$("#look-in .look-zoom button")) b.setAttribute("aria-pressed", String((b.dataset.zoom === "on") === look.zoom));
  const slowLen = span ? span[1] - span[0] : 0;
  $("#look-slow-sum").textContent = !look.slowOn ? "Switch slow-mo on to slow down part of your clip." : !span ? "Play the clip, pause where the slow-mo should start and press Starts here." : `${slowLen.toFixed(1)}s of the clip plays at ${Math.round(look.slowSpeed * 100)}% speed, so it lasts ${(slowLen / look.slowSpeed).toFixed(1)}s in the edit.`;
  for (const chip of $$("#look-in .look-chip[data-fade]")) {
    const f = OPT.fades.find((x) => x.key === chip.dataset.fade);
    chip.classList.toggle("on", Math.abs(f.in - look.fadeIn) < 0.005 && Math.abs(f.out - look.fadeOut) < 0.005 && (f.color === look.fadeColor || !fadeOn));
  }
  for (const chip of $$("#look-in .look-chip[data-sound]")) {
    const f = SOUND_FADES.find((x) => x[0] === chip.dataset.sound);
    chip.classList.toggle("on", Math.abs(f[2] - look.soundIn) < 0.005 && Math.abs(f[3] - look.soundOut) < 0.005);
  }
  for (const [id, val] of [["#look-fade-in", look.fadeIn], ["#look-fade-out", look.fadeOut], ["#look-sound-in", look.soundIn], ["#look-sound-out", look.soundOut]]) {
    if (Number($(id).value) !== val) $(id).value = val;
    $(id + "-out").textContent = secs(val);
  }
  for (const b of $$("#look-in .look-colour button[data-color]")) b.setAttribute("aria-pressed", String(b.dataset.color === look.fadeColor));
  renderMyLooks();
}
// ---- little pictures of each look, made from the frame the clip is on
const TILE_W = 176, TILE_H = 99;
let tileFrame = null;    // that frame, small, untouched
function tilePicture(cv, l) {   // l: a look from the app, or one of the player's own
  if (!tileFrame) return;
  const src = tileFrame.data, img = new ImageData(TILE_W, TILE_H), out = img.data;
  if (l.lut) {
    const t = luts[l.key];
    if (!t || !t.data) return;
    const n = t.size, d = t.data;
    for (let i = 0; i < src.length; i += 4) {
      const r = src[i] / 255 * (n - 1), g = src[i + 1] / 255 * (n - 1), b = src[i + 2] / 255 * (n - 1);
      const r0 = Math.min(n - 2, r | 0), g0 = Math.min(n - 2, g | 0), b0 = Math.min(n - 2, b | 0), fr = r - r0, fg = g - g0, fb = b - b0;
      const at = (r0 + g0 * n + b0 * n * n) * 3;
      for (let c = 0; c < 3; c++) {
        const q = at + c, G = n * 3, B = n * n * 3;
        const lo = (d[q] * (1 - fr) + d[q + 3] * fr) * (1 - fg) + (d[q + G] * (1 - fr) + d[q + G + 3] * fr) * fg;
        const hi = (d[q + B] * (1 - fr) + d[q + B + 3] * fr) * (1 - fg) + (d[q + B + G] * (1 - fr) + d[q + B + G + 3] * fr) * fg;
        out[i + c] = (lo * (1 - fb) + hi * fb) * 255;
      }
      out[i + 3] = 255;
    }
  } else {
    const m = colourMatrix(offDefault(l.values));
    for (let i = 0; i < src.length; i += 4) {
      for (let c = 0; c < 3; c++) out[i + c] = m[c][0] * src[i] + m[c][1] * src[i + 1] + m[c][2] * src[i + 2] + m[c][3] * 255;
      out[i + 3] = 255;
    }
  }
  const g = cv.getContext("2d"), fx = l.fx || l.values || {};
  g.putImageData(img, 0, 0);
  if (fx.glow) {   // same idea as the real glow, small
    const lit = new ImageData(TILE_W, TILE_H), t = OPT.fx.glow_from * 255, k = fx.glow * OPT.fx.glow_gain / (1 - OPT.fx.glow_from), tint = fx.glow_tint || [1, 1, 1];
    for (let i = 0; i < out.length; i += 4) { for (let c = 0; c < 3; c++) lit.data[i + c] = Math.max(0, out[i + c] - t) * k * tint[c]; lit.data[i + 3] = 255; }
    const c2 = Object.assign(document.createElement("canvas"), { width: TILE_W, height: TILE_H });
    c2.getContext("2d").putImageData(lit, 0, 0);
    g.save();
    g.globalCompositeOperation = "screen";
    g.filter = `blur(${OPT.fx.glow_blur * TILE_H / OPT.fx.glow_h}px)`;
    g.drawImage(c2, 0, 0);
    g.restore();
  }
  if (fx.grain) {
    g.save();
    g.globalCompositeOperation = "overlay";
    g.globalAlpha = Math.min(1, fx.grain);
    g.drawImage(grainTile(0), 0, 0);
    g.restore();
  }
  if (fx.vignette) g.drawImage(vignettePicture(fx.vignette), 0, 0, TILE_W, TILE_H);
}
// ---- effects that lie over the finished frame: vignette and film grain (finishes.vignette_at, grain_graph)
let shownFx = {};
const vigKept = {};
function vignettePicture(amount) {
  const key = Math.round(amount * 100);
  if (vigKept[key]) return vigKept[key];
  const W = 160, H = 90, f = OPT.fx, cv = Object.assign(document.createElement("canvas"), { width: W, height: H });
  const im = new ImageData(W, H);
  for (let i = 0; i < W * H; i++) {
    const x = (i % W + 0.5) / W * 2 - 1, y = (Math.floor(i / W) + 0.5) / H * 2 - 1;
    const d = Math.min(1, Math.max(0, (Math.sqrt((x * x + y * y) / 2) - f.vig_from) / (f.vig_to - f.vig_from)));
    im.data[i * 4 + 3] = 255 * amount * f.vig_dark * d * d * (3 - 2 * d);
  }
  cv.getContext("2d").putImageData(im, 0, 0);
  return (vigKept[key] = cv);
}
function overFrame(e) {   // lay an effect exactly over the picture
  const b = videoBox();
  Object.assign(e.style, { left: b.x + "px", top: b.y + "px", width: b.w + "px", height: b.h + "px" });
  return b;
}
function drawVignette() {
  const cv = $("#fx-vignette");
  cv.hidden = !shownFx.vignette;
  if (cv.hidden) return;
  overFrame(cv);
  const g = cv.getContext("2d"), pic = vignettePicture(shownFx.vignette);
  if (cv.width !== pic.width) { cv.width = pic.width; cv.height = pic.height; }
  g.clearRect(0, 0, cv.width, cv.height);
  g.drawImage(pic, 0, 0);
}
const grainKept = [];
function grainTile(i) {   // squares of soft noise around middle grey, made once
  if (grainKept[i]) return grainKept[i];
  const n = 256, cv = Object.assign(document.createElement("canvas"), { width: n, height: n }), im = new ImageData(n, n);
  for (let k = 0; k < n * n; k++) {
    const r = Math.sqrt(-2 * Math.log(1 - Math.random())) * Math.cos(6.2832 * Math.random());
    im.data[k * 4] = im.data[k * 4 + 1] = im.data[k * 4 + 2] = 128 + r * OPT.fx.grain_noise / 1.732 * 1.164;
    im.data[k * 4 + 3] = 255;
  }
  cv.getContext("2d").putImageData(im, 0, 0);
  return (grainKept[i] = cv);
}
let grainAt = 0;
function drawGrain(now) {
  const cv = $("#fx-grain");
  cv.hidden = !shownFx.grain;
  if (cv.hidden) return;
  const t = performance.now();
  if (!now && t - grainAt < 1000 / OPT.fx.grain_fps) return;
  grainAt = t;
  const b = overFrame(cv), k = OPT.fx.grain_h / 1.5 / Math.min(b.w, b.h);
  const w = Math.round(b.w * k), h = Math.round(b.h * k);
  if (cv.width !== w || cv.height !== h) { cv.width = w; cv.height = h; }
  const g = cv.getContext("2d"), tile = grainTile(Math.floor(Math.random() * 4)), ox = Math.random() * 256 | 0, oy = Math.random() * 256 | 0;
  for (let y = -oy; y < h; y += 256) for (let x = -ox; x < w; x += 256) g.drawImage(tile, x, y);
  cv.style.opacity = shownFx.grain;
}
function paintTiles(fresh) {   // fresh: the clip is on another frame now
  if (!OPT || lookTab !== "colour" || $("#player").hidden) return;
  const v = $("#player-video");
  if ((fresh || !tileFrame) && v.videoWidth && v.readyState >= 2) {
    const g = Object.assign(document.createElement("canvas"), { width: TILE_W, height: TILE_H }).getContext("2d");
    const s = Math.max(TILE_W / v.videoWidth, TILE_H / v.videoHeight), w = v.videoWidth * s, h = v.videoHeight * s;
    g.imageSmoothingQuality = "high";
    g.drawImage(v, (TILE_W - w) / 2, (TILE_H - h) / 2, w, h);
    try { tileFrame = g.getImageData(0, 0, TILE_W, TILE_H); } catch (e) { return; }
  }
  for (const l of OPT.looks) {
    if (l.lut) loadLut(l.key);
    for (const cv of $$(`canvas[data-tile="${l.key}"]`)) if (cv.offsetParent) tilePicture(cv, l);
  }
  for (const box of $$(".my-looks")) $$("canvas", box).forEach((cv, i) => { if (myLooks[i] && cv.offsetParent) tilePicture(cv, myLooks[i]); });
}
const tileCanvas = (attrs = {}) => el("canvas", { width: TILE_W, height: TILE_H, "aria-hidden": "true", ...attrs });
let myLooks = [];
let savingLook = false;
const sameValues = (a, b) => { const k = Object.keys(a); return k.length === Object.keys(b).length && k.every((x) => Math.abs(a[x] - (b[x] ?? 1e9)) < 0.0015); };
function renderMyLooks() {
  if (!$("#my-looks")) return;
  const now = look.preset ? null : offDefault(look.values);
  let built = false;
  for (const box of $$(".my-looks")) {
    if (box.shown !== myLooks) {
    box.shown = myLooks;
    built = true;
    box.replaceChildren(...myLooks.map((m) => el("span", { class: "look-tile mine", title: `Use your preset "${m.name}"` },
    el("button", { type: "button", class: "mine-use", onclick: () => { look.preset = null; look.own = true; look.strength = 1; look.values = { ...m.values }; applyLook(); } }, tileCanvas(), el("span", {}, m.name)),
    el("button", { type: "button", class: "mine-x", title: `Remove "${m.name}"`, "aria-label": `Remove ${m.name}`,
      onclick: async () => { const r = await call("delete_my_look", m.name); if (r && r.my_looks) { myLooks = r.my_looks; renderMyLooks(); toast(`Removed "${m.name}"`); } } }, "\u00d7"))));
    }
    myLooks.forEach((m, i) => box.children[i].classList.toggle("on", !!now && sameValues(now, m.values)));
  }
  $("#looks-mine").hidden = !myLooks.length;
  $("#looks-mine-count").textContent = myLooks.length;
  if (built) paintTiles();
  $("#my-looks-wrap").hidden = !myLooks.length && !savingLook;
  $("#my-looks-empty").hidden = !!myLooks.length;
  const canSave = Object.keys(lookValues()).length > 0;
  $("#look-save-btn").disabled = !canSave;
  $("#look-save-btn").title = canSave ? "Keep this colour so you can use it on other clips" : "Pick a preset or move a slider first";
  $("#look-save-row").hidden = !savingLook;
}
async function saveMyLook() {
  const name = $("#look-save-name").value.trim();
  if (!name) return toast("Give your preset a name first");
  const r = await call("save_my_look", name, lookValues());
  if (!r) return;
  if (r.error) return toast(r.error);
  myLooks = r.my_looks;
  savingLook = false;
  look.preset = null; look.values = { ...myLooks.find((m) => m.name.toLowerCase() === name.toLowerCase()).values }; look.strength = 1;
  applyLook();
  toast(`Saved "${name}". It's under My presets on every clip`);
}
// ---- looks that are a colour table (LUT). The page's own colour filter can't do these, so the video is drawn
// through the table on a canvas behind it, and the video itself only shows its buttons (see .lut-on).
const luts = {};       // key -> { size, data } as loaded from the app, or "loading"
let lutGl = null;      // { gl, ... } once set up, false when this PC can't
let lutShown = false;
let fitFor = "", fitKept = null;
const lutOf = () => { const l = OPT && look.preset && OPT.looks.find((x) => x.key === look.preset); return l && l.lut ? l.key : null; };
function lutRecipe() {
  return lutOf() && look.strength > 0 ? { key: look.preset, strength: look.strength } : null;
}
function lutAt(t, strength) {   // the table at some strength, same sum as finishes.lut_table
  const n = t.size, out = new Float32Array(n * n * n * 4);
  for (let i = 0; i < n * n * n; i++) {
    const home = [i % n, Math.floor(i / n) % n, Math.floor(i / n / n)];
    for (let c = 0; c < 3; c++) {
      const h = home[c] / (n - 1);
      out[i * 4 + c] = Math.min(1, Math.max(0, h + (t.data[i * 3 + c] - h) * strength));
    }
    out[i * 4 + 3] = 1;
  }
  return out;
}
function lutSetup() {
  if (lutGl !== null) return lutGl;
  lutGl = false;
  const cv = $("#lut-view"), gl = cv.getContext("webgl2", { alpha: false, antialias: false, preserveDrawingBuffer: true });
  if (!gl) return lutGl;
  const make = (type, src) => { const x = gl.createShader(type); gl.shaderSource(x, "#version 300 es\n" + src); gl.compileShader(x); return x; };
  const program = (body) => {
    const p = gl.createProgram();
    gl.attachShader(p, make(gl.VERTEX_SHADER, `uniform bool flip; out vec2 uv;
      void main() { vec2 q = vec2(gl_VertexID & 1, gl_VertexID >> 1) * 2.0; uv = vec2(q.x, flip ? 1.0 - q.y : q.y); gl_Position = vec4(q * 2.0 - 1.0, 0.0, 1.0); }`));
    gl.attachShader(p, make(gl.FRAGMENT_SHADER, "precision highp float; precision highp sampler3D; in vec2 uv; out vec4 o;\n" + body));
    gl.linkProgram(p);
    if (!gl.getProgramParameter(p, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(p) || "link");
    const at = {};
    return { p, u: (n) => (n in at ? at[n] : (at[n] = gl.getUniformLocation(p, n))) };
  };
  let progs;
  try {
    progs = {
      // colour (sliders or table), then the colour split: each colour is read from a slightly bigger copy
      main: program(`uniform sampler2D pic; uniform sampler3D lut; uniform int n; uniform mat4 m; uniform float split;
        vec3 at(ivec3 i) { return texelFetch(lut, min(i, ivec3(n - 1)), 0).rgb; }
        vec3 colour(vec2 p) {
          vec3 x = clamp((m * vec4(texture(pic, p).rgb, 1.0)).rgb, 0.0, 1.0);
          if (n < 2) return x;
          vec3 s = x * float(n - 1);   // between the table's points the same way FFmpeg does it (tetrahedral)
          ivec3 i = ivec3(floor(s)); vec3 d = s - vec3(i), a = at(i), z = at(i + 1), c;
          if (d.r > d.g) {
            if (d.g > d.b) c = (1.-d.r)*a + (d.r-d.g)*at(i+ivec3(1,0,0)) + (d.g-d.b)*at(i+ivec3(1,1,0)) + d.b*z;
            else if (d.r > d.b) c = (1.-d.r)*a + (d.r-d.b)*at(i+ivec3(1,0,0)) + (d.b-d.g)*at(i+ivec3(1,0,1)) + d.g*z;
            else c = (1.-d.b)*a + (d.b-d.r)*at(i+ivec3(0,0,1)) + (d.r-d.g)*at(i+ivec3(1,0,1)) + d.g*z;
          } else {
            if (d.b > d.g) c = (1.-d.b)*a + (d.b-d.g)*at(i+ivec3(0,0,1)) + (d.g-d.r)*at(i+ivec3(0,1,1)) + d.r*z;
            else if (d.b > d.r) c = (1.-d.g)*a + (d.g-d.b)*at(i+ivec3(0,1,0)) + (d.b-d.r)*at(i+ivec3(0,1,1)) + d.r*z;
            else c = (1.-d.g)*a + (d.g-d.r)*at(i+ivec3(0,1,0)) + (d.r-d.b)*at(i+ivec3(1,1,0)) + d.b*z;
          }
          return c;
        }
        void main() {
          vec3 c = colour(uv);
          if (split > 0.0) c.rg = vec2(colour((uv - 0.5) / (1.0 + 2.0 * split) + 0.5).r, colour((uv - 0.5) / (1.0 + split) + 0.5).g);
          o = vec4(c, 1.0);
        }`),
      lit: program(`uniform sampler2D pic; uniform float from; uniform vec3 gain;
        void main() { o = vec4(clamp((texture(pic, uv).rgb - from) / (1.0 - from), 0.0, 1.0) * gain, 1.0); }`),
      blur: program(`uniform sampler2D pic; uniform vec2 step1; uniform float sigma;
        void main() { vec3 s = vec3(0.0); float t = 0.0; int r = int(ceil(sigma * 2.6));
          for (int i = -r; i <= r; i++) { float w = exp(-0.5 * float(i * i) / (sigma * sigma)); s += w * texture(pic, uv + step1 * float(i)).rgb; t += w; }
          o = vec4(s / t, 1.0); }`),
      mixed: program(`uniform sampler2D pic, glow; void main() { vec3 a = texture(pic, uv).rgb, b = texture(glow, uv).rgb; o = vec4(a + b - a * b, 1.0); }`),
    };
  } catch (e) { console.warn("look preview:", e); return lutGl; }
  gl.bindVertexArray(gl.createVertexArray());
  const deep = !!gl.getExtension("EXT_color_buffer_float");
  const tex = (kind, how) => {
    const x = gl.createTexture();
    gl.bindTexture(kind, x);
    for (const k of [gl.TEXTURE_WRAP_S, gl.TEXTURE_WRAP_T, gl.TEXTURE_WRAP_R]) if (kind === gl.TEXTURE_3D || k !== gl.TEXTURE_WRAP_R) gl.texParameteri(kind, k, gl.CLAMP_TO_EDGE);
    gl.texParameteri(kind, gl.TEXTURE_MIN_FILTER, how);
    gl.texParameteri(kind, gl.TEXTURE_MAG_FILTER, how === gl.NEAREST ? how : gl.LINEAR);
    return x;
  };
  const kept = {};
  const target = (name, w, h, soft) => {   // a picture kept on the graphics card to draw into
    let k = kept[name];
    if (!k) { k = kept[name] = { tex: tex(gl.TEXTURE_2D, soft ? gl.LINEAR : gl.LINEAR_MIPMAP_LINEAR), fb: gl.createFramebuffer() }; }
    if (k.w !== w || k.h !== h) {
      gl.bindTexture(gl.TEXTURE_2D, k.tex);
      if (soft && deep) gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA16F, w, h, 0, gl.RGBA, gl.HALF_FLOAT, null);
      else gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, w, h, 0, gl.RGBA, gl.UNSIGNED_BYTE, null);
      gl.bindFramebuffer(gl.FRAMEBUFFER, k.fb);
      gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, k.tex, 0);
      k.w = w; k.h = h;
    }
    return k;
  };
  cv.addEventListener("webglcontextlost", () => { lutGl = false; applyLook(); });   // graphics driver restarted
  gl.activeTexture(gl.TEXTURE1);
  const table = tex(gl.TEXTURE_3D, gl.NEAREST);
  gl.texImage3D(gl.TEXTURE_3D, 0, gl.RGBA32F, 1, 1, 1, 0, gl.RGBA, gl.FLOAT, new Float32Array(4));
  gl.activeTexture(gl.TEXTURE0);
  lutGl = { gl, progs, target, table, pic: tex(gl.TEXTURE_2D, gl.LINEAR_MIPMAP_LINEAR), loaded: "" };
  return lutGl;
}
function drawLut() {
  const v = $("#player-video"), cv = $("#lut-view");
  if (!lutShown || !lutGl) return;
  const { gl, progs, target } = lutGl, w = v.offsetWidth, h = v.offsetHeight, fx = lookFx(), key = lutOf();
  Object.assign(cv.style, { left: v.offsetLeft + "px", top: v.offsetTop + "px", width: w + "px", height: h + "px" });
  if (!v.videoWidth || v.readyState < 2) return;       // still loading the frame: the last one stays, in the right place
  // as many pixels as are on screen, never more than the clip has
  const s = Math.min(1, Math.max(w / v.videoWidth, h / v.videoHeight) * (window.devicePixelRatio || 1));
  const cw = Math.max(2, Math.round(v.videoWidth * s)), ch = Math.max(2, Math.round(v.videoHeight * s));
  if (cv.width !== cw || cv.height !== ch) { cv.width = cw; cv.height = ch; }
  const t = key && luts[key], want = key + "@" + look.strength;
  if (t && lutGl.loaded !== want) {
    gl.activeTexture(gl.TEXTURE1);
    gl.texImage3D(gl.TEXTURE_3D, 0, gl.RGBA32F, t.size, t.size, t.size, 0, gl.RGBA, gl.FLOAT, lutAt(t, look.strength));
    lutGl.loaded = want;
  }
  gl.activeTexture(gl.TEXTURE0);
  gl.bindTexture(gl.TEXTURE_2D, lutGl.pic);
  try { gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, v); } catch (e) { return; }
  gl.generateMipmap(gl.TEXTURE_2D);   // so small text doesn't shimmer when the picture is shrunk
  const pass = (p, to, from, set) => {
    gl.bindFramebuffer(gl.FRAMEBUFFER, to ? to.fb : null);
    gl.viewport(0, 0, to ? to.w : cw, to ? to.h : ch);
    gl.useProgram(p.p);
    gl.activeTexture(gl.TEXTURE0);
    gl.bindTexture(gl.TEXTURE_2D, from);
    gl.uniform1i(p.u("pic"), 0);
    if (set) set(p.u);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
  };
  const f = OPT.fx, mid = fx.glow ? target("mid", cw, ch) : null;
  pass(progs.main, mid, lutGl.pic, (u) => {
    const m = t ? [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0]] : colourMatrix(colourOnly(lookValues()));
    gl.uniform1i(u("flip"), 1);
    gl.uniform1i(u("lut"), 1);
    gl.uniform1i(u("n"), t ? t.size : 0);
    gl.uniform1f(u("split"), (fx.fringe || 0) * f.fringe_zoom);
    gl.uniformMatrix4fv(u("m"), false, [0, 1, 2, 3].flatMap((c) => [m[0][c], m[1][c], m[2][c], c === 3 ? 1 : 0]));
  });
  if (!mid) return;
  gl.bindTexture(gl.TEXTURE_2D, mid.tex);
  gl.generateMipmap(gl.TEXTURE_2D);
  const gh = f.glow_h, gw = Math.round(v.videoWidth * gh / v.videoHeight), one = target("one", gw, gh, true), two = target("two", gw, gh, true);
  const tint = fx.glow_tint || [1, 1, 1], k = fx.glow * f.glow_gain;
  pass(progs.lit, one, mid.tex, (u) => { gl.uniform1f(u("from"), f.glow_from); gl.uniform3f(u("gain"), tint[0] * k, tint[1] * k, tint[2] * k); });
  pass(progs.blur, two, one.tex, (u) => { gl.uniform1f(u("sigma"), f.glow_blur); gl.uniform2f(u("step1"), 1 / gw, 0); });
  pass(progs.blur, one, two.tex, (u) => { gl.uniform1f(u("sigma"), f.glow_blur); gl.uniform2f(u("step1"), 0, 1 / gh); });
  pass(progs.mixed, null, mid.tex, (u) => {
    gl.activeTexture(gl.TEXTURE2);
    gl.bindTexture(gl.TEXTURE_2D, one.tex);
    gl.uniform1i(u("glow"), 2);
  });
  gl.activeTexture(gl.TEXTURE0);
}
function lutFit(t, strength) {   // the nearest plain colour change, for full screen or a PC that can't draw the table
  const n = t.size, d = lutAt(t, strength), A = Array.from({ length: 4 }, () => [0, 0, 0, 0, 0, 0, 0]);
  for (let i = 0; i < n * n * n; i++) {
    const x = [i % n / (n - 1), Math.floor(i / n) % n / (n - 1), Math.floor(i / n / n) / (n - 1), 1];
    for (let r = 0; r < 4; r++) {
      for (let c = 0; c < 4; c++) A[r][c] += x[r] * x[c];
      for (let c = 0; c < 3; c++) A[r][4 + c] += x[r] * d[i * 4 + c];
    }
  }
  for (let k = 0; k < 4; k++) for (let r = 0; r < 4; r++) if (r !== k) {
    const f = A[r][k] / A[k][k];
    for (let c = 0; c < 7; c++) A[r][c] -= f * A[k][c];
  }
  return [0, 1, 2].map((c) => A.map((row, k) => row[4 + c] / row[k]));
}
function loadLut(key) {
  if (luts[key]) return;
  luts[key] = "loading";
  call("look_lut", key).then((r) => {
    if (r && r.data) { luts[key] = r; paintTiles(); if (look.preset === key) applyLook(); return; }
    luts[key] = "failed";
    if (look.preset === key) { look.preset = null; applyLook(); toast((r && r.error) || "That preset couldn't be loaded"); }
  });
}
function applyLut(show, values = {}) {   // returns the plain colour change to fall back on, or null when no table look is picked
  const key = lutOf(), v = $("#player-video");
  if (key && luts[key] === "failed") delete luts[key];   // picked by hand: try again
  if (key) loadLut(key);
  const t = key && luts[key];
  const ready = !!(t && t.data && show && look.strength > 0), fx = OPT && show && !(key && !ready) ? lookFx() : {};
  lutShown = (ready || !!(fx.glow || fx.fringe)) && !!lutSetup();
  $("#lut-view").hidden = !lutShown;
  $("#stage").classList.toggle("lut", lutShown);
  v.classList.toggle("lut-on", lutShown);
  drawLut();
  if (!ready) return null;
  if (fitFor !== key + look.strength) { fitKept = lutFit(t, look.strength); fitFor = key + look.strength; }
  return fitKept;
}
function resetLook() {
  look = freshLook();
  applyLook();
}
function pickLook(l) {
  look.preset = l.key === "original" ? null : l.key;
  look.own = false; look.values = {}; look.strength = 1;
  applyLook();
}
const lookTile = (l) => el("button", { class: "look-tile", type: "button", "data-look": l.key, title: l.label, onclick: () => pickLook(l) }, tileCanvas({ "data-tile": l.key }), el("span", {}, l.label));
const ownTile = (id) => el("button", { class: "look-tile own", type: "button", id, title: "Set the colour and effects yourself with sliders, and save it if you like it",
  onclick: () => {
    if (!look.own) { look.preset = null; look.own = true; look.values = {}; look.strength = 1; }
    browsing = false;
    applyLook();
    $("#look-own").scrollIntoView({ block: "start", behavior: "smooth" });
  } }, el("i", {}, "+"), el("span", {}, "Your own"));
let browsing = false;   // the big looks browser, over the trim part so the clip stays in view
function browseLooks(open) {
  browsing = open;
  const b = $("#looks-browser"), st = $("#stage");
  $("#look-in").classList.toggle("browsing", open);      // the small copies would only repeat what's below
  b.style.top = st.offsetTop + st.offsetHeight + 12 + "px";
  applyLook();
  if (open) paintTiles();
}
function buildLookPanel() {
  if (!OPT) return;
  const box = $("#look-in");
  const compare = el("button", { class: "btn btn-quiet btn-sm", type: "button", title: "Hold to see the clip without the colour changes" }, "Hold to compare");
  compare.addEventListener("pointerdown", () => applyLook(false));
  for (const ev of ["pointerup", "pointerleave", "pointercancel", "blur"]) compare.addEventListener(ev, () => applyLook(true));
  const slider = (id, label, min, max, step, value, oninput, ondblclick) => el("label", { class: "look-row" },
    el("span", {}, label),
    el("input", { type: "range", id, min, max, step, value, "aria-label": label, oninput, ondblclick }),
    el("output", { id: id + "-out" }, ""));
  const S = OPT.strength;
  $("#looks-count").textContent = OPT.looks.length - 1;      // Original isn't one
  $("#looks-all").replaceChildren(...OPT.looks.map(lookTile), ownTile("looks-own-big"));
  box.replaceChildren(
    el("div", { class: "look-head" },
      el("div", { class: "look-tabs", role: "tablist" },
        ...[["slowmo", "Slow-mo"], ["colour", "Colour"], ["fades", "Fades"], ["sound", "Sound"], ["words", "Words"]].map(([k, name]) => el("button", { class: "look-tab", type: "button", role: "tab", "data-tab": k,
          onclick: () => { lookTab = k; applyLook(); paintTiles(true); } }, name)))),
    el("div", { class: "look-page", "data-tab": "slowmo" },
      el("div", { class: "look-row look-colour look-switch" }, el("span", {}, "Slow-mo"),
        el("div", { class: "seg look-slow-on" }, ...[["off", "Off"], ["on", "On"]].map(([k, name]) => el("button", { type: "button", "data-on": k,
          onclick: () => {
            look.slowOn = k === "on";
            const span = slowSpan();
            if (look.slowOn && (!span || span[1] <= trim.start || span[0] >= trim.end)) {   // nothing picked in this part yet: start around where the video is
              const t = $("#player-video").currentTime || 0;
              setSlow(Math.max(0, t - 0.8), t + 0.8);
            }
            applyLook();
          } }, name)))),
      el("div", { class: "look-slow-body" },
      ...[["from", "Starts"], ["to", "Ends"]].map(([k, name]) => el("div", { class: "look-row look-slow-at" },
        el("span", {}, name),
        el("input", { type: "text", class: "time-in", id: `look-slow-${k}-in`, inputmode: "decimal", spellcheck: "false", placeholder: "0:00.0",
          "aria-label": `Slow-mo ${name.toLowerCase()} time`, title: "Type a time like 4.2 or 0:04.2, then press Enter",
          onkeydown: (e) => { if (e.key === "Enter") e.target.blur(); if (e.key === "Escape") { e.target.value = ""; e.target.blur(); } },
          onchange: (e) => typedSlow(k, e.target),
          onblur: (e) => { if (!e.target.classList.contains("bad")) applyLook(); } }),
        el("button", { class: "btn btn-quiet btn-sm", type: "button", title: `The slow-mo ${name.toLowerCase()} where the video is now`,
          onclick: () => {
            const t = $("#player-video").currentTime, span = slowSpan();
            if (k === "from") setSlow(t, span && span[1] > t + SLOW_MIN ? span[1] : t + 1.6);
            else setSlow(span && span[0] < t - SLOW_MIN ? span[0] : Math.max(0, t - 1.6), t);
          } }, `${name} here`))),
      el("div", { class: "look-row look-colour" }, el("span", {}, "Speed"),
        el("div", { class: "seg look-speed" }, ...OPT.slow.speeds.map((x) => el("button", { type: "button", "data-speed": x.key, title: x.label,
          onclick: () => { look.slowSpeed = x.key; applyLook(); } }, Math.round(x.key * 100) + "%")))),
      el("div", { class: "look-row look-colour" }, el("span", {}, "Zoom in"),
        el("div", { class: "seg look-zoom" }, ...[["on", "On"], ["off", "Off"]].map(([k, name]) => el("button", { type: "button", "data-zoom": k,
          onclick: () => { look.zoom = k === "on"; applyLook(); } }, name)))),
      el("p", { class: "muted look-note", id: "look-slow-sum" }, ""),
      el("p", { class: "muted look-note" }, "Or drag the striped part on the trim bar: grab the middle to move it, or an end to make it longer or shorter."))),
    el("div", { class: "look-page", "data-tab": "colour", hidden: true },
      el("div", { class: "looks-top" }, el("span", { class: "look-sub" }, "Verse Presets"),
        el("button", { class: "link-btn", type: "button", onclick: () => browseLooks(true) }, "See them bigger")),
      el("div", { class: "look-tiles" }, ...OPT.looks.map(lookTile), ownTile("look-own-chip")),
      el("div", { class: "my-looks-wrap", id: "my-looks-wrap", hidden: true },
        el("div", { class: "look-sub" }, "My presets"),
        el("div", { class: "look-tiles my-looks", id: "my-looks" }),
        el("p", { class: "muted look-note", id: "my-looks-empty" }, "Your saved presets show here.")),
      el("label", { class: "look-row look-strength", id: "look-strength-row", title: "How much of the picked preset: less to the left, more to the right" },
        el("span", {}, "Preset strength"),
        el("input", { type: "range", id: "look-strength", min: S.min, max: S.max, step: S.step, value: S.default, "aria-label": "Strength of the preset",
          oninput: (e) => { look.strength = Number(e.target.value); applyLook(); },
          ondblclick: () => { look.strength = 1; applyLook(); } }),
        el("output", { id: "look-strength-out" }, "100%")),
      el("div", { class: "look-own", id: "look-own", hidden: true }, ...sliders().flatMap((c) => [c === OPT.controls[0] ? el("div", { class: "look-sub" }, "Colour") : c === OPT.effects[0] ? el("div", { class: "look-sub" }, "Effects") : null, el("label", { class: "look-row" },
        el("span", {}, c.label),
        el("input", { type: "range", min: c.min, max: c.max, step: c.step, value: c.default, "data-key": c.key, "aria-label": c.label,
          // moving a slider by hand keeps what's on screen and lets go of the preset
          oninput: (e) => { look.values = shownValues(); look.preset = null; look.strength = 1; look.values[c.key] = Number(e.target.value); applyLook(); },
          ondblclick: () => { look.values = shownValues(); look.preset = null; look.strength = 1; delete look.values[c.key]; applyLook(); } }),
        el("output", { "data-key": c.key }, "0"))]).filter(Boolean)),
      el("div", { class: "look-save-row", id: "look-save-row", hidden: true },
        el("input", { type: "text", id: "look-save-name", maxlength: 24, placeholder: "Name it, like My League preset", "aria-label": "Name for your preset",
          onkeydown: (e) => { if (e.key === "Enter") saveMyLook(); if (e.key === "Escape") { savingLook = false; renderMyLooks(); } } }),
        el("button", { class: "btn btn-sm btn-make", type: "button", onclick: saveMyLook }, "Save"),
        el("button", { class: "link-btn", type: "button", onclick: () => { savingLook = false; renderMyLooks(); } }, "Cancel")),
      el("div", { class: "look-foot look-foot-row" }, compare,
        el("button", { class: "btn btn-quiet btn-sm", type: "button", id: "look-save-btn",
          onclick: () => { savingLook = true; renderMyLooks(); $("#look-save-name").value = ""; $("#look-save-name").focus(); } }, "Save as preset"))),
    el("div", { class: "look-page", "data-tab": "fades", hidden: true },
      el("div", { class: "look-chips" }, ...OPT.fades.map((f) => el("button", { class: "look-chip", type: "button", "data-fade": f.key,
        onclick: () => { look.fadeIn = f.in; look.fadeOut = f.out; look.fadeColor = f.color; applyLook(); } }, f.label))),
      slider("look-fade-in", "Fade in", 0, OPT.fade_max, 0.1, 0, (e) => { look.fadeIn = Number(e.target.value); applyLook(); }, () => { look.fadeIn = 0; applyLook(); }),
      slider("look-fade-out", "Fade out", 0, OPT.fade_max, 0.1, 0, (e) => { look.fadeOut = Number(e.target.value); applyLook(); }, () => { look.fadeOut = 0; applyLook(); }),
      el("div", { class: "look-row look-colour" }, el("span", {}, "Fade from"),
        el("div", { class: "seg" }, ...[["black", "Black"], ["white", "White"]].map(([k, name]) => el("button", { type: "button", "data-color": k,
          onclick: () => { look.fadeColor = k; applyLook(); } }, name)))),
      el("p", { class: "muted look-note" }, "Fades the picture only. It starts at the left handle of the part you picked and ends at the right one. To fade the sound, use the Sound tab.")),
    el("div", { class: "look-page", "data-tab": "sound", hidden: true },
      el("div", { class: "look-chips" }, ...SOUND_FADES.map(([k, name, a, z]) => el("button", { class: "look-chip", type: "button", "data-sound": k,
        onclick: () => { look.soundIn = a; look.soundOut = z; applyLook(); } }, name))),
      slider("look-sound-in", "Fade in", 0, OPT.fade_max, 0.1, 0, (e) => { look.soundIn = Number(e.target.value); applyLook(); }, () => { look.soundIn = 0; applyLook(); }),
      slider("look-sound-out", "Fade out", 0, OPT.fade_max, 0.1, 0, (e) => { look.soundOut = Number(e.target.value); applyLook(); }, () => { look.soundOut = 0; applyLook(); }),
      el("p", { class: "muted look-note" }, "Fades the sound only. The white line on the sound bar shows it, and you'll hear it when you play the clip.")),
    el("div", { class: "look-page", "data-tab": "words", hidden: true }, el("div", { class: "words-list", id: "words-list" })),
    el("div", { class: "look-reset", id: "look-reset" }, el("button", { class: "link-btn", type: "button", title: "Puts slow-mo, colour, fades and sound back to how they were. Your words stay.", onclick: resetLook }, "Reset")));
  renderWords(true);
  applyLook();
}
function showMaking(b) {   // the bar beside Make my clip while it's being made. Returns what to call when it's done
  const box = $("#making"), bar = $("#making-bar i"), text = $("#making-text"), hint = $(".quick-shape-hint");
  let on = true, first = null;
  const show = (p) => {
    const pct = Math.round(p * 100);
    bar.style.width = pct + "%";
    $("#making-bar").setAttribute("aria-valuenow", pct);
    b.lastChild.textContent = pct ? `Making ${pct}%` : "Making...";
    if (p > 0 && !first) first = { t: Date.now(), p };
    const run = first ? (Date.now() - first.t) / 1000 : 0, left = first && run > 1.5 && p - first.p > 0.04 ? (1 - p) * run / (p - first.p) : null;
    text.textContent = !pct ? "Getting your clip ready" : left == null ? "" : left < 3 ? "Nearly done" : left < 60 ? `About ${Math.ceil(left / 5) * 5}s left` : `About ${Math.ceil(left / 60)} min left`;
  };
  hint.hidden = true;
  box.hidden = false;
  show(0);
  (async () => {
    while (on) {
      await new Promise((r) => setTimeout(r, 400));
      const p = on ? await call("quick_edit_progress") : null;
      if (on && typeof p === "number") show(p);
    }
  })();
  return (ok) => {
    on = false;
    if (ok) show(1);
    box.hidden = true;
    hint.hidden = false;
  };
}
const SOUND_FADES = [["none", "No fade", 0, 0], ["quick", "Quick fade", 0.3, 0.6], ["smooth", "Smooth fade", 0.5, 0.8], ["slow", "Slow fade", 0.8, 1.2]];
async function quickEdit(b) {
  if (b.disabled) return;
  const kind = b.dataset.quick, say = wordRecipe();
  const colour = colourOnly(lookValues()), fade = lookFade(), lut = lutRecipe(), effects = lookFx();
  const sound = { in: Math.round(look.soundIn * 100) / 100, out: Math.round(look.soundOut * 100) / 100 };
  const shape = $("#quick-shape").value;
  const cur = clips.find((x) => x.id === openClipId) || {};
  if (cur.watermarked && !look.slowOn && !shape && !say.length && !Object.keys(colour).length && !lut && !Object.keys(effects).length && !(fade.in || fade.out || sound.in || sound.out))
    return toast("Nothing to make yet: switch on slow-mo, pick a vertical shape, or add words, a preset or a fade");
  const span = slowSpan();
  if (look.slowOn && !span) return toast("Pick the slow-mo part first: pause where it should start and press Starts here in the Slow-mo tab");
  const btns = $$("[data-quick]");
  btns.forEach((x) => (x.disabled = true));
  const label = b.lastChild.textContent;
  const madeFrom = openClipId, stopBar = showMaking(b);
  $("#player-video").pause();
  const q = { ...QUICK[kind], vertical: shape };
  if (look.slowOn) { q.slowmo = true; q.zoom = look.zoom; q.slow = { from: span[0], to: span[1], speed: look.slowSpeed }; }
  const r = await call("quick_edit", openClipId, { ...q, start: trim.start, end: trim.end, moment, words: say,
    colour, lut, effects, fade, sound, remove_voice: $("#remove-voice").checked });
  stopBar(!!(r && r.ok));
  btns.forEach((x) => (x.disabled = false));
  b.lastChild.textContent = label;
  if (!r) return;
  if (r.error) return toast(r.error);
  toast("Edit saved to My clips");
  await loadClips();
  if (openClipId === madeFrom) openPlayer(r.id);      // closed or on another clip by now: don't pull them away from it
}
function setupTrim(dur) {
  trim.dur = Math.max(1, dur);
  trim.end = trim.dur;
  const cur = clips.find((x) => x.id === openClipId) || {};
  if (cur.imported) {   // a video from the PC: its first 60 seconds
    trim.start = 0;
    trim.end = Math.min(trim.dur, MAX_POST());
  } else {
    trim.start = Math.max(0, trim.dur - MAX_POST()); // a recording: the last 60 seconds, where the play is
  }
  for (const r of [$("#trim-start"), $("#trim-end")]) r.max = trim.dur.toFixed(1);
  $("#trim-start").value = trim.start;
  $("#trim-end").value = trim.end;
  renderTrim();
  renderMoment();
  renderRuler();
  updatePlayhead();
}
function renderRuler() {   // second marks above the trim bar, like the website's
  const step = [1, 2, 5, 10, 15, 30, 60, 120, 300].find((s) => trim.dur / s <= 10) || 600;
  const marks = [];
  for (let t = 0; t <= trim.dur + 0.001; t += step)
    marks.push(el("span", { style: `left:${(t / trim.dur) * 100}%` }, fmtDur(t)));
  $("#trim-ruler").replaceChildren(...marks);
}
// where the video is, as a white line on the trim bar, and the fades shown over the picture
function fadeAmount(t) {   // 0 = clear, 1 = fully black/white, the same sums the finished clip uses
  if (!quickOpen() || !OPT) return 0;
  const len = trim.end - trim.start;
  const fin = Math.min(look.fadeIn, len / 3), fout = Math.min(look.fadeOut, len / 3);
  let a = 0;
  if (fin > 0 && t < trim.start + fin) a = Math.max(a, 1 - Math.max(0, t - trim.start) / fin);
  if (fout > 0 && t > trim.end - fout) a = Math.max(a, 1 - Math.max(0, trim.end - t) / fout);
  return Math.min(1, Math.max(0, a));
}
function videoBox() {   // where the picture actually is inside the video element (it can be letterboxed)
  const v = $("#player-video");
  if ($("#quick-shape").value) return { x: v.offsetLeft, y: v.offsetTop, w: v.offsetWidth, h: v.offsetHeight };   // vertical: the whole 9:16 frame
  const ew = v.offsetWidth, eh = v.offsetHeight, vw = v.videoWidth || 16, vh = v.videoHeight || 9;
  const s = Math.min(ew / vw, eh / vh), w = vw * s, h = vh * s;
  return { x: v.offsetLeft + (ew - w) / 2, y: v.offsetTop + (eh - h) / 2, w, h };
}
// ---- words on the clip: as many pieces as you like, each with its own time, size and spot. Drawn over the video
// as they'll land in the finished clip (finishes.words_layout and words_spot: keep the sums in step).
let words = [];            // {id, text, from, to, size, pos, x, y}; from and to are null for the whole clip
let wordSel = null, wordId = 0;
const wordDrafts = new Map();
const WORD_MIN = 0.3, WORD_LEN = 2.5;
const wordSpan = (w) => (w.from == null ? [trim.start, trim.end] : [w.from, w.to]);
const wordOn = (w, t) => w.from == null || (t >= w.from && (t < w.to || w.to >= trim.dur - 0.05));
const wordNow = () => words.find((w) => w.id === wordSel) || null;
const wordOut = (w) => w.from != null && (w.to <= trim.start + 0.05 || w.from >= trim.end - 0.05);   // not in the part picked
function cleanWords(text) {   // one line, no emoji (the font has none): finishes.clean_caption
  return [...String(text || "").split(/\s+/).filter(Boolean).join(" ")].filter((ch) => {
    const o = ch.codePointAt(0);
    return !(o > 0xffff || (o >= 0x2600 && o <= 0x27bf) || o === 0xfe0f || o === 0x200d || (o >= 0x2190 && o <= 0x21ff) || o < 32);
  }).join("").split(/\s+/).filter(Boolean).join(" ").slice(0, OPT ? OPT.words.letters : 120);
}
function wordRecipe() {
  return words.filter((w) => cleanWords(w.text)).map((w) => ({ text: cleanWords(w.text), from: w.from, to: w.to, size: w.size, pos: w.pos,
    ...(w.pos === "custom" ? { x: w.x, y: w.y } : {}) }));
}
let wordPen = null;
function measureWords(line, size) {
  if (!wordPen) wordPen = document.createElement("canvas").getContext("2d");
  wordPen.font = `700 ${size}px "Verse Words", "Segoe UI", sans-serif`;
  return wordPen.measureText(line).width;
}
function wordsLayout(text, W, H, vert, scale) {
  let size = Math.max(26, Math.round((vert ? W : H * 16 / 9) / 1920 * (vert ? 84 : 60))) * scale;
  const maxW = W * Math.min(0.92, (vert ? 0.86 : 0.7) * Math.max(1, scale));
  let lines, widest, lineH, stroke, pad;
  for (;;) {
    size = Math.max(10, Math.floor(size + 0.5));
    stroke = Math.max(2, Math.floor(size / 9));
    pad = stroke + Math.floor(size / 3);
    const room = Math.min(maxW, W - 2 * pad);
    lines = [];
    let line = "";
    for (const word of text.split(" ")) {
      const test = line ? line + " " + word : word;
      if (!line || measureWords(test, size) <= room) line = test;
      else { lines.push(line); line = word; }
    }
    lines.push(line);
    widest = Math.max(...lines.map((l) => measureWords(l, size)));
    lineH = Math.floor(size * OPT.words.line + 0.5);
    if (size <= 10 || (widest <= room - 1 && lines.length <= OPT.words.lines && lineH * lines.length <= H * 0.6)) break;
    size *= 0.94;
  }
  return { size, lines, lineH, stroke, pad, w: Math.ceil(widest) + pad * 2, h: lineH * lines.length + pad * 2 };
}
function wordsSpot(w, h, W, H, shape, srcW, srcH, it) {
  const fgH = W * srcH / srcW, band = (H - fgH) / 2, roomy = shape === "blur" && band >= h + H * 0.12;
  let x = (W - w) / 2, y;
  if (it.pos === "custom" && it.y != null) {
    if (w < W) x = Math.max(0, Math.min(W * it.x - w / 2, W - w));
    return [x, Math.max(0, Math.min(H * it.y - h / 2, H - h))];
  }
  if (it.pos === "middle") y = (H - h) / 2;
  else if (it.pos === "top") y = shape === "blur" ? (roomy ? band - h - H * 0.012 : H * 0.14) : H * (shape ? 0.14 : 0.16);
  else if (it.pos === "bottom" && shape === "blur") y = roomy ? band + fgH + H * 0.012 : H * 0.72 - h;
  else if (it.pos === "auto" && roomy) y = band - h - H * 0.012;
  else y = H * (shape ? 0.72 : 0.84) - h;
  return [x, Math.max(H * 0.1, Math.min(y, H - h))];
}
const wordBoxes = new Map();   // word id -> its element over the video
function renderCaption() {
  const layer = $("#cap-layer"), v = $("#player-video"), t = v.currentTime || 0, gone = new Set(wordBoxes.keys());
  if (OPT) for (const it of words) {
    const text = cleanWords(it.text);
    if (!text || !wordOn(it, t)) continue;
    gone.delete(it.id);
    let box = wordBoxes.get(it.id);
    if (!box) {
      box = el("div", { class: "cap-preview", "data-word": it.id, title: "Drag to move these words" });
      wordBoxes.set(it.id, box);
      layer.append(box);
    }
    const shape = $("#quick-shape").value, b = videoBox(), sw = v.videoWidth || 1920, sh = v.videoHeight || 1080;
    const W = shape ? 1080 : sw, H = shape ? 1920 : sh, k = b.w / W;
    const key = [text, it.size, it.pos, it.x, it.y, shape, sw, sh, b.x, b.y, b.w, wordFont].join("|");
    box.classList.toggle("sel", it.id === wordSel && lookTab === "words");
    if (box._key === key) continue;
    box._key = key;
    const l = wordsLayout(text, W, H, !!shape, it.size), [x, y] = wordsSpot(l.w, l.h, W, H, shape, sw, sh, it);
    box._at = { cx: (x + l.w / 2) / W, cy: (y + l.h / 2) / H, w: l.w / W, h: l.h / H };
    box.replaceChildren(...l.lines.map((line) => el("div", {}, line)));
    Object.assign(box.style, { left: b.x + x * k + "px", top: b.y + y * k + "px", width: l.w * k + "px", padding: `${l.pad * k}px 0`,
      fontSize: l.size * k + "px", lineHeight: l.lineH * k + "px", WebkitTextStrokeWidth: l.stroke * 2 * k + "px" });
  }
  for (const id of gone) { wordBoxes.get(id).remove(); wordBoxes.delete(id); }
}
let wordFont = 0;   // goes up once the font has loaded, so the words are measured again with it
function setupCaptionDrag() {   // drag the words anywhere on the picture; they stick to the middle when they're close to it
  const layer = $("#cap-layer");
  let from = null;
  layer.addEventListener("pointerdown", (e) => {
    const box = e.target.closest(".cap-preview"), it = box && words.find((w) => String(w.id) === box.dataset.word);
    if (!it) return;
    e.preventDefault();
    from = { x: e.clientX, y: e.clientY, at: box._at, b: videoBox(), it, moved: false };
    layer.setPointerCapture(e.pointerId);
    pickWord(it.id, false);
  });
  layer.addEventListener("pointermove", (e) => {
    if (!from || (!from.moved && Math.hypot(e.clientX - from.x, e.clientY - from.y) < CLICK_PX)) return;
    from.moved = true;
    const { at, b, it } = from, keep = (c, size) => (size >= 1 ? 0.5 : Math.max(size / 2, Math.min(c, 1 - size / 2)));
    let x = keep(at.cx + (e.clientX - from.x) / b.w, at.w);
    const y = keep(at.cy + (e.clientY - from.y) / b.h, at.h);
    if (Math.abs(x - 0.5) < 0.02) x = 0.5;
    Object.assign(it, { pos: "custom", x: Math.round(x * 1000) / 1000, y: Math.round(y * 1000) / 1000 });
    renderWords();
  });
  const end = () => { from = null; };
  layer.addEventListener("pointerup", end);
  layer.addEventListener("pointercancel", end);
  window.addEventListener("resize", renderCaption);
  $("#player-video").addEventListener("loadedmetadata", renderCaption);
  if (document.fonts) document.fonts.load('700 40px "Verse Words"').then(() => { wordFont++; renderCaption(); }).catch(() => {});
}
function pickWord(id, seek = true) {
  const v = $("#player-video");
  wordSel = id;
  if (lookTab !== "words") lookTab = "words";
  const w = wordNow();
  if (w && seek && !wordOn(w, v.currentTime || 0)) v.currentTime = w.from + 0.02;   // go to where they show
  if (browsing) browseLooks(false);
  renderWords(true);
  applyLook();
}
function setWordSpan(w, a, b) {
  const len = Math.max(WORD_MIN, b - a);
  a = Math.max(0, Math.min(a, trim.dur - WORD_MIN));
  b = Math.min(trim.dur, Math.max(b, a + WORD_MIN));
  if (b - a < WORD_MIN) a = Math.max(0, b - len);
  w.from = Math.round(a * 10) / 10;
  w.to = Math.round(b * 10) / 10;
  if (w.to - w.from < WORD_MIN - 0.01) w.to = Math.round((w.from + WORD_MIN) * 10) / 10;
  renderWords();
}
function addWord() {
  if (!OPT) return;
  if (words.length >= OPT.words.max) return toast(`That's the most words one clip can have (${OPT.words.max})`);
  const v = $("#player-video"), last = wordNow() || words[words.length - 1];
  v.pause();
  const w = { id: ++wordId, text: "", from: null, to: null, size: last ? last.size : 1, pos: "auto", x: 0.5, y: null };
  if (words.length) {     // the first covers the whole clip, the next ones start where the video is
    let t = v.currentTime || 0;
    if (last && last.from != null && t >= last.from - 0.05 && t < last.to) t = last.to;     // straight after the last ones
    if (t < trim.start || t > trim.end - WORD_MIN) t = Math.max(trim.start, Math.min(t, trim.end - WORD_MIN));
    w.from = Math.round(t * 10) / 10;
    w.to = Math.round(Math.max(w.from + WORD_MIN, Math.min(t + WORD_LEN, trim.end)) * 10) / 10;
    if (last) Object.assign(w, { pos: last.pos, x: last.x, y: last.y });
    const at = wordSpan(w), busy = words.filter((o) => { const s = wordSpan(o); return s[0] < at[1] && s[1] > at[0]; });
    const spot = (p) => (p === "bottom" && !$("#quick-shape").value ? "auto" : p);
    if (busy.some((o) => spot(o.pos) === spot(w.pos) && (o.pos !== "custom" || (o.x === w.x && o.y === w.y))))     // never on top of other words
      w.pos = ["auto", "top", "middle", "bottom"].find((p) => !busy.some((o) => spot(o.pos) === spot(p))) || "middle";
  }
  words.push(w);
  if (w.from != null) words.sort((a, b) => (a.from == null ? -1 : a.from) - (b.from == null ? -1 : b.from));
  pickWord(w.id);
  $("#word-text").focus();
}
function removeWord(id) {
  words.splice(words.findIndex((w) => w.id === id), 1);
  if (wordSel === id) wordSel = null;
  renderWords(true);
}
function typedWordTime(k, box) {
  const w = wordNow(), t = parseTime(box.value);
  if (!w) return;
  if (t == null || t > trim.dur + 0.05) {
    box.classList.add("bad");
    return toast(t == null ? "Type a time like 4.2 or 0:04.2" : `That's past the end of the clip (${fmtTenths(trim.dur)})`);
  }
  box.classList.remove("bad");
  moveWordEnd(w, k, t);
}
function moveWordEnd(w, k, t) {
  const [a, b] = wordSpan(w);
  if (k === "from") setWordSpan(w, t, b > t + WORD_MIN ? b : t + WORD_LEN);
  else setWordSpan(w, a < t - WORD_MIN ? a : Math.max(0, t - WORD_LEN), t);
}
let wordsDrawn = "";
function wordEditor(w) {
  const W = OPT.words;
  return el("div", { class: "word-edit" },
    el("input", { type: "text", id: "word-text", maxlength: W.letters, value: w.text, spellcheck: "true", autocomplete: "off", placeholder: "Type your words", "aria-label": "Your words",
      oninput: (e) => { w.text = e.target.value; renderWords(); }, onkeydown: (e) => { if (e.key === "Enter" || e.key === "Escape") { e.stopPropagation(); e.target.blur(); } } }),
    el("label", { class: "look-row" }, el("span", {}, "Size"),
      el("input", { type: "range", id: "word-size", min: W.size.min, max: W.size.max, step: W.size.step, value: w.size, "aria-label": "Size of the words", title: "Double click for the normal size",
        oninput: (e) => { w.size = Number(e.target.value); renderWords(); }, ondblclick: () => { w.size = 1; renderWords(); } }),
      el("output", { id: "word-size-out" }, "")),
    el("div", { class: "look-row look-colour" }, el("span", {}, "Where"),
      el("select", { id: "word-pos", "aria-label": "Where the words go", title: "Or drag the words on the video",
        onchange: (e) => { w.pos = e.target.value; renderWords(); } },
        ...OPT.positions.filter((p) => p !== "custom" || w.pos === "custom").map((p) => el("option", { value: p }, POS_LABEL[p] || p)))),
    el("div", { class: "look-row look-colour" }, el("span", {}, "Show"),
      el("div", { class: "seg word-when" }, ...[["all", "Whole clip"], ["part", "Set times"]].map(([k, name]) => el("button", { type: "button", "data-when": k,
        onclick: () => {
          if (k === "all") { w.from = w.to = null; renderWords(); }
          else if (w.from == null) {
            const t = Math.max(trim.start, Math.min($("#player-video").currentTime || 0, trim.end - WORD_MIN));
            setWordSpan(w, t, Math.min(trim.end, t + WORD_LEN));
          }
        } }, name)))),
    ...[["from", "Starts"], ["to", "Ends"]].map(([k, name]) => el("div", { class: "look-row look-slow-at word-at" }, el("span", {}, name),
      el("input", { type: "text", class: "time-in", id: `word-${k}`, inputmode: "decimal", spellcheck: "false", placeholder: "0:00.0", "aria-label": `Words ${name.toLowerCase()} time`,
        title: "Type a time like 4.2 or 0:04.2, then press Enter",
        onkeydown: (e) => { if (e.key === "Enter" || e.key === "Escape") { e.stopPropagation(); if (e.key === "Escape") e.target.value = fmtTenths(wordSpan(w)[k === "from" ? 0 : 1]); e.target.blur(); } },
        onchange: (e) => typedWordTime(k, e.target), onblur: () => renderWords() }),
      el("button", { class: "btn btn-quiet btn-sm", type: "button", title: `The words ${k === "from" ? "start" : "end"} where the video is now`,
        onclick: () => moveWordEnd(w, k, $("#player-video").currentTime || 0) }, `${name} here`))),
    el("p", { class: "muted look-note word-note", id: "word-note" }, ""));
}
function renderWords(fresh) {   // the Words tab, the bar of words under the trim bar, and the words over the video
  const list = $("#words-list");
  if (list && OPT) {
    const sig = words.map((w) => w.id).join() + "|" + wordSel + "|" + ((wordNow() || {}).pos === "custom");
    if (fresh || sig !== wordsDrawn) {
      wordsDrawn = sig;
      list.replaceChildren(
        ...(words.length ? [] : [el("p", { class: "muted look-note" }, "Put words on your clip: a title for the whole clip, or captions that come and go.")]),
        ...words.map((w) => el("div", { class: "word" + (w.id === wordSel ? " on" : ""), "data-word": w.id },
          el("div", { class: "word-row" },
            el("button", { class: "word-pick", type: "button", "aria-expanded": String(w.id === wordSel), onclick: () => (w.id === wordSel ? ((wordSel = null), renderWords(true)) : pickWord(w.id)) },
              el("b", {}, ""), el("span", {}, "")),
            el("button", { class: "word-x", type: "button", title: "Remove these words", "aria-label": "Remove these words", onclick: () => removeWord(w.id) }, "×")),
          ...(w.id === wordSel ? [wordEditor(w)] : []))),
        el("button", { class: "btn btn-sm btn-quiet word-add", type: "button", id: "word-add", onclick: addWord }, words.length ? "+ Add more words" : "+ Add words"));
    }
    for (const w of words) {
      const row = list.querySelector(`[data-word="${w.id}"]`);
      row.querySelector(".word-pick b").textContent = w.from == null ? "Whole clip" : `${fmtTenths(w.from)} to ${fmtTenths(w.to)}`;
      row.querySelector(".word-pick span").textContent = cleanWords(w.text) || "No words yet";
      row.classList.toggle("out", wordOut(w));
    }
    const w = wordNow();
    if (w) {
      const size = $("#word-size"), pos = $("#word-pos");
      if (Number(size.value) !== w.size) size.value = w.size;
      $("#word-size-out").textContent = Math.round(w.size * 100) + "%";
      if (pos.value !== w.pos) pos.value = w.pos;
      for (const b of $$(".word-when button")) b.setAttribute("aria-pressed", String((b.dataset.when === "all") === (w.from == null)));
      for (const r of $$(".word-at")) r.hidden = w.from == null;
      for (const [k, t] of [["from", w.from], ["to", w.to]]) {
        const box = $(`#word-${k}`);
        if (document.activeElement !== box && t != null) { box.value = fmtTenths(t); box.classList.remove("bad"); }
      }
      $("#word-note").textContent = wordOut(w) ? "These words are outside the part you picked, so they won't be in your clip."
        : /[^\s]/.test(w.text) && cleanWords(w.text) !== w.text.split(/\s+/).filter(Boolean).join(" ") ? "Emoji can't go on clips yet, so they're left out."
        : "Drag the words on the video to move them.";
    }
  }
  renderWordLane();
  renderCaption();
}
function renderWordLane() {   // each piece of words as a block under the trim bar, on its own row when two overlap
  const lane = $("#words-lane"), ends = [];
  lane.hidden = !words.length;
  if (lane.hidden || !trim.dur) return laneRoom(0);
  lane.replaceChildren(...words.map((w) => {
    const [a, b] = wordSpan(w);
    let row = ends.findIndex((e) => e <= a + 0.01);
    if (row < 0) row = ends.length;
    ends[row] = b;
    return el("div", { class: "word-block" + (w.id === wordSel ? " on" : "") + (wordOut(w) ? " out" : "") + (w.from == null ? " whole" : ""), "data-word": w.id,
      title: "Drag to move, drag an end to change how long they show", style: `left:${(a / trim.dur) * 100}%;width:${((b - a) / trim.dur) * 100}%;top:${row * 24}px` },
      el("i", { class: "word-grip", "data-end": "a" }), el("span", {}, cleanWords(w.text) || "..."), el("i", { class: "word-grip", "data-end": "b" }));
  }));
  lane.style.height = ends.length * 24 - 2 + "px";
  laneRoom(ends.length * 24 + 4);
}
function laneRoom(px) {   // the video gives up the height the bar of words takes, so the buttons below stay on screen
  const p = $("#player");
  if (p.style.getPropertyValue("--lane") === px + "px") return;
  p.style.setProperty("--lane", px + "px");
  if (!p.hidden) layoutStage();
}
function setupWordLane() {
  const lane = $("#words-lane");
  let from = null;
  lane.addEventListener("pointerdown", (e) => {
    const block = e.target.closest(".word-block"), w = block && words.find((x) => String(x.id) === block.dataset.word);
    if (!w) return;
    e.preventDefault();
    if (document.activeElement && document.activeElement !== document.body) document.activeElement.blur();
    const [a, b] = wordSpan(w);
    from = { x: e.clientX, a, b, w, end: e.target.dataset.end || "move", px: lane.getBoundingClientRect().width, moved: false };
    lane.setPointerCapture(e.pointerId);
  });
  lane.addEventListener("pointermove", (e) => {
    if (!from || (!from.moved && Math.abs(e.clientX - from.x) < CLICK_PX)) return;
    const { a, b, w, end } = from, d = ((e.clientX - from.x) / from.px) * trim.dur, len = b - a;
    if (end === "move" && w.from == null) return;       // words for the whole clip have nowhere to go: drag an end to shorten them
    if (!from.moved) { from.moved = true; if (wordSel !== w.id) pickWord(w.id, false); }
    if (end === "a") setWordSpan(w, Math.min(a + d, b - WORD_MIN), b);
    else if (end === "b") setWordSpan(w, a, Math.max(b + d, a + WORD_MIN));
    else { const to = Math.max(0, Math.min(a + d, trim.dur - len)); setWordSpan(w, to, to + len); }
  });
  const up = () => {
    if (!from) return;
    const { w, moved } = from;
    from = null;
    if (!moved) pickWord(w.id);
    else if (w.from != null && !wordOn(w, $("#player-video").currentTime || 0)) $("#player-video").currentTime = w.from + 0.02;
  };
  lane.addEventListener("pointerup", up);
  lane.addEventListener("pointercancel", up);
}
// the sound bar under the trim bar: how loud the clip is, with the fades drawn on it
let wave = null;
function drawWave() {
  const cv = $("#trim-wave");
  if (!cv) return;
  const box = cv.parentElement, w = box.clientWidth, h = box.clientHeight, dpr = window.devicePixelRatio || 1;
  if (!w || !h) return;
  if (cv.width !== Math.round(w * dpr) || cv.height !== Math.round(h * dpr)) { cv.width = Math.round(w * dpr); cv.height = Math.round(h * dpr); }
  const g = cv.getContext("2d");
  g.setTransform(dpr, 0, 0, dpr, 0, 0);
  g.clearRect(0, 0, w, h);
  if (wave == null) return;
  if (!wave.length) {
    g.fillStyle = "rgba(255,255,255,.35)";
    g.font = '500 11px "Space Grotesk", sans-serif';
    g.textBaseline = "middle";
    g.fillText("No sound in this clip", 10, h / 2);
    return;
  }
  const dur = trim.dur || 1, len = trim.end - trim.start;
  const fin = Math.min(look.soundIn, len / 3), fout = Math.min(look.soundOut, len / 3);
  const gain = (t) => {   // the same sums the finished clip uses for its sound fades
    if (t < trim.start || t > trim.end) return 1;
    let k = 1;
    if (fin > 0 && t < trim.start + fin) k = Math.min(k, (t - trim.start) / fin);
    if (fout > 0 && t > trim.end - fout) k = Math.min(k, (trim.end - t) / fout);
    return Math.max(0, k);
  };
  const n = wave.length, bw = w / n, mid = h / 2, x0 = (trim.start / dur) * w, x1 = (trim.end / dur) * w;
  const grad = g.createLinearGradient(0, 0, 0, h);
  grad.addColorStop(0, "#49c0f5"); grad.addColorStop(.5, "#0DA2E7"); grad.addColorStop(1, "#49c0f5");
  for (let i = 0; i < n; i++) {
    const t = ((i + .5) / n) * dur, x = i * bw, inside = x + bw > x0 && x < x1;
    const amp = Math.max(1, wave[i] * gain(t) * (h / 2 - 3));
    g.fillStyle = inside ? grad : "rgba(255,255,255,.16)";
    g.fillRect(x + bw * .18, mid - amp, Math.max(1, bw * .64), amp * 2);
  }
  // the fade line: full height in the middle of the part, sloping down to nothing at the very start and end
  if (fin > 0 || fout > 0) {
    const y = (k) => 3 + (1 - k) * (h - 6);
    g.strokeStyle = "rgba(255,255,255,.9)";
    g.lineWidth = 1.5;
    g.beginPath();
    g.moveTo(x0, y(fin > 0 ? 0 : 1));
    if (fin > 0) g.lineTo(((trim.start + fin) / dur) * w, y(1));
    g.lineTo(fout > 0 ? ((trim.end - fout) / dur) * w : x1, y(1));
    g.lineTo(x1, y(fout > 0 ? 0 : 1));
    g.stroke();
  }
  const v = $("#player-video");   // where the video is, matching the white line above
  if (v && v.currentTime) {
    g.fillStyle = "#fff";
    g.fillRect((Math.min(v.currentTime, dur) / dur) * w - 1, 0, 2, h);
  }
}
window.addEventListener("resize", drawWave);
// the viewer shows the shape you picked: a 9:16 frame, the picture over a blurred copy or cropped to fill
function layoutStage() {
  const v = $("#player-video"), shape = $("#quick-shape").value, stage = $("#stage");
  stage.classList.toggle("vert", !!shape);
  stage.classList.toggle("vert-crop", shape === "crop");
  v.style.width = v.style.height = "";
  if (shape) {
    const h = v.offsetHeight || 360;   // the height the normal picture gets, so nothing else moves
    v.style.height = h + "px";
    v.style.width = Math.round(h * 9 / 16) + "px";
  }
  $("#vert-bg").hidden = shape !== "blur";
  drawVertBg();
  drawVignette();
  drawGrain(true);
  renderCaption();
  updatePlayhead();
}
function drawVertBg() {
  const cv = $("#vert-bg"), v = $("#player-video");
  if (cv.hidden || !v.videoWidth) return;
  const w = v.offsetWidth, h = v.offsetHeight;
  Object.assign(cv.style, { left: v.offsetLeft + "px", top: v.offsetTop + "px", width: w + "px", height: h + "px" });
  const cw = Math.round(w / 2), ch = Math.round(h / 2);   // half size is plenty for a blur
  if (cv.width !== cw || cv.height !== ch) { cv.width = cw; cv.height = ch; }
  const g = cv.getContext("2d"), s = Math.max(cw / v.videoWidth, ch / v.videoHeight);
  g.filter = `blur(${Math.max(4, cw / 1080 * 60)}px) brightness(.92)`;
  const dw = v.videoWidth * s, dh = v.videoHeight * s;
  g.drawImage(lutShown ? $("#lut-view") : v, (cw - dw) / 2 - 20, (ch - dh) / 2 - 20, dw + 40, dh + 40);
}
let ear = null;   // the sound fades are heard live: the video's volume follows them, times whatever the player set it to
function hearFade(v, t) {
  const len = trim.end - trim.start, fin = Math.min(look.soundIn, len / 3), fout = Math.min(look.soundOut, len / 3);
  let k = 1;
  if (t >= trim.start && t <= trim.end) {
    if (fin > 0) k = Math.min(k, (t - trim.start) / fin);
    if (fout > 0) k = Math.min(k, (trim.end - t) / fout);
  }
  k = v.paused ? 1 : Math.min(1, Math.max(0, k));
  if (!ear) ear = { base: v.volume, set: v.volume };
  if (Math.abs(v.volume - ear.set) > 0.002) ear.base = Math.min(1, v.volume / Math.max(0.05, ear.k || 1));   // moved by hand
  ear.k = k;
  const want = ear.base * k;
  if (Math.abs(v.volume - want) > 0.002) v.volume = want;
  ear.set = v.volume;
}
function previewSpeed(v, t) {   // inside the slow part the viewer plays slowed down too, so you hear and see it
  const span = look.slowOn ? slowSpan() : null;
  const want = span && t >= span[0] && t < span[1] ? look.slowSpeed : 1;
  if (v.playbackRate !== want) v.playbackRate = want;
}
function updatePlayhead() {
  const v = $("#player-video");
  if (!v || !trim.dur) return;
  const t = v.currentTime || 0;
  previewSpeed(v, t);
  hearFade(v, t);
  drawLut();
  drawVertBg();
  if (!v.paused) drawGrain();
  drawCards(t);
  renderCaption();
  const head = $("#trim-playhead"), px = $("#trim-track").clientWidth / trim.dur;
  head.style.left = (Math.min(t, trim.dur) / trim.dur) * 100 + "%";
  // standing on a handle only its dot can be grabbed, so the handle underneath still works
  const ends = [trim.start, trim.end, ...((look.slowOn && slowSpan()) || [])];
  head.classList.toggle("on-grip", ends.some((x) => Math.abs(x - t) * px < 24));
  drawWave();
  const veil = $("#fade-veil");
  let a = fadeAmount(t);
  if (a > 0.55 && v.paused && $("#stage").matches(":hover")) a = 0.55;   // keep the video's buttons usable
  veil.style.opacity = a;
  veil.classList.toggle("white", look.fadeColor === "white");
  if (a > 0) Object.assign(veil.style, { left: v.offsetLeft + "px", top: v.offsetTop + "px",
    width: v.offsetWidth + "px", height: v.offsetHeight + "px" });
}
// Verse's own cards on top of everything: the ones already in the clip as they were recorded, so a preset doesn't
// touch them, and the ones the finished clip gets put on (library._cards_needed has the same rules)
let cardInfo = null;
const cardPics = {};
const easeOut = (t) => 1 - (1 - Math.min(1, Math.max(0, t))) ** 3;
const easeInOut = (t) => { t = Math.min(1, Math.max(0, t)); return 3 * t * t - 2 * t * t * t; };
function cardMove(t, len) {   // the same slide and fade the cards are drawn with (watermark._frame)
  const i = easeOut(t / 0.5), o = easeInOut((t - (len - 0.45)) / 0.45);
  return { alpha: i * (1 - o), dx: i - 0.6 * o - 1 };
}
function outTime(t) {   // where a moment of the clip lands in the finished clip
  const span = look.slowOn ? slowSpan() : null, x = t - trim.start;
  if (!span) return x;
  const a = Math.max(0, span[0] - trim.start), b = Math.min(trim.end - trim.start, span[1] - trim.start);
  return b <= a || x <= a ? x : a + (Math.min(x, b) - a) / look.slowSpeed + Math.max(0, x - b);
}
function tagTime(len) {   // when the new Clipped by card goes on, clear of the cards already there (cards.tag_time)
  const busy = [];
  for (const c of cardInfo.kept) {
    const a = c.t0 - (c.soft_in || 0), b = c.t1 + (c.soft_out || 0);
    if (b - trim.start <= 0.05 || a >= trim.end) continue;
    if (c.kind === "tag" && b - trim.start > 1.75) return null;
    busy.push([outTime(Math.max(trim.start, a)), outTime(b)]);
  }
  let at = 0;
  for (const [a, b] of busy.sort((x, y) => x[0] - y[0])) if (a < at + 3 && b > at) at = b;
  return at === 0 || at + 3 <= len ? at : null;
}
function drawCards(t) {
  const cv = $("#fx-cards"), v = $("#player-video");
  const shape = $("#quick-shape").value, jobs = [];
  if (cardInfo && cardInfo.id === openClipId && v.videoWidth && v.readyState >= 2) {
    if (shape !== "crop" && (lutShown || v.classList.contains("look-on") || shownFx.vignette || shownFx.grain))
      for (const c of cardInfo.kept) {
        const a = c.t0 - (c.soft_in || 0), z = c.t1 + (c.soft_out || 0);
        if (t < a || t >= z) continue;
        const m = c.moving ? cardMove(t - c.t0, c.t1 - c.t0)
          : { alpha: Math.min(1, c.soft_in ? (t - a) / c.soft_in : 1, c.soft_out ? (z - t) / c.soft_out : 1), dx: 0 };
        if (m.alpha > 0.01) jobs.push({ c, ...m });
      }
    const n = cardInfo.new, inside = t >= trim.start - 0.01 && t <= trim.end;
    if (n && inside && (!n.marked || shape === "crop" || trim.start >= 0.05)) {
      const x = outTime(t), k = shape ? "v" : "", len = outTime(trim.end);
      const at0 = shape ? 0 : tagTime(len);
      if (at0 != null && x >= at0 && x < at0 + 3) jobs.push({ pic: n["tag" + k], ...cardMove(x - at0, 3) });
      const big = moment != null ? moment : n.at;
      if (n["hl" + k] && n.at >= trim.start && n.at <= trim.end && (shape === "crop" || (!n.marked && !n.live)) && len >= 5.6 && big != null) {
        const at = Math.min(Math.max(3.15, outTime(big)), len - 2.6);
        if (at >= 3 && x >= at && x < at + 2.6) jobs.push({ pic: n["hl" + k], ...cardMove(x - at, 2.6) });
      }
    }
  }
  cv.hidden = !jobs.length;
  if (cv.hidden) return;
  const b = overFrame(cv), dpr = window.devicePixelRatio || 1, w = Math.round(b.w * dpr), h = Math.round(b.h * dpr);
  if (cv.width !== w || cv.height !== h) { cv.width = w; cv.height = h; }
  const g = cv.getContext("2d");
  g.clearRect(0, 0, w, h);
  g.imageSmoothingQuality = "high";
  for (const j of jobs) {
    g.save();
    g.globalAlpha = Math.min(1, Math.max(0, j.alpha));
    if (j.c) {        // the clip's own pixels, cut to the shape of the card
      const c = j.c, vw = v.videoWidth, vh = v.videoHeight, ph = shape ? w * vh / vw : h, top = shape ? (h - ph) / 2 : 0, grow = 3 / 1080;
      const x = c.x + c.slide * j.dx - grow * vh / vw, y = c.y - grow, cw = c.w + 2 * grow * vh / vw, ch = c.h + 2 * grow;
      g.beginPath();
      g.roundRect(x * w, top + y * ph, cw * w, ch * ph, (c.r + grow) * ph);
      g.clip();
      g.drawImage(v, x * vw, y * vh, cw * vw, ch * vh, x * w, top + y * ph, cw * w, ch * ph);
    } else {
      const p = j.pic, img = cardPics[p.img] || (cardPics[p.img] = Object.assign(new Image(), { src: p.img, onload: () => updatePlayhead() }));
      if (img.complete && img.naturalWidth) g.drawImage(img, (0.022 + p.slide * j.dx) * w, 0.035 * h, p.w * w, p.h * w);
    }
    g.restore();
  }
}
function loadCards(id) {
  cardInfo = null;
  for (const k of Object.keys(cardPics)) delete cardPics[k];
  call("clip_cards", id).then((r) => { if (r && openClipId === id) { cardInfo = { ...r, id }; updatePlayhead(); } });
}
let headLoop = 0;
function followVideo() {   // smooth while playing, the timeupdate event alone is only ~4 times a second
  cancelAnimationFrame(headLoop);
  const tick = () => {
    updatePlayhead();
    if (!$("#player-video").paused) headLoop = requestAnimationFrame(tick);
  };
  tick();
}
function renderTrim() {
  const pct = (x) => (x / trim.dur) * 100;
  $("#trim-fill").style.left = pct(trim.start) + "%";
  $("#trim-fill").style.width = pct(trim.end - trim.start) + "%";
  const len = trim.end - trim.start;
  $("#trim-label").textContent = `${fmtDur(trim.start)} to ${fmtDur(trim.end)}  ·  ${len.toFixed(1)}s`;
  if (OPT) { renderFadeRamps(); renderSlowSpan(); renderWords(); }
  $("#trim-hint").textContent = trim.dur <= MAX_POST()
    ? "The whole clip fits. Drag the ends to post just part of it."
    : `This clip is ${fmtDur(trim.dur)} long. Verse posts can be up to ${MAX_POST()} seconds: drag the blue box to slide it along, or drag its ends.`;
}
function onTrimInput(which) {
  const s = $("#trim-start"), e = $("#trim-end");
  let a = Number(s.value), b = Number(e.value);
  if (which === "start") {
    if (a > b - 1) a = b - 1;
    if (b - a > MAX_POST()) b = a + MAX_POST();
  } else {
    if (b < a + 1) b = a + 1;
    if (b - a > MAX_POST()) a = b - MAX_POST();
  }
  trim.start = Math.max(0, a);
  trim.end = Math.min(trim.dur, b);
  s.value = trim.start;
  e.value = trim.end;
  const v = $("#player-video");
  v.currentTime = which === "start" ? trim.start : Math.max(trim.start, trim.end - 1);
  renderTrim();
}
// moves the video to where the pointer is on the bar
function scrubTo(x) {
  const r = $("#trim-track").getBoundingClientRect(), v = $("#player-video");
  if (!trim.dur || !r.width) return;
  stopAt = null;
  v.currentTime = Math.min(trim.dur, Math.max(0, ((x - r.left) / r.width) * trim.dur));
  updatePlayhead();
}
// holds the video still while the pointer is down on "on", follows it, and carries on playing after if it was playing
function startScrub(on, e, offset = 0) {
  if (!trim.dur || e.button) return;
  const v = $("#player-video"), wasPlaying = !v.paused, head = $("#trim-playhead");
  v.pause();
  on.setPointerCapture(e.pointerId);
  head.classList.add("dragging");
  if (!offset) scrubTo(e.clientX);
  const move = (m) => scrubTo(m.clientX - offset);
  const up = () => {
    on.removeEventListener("pointermove", move);
    for (const ev of ["pointerup", "pointercancel"]) on.removeEventListener(ev, up);
    head.classList.remove("dragging");
    if (wasPlaying) v.play().catch(() => {});
  };
  on.addEventListener("pointermove", move);
  for (const ev of ["pointerup", "pointercancel"]) on.addEventListener(ev, up);
  e.preventDefault();
}
const CLICK_PX = 4;      // less movement than this is a click, not a drag
// dragging the blue box slides the whole part along, keeping its length. A plain click moves the playhead there
function setupTrimDrag() {
  const fill = $("#trim-fill"), track = $("#trim-track");
  let from = null;
  fill.addEventListener("pointerdown", (e) => {
    if (e.button) return;
    if (trim.end - trim.start >= trim.dur - 0.05) return startScrub(fill, e);   // the whole clip is picked: nothing to slide
    from = { x: e.clientX, start: trim.start, len: trim.end - trim.start, w: track.getBoundingClientRect().width };
    fill.setPointerCapture(e.pointerId);
    fill.classList.add("dragging");
    e.preventDefault();
  });
  fill.addEventListener("pointermove", (e) => {
    if (!from) return;
    if (!from.moved && Math.abs(e.clientX - from.x) < CLICK_PX) return;
    from.moved = true;
    const moved = ((e.clientX - from.x) / from.w) * trim.dur;
    trim.start = Math.min(trim.dur - from.len, Math.max(0, from.start + moved));
    trim.end = trim.start + from.len;
    $("#trim-start").value = trim.start;
    $("#trim-end").value = trim.end;
    renderTrim();
  });
  const end = () => {
    if (!from) return;
    const { moved, x } = from;
    from = null;
    fill.classList.remove("dragging");
    if (moved) $("#player-video").currentTime = trim.start;
    else scrubTo(x);
  };
  fill.addEventListener("pointerup", end);
  fill.addEventListener("pointercancel", end);
}
let stopAt = null;
function playSelection() {
  const v = $("#player-video");
  v.currentTime = trim.start;
  stopAt = trim.end;
  v.play().catch(() => {});
}
function renderPlayerBar() {
  const c = clips.find((x) => x.id === openClipId);
  if (!c) return closePlayer();
  $("#player-meta").replaceChildren(el("span", {}, c.game || "Clip"), el("span", {}, fmtDur(c.duration)),
    el("span", {}, `${(c.size / 1048576).toFixed(0)} MB`), el("span", {}, fmtWhen(c.created)));
  $("#player-posted").hidden = !isPosted(c);
  $("#publish-btn").lastChild.textContent = isPosted(c) ? "Publish again" : "Publish to Verse";
}
function closePlayer() {
  const v = $("#player-video");
  v.pause();
  v.removeAttribute("src");
  v.load();
  $("#player").hidden = true;
  v.classList.remove("look-on");
  look = freshLook();
  tileFrame = null;
  browsing = false;
  applyLut(false);
  shownFx = {};
  drawVignette();
  drawGrain(true);
  openClipId = null;
  stopAt = null;
}
async function publish() {
  const btn = $("#publish-btn");
  if (btn.disabled) return;
  btn.disabled = true;
  const label = btn.lastChild.textContent;
  btn.lastChild.textContent = "Preparing...";
  $("#player-video").pause();
  const r = await call("publish_clip", openClipId, trim.start, trim.end, $("#remove-voice").checked);
  btn.disabled = false;
  btn.lastChild.textContent = label;
  if (!r) return;
  if (r.error) return toast(r.error);
  toast("Opening Verse to post your clip...");
}

// ---------------------------------------------------------------- settings
async function loadSettings() {
  const r = await call("get_settings");
  if (!r) return;
  settings = r;
  // clip length buttons
  $("#len-seg").replaceChildren(...LENGTHS.map(([sec, label]) =>
    el("button", { role: "radio", "data-set": "buffer_seconds", "data-value": sec, "data-num": true, title: fmtLen(sec) }, label)));
  // mic list
  const mic = $("#mic-select");
  mic.replaceChildren(el("option", { value: "" }, "No microphone"), ...r.mics.map((m) => el("option", { value: m }, m)));
  // keep a hand-edited quality value selectable
  const q = $("select[data-set=bitrate]");
  $$("option[data-custom]", q).forEach((o) => o.remove());
  if (![...q.options].some((o) => o.value === r.config.bitrate)) {
    q.append(el("option", { value: r.config.bitrate, "data-custom": true }, `Custom (${r.config.bitrate}bps)`));
  }
  // simple bindings
  for (const b of $$("[data-set]")) {
    const key = b.dataset.set;
    const val = r.config[key];
    if (b.tagName === "BUTTON") b.setAttribute("aria-checked", String(String(val) === b.dataset.value));
    else if (b.type === "checkbox") b.checked = !!val;
    else b.value = String(val ?? "");
  }
  const byGame = r.highlight_by_game || {};
  for (const body of $$(".hl-body[data-game]")) {
    const hl = byGame[body.dataset.game] || r.highlight_defaults || {};
    for (const c of body.querySelectorAll("[data-hl]")) c.checked = !!hl[c.dataset.hl];
    body.classList.toggle("off", !r.config.auto_highlights);
  }
  $(".hl-general").classList.toggle("off", !r.config.auto_highlights);
  const gs = r.gsi_games || {};
  const found = Object.entries(gs).filter(([, ok]) => ok).map(([g]) => g);
  $("#cs2-note").textContent = gs["Counter-Strike 2"] ? "It's set up." : "";
  $("#dota-note").textContent = gs["Dota 2"] ? "It's set up on this PC." : "";
  call("squad_status").then((sq) => {
    if (!sq) return;
    $("#squad-status").textContent = !sq.code ? "Make a code and send it to your mates, or paste theirs"
      : sq.error ? sq.error
      : sq.connected ? `Connected as ${sq.name}` : `You're ${sq.name}. Works while you're in a game`;
    $("#squad-copy").hidden = !sq.code;
  });
  refreshApex();
  const combo = $("#combo-select");
  if (combo && r.controller_combos) {
    combo.replaceChildren(el("option", { value: "" }, "Off"),
      ...Object.entries(r.controller_combos).map(([k, v]) => el("option", { value: k }, v)));
    combo.value = r.config.controller_combo || "";
  }
  call("storage_info").then((st) => {
    if (!st) return;
    const pct = st.total ? Math.min(100, (st.used / st.total) * 100) : 0;
    $("#store-used").style.width = Math.max(pct, st.used ? 1 : 0) + "%";
    $("#store-text").textContent = `Your clips use ${fmtBytes(st.used)} (${st.count} clip${st.count === 1 ? "" : "s"}). ${fmtBytes(st.free)} free on this drive.`;
    $("#clean-row").hidden = !st.old_count;
    $("#clean-text").textContent = `${st.old_count} old clip${st.old_count === 1 ? "" : "s"} can go (${fmtBytes(st.old_bytes)})`;
  });
  $("#autostart").checked = r.autostart;
  $("#hotkey-btn").textContent = r.config.hotkey.toUpperCase().replace(/\+/g, " + ");
  const ih = (r.config.item_ideas_hotkey || "alt+shift+i").toUpperCase().replace(/\+/g, " + ");
  $("#items-hotkey-btn").textContent = ih;
  for (const k of $$("[data-items-hotkey]")) k.textContent = ih;
  const bh = (r.config.lol_box_hotkey || "alt+shift+b").toUpperCase().replace(/\+/g, " + ");
  const mh = (r.config.overlay_move_hotkey || "alt+shift+m").toUpperCase().replace(/\+/g, " + ");
  $("#box-hotkey-btn").textContent = bh;
  $("#move-hotkey-btn").textContent = mh;
  const pretty = (v, d) => (v || d).toUpperCase().replace(/\+/g, " + ");
  $("#finals-box-hotkey-btn").textContent = pretty(r.config.finals_box_hotkey, "alt+shift+b");
  $("#finals-move-hotkey-btn").textContent = pretty(r.config.finals_move_hotkey, "alt+shift+m");
  $("#wow-move-hotkey-btn").textContent = pretty(r.config.wow_move_hotkey, "alt+shift+m");
  $("#folder-path").textContent = r.config.clips_folder;
  $("#version").textContent = `Verse Platform for Windows ${r.version}. Updates install by themselves`;
  $("#known-games-hint").textContent = `${r.known_games.length} popular games are picked up automatically, including ${r.known_games.slice(0, 6).join(", ")}.`;
  renderCustomGames();
  const apps = $("#running-apps");
  apps.replaceChildren(el("option", { value: "" }, r.running_apps.length ? "Choose a running app" : "No other apps open"),
    ...r.running_apps.map((a) => el("option", { value: a.exe, "data-name": a.name }, `${a.name} (${a.exe})`)));
}
function renderCustomGames() {
  const games = settings.config.custom_games || {};
  $("#custom-games").replaceChildren(...Object.entries(games).map(([exe, name]) =>
    el("li", {}, `${name}`, el("button", { "aria-label": `Remove ${name}`, onclick: async () => {
      await call("remove_game", exe); loadSettings();
    } }, icon("i-close")))));
}
async function setSetting(key, value) {
  const r = await call("set_setting", key, value);
  if (r && r.message) toast(r.message);
  await loadSettings();
}
// hotkey capture
let listening = false;
function hotkeyFromEvent(e) {
  const k = e.key;
  if (["Control", "Shift", "Alt", "Meta"].includes(k)) return null;
  const parts = [];
  if (e.ctrlKey) parts.push("ctrl");
  if (e.altKey) parts.push("alt");
  if (e.shiftKey) parts.push("shift");
  let key = k.length === 1 ? k.toLowerCase() : k.toLowerCase();
  const map = { " ": "space", arrowup: "up", arrowdown: "down", arrowleft: "left", arrowright: "right", escape: "esc", pageup: "page up", pagedown: "page down" };
  key = map[key] || key;
  parts.push(key);
  return parts.join("+");
}

// ---------------------------------------------------------------- wiring
function wire() {
  for (const b of $$(".rail-btn")) b.addEventListener("click", () => show(b.dataset.view));
  $("#save-btn").addEventListener("click", async () => {
    const r = await call("save_clip");
    if (r && r.message) toast(r.message);
  });
  $("#open-folder").addEventListener("click", () => call("open_clips_folder"));

  document.addEventListener("click", (e) => {
    const b = e.target.closest("button[data-set]");
    if (!b) return;
    setSetting(b.dataset.set, "num" in b.dataset ? Number(b.dataset.value) : b.dataset.value);
  });
  document.addEventListener("change", (e) => {
    const t = e.target;
    if (!t.dataset || !t.dataset.set) return;
    const v = t.type === "checkbox" ? t.checked : "num" in t.dataset ? Number(t.value) : t.value;
    setSetting(t.dataset.set, v);
  });
  document.addEventListener("change", (e) => {
    const c = e.target;
    if (!c.dataset || !c.dataset.hl) return;
    // one set of switches per game: {"League of Legends": {...}, "The Finals": {...}, ...}
    const body = c.closest(".hl-body[data-game]");
    if (!body) return;
    const all = {};
    for (const b of $$(".hl-body[data-game]")) {
      const vals = {};
      for (const x of b.querySelectorAll("[data-hl]")) vals[x.dataset.hl] = x.checked;
      all[b.dataset.game] = vals;
    }
    settings.highlight_by_game = Object.assign({}, settings.highlight_by_game, all);
    setSetting("highlight_events", all);
  });
  $("#squad-new").addEventListener("click", async () => {
    const r = await call("squad_new_code");
    if (r && r.code) {
      try { await navigator.clipboard.writeText(r.code); toast(`Squad code ${r.code} copied. Send it to your mates`); }
      catch { toast(`Your squad code is ${r.code}`); }
    }
    loadSettings();
  });
  $("#apex-copy").addEventListener("click", async () => {
    const t = $("#apex-opts").textContent;
    try { await navigator.clipboard.writeText(t); toast("Launch options copied"); } catch { toast(t); }
  });
  $("#apex-folder").addEventListener("click", () => call("apex_open_folder"));
  $("#lobby-read").addEventListener("click", () => lobbyDo("read", "Asking Apex who's in the lobby"));
  $("#lobby-apply").addEventListener("click", () => lobbyDo("apply", "Setting up the lobby, this takes a few seconds"));
  $("#lobby-map").addEventListener("change", () => { lobbySt.plan.map = $("#lobby-map").value; saveLobby(); });
  $("#lobby-verse").addEventListener("click", () => lobbyDo("verse", "Getting the teams from Verse"));
  $("#lobby-source").addEventListener("change", () => { lobbySt.plan = lobbyPlan(); if (lobbySt.plan.source === "verse" && lobbySt.linked) lobbyDo("verse", "Getting the teams from Verse"); else saveLobby(); });
  $("#lobby-which").addEventListener("change", () => { lobbySt.plan.lobby = $("#lobby-which").value; lobbyDo("verse", "Getting that lobby from Verse"); });
  $("#lobby-paste").addEventListener("click", () => {
    const b = $("#lobby-paste-box");
    b.hidden = !b.hidden;
    if (!b.hidden) { $("#lobby-names").value = lobbySt.plan.teams.map((r) => r.name).join("\n"); $("#lobby-names").focus(); }
  });
  $("#lobby-names-ok").addEventListener("click", () => {
    const names = $("#lobby-names").value.split("\n").map((n) => n.trim()).filter(Boolean);
    if (names.length) lobbyFill(names);
    $("#lobby-paste-box").hidden = true;
  });
  $("#lobby-add").addEventListener("click", () => {
    const used = new Set(lobbySt.plan.teams.map((r) => r.team));
    let n = lobbySt.first_team;
    while (used.has(n)) n++;
    lobbySt.plan.teams.push({ team: n, name: "", spots: {} });
    saveLobby();
  });
  $("#apex-key-save").addEventListener("click", async () => {
    const key = $("#apex-key").value.trim();
    if (!key) { toast("Paste the results key from the tournament page first"); return; }
    $("#apex-key-save").disabled = true;
    const r = await call("apex_set_key", key);
    $("#apex-key-save").disabled = false;
    if (r) toast(r.message);
    if (r && r.ok) $("#apex-key").value = "";
    refreshApex();
  });
  $("#apex-key-clear").addEventListener("click", async () => {
    const r = await call("apex_set_key", "");
    if (r) toast(r.message);
    refreshApex();
  });
  $("#squad-copy").addEventListener("click", async () => {
    const code = $("#squad-code").value;
    try { await navigator.clipboard.writeText(code); toast("Squad code copied"); } catch { toast(code); }
  });
  $("#autostart").addEventListener("change", (e) => call("set_autostart", e.target.checked));
  $("#check-updates").addEventListener("click", async (e) => {
    const b = e.currentTarget;
    b.disabled = true; b.textContent = "Checking...";
    const r = await call("check_updates");
    b.disabled = false; b.textContent = "Check for updates";
    if (r && r.message) toast(r.message);
    tick();
  });
  $("#change-folder").addEventListener("click", async () => {
    const r = await call("choose_clips_folder");
    if (r && r.message) toast(r.message);
    loadSettings();
  });
  $("#add-game").addEventListener("click", async () => {
    const sel = $("#running-apps");
    const opt = sel.selectedOptions[0];
    if (!sel.value) return toast("Open the game, then pick it from the list");
    await call("add_game", sel.value, opt.dataset.name);
    toast(`${opt.dataset.name} added`);
    loadSettings();
  });

  // shortcut buttons: saving a clip, and each game's own in-game shortcuts
  let hk = $("#hotkey-btn"), hkSetting = "hotkey";
  for (const [btn, setting] of [[$("#hotkey-btn"), "hotkey"], [$("#items-hotkey-btn"), "item_ideas_hotkey"], [$("#box-hotkey-btn"), "lol_box_hotkey"], [$("#move-hotkey-btn"), "overlay_move_hotkey"],
                               [$("#finals-box-hotkey-btn"), "finals_box_hotkey"], [$("#finals-move-hotkey-btn"), "finals_move_hotkey"],
                               [$("#wow-move-hotkey-btn"), "wow_move_hotkey"]]) {
    btn.addEventListener("click", () => {
      if (listening) hk.classList.remove("listening");
      hk = btn; hkSetting = setting;
      listening = true;
      btn.classList.add("listening");
      btn.textContent = "Press keys...";
    });
  }
  window.addEventListener("keydown", async (e) => {
    if (!listening) {
      if (e.key === "Escape" && browsing) { browseLooks(false); return; }
      if (e.key === "Escape" && openClipId) closePlayer();
      return;
    }
    e.preventDefault();
    if (e.key === "Escape") {
      listening = false;
      hk.classList.remove("listening");
      return loadSettings();
    }
    const combo = hotkeyFromEvent(e);
    if (!combo) return;
    listening = false;
    hk.classList.remove("listening");
    await setSetting(hkSetting, combo);
  });

  for (const b of $$("[data-reset-game]")) b.addEventListener("click", async () => {
    const r = await call("reset_overlay_positions", b.dataset.resetGame);
    if (r && r.message) toast(r.message);
  });
  $("#player-close").addEventListener("click", closePlayer);
  $("#player").addEventListener("click", (e) => { if (e.target.id === "player") closePlayer(); });
  $("#player-title").addEventListener("change", async (e) => {
    await call("rename_clip", openClipId, e.target.value);
    loadClips();
  });
  $("#player-title").addEventListener("keydown", (e) => { if (e.key === "Enter") e.target.blur(); });
  $("#publish-btn").addEventListener("click", publish);
  $("#trim-start").addEventListener("input", () => onTrimInput("start"));
  $("#trim-end").addEventListener("input", () => onTrimInput("end"));
  $("#trim-play").addEventListener("click", playSelection);
  $("#player-video").addEventListener("timeupdate", (e) => {
    if (stopAt != null && e.target.currentTime >= stopAt) { e.target.pause(); stopAt = null; }
    updatePlayhead();
  });
  for (const ev of ["play", "pause", "seeked", "loadedmetadata"]) $("#player-video").addEventListener(ev, followVideo);
  $("#stage").addEventListener("pointerleave", updatePlayhead);
  $("#stage").addEventListener("pointerenter", updatePlayhead);
  // drag the playhead, or click or drag on the bar outside the blue box or on the sound bar, to move through the video
  $("#trim-playhead").addEventListener("pointerdown", (e) => {
    const r = e.currentTarget.getBoundingClientRect();
    e.stopPropagation();
    startScrub(e.currentTarget, e, (e.clientX - (r.left + r.width / 2)) || 0.01);      // keeps its distance to the pointer, so it never jumps
  });
  $("#trim-track").addEventListener("pointerdown", (e) => { if (e.target === e.currentTarget) startScrub(e.currentTarget, e); });
  $("#trim-wave-box").addEventListener("pointerdown", (e) => startScrub(e.currentTarget, e));
  setupTrimDrag();
  setupCaptionDrag();
  setupWordLane();
  $("#words-open").addEventListener("click", () => { if (words.length && !wordNow()) return pickWord(words[0].id); if (!words.length) addWord(); else pickWord(wordSel); });
  for (const t of $$(".ed-tab")) t.addEventListener("click", () => { edTab = t.dataset.ed; edShown = 24; renderEditor(); });
  $("#ed-more").addEventListener("click", () => { edShown += 24; renderEditor(); });
  $("#ed-add").addEventListener("click", async () => {
    const b = $("#ed-add");
    if (b.disabled) return;
    b.disabled = true;
    const r = await call("import_videos");
    if (!r || r.error || !r.job) {
      b.disabled = false;
      if (r && r.error) toast(r.error);
      return;
    }
    renderJobs(r.items);
    // follow the job until every video is in, then show them
    let opened = false;
    while (true) {
      await new Promise((res) => setTimeout(res, 400));
      const p = await call("import_progress", r.job);
      const items = (p && p.items) || [];
      renderJobs(items);
      const first = items.find((x) => x.state === "done");
      if (first && !opened) {     // open the first one as soon as it's in, if nothing else is open
        opened = true;
        await loadClips();
        edTab = "added";
        renderEditor();
        if (!openClipId && view === "editor") openEditor(first.id);
      }
      if (!items.length || items.every((x) => x.state === "done" || x.state === "error")) {
        const ok = items.filter((x) => x.state === "done").length, bad = items.find((x) => x.state === "error");
        if (bad) toast(bad.error);
        else toast(ok > 1 ? `${ok} videos added` : "Video added");
        await loadClips();
        setTimeout(() => renderJobs([]), 1500);
        break;
      }
    }
    b.disabled = false;
  });
  for (const id of ["#go-verse", "#go-verse-logo"]) $(id).addEventListener("click", () => call("go_verse", "/Home"));
  $("#player-folder").addEventListener("click", () => call("show_in_folder", openClipId));
  $("#player-delete").addEventListener("click", () => confirmDelete([openClipId]));
  $("#player-star").addEventListener("click", async () => {
    const on = $("#player-star").getAttribute("aria-pressed") !== "true";
    $("#player-star").setAttribute("aria-pressed", String(on));
    await call("set_star", openClipId, on);
    toast(on ? "Starred: this clip won't be cleaned up" : "Star removed");
    loadClips();
  });
  for (const b of $$("[data-quick]")) b.addEventListener("click", () => quickEdit(b));
  setupSlowDrag();
  $("#looks-done").addEventListener("click", () => browseLooks(false));
  $("#quick-shape").addEventListener("change", layoutStage);
  window.addEventListener("resize", layoutStage);
  $("#player-video").addEventListener("loadedmetadata", layoutStage);
  for (const ev of ["loadeddata", "seeked", "pause"]) $("#player-video").addEventListener(ev, () => paintTiles(true));
  for (const ev of ["loadeddata", "seeked"]) $("#player-video").addEventListener(ev, updatePlayhead);   // a new still picture
  $("#recap-btn").addEventListener("click", async () => {
    const p = await call("recap_preview");
    if (!p) return;
    if (p.count < 2) return toast("Not enough clips from the last week for a recap yet. Save a few more!");
    if (!(await askConfirm("Make your weekly recap?",
      `Stitches your ${p.count} best clips from the last 7 days into one ${p.seconds} second video, ready to post. It can take a minute.`,
      "Make recap"))) return;
    const b = $("#recap-btn");
    b.disabled = true;
    b.lastChild.textContent = "Making recap...";
    const r = await call("make_recap");
    b.disabled = false;
    b.lastChild.textContent = "Weekly recap";
    if (!r) return;
    if (r.error) return toast(r.error);
    toast(`${r.title} saved to My clips`);
    await loadClips();
    openPlayer(r.id);
  });
  $("#clean-now").addEventListener("click", async () => {
    const t = $("#clean-text").textContent;
    if (!(await askConfirm("Clean up now?", t + ". Starred and posted clips are kept.", "Clean up"))) return;
    const r = await call("clean_now");
    if (r && r.message) toast(r.message);
    loadClips();
    loadSettings();
  });
  $("#select-btn").addEventListener("click", () => setSelecting(!selecting));
  $("#select-cancel").addEventListener("click", () => setSelecting(false));
  $("#select-all").addEventListener("click", () => selectMany(order));
  $("#select-delete").addEventListener("click", () => confirmDelete([...selected]));
  window.addEventListener("keydown", (e) => {
    if (!$("#confirm").hidden || e.target.matches("input, textarea, select")) return;
    if (selecting) {
      if (e.key === "Escape") setSelecting(false);
      else if ((e.key === "Delete" || e.key === "Backspace") && selected.size) confirmDelete([...selected]);
      else if (e.key.toLowerCase() === "a" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); selectMany(order); }
    } else if (e.key === "Delete" && openClipId) confirmDelete([openClipId]);
  });
}

async function startUpdate() {
  const b = $("#update-btn");
  b.disabled = true;
  b.textContent = "Updating...";
  const r = await call("update_now");
  if (!r || !r.ok) { b.disabled = false; renderDeckUpdateLabel(); }
}
function renderDeckUpdateLabel() {
  $("#update-btn").innerHTML = 'Update to <span id="update-ver"></span>';
  $("#update-ver").textContent = S.update || "";
}

async function tick() {
  const r = await call("get_state");
  if (!r) return;
  S = r;
  renderDeck();
  if (r.clips_rev !== clipsRev) {
    clipsRev = r.clips_rev;
    await loadClips();
  }
  if (r.notice) toast(r.notice);
}

// ---------- settings: every group starts closed; click its header to open it
const GROUP_INFO = {
  "Recording": ["i-rec", "Shortcut, clip length, quality and screen"],
  "Games": ["i-pad", "Which games and apps get recorded"],
  "Audio": ["i-sound", "Game sound and microphone"],
  "League of Legends": ["games/league-of-legends.png", "Highlights, pop-ups, stats box and shortcuts"],
  "Teamfight Tactics": ["games/teamfight-tactics.png", "Record TFT's own app"],
  "The Finals": ["games/the-finals.png", "Highlights, elimination cards and your game so far"],
  "World of Warcraft": ["games/world-of-warcraft.png", "Highlights from WoW's combat log, switched on for you"],
  "Counter-Strike 2": ["games/counter-strike-2.png", "Highlights from Valve's game data"],
  "Dota 2": ["games/dota-2.png", "Highlights from Valve's game data"],
  "Apex Legends": ["games/apex-legends.png", "Tournament mode for lobby observers (beta)"],
  "Auto highlights": ["i-star", "On or off, clip length and death reviews"],
  "Squad POV": ["i-squad", "Clip your mates' view of the same moment"],
  "More ways to save a clip": ["i-mic", "Voice command and controller combo"],
  "Storage": ["i-folder", "Space used and auto clean"],
  "General": ["i-gear", "Start with Windows, clips folder and updates"],
};
const OPEN_KEY = "verse.settings.open";
function openGroups() {
  try { return new Set(JSON.parse(localStorage.getItem(OPEN_KEY) || "[]")); } catch (e) { return new Set(); }
}
function saveOpenGroups(set) {
  try { localStorage.setItem(OPEN_KEY, JSON.stringify([...set])); } catch (e) { /* not kept, that's fine */ }
}
function setupGroups() {
  const groups = [...document.querySelectorAll("#view-settings .set-group")];
  if (!groups.length || groups[0].querySelector(".set-head")) return;
  const open = openGroups();
  groups.forEach((g, i) => {
    const h3 = g.querySelector(":scope > h3");
    if (!h3) return;
    const name = h3.childNodes[0].textContent.trim();
    const key = g.id || name;
    const [ic, sum] = GROUP_INFO[name] || ["i-gear", ""];
    const bodyId = `set-body-${i}`;
    const inner = el("div", { class: "set-inner" });
    while (h3.nextSibling) inner.append(h3.nextSibling);
    const body = el("div", { class: "set-body", id: bodyId, role: "region" }, inner);
    const ico = el("span", { class: "set-ico", "aria-hidden": "true" });
    if (ic.startsWith("i-")) ico.append(icon(ic));
    else ico.append(el("img", { src: ic, alt: "" }));
    const chev = icon("i-chev");
    chev.setAttribute("class", "set-chev");
    chev.setAttribute("aria-hidden", "true");
    const head = el("button", { class: "set-head", type: "button", "aria-controls": bodyId },
      ico, el("span", { class: "set-title" }, h3, sum ? el("span", { class: "set-sum" }, sum) : null), chev);
    const toggle = (want) => {
      const on = want ?? !g.classList.contains("open");
      g.classList.toggle("open", on);
      head.setAttribute("aria-expanded", on ? "true" : "false");
      inner.inert = !on;
      const now = openGroups();
      on ? now.add(key) : now.delete(key);
      saveOpenGroups(now);
    };
    head.addEventListener("click", () => toggle());
    g.prepend(head, body);
    const startOpen = open.has(key);
    g.classList.toggle("open", startOpen);
    head.setAttribute("aria-expanded", startOpen ? "true" : "false");
    inner.inert = !startOpen;
  });
  const settings = document.querySelector("#view-settings .settings");
  if (settings) {
    // two fixed columns, so opening a group never makes the others jump sides
    const left = el("div", { class: "set-col" }), right = el("div", { class: "set-col" });
    groups.forEach((g) => (g.dataset.col === "2" ? right : left).append(g));
    settings.classList.add("set-cols");
    settings.append(left, right);
    const all = (on) => groups.forEach((g) => { if (g.classList.contains("open") !== on) g.querySelector(".set-head").click(); });
    // general first, then each game, then the rest
    const SEC_ORDER = ["Recording", "Games", "Audio", "Auto highlights", "League of Legends", "Teamfight Tactics", "The Finals", "World of Warcraft",
      "Counter-Strike 2", "Dota 2", "Apex Legends", "Squad POV", "More ways to save a clip", "Storage", "General"];
    const nameOf = (g) => g.querySelector(".set-title h3").childNodes[0].textContent.trim();
    const rank = (g) => { const i = SEC_ORDER.indexOf(nameOf(g)); return i < 0 ? 99 : i; };
    const secOrder = [...left.children, ...right.children].sort((a, b) => rank(a) - rank(b));
    // jump list down the left: opens the section and scrolls to it
    const nav = el("nav", { class: "set-nav", "aria-label": "Settings sections" });
    const navBtns = [];
    secOrder.forEach((g) => {
      const name = nameOf(g);
      const [ic] = GROUP_INFO[name] || ["i-gear"];
      const b = el("button", { type: "button" }, ic.startsWith("i-") ? icon(ic) : el("img", { src: ic, alt: "" }),
        name === "More ways to save a clip" ? "More ways to save" : name);
      b.addEventListener("click", () => {
        if (!g.classList.contains("open")) g.querySelector(".set-head").click();
        g.scrollIntoView({ behavior: "smooth", block: "start" });
        navBtns.forEach((x) => x.classList.toggle("on", x === b));
        g.classList.add("flash");
        setTimeout(() => g.classList.remove("flash"), 900);
      });
      navBtns.push(b);
      nav.append(b);
    });
    settings.replaceChildren(...secOrder);
    const wrap = el("div", { class: "set-wrap" });
    settings.before(wrap);
    wrap.append(nav, settings);
    const pane = $("#view-settings");
    pane.addEventListener("scroll", () => {
      const top = pane.getBoundingClientRect().top + 90;
      let cur = 0;
      secOrder.forEach((g, i) => { if (g.getBoundingClientRect().top <= top) cur = i; });
      navBtns.forEach((x, i) => x.classList.toggle("on", i === cur));
    }, { passive: true });
    navBtns[0] && navBtns[0].classList.add("on");
    wrap.before(el("div", { class: "set-tools" },
      el("button", { class: "link-btn", type: "button", onclick: () => all(true) }, "Open all"),
      el("button", { class: "link-btn", type: "button", onclick: () => all(false) }, "Close all")));
  }
}

async function start() {
  api = window.pywebview.api;
  setupGroups();
  wire();
  $("#update-btn").addEventListener("click", startUpdate);
  show("clips");
  call("quick_edit_options").then((o) => { if (o && o.controls) { OPT = o; myLooks = o.my_looks || []; look = freshLook(); buildLookPanel(); } });
  await tick();
  setInterval(tick, 1000);
}
if (window.pywebview && window.pywebview.api) start();
else window.addEventListener("pywebviewready", start, { once: true });


// ---------- Apex tournament mode: status and the last games, refreshed while Settings is open
function apexMapName(m) {
  const names = { mp_rr_desertlands: "World's Edge", mp_rr_tropic_island: "Storm Point", mp_rr_district: "E-District",
    mp_rr_canyonlands: "Kings Canyon", mp_rr_olympus: "Olympus", mp_rr_divided_moon: "Broken Moon" };
  const k = Object.keys(names).find((p) => (m || "").startsWith(p));
  return k ? names[k] : (m || "Unknown map");
}
// The lobby's team names and landing spots. "lobby" is Apex's last answer, plan is what the host wants
let lobbySt = null, lobbyBusy = false;
function lobbyPlan() {
  return { ...lobbySt.plan, map: $("#lobby-map").value, source: $("#lobby-source").checked ? "verse" : "hand" };
}
function drawLobby(st) {
  if (st) lobbySt = st;
  if (!lobbySt) return;
  const { plan, lobby, spots } = lobbySt;
  const map = $("#lobby-map");
  if (!map.options.length) map.append(...Object.keys(spots).map((m) => el("option", { value: m }, m)));
  map.value = plan.map;
  const auto = plan.source === "verse", verse = lobbySt.verse;
  $("#lobby-source").checked = auto;
  $("#lobby-from").textContent = !auto ? "Off. Type the teams in below, or turn this on to get them from Verse"
    : !lobbySt.linked ? "Link the tournament with your results key first, further up this page"
    : verse ? `Teams and landing spots come from Verse${verse.game ? `. Next up is game ${verse.game}${verse.map ? ` on ${verse.map}` : ""}` : ""}`
    : "Teams and landing spots come from Verse. Turn this off to type them in yourself";
  const which = $("#lobby-which"), lobbies = (auto && verse && verse.lobbies) || [];
  which.replaceChildren(...lobbies.map((l) => el("option", { value: l.id }, l.label)));
  if (lobbies.length) which.value = plan.lobby;
  $("#lobby-which-box").hidden = lobbies.length < 2;
  const inLobby = new Map(lobby.map((t) => [t.team, t]));
  // a team that's in the lobby but not on our list yet gets a row too
  for (const t of auto ? [] : lobby) {
    if ((t.players.length || t.name) && !plan.teams.some((r) => r.team === t.team)) plan.teams.push({ team: t.team, name: t.name, spots: {} });
  }
  plan.teams.sort((a, b) => a.team - b.team);
  $("#lobby-rows").replaceChildren(...plan.teams.map((r) => {
    const now = inLobby.get(r.team), n = r.spots[plan.map] || 0;
    const status = lobbyWho(r, now);
    if (auto) {
      return el("div", { class: "lobby-row" }, el("span", { class: "lobby-no" }, String(r.team)), el("strong", { class: "lobby-name" }, r.name),
        el("span", { class: "lobby-spot" }, n ? `${n}. ${spots[plan.map][n - 1]}` : "No landing spot yet"), el("span"), status);
    }
    const name = el("input", { type: "text", maxlength: "60", placeholder: "Team name", spellcheck: "false", "aria-label": `Name of team ${r.team}` });
    name.value = r.name;
    name.addEventListener("change", () => { r.name = name.value.trim(); saveLobby(); });
    const spot = el("select", { "aria-label": `Landing spot of team ${r.team}` },
      el("option", { value: "0" }, "No landing spot"),
      ...spots[plan.map].map((s, i) => {
        const taken = plan.teams.find((o) => o !== r && o.spots[plan.map] === i + 1);
        const o = el("option", { value: String(i + 1) }, `${i + 1}. ${s}${taken ? " (taken)" : ""}`);
        o.disabled = !!taken;
        return o;
      }));
    spot.value = String(n);
    spot.addEventListener("change", () => { r.spots[plan.map] = Number(spot.value); saveLobby(); });
    const drop = el("button", { class: "lobby-drop", type: "button", title: "Take this team off the list", "aria-label": `Take team ${r.team} off the list` }, "\u00d7");
    drop.addEventListener("click", () => { plan.teams = plan.teams.filter((o) => o !== r); if (now) lobbySt.lobby = lobby.filter((t) => t !== now); saveLobby(); });
    return el("div", { class: "lobby-row" }, el("span", { class: "lobby-no" }, String(r.team)), name, spot, drop, status);
  }));
  $("#lobby-verse").hidden = !auto || !lobbySt.linked;
  $("#lobby-paste").hidden = $("#lobby-add").hidden = auto;
  if (auto) $("#lobby-paste-box").hidden = true;
  $("#lobby-apply").disabled = lobbyBusy || (auto ? !lobbySt.linked : !plan.teams.length);
  $("#lobby-verse").disabled = lobbyBusy;
  $("#lobby-read").disabled = lobbyBusy;
  $("#lobby-add").disabled = plan.teams.length >= lobbySt.max_teams;
}
function lobbyWho(r, now) {
  const { plan, spots } = lobbySt, n = r.spots[plan.map] || 0;
  const same = now && r.name && r.name === now.name && n === now.spot;
  return el("span", { class: "lobby-who" + (same ? " ok" : "") },
    !lobbySt.read ? "" : !now ? "Not in the lobby yet"
      : [same ? "In the lobby" : `Apex has ${now.name || "no name"}${now.spot ? `, ${spots[plan.map][now.spot - 1] || `spot ${now.spot}`}` : ""}`,
        now.players.join(", ")].filter(Boolean).join(". "));
}
async function saveLobby() {
  drawLobby();
  await call("apex_lobby", "save", lobbyPlan());
}
function lobbyFill(names) {
  const old = new Map(lobbySt.plan.teams.map((r) => [r.name.toLowerCase(), r.spots]));    // a team keeps its spots if it moves
  lobbySt.plan.teams = names.slice(0, lobbySt.max_teams).map((n, i) => ({ team: lobbySt.first_team + i, name: n, spots: old.get(n.toLowerCase()) || {} }));
  lobbySt.lobby = lobbySt.lobby.filter((t) => t.team < lobbySt.first_team + names.length);
  saveLobby();
}
async function lobbyDo(action, words) {
  if (lobbyBusy) return;
  lobbyBusy = true;
  const msg = $("#lobby-msg");
  msg.hidden = false; msg.className = "lobby-msg"; msg.textContent = words;
  drawLobby();
  const r = await call("apex_lobby", action, lobbyPlan());
  lobbyBusy = false;
  msg.className = "lobby-msg " + (r && r.ok ? "ok" : "bad");
  msg.textContent = r ? r.message : "Something went wrong, try again";
  drawLobby(r);
}
let apexTimer = null;
async function refreshApex() {
  clearTimeout(apexTimer);
  const box = document.querySelector("#apex-games");
  if (!box) return;
  const st = await call("apex_status");
  if (!st) return;
  $("#apex-opts").textContent = st.launch_options;
  $("#apex-status").textContent = !st.on ? (st.error || "Off")
    : st.connected ? `Apex is connected. ${st.events} events so far${st.last_event ? `, last at ${st.last_event}` : ""}`
    : "On. Waiting for Apex to start with the launch options";
  const res = st.results || {};
  const link = res.link || {};
  $("#apex-link").textContent = res.has_key
    ? (res.link ? `Linked to ${link.tournament || link.tournament_name || "your tournament"}${link.observer ? ` as ${link.observer}` : ""}${link.games_total ? ` (${link.games_so_far || 0} of ${link.games_total} games in)` : ""}. Finished games are sent for the host to confirm`
      : res.error ? `That key didn't work: ${res.error}` : "Checking your key with Verse")
    : "Step 3: paste the results key from the tournament page on Verse";
  $("#apex-key-clear").hidden = !res.has_key;
  if (!lobbySt) drawLobby(await call("apex_lobby", "status"));
  else if (lobbySt.linked !== res.has_key) { lobbySt.linked = res.has_key; drawLobby(); }
  const games = [...(st.live ? [{ ...st.live, live: true }] : []), ...[...st.games].reverse()];
  box.replaceChildren(...games.slice(0, 4).map((g) => {
    let sent = null;
    if (!g.live) {
      const label = g.void ? `Doesn't count, ${g.problem}. The next match takes its number`
        : g.sent === "ok" ? `Sent to Verse, ${g.send_status || "waiting for the host"}${g.note ? `. ${g.note}` : ""}`
        : g.sent === "waiting" ? "Sending to Verse"
        : g.sent === "retry" ? `Not sent yet (${g.send_error || "Verse unreachable"}), trying again`
        : g.sent === "held" || (g.problem && !g.sent) ? `Not sent, ${g.problem}. Only send it if it counts`
        : g.sent === "failed" ? `Not sent: ${g.send_error || "Verse said no"}` : "";
      const canSend = res.has_key && !g.void && g.sent !== "ok" && g.sent !== "waiting";
      sent = el("div", { class: "apex-sent" + (g.sent === "ok" ? " ok" : "") },
        el("span", {}, label || (res.has_key ? "Not sent" : "")),
        canSend ? el("button", { class: "btn btn-quiet", type: "button", onclick: async () => {
          const r = await call("apex_send", g.id || g.game); if (r) toast(r.message); setTimeout(refreshApex, 1500);
        } }, g.sent === "held" ? "Send anyway" : g.sent ? "Send again" : "Send to Verse") : "");
    }
    const head = el("div", { class: "apex-game-head" },
      el("strong", {}, `Game ${g.game}${g.live ? " (playing now)" : ""}`), el("span", {}, apexMapName(g.map)));
    const rows = g.teams.slice(0, 20).map((t) => el("div", { class: "apex-row" },
      el("span", { class: "apex-place" }, t.place ? `#${t.place}` : ""), el("span", { class: "apex-team" }, t.name),
      el("span", { class: "apex-kills" }, `${t.kills} kills`)));
    return el("div", { class: "apex-game" }, head, ...rows, ...(sent ? [sent] : []));
  }));
  if (st.on && view === "settings" && document.querySelector("#apex-group.open")) apexTimer = setTimeout(refreshApex, 5000);
}
