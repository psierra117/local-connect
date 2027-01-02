import * as maplibregl from "./lib/maplibre-gl.mjs";
import {T, LANG} from "./text.js";
import {$, esc, icon, COLOR, GROUPS, groupOf, eventText, clock, setClock, day, span, mins, num, km, bytes, share, where, band} from "./base.js";
import {renderHome, renderStats, setRange} from "./pages.js";
import {openLink, closeLink} from "./link.js";

let status = {}, trips = [], trip = null, filter = {range: "week", star: false, still: false, from: "", to: ""};

async function api(path, data) {
  const r = await fetch(path, data ? {method: "POST", body: JSON.stringify(data), headers: {"X-Token": status.token, "X-Local-Connect": "1"}} : {});
  if (r.status === 401 && status.token) location.reload(); // logged out meanwhile
  if (!r.ok) throw new Error(r.status === 404 ? T.gone : T.error(r.status));
  return r.json();
}
let toastTimer;
function toast(text) { const t = $("#toast"); t.textContent = text; t.classList.add("show"); clearTimeout(toastTimer); toastTimer = setTimeout(() => t.classList.remove("show"), 2600); }
const attempt = fn => async (...a) => { try { await fn(...a); } catch (e) { toast(e.message === "Failed to fetch" ? T.offline : e.message); } };
function ask(title, text, yes, danger) {
  const d = $("#dialog");
  d.innerHTML = `<h2>${esc(title)}</h2><p>${esc(text)}</p><div class="tools"><button class="btn" value="">${T.cancel}</button><button class="btn ${danger ? "danger" : "main"}" value="1">${esc(yes)}</button></div>`;
  d.showModal();
  return new Promise(done => { d.onclick = e => { const b = e.target.closest("button"); if (b) d.close(b.value); }; d.onclose = () => done(d.returnValue === "1"); });
}

/* ---- Users ---- */
const field = ([id, label, type = "password", fill = "new-password"]) => `<label>${label}<input name="${id}" type="${type}" autocomplete="${fill}" required maxlength="${type === "text" ? 40 : 200}"></label>`;
// Runs send with the values and shows what it returns as the mistake, until it returns nothing
function onForm(form, send) {
  return new Promise(done => { form.onsubmit = async e => {
    e.preventDefault(); const v = Object.fromEntries(new FormData(form)), b = $("button[type=submit]", form); b.disabled = true;
    let wrong; try { wrong = "again" in v && v.password.length < 8 ? T.tooShort : "again" in v && v.password !== v.again ? T.notSame : await send(v); } catch { wrong = T.offline; }
    b.disabled = false; $(".wrong", form).textContent = wrong || ""; if (!wrong) done(v);
  }; });
}
const post = async (path, data) => (await fetch(path, {method: "POST", body: JSON.stringify(data), headers: {"X-Token": status.token || "", "X-Local-Connect": "1"}})).status;
async function door() {
  const d = await (await fetch("/api/door")).json(), box = $("#door"); document.body.dataset.page = "door"; box.hidden = false; $("#nav").innerHTML = "";
  box.innerHTML = `<form class="card doorcard"><h1>${d.setup ? T.hello : "Local Connect"}</h1>${d.setup ? `<p class="soft" style="margin-top:8px">${T.helloText}</p>` : ""}
    <div class="fields">${(d.setup ? [["name", T.name, "text", "username"], ["password", T.passwordNew], ["again", T.again]] : [["name", T.name, "text", "username"], ["password", T.password, "password", "current-password"]]).map(field).join("")}
    ${d.old_password ? field(["old", T.oldPassword, "password", "off"]) + `<p class="soft" style="font-size:13px">${T.oldNote}</p>` : ""}</div><p class="wrong" role="alert"></p><button class="btn main" type="submit">${d.setup ? T.create : T.login}</button></form>`;
  $("input", box).focus(); document.body.dataset.ready = "1";
  await onForm($("form", box), async v => { const s = await post(d.setup ? "/api/setup" : "/api/login", v); return s === 200 ? "" : d.setup ? (s === 403 ? T.wrongOld : T.taken) : T.wrongLogin; });
  location.reload();
}
async function userForm(action, name) {
  const d = $("#dialog"), fields = [...(action === "add" ? [["name", T.name, "text", "off"]] : []), ...(action === "remove" ? [] : [["password", T.passwordNew], ["again", T.again]]), ["mine", T.mine, "password", "current-password"]];
  d.innerHTML = `<form><h2>${action === "add" ? T.userAdd : action === "remove" ? T.userRemoveTitle(esc(name)) : `${T.passwordChange}: ${esc(name)}`}</h2><div class="fields">${fields.map(field).join("")}</div><p class="wrong" role="alert"></p>
    <div class="tools"><button class="btn" type="button">${T.cancel}</button><button class="btn ${action === "remove" ? "danger" : "main"}" type="submit">${action === "remove" ? T.userRemove : T.save}</button></div></form>`;
  d.onclick = e => { if (e.target.closest("button[type=button]")) d.close(); }; d.onclose = null; d.showModal();
  await onForm($("form", d), async v => { const s = await post("/api/users", {name, ...v, action}); return s === 200 ? "" : s === 403 ? T.wrongMine : T.taken; });
  d.close(); toast(T.saved); await refresh(); renderPage();
}
const users = () => `<div class="card"><h2>${T.users}</h2>${status.users.map(n => `<div class="userrow"><span>${esc(n)}${n === status.user ? ` <small class="soft">(${T.you})</small>` : ""}</span><button class="btn" data-user="password" data-name="${esc(n)}">${T.passwordChange}</button>${n !== status.user ? `<button class="btn" data-user="remove" data-name="${esc(n)}">${T.userRemove}</button>` : ""}</div>`).join("")}
  <p class="soft small">${T.usersNote}</p><div class="tools" style="margin-top:14px"><button class="btn" data-user="add">${T.userAdd}</button><button class="btn" data-logout>${T.logout}</button></div></div>`;

/* ---- List ---- */
function shown() {
  const now = Date.now() / 1000, since = {week: now - 7 * 86400, month: now - 30 * 86400}[filter.range] ?? 0;
  const from = filter.range === "custom" && filter.from ? new Date(`${filter.from}T00:00`) / 1000 : since;
  const to = filter.range === "custom" && filter.to ? new Date(`${filter.to}T23:59:59`) / 1000 : Infinity;
  return trips.filter(d => d.start >= from && d.start <= to && (!filter.star || d.kept));
}
const stands = d => d.ready && d.dist < 100 && !d.kept && d.name !== trip?.name;
function renderList() {
  const all = shown(), still = all.filter(stands).length, found = filter.still ? all : all.filter(d => !stands(d)), sum = k => found.reduce((a, d) => a + d[k], 0);
  const chip = (id, text) => `<button class="chip" data-range="${id}" aria-pressed="${filter.range === id}">${text}</button>`;
  let last = "";
  $("#list").innerHTML = `<h1>${T.trips}</h1>
    <div class="chips" style="margin-top:16px">${chip("week", T.week)}${chip("month", T.month)}${chip("all", T.all)}${chip("custom", T.custom)}
      <button class="chip" data-star aria-pressed="${filter.star}">★ ${T.bookmarks}</button></div>
    ${filter.range === "custom" ? `<div class="dates"><input type="date" aria-label="${T.from}" value="${filter.from}"><input type="date" aria-label="${T.to}" value="${filter.to}"></div>` : ""}
    ${found.length ? `<p class="total soft num">${T.drives(found.length)} · ${km(sum("dist"))} · ${mins(sum("length"))} · ${T.engagedShare(Math.round(100 * (sum("engaged_s") + sum("override_s")) / Math.max(sum("length"), 1)))}</p>` : ""}
    ${still ? `<button class="quiet" data-still>${filter.still ? T.stillHide(still) : T.stillShow(still)}</button>` : ""}
    ${found.map(d => {
      const head = day(d.start), title = head === last ? "" : `<h2 class="day">${head}</h2>`; last = head;
      return `${title}<a class="trip" href="#/drive/${d.name}" ${trip?.name === d.name ? 'aria-current="true"' : ""}>
        <span class="top num"><span>${clock(d.start)} – ${clock(d.end)}</span><span>${mins(d.length)}</span></span>
        <p class="where soft">${esc(where(d))}</p>${band(d.states, d.length)}
        <span class="foot num"><span>${km(d.dist)}</span><span>${d.ready ? T.engagedShare(share(d)) : T.analysing}</span>
        ${d.alerts ? `<span class="bell">${T.warnings(d.alerts)}</span>` : ""}${d.kept ? `<span class="star">★ ${d.kept} min</span>` : ""}</span></a>`;
    }).join("") || `<p class="soft" style="margin-top:28px">${trips.length ? T.noneInRange : status.paired ? T.nothingYet : T.notPaired}</p>`}`;
}
$("#list").addEventListener("click", e => {
  const range = e.target.closest("[data-range]"), star = e.target.closest("[data-star]");
  if (e.target.closest("[data-still]")) { filter.still = !filter.still; return renderList(); }
  if (range) filter.range = range.dataset.range; else if (star) filter.star = !filter.star; else return;
  renderList();
});
$("#list").addEventListener("change", () => { [filter.from, filter.to] = [...$("#list").querySelectorAll("input")].map(i => i.value); renderList(); });

// Whether the video gets there. Not if it breaks, or takes far too long
const arrives = (video, what) => new Promise(done => {
  const end = e => { clearTimeout(timer); for (const n of [what, "error"]) video.removeEventListener(n, end); done(e?.type === what); }, timer = setTimeout(end, 20000);
  for (const n of [what, "error"]) video.addEventListener(n, end);
});
/* ---- Player: one clock over all minutes, two videos taking turns ---- */
class Player {
  constructor(drive, stage, tell) {
    Object.assign(this, {drive, stage, tell, time: 0, playing: false, camera: "q", index: -1, rate: 1});
    this.videos = [...stage.querySelectorAll("video")];
    this.videos.forEach(v => {
      v.onended = () => v === this.now && !this.held && this.next();
      v.onerror = () => v === this.now && v.dataset.src && this.failed();
    });
    this.seek(drive.minutes.findIndex(m => m.cameras.includes("q")) > 0 ? drive.minutes.find(m => m.cameras.includes("q")).t : 0);
    const tick = () => { if (!stage.isConnected) return this.stop(); this.advance(); this.frame = requestAnimationFrame(tick); };
    this.frame = requestAnimationFrame(tick);
  }
  get now() { return this.videos[0]; }
  get minute() { return this.drive.minutes[this.index]; }
  find(t) { return Math.max(this.drive.minutes.findLastIndex(m => m.t <= t + .001), 0); }
  source(i) { const m = this.drive.minutes[i]; return m?.cameras.includes(this.camera) ? `/video/${m.key}/${this.camera}.mp4` : ""; }
  none(on) { // no picture here, and why
    const box = $(".none", this.stage), why = this.minute?.paused; box.hidden = !on;
    if (on) box.innerHTML = why ? `<b>${T.paused}</b><span>${T.pausedWhy[why]}</span>` : `<b>${T.noVideo}</b><span>${T.noVideoText}</span>`;
  }
  put(video, src) { if (video.dataset.src === src) return; video.dataset.src = src; video.onloadedmetadata = null; src ? video.src = src : video.removeAttribute("src"); video.load(); }
  inside(t) { return Math.min(Math.max(t, 0), this.drive.length - .05); }
  seek(t) {
    this.chasing = null; this.time = this.inside(t);
    const i = this.find(this.time); this.show(i, this.time - this.drive.minutes[i].t);
  }
  // Dragging: only one jump at a time, then the newest position. A new jump for every move would never let a picture appear
  grab() { this.held = true; this.resume = this.playing; if (this.playing) this.pause(); }
  drag(t) { this.time = this.inside(t); this.tell(); if (!this.chasing) this.chase(); }
  release() { if (!this.held) return; this.held = false; this.index = -1; this.seek(this.time); if (this.resume) this.play(); }
  async chase() {
    const own = this.chasing = {}; let done = -1;
    while (this.chasing === own && done !== this.time) {
      done = this.time; const i = this.find(done), src = this.source(i), same = this.now.dataset.src === src, video = this.videos[same ? 0 : 1];
      let ok = !!src; // the old picture stays until the one of another minute is there
      if (ok) {
        this.put(video, src); ok = video.readyState > 0 || await arrives(video, "loadedmetadata");
        if (this.chasing !== own) return;
        if (ok) { video.currentTime = done - this.drive.minutes[i].t; ok = await arrives(video, "seeked"); }
        if (this.chasing !== own) return;
        if (ok && !same) this.videos.reverse();
      }
      this.index = i; this.videos[1].classList.remove("show"); this.now.classList.toggle("show", ok); this.none(!ok);
    }
    if (this.chasing === own) this.chasing = null;
  }
  show(i, at) {
    const changed = i !== this.index; this.index = i; const src = this.source(i);
    if (changed && src && this.videos[1].dataset.src === src) this.videos.reverse();
    this.put(this.now, src);
    this.videos[1].onloadedmetadata = null; this.videos[1].pause(); this.videos[1].classList.remove("show"); this.now.classList.toggle("show", !!src);
    this.none(!src);
    if (src) {
      const go = () => { if (Math.abs(this.now.currentTime - at) > .05) this.now.currentTime = at; this.now.playbackRate = this.rate; if (this.playing) this.now.play().catch(() => this.pause()); };
      this.now.onloadedmetadata = null; this.now.readyState ? go() : this.now.onloadedmetadata = go;
    }
    if (changed) this.put(this.videos[1], this.source(i + 1));
    this.last = performance.now(); this.tell();
  }
  next() { const m = this.drive.minutes[this.index + 1]; if (!m) return this.pause(); this.time = m.t; this.show(this.index + 1, 0); }
  failed() {
    if (this.camera === "q") { this.now.classList.remove("show"); this.none(true); return; }
    toast(T.noBigVideo); this.setCamera("q");
  }
  setCamera(c) { this.camera = c; this.index = -1; this.seek(this.time); }
  advance() {
    if (!this.playing) return;
    const now = performance.now(), passed = (now - this.last) / 1000 * this.rate; this.last = now;
    if (this.source(this.index)) { if (this.now.readyState >= 2 && !this.now.seeking) this.time = this.minute.t + Math.min(this.now.currentTime, this.minute.length); }
    else { this.time += Math.min(passed, 1); if (this.time >= this.minute.t + this.minute.length) return this.next(); }
    this.tell();
  }
  play() { if (this.time >= this.drive.length - .2) this.seek(0); this.playing = true; this.last = performance.now(); if (this.source(this.index)) this.now.play().catch(() => this.pause()); this.tell(); }
  pause() { this.playing = false; this.videos.forEach(v => v.pause()); this.tell(); }
  toggle() { this.playing ? this.pause() : this.play(); }
  stop() { cancelAnimationFrame(this.frame); this.videos.forEach(v => { v.pause(); v.removeAttribute("src"); v.load(); }); }
}

/* ---- Drive ---- */
let player, view = {};
const at = (rows, t) => { let a = 0, b = rows.length; while (a < b) { const m = (a + b) >> 1; rows[m][0] <= t ? a = m + 1 : b = m; } return rows[a - 1]; };
// The signs look as on the device (speed_limit_ahead.py in the fork, same measures): at the top left a folded map or an eye says where a limit comes from
const SOURCES = {
  map: `<path d="M-13-11v18l7.5 4v-18zM-4-7v18l7.5-4v-18zM5-11v18l7.5 4v-18z"/>`,
  camera: `<path fill-rule="evenodd" d="M-17 0C-15 -6 -8-12 0-12S15 -6 17 0 8 12 0 12 -15 6-17 0zM-8 0a8 8 0 1 0 16 0a8 8 0 1 0-16 0z"/><circle r="3.75"/>`};
const ROADWORKS = `<g transform="translate(0 7) scale(1.6)"><path fill="#fff" d="M0-24 22 15h-44z"/><path fill="#c92231" d="M0-21.5 19.8 13.3h-39.6z"/><path fill="#fff" d="M0-15 13.8 9.3h-27.6z"/><circle cx="-.5" cy="-5.5" r="2.3"/><path fill="none" stroke="#000" stroke-width="2.2" d="M-1-3-3 3-6 8M-3 3 0 8M-1-2 3 2M0-1 6 6"/><path d="M6 3.5 9.5 8.7h-7z"/></g>`;
function signHtml(limit, size, from, kind) {
  const n = limit > 99 ? 25 : 35, source = SOURCES[from] ? `<g transform="translate(-29.5 -34.5)"><g fill="#000" opacity=".5" transform="translate(1.5 1.5)">${SOURCES[from]}</g><g fill="#fff">${SOURCES[from]}</g></g>` : "";
  const face = limit ? `<circle r="36" fill="#c92231"/><circle r="28" fill="#fff"/><text y="${.37 * n}" font-size="${n}">${limit}</text>`
    : kind === "roadworks" ? ROADWORKS : `<circle r="36" fill="#fff"/><path stroke="#333" stroke-width="7" d="M-23 23 23-23"/><circle r="34.5" fill="none" stroke="#333" stroke-width="2"/>`;
  return `<svg class="sign" viewBox="-36 -36 72 72" width="${size}" height="${size}" aria-hidden="true">${face}${source}</svg>`;
}

// The limits at that time: [name, km/h, where from], -1 is the end of all limits. Without any of the two, the one Speed Limit Assist had
function posted(t) {
  const out = [[T.byMap, at(trip.map, t)?.[1], "map"], [T.byCamera, at(trip.camera || [], t)?.[1], "camera"]].filter(l => l[1]), own = at(trip.speed, t)?.[3];
  return out.length || !own ? out : [[T.limit, own]];
}
// The parts without video, as [begin, end]
function unfilmed() {
  const out = [];
  for (const m of trip.minutes) if (m.paused) { if (out.at(-1)?.[1] >= m.t - .1) out.at(-1)[1] = m.t + m.length; else out.push([m.t, m.t + m.length]); }
  return out;
}
const MIN_HATCH = 6; // px, a few seconds would be invisible in a long drive
function renderTrip() {
  const d = trip, hasMap = d.map.some(l => l[1] > 0), cams = [...new Set(d.minutes.flatMap(m => m.cameras))], total = Math.max(d.length, 1);
  const arc = 2 * Math.PI * 52, parts = [[d.engaged_s, COLOR[1]], [d.override_s, COLOR[2]], [d.off_s, COLOR[0]]];
  let pos = 0;
  const ring = parts.map(([s, c]) => { const l = arc * s / total, gap = s && s < total ? 2 : 0, out = `<circle cx="64" cy="64" r="52" fill="none" stroke="${c}" stroke-width="15" stroke-dasharray="${Math.max(l - gap, 0)} ${arc}" stroke-dashoffset="${-pos}"/>`; pos += l; return out; }).join("");
  $("#detail").innerHTML = `
  <header class="head"><a class="iconb back" href="#/drives" aria-label="${T.backToList}">${icon("back")}</a>
    <div><h1>${day(d.start)}</h1><p class="num">${clock(d.start)} – ${clock(d.end)} · ${esc(where(d))}${d.breaks.length ? ` · ${T.breaks(d.breaks.length, mins(d.breaks.reduce((a, b) => a + b[1], 0)))}` : ""}</p></div></header>
  <div class="grid"><div class="col">
    <div class="stage"><video playsinline muted preload="auto"></video><video playsinline muted preload="auto"></video>
      <div class="none" hidden></div>
      <button class="tap" aria-label="${T.playPause}"></button><div class="hud num"></div>
      <div class="ctl"><div class="line mini" id="miniline"><i></i>${unfilmed().map(([a, b]) => `<u style="left:min(${100 * a / total}%, 100% - ${MIN_HATCH}px);width:max(${100 * (b - a) / total}%, ${MIN_HATCH}px)"></u>`).join("")}<span class="head-line"></span></div><button data-a="back" aria-label="${T.back10}">${icon("back10")}</button><button data-a="play" aria-label="${T.play}">${icon("play")}</button>
        <button data-a="fwd" aria-label="${T.fwd10}">${icon("fwd10")}</button><span class="time num"></span>
        <button class="text num" data-a="rate">1×</button>${cams.length > 1 ? `<button class="text" data-a="cam">${T.cameras.q}</button>` : ""}
        <button data-a="full" aria-label="${T.full}">${icon("full")}</button></div></div>
    <div class="card bandcard"><div class="line" id="bandline" role="slider" tabindex="0" aria-label="${T.timeline}" aria-valuemin="0" aria-valuemax="${Math.round(d.length)}"><canvas></canvas><span class="head-line"></span></div>
      <div class="legend">${[1, 2, 0].map(s => `<span><span class="dot" style="--c:${COLOR[s]}"></span>${T.states[s]}</span>`).join("")}${unfilmed().length ? `<span><span class="hatch"></span>${T.unfilmed}</span>` : ""}</div></div>
    <div class="card tempo"><h2>${T.speed}</h2><div class="line" id="speedline"><canvas></canvas><span class="head-line"></span><div class="tip num"></div></div>
      <div class="legend"><span><i style="--c:#e8ecef"></i>${T.driven}</span><span><i style="--c:#c98a2b"></i>${T.setSpeed}</span><span><i style="--c:#e0484a"></i>${hasMap ? `${T.limit} (${T.byMap})` : T.limit}</span>${d.camera?.some(l => l[1]) ? `<span><i style="--c:#5b9bd5"></i>${T.limit} (${T.byCamera})</span>` : ""}<span>km/h</span></div></div>
    <div class="tools main-tools"><button class="btn" data-a="keep"></button><button class="btn" data-a="clip">${icon("clip")}${T.clip}</button></div>
    <div class="card clip" hidden></div>
    <div class="card filecard"><details><summary>${T.files}${icon("down")}</summary><div class="inner"></div></details></div>
  </div><div class="col">
    <div id="map" aria-label="${T.mapOfTrip}"></div>
    <div class="card stats"><div class="ring"><svg viewBox="0 0 128 128" role="img" aria-label="${T.engagedAria(share(d))}"><g transform="rotate(-90 64 64)">${ring}</g>
        <text x="64" y="66" text-anchor="middle" fill="#e8ecef" font-size="25" font-weight="600">${T.percent(share(d))}</text><text x="64" y="84" text-anchor="middle" fill="#98a3ac" font-size="11">${T.engaged}</text></svg>
      <dl class="num"><span class="dot" style="--c:${COLOR[1]}"></span><dt>${T.states[1]}</dt><dd class="soft">${mins(d.engaged_s)}</dd>
        <span class="dot" style="--c:${COLOR[2]}"></span><dt>${T.overrides}</dt><dd class="soft">${mins(d.override_s)}</dd>
        ${Object.entries(d.overrides).map(([k, [n, s]]) => `<dt class="sub">${T.ways[k]}</dt><dd class="soft">${n}${n && k !== "brake" ? ` · ${mins(s)}` : ""}</dd>`).join("")}
        <span class="dot" style="--c:${COLOR[0]}"></span><dt>${T.states[0]}</dt><dd class="soft">${d.disengages} · ${mins(d.off_s)}</dd></dl></div>
      <div class="facts num"><div><b>${km(d.dist)}</b><span>${T.distance}</span></div><div><b>${mins(d.length)}</b><span>${T.duration}</span></div>
        <div><b>${Math.round(Math.max(0, ...d.speed.map(s => s[1])))} km/h</b><span>${T.top}</span></div></div></div>
    <div class="card eventcard"><h2>${T.events}</h2><div class="chips"></div><ul class="events"></ul></div>
  </div></div>`;
  view.map?.remove();
  view = {hidden: new Set(d.events.length > 60 ? ["slow"] : []), clip: null};
  player?.stop();
  player = new Player(d, $(".stage"), sync);
  scrub($("#bandline"), 0); scrub($("#speedline"), LEFT); scrub($("#miniline"), 0);
  renderEvents(); renderFiles(); drawLines(); sync();
  try { openMap(); } catch (e) { console.error(e); view.here = null; $("#map").innerHTML = `<div class="empty">${T.noMap}</div>`; }
}
const visible = () => trip.events.filter(e => !view.hidden.has(groupOf(e.kind)));
function renderEvents() {
  const groups = Object.entries(GROUPS).filter(([, g]) => trip.events.some(e => g.kinds.includes(e.kind)));
  $("#detail .eventcard .chips").innerHTML = groups.map(([id, g]) => `<button class="chip" data-group="${id}" aria-pressed="${!view.hidden.has(id)}"><span class="dot" style="--c:${g.color}"></span>${T.groups[id]} <span class="num">${trip.events.filter(e => g.kinds.includes(e.kind)).length}</span></button>`).join("");
  const mark = e => e.kind === "sign" || e.kind === "limit" || e.kind === "offer" ? signHtml(e.limit, 28, e.kind === "sign" || e.source === "car" ? "camera" : e.source, e.sign) : `<span style="color:${GROUPS[groupOf(e.kind)].color}">${icon(e.kind === "critical" ? "warning" : e.kind === "bookmark" ? "star" : e.kind)}</span>`;
  $(".events").innerHTML = visible().map(e => `<li><button data-t="${e.t}"><time class="num">${span(e.t)}</time><span class="mark">${mark(e)}</span><span>${esc(eventText(e))}</span></button></li>`).join("") || `<li class="soft" style="padding:8px">${T.nothingSelected}</li>`;
}
function renderFiles() {
  $("details .inner").innerHTML = `<table class="files">${trip.minutes.map((m, i) => `<tr><td colspan="2" class="soft num">${T.minute} ${i} · ${clock(m.start)}${m.kept ? " · ★" : ""}</td></tr>` + m.files.map(([f, s]) => `<tr><td><a href="/file/${m.key}/${encodeURIComponent(f)}" download>${esc(f)}</a></td><td class="soft num">${bytes(s)}</td></tr>`).join("")).join("")}</table>`;
}

/* ---- Timeline and speed ---- */
function canvas(line, height) {
  const c = $("canvas", line), w = line.clientWidth, r = devicePixelRatio || 1;
  c.width = Math.round(w * r); c.height = Math.round(height * r); c.style.height = `${height}px`;
  const g = c.getContext("2d"); g.scale(r, r); g.font = "500 12px Inter,sans-serif"; return [g, w];
}
const LEFT = 30, MAX_TOP = 14;
function drawLines() {
  const d = trip, L = d.length;
  { const [g, w] = canvas($("#bandline"), 46), y = 18, h = 18;
    g.save(); g.beginPath(); g.roundRect(0, y, w, h, 6); g.clip();
    d.states.forEach(([t, s], i) => { g.fillStyle = COLOR[s]; g.fillRect(w * t / L, y, Math.max(w * ((d.states[i + 1]?.[0] ?? L) - t) / L, .6), h); });
    for (const [a, b] of unfilmed()) {
      const wide = Math.max(w * (b - a) / L, MIN_HATCH), x = Math.min(w * a / L, w - wide);
      g.save(); g.beginPath(); g.rect(x, y, wide, h); g.clip(); g.fillStyle = "#12161a"; g.fillRect(x, y, wide, h);
      g.strokeStyle = "#e8ecef"; g.lineWidth = 1.5; g.beginPath(); for (let i = Math.floor(x / 5) * 5 - h; i < x + wide; i += 5) { g.moveTo(i, y + h); g.lineTo(i + h, y); } g.stroke(); g.restore();
    }
    g.fillStyle = "#12161a"; for (const [t] of d.breaks) g.fillRect(w * t / L - 2, y, 4, h);
    g.restore();
    for (const m of d.minutes) if (m.kept) { g.fillStyle = "#f0c04f"; g.fillRect(w * m.t / L + 1, y + h + 5, Math.max(w * m.length / L - 2, 2), 4); }
    for (const e of visible()) { g.fillStyle = GROUPS[groupOf(e.kind)].color; g.beginPath(); g.arc(Math.min(Math.max(w * e.t / L, 4), w - 4), 8, 3.6, 0, 7); g.fill(); g.strokeStyle = "#12161a"; g.lineWidth = 1.5; g.stroke(); } }
  { const line = $("#speedline"), H = 190, [g, w] = canvas(line, H), top = MAX_TOP, bottom = H - 22;
    const max = Math.max(50, Math.ceil(Math.max(0, ...d.speed.flatMap(s => s.slice(1)), ...[...d.map, ...d.camera || []].map(l => l[1])) / 10) * 10 + 5), step = max > 130 ? 50 : max > 70 ? 25 : 10;
    const X = t => LEFT + (w - LEFT) * t / L, Y = v => bottom - (bottom - top) * v / max;
    g.textBaseline = "middle"; g.lineWidth = 1;
    for (let v = 0; v < max; v += step) { g.strokeStyle = v ? "#232b32" : "#3a454e"; g.beginPath(); g.moveTo(LEFT, Y(v)); g.lineTo(w, Y(v)); g.stroke(); g.fillStyle = "#98a3ac"; g.textAlign = "right"; g.fillText(v, LEFT - 7, Y(v)); }
    const every = [10, 30, 60, 120, 300, 600, 1200, 1800].find(s => L / s <= Math.max(w / 85, 2)) ?? 3600;
    g.textAlign = "center"; for (let t = every; t < L - every * .3; t += every) g.fillText(span(t), X(t), H - 8);
    const draw = (k, color, width, steps) => { g.strokeStyle = color; g.lineWidth = width; g.lineJoin = "round"; g.beginPath(); let on = false, y;
      for (const s of d.speed) { const v = s[k]; if (k > 1 && !v) { on = false; continue; } const x = X(s[0]), n = Y(v); if (!on) g.moveTo(x, n); else { if (steps) g.lineTo(x, y); g.lineTo(x, n); } on = true; y = n; } g.stroke(); };
    const level = (rows, color, width) => { g.strokeStyle = color; g.lineWidth = width; g.beginPath();
      rows.forEach(([t, v], i) => { if (v <= 0) return; if (rows[i - 1]?.[1] > 0) g.lineTo(X(t), Y(v)); else g.moveTo(X(t), Y(v)); g.lineTo(X(rows[i + 1]?.[0] ?? L), Y(v)); }); g.stroke(); };
    g.globalAlpha = .55; if (d.map.some(l => l[1] > 0)) level(d.map, "#e0484a", 6); else draw(3, "#e0484a", 6, true);
    g.globalAlpha = 1; level(d.camera || [], "#5b9bd5", 8); draw(2, "#c98a2b", 2, true); draw(1, "#e8ecef", 2, false); }
}
function scrub(line, left) {
  const t = e => { const r = line.getBoundingClientRect(); return trip.length * Math.min(Math.max((e.clientX - r.left - left) / (r.width - left), 0), 1); };
  let down = false;
  line.onpointerdown = e => { if (e.button) return; down = true; line.setPointerCapture(e.pointerId); player.grab(); player.drag(t(e)); };
  line.onpointermove = e => { if (down) player.drag(t(e)); tip(line, t(e)); };
  line.onpointerup = line.onpointercancel = () => { if (down) player.release(); down = false; };
  line.onpointerleave = () => { const b = $(".tip", line); if (b) b.style.display = "none"; };
}
function tip(line, t) {
  const box = $(".tip", line), s = box && at(trip.speed, t); if (!s) return;
  const w = line.clientWidth, x = LEFT + (w - LEFT) * t / trip.length;
  box.innerHTML = `${span(t)} · <b>${Math.round(s[1])}</b> km/h${s[2] ? ` · ${T.setSpeed} ${s[2]}` : ""}${posted(t).map(([name, v]) => ` · ${name} ${v > 0 ? v : T.noLimit}`).join("")}`;
  box.style.display = "block"; box.style.left = `${Math.min(Math.max(x, box.offsetWidth / 2), w - box.offsetWidth / 2)}px`;
}
function sync() {
  if (!player || !trip) return;
  const t = player.time, s = at(trip.speed, t), key = `${Math.round(t * 4)}|${player.playing}|${player.camera}|${player.rate}`;
  const f = t / trip.length;
  for (const line of ["#bandline", "#miniline"]) $(`${line} .head-line`).style.left = `${100 * f}%`;
  $("#miniline i").style.width = `${100 * f}%`;
  $("#speedline .head-line").style.left = `calc(${LEFT}px + (100% - ${LEFT}px) * ${f})`;
  if (view.here) { const p = position(t); if (p) view.here.setLngLat(p); }
  if (view.key === key) return; view.key = key;
  $(".stage .time").textContent = `${span(t)} / ${span(trip.length)}`;
  $("#bandline").setAttribute("aria-valuenow", Math.round(t)); $("#bandline").setAttribute("aria-valuetext", span(t));
  const b = $("[data-a=play]"); if (view.playing !== player.playing) { b.innerHTML = icon(player.playing ? "pause" : "play"); b.setAttribute("aria-label", player.playing ? T.pause : T.play); view.playing = player.playing; }
  $("[data-a=rate]").textContent = `${player.rate}×`; const cam = $("[data-a=cam]"); if (cam) cam.textContent = T.cameras[player.camera];
  $(".hud").innerHTML = s ? `<span><b>${Math.round(s[1])}</b> <small>km/h</small></span>${posted(t).map(([name, v, from]) => `<span class="posted" role="img" aria-label="${name}: ${v > 0 ? v : T.noLimit}">${signHtml(Math.max(v, 0), 44, from)}</span>`).join("")}${s[2] ? `<span class="set">${T.setSpeed}<b>${s[2]}</b></span>` : ""}` : "";
  const m = trip.minutes[player.find(t)], keep = $("[data-a=keep]"); keep.classList.toggle("on", m.kept); keep.innerHTML = `${icon("star")}${m.kept ? T.kept : T.keep}`;
  const list = visible(); let now = -1; list.forEach((e, i) => { if (e.t <= t + .3 && t - e.t < 8) now = i; });
  if (now !== view.now) { view.now = now; const box = $(".events"); [...box.children].forEach((li, i) => li.firstChild.classList?.toggle("now", i === now)); const li = box.children[now]; if (li && player.playing) box.scrollTo({top: li.offsetTop - box.offsetTop - 120, behavior: "smooth"}); }
}

/* ---- Map, completely from this server ---- */
maplibregl.setWorkerUrl("/lib/maplibre-gl-worker.mjs");
maplibregl.addProtocol("pmtiles", new pmtiles.Protocol().tile);
function position(t) {
  const a = at(trip.track, t); if (!a) return trip.track[0] && [trip.track[0][2], trip.track[0][1]];
  const b = trip.track[trip.track.indexOf(a) + 1]; if (!b || b[0] - a[0] > 5) return [a[2], a[1]];
  const f = (t - a[0]) / (b[0] - a[0]); return [a[2] + (b[2] - a[2]) * f, a[1] + (b[1] - a[1]) * f];
}
function pieces() {
  const out = []; let run = null, before = null;
  for (const p of trip.track) {
    const s = at(trip.states, p[0])?.[1] ?? 0, here = [p[2], p[1]], jump = before && (p[0] - before[0] > 8 || trip.breaks.some(([t]) => t > before[0] && t <= p[0]));
    if (!run || run.s !== s || jump) { run = {s, c: run && !jump ? [run.c.at(-1), here] : [here]}; out.push(run); } else run.c.push(here);
    before = p;
  }
  return {type: "FeatureCollection", features: out.filter(r => r.c.length > 1).map(r => ({type: "Feature", properties: {s: r.s}, geometry: {type: "LineString", coordinates: r.c}}))};
}
function newMap(box, bounds) {
  const flavor = {...basemaps.namedFlavor("dark"), background: "#0f1316", earth: "#12171b", water: "#0c1a24", park_a: "#121c18", park_b: "#121c18", wood_a: "#121c18", wood_b: "#121c18", buildings: "#171d22",
    minor_a: "#262e35", minor_b: "#262e35", minor_service: "#20272d", major: "#343e47", highway: "#414d57", link: "#343e47", city_label: "#b4bec6", city_label_halo: "#0f1316", subplace_label: "#7e8992", subplace_label_halo: "#0f1316", roads_label_minor: "#77828b", roads_label_major: "#87929b"};
  const style = {version: 8, glyphs: `${location.origin}/map/fonts/{fontstack}/{range}.pbf`, sprite: `${location.origin}/map/sprites/dark`,
    sources: status.map ? {map: {type: "vector", url: `pmtiles://${location.origin}/map/map.pmtiles`, attribution: '© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>'}} : {},
    layers: status.map ? basemaps.layers("map", flavor, {lang: LANG}) : [{id: "empty", type: "background", paint: {"background-color": "#0f1316"}}]};
  const map = new maplibregl.Map({container: box, style, bounds, fitBoundsOptions: {padding: 44, maxZoom: 15}, attributionControl: {compact: true}, dragRotate: false, pitchWithRotate: false, cooperativeGestures: matchMedia("(pointer:coarse)").matches,
    locale: {"CooperativeGesturesHandler.MobileHelpText": T.twoFingers, "CooperativeGesturesHandler.WindowsHelpText": T.ctrlZoom, "CooperativeGesturesHandler.MacHelpText": T.ctrlZoom}});
  map.touchZoomRotate.disableRotation();
  return map;
}
function openMap() {
  view.map?.remove(); const box = $("#map");
  if (!trip.track.length) { box.innerHTML = `<div class="empty">${T.noPosition}</div>`; return; }
  const map = view.map = newMap(box, trip.track.reduce((b, p) => b.extend([p[2], p[1]]), new maplibregl.LngLatBounds())), own = trip;
  map.on("load", () => {
    map.addSource("way", {type: "geojson", data: pieces()});
    const below = map.getStyle().layers.find(l => l.type === "symbol")?.id, line = {type: "line", source: "way", layout: {"line-cap": "round", "line-join": "round"}};
    map.addLayer({...line, id: "edge", paint: {"line-color": "#0b0e11", "line-width": 9}}, below);
    map.addLayer({...line, id: "way", paint: {"line-color": ["match", ["get", "s"], 1, COLOR[1], 2, COLOR[2], "#8a959e"], "line-width": 5}}, below);
    document.body.dataset.map = "ready";
  });
  map.on("click", e => {
    const near = own.track.map(p => [Math.hypot(...Object.values(map.project([p[2], p[1]])).map((v, i) => v - [e.point.x, e.point.y][i])), p[0]]).reduce((a, b) => b[0] < a[0] ? b : a);
    if (near[0] < 40) player.seek(near[1]);
  });
  const dot = document.createElement("div"); dot.className = "here";
  view.here = new maplibregl.Marker({element: dot}).setLngLat(position(player.time)).addTo(map);
}

/* ---- Map with all drives of the statistics. It outlives the page around it, which is drawn again when something changes ---- */
const all = {box: null, map: null, ways: {}, version: "", shown: "", range: "", loading: false};
function closeAll() { all.map?.remove(); Object.assign(all, {box: null, map: null, shown: "", range: ""}); }
function showAll(rows, range) {
  const place = $("#allways"); if (!place) return closeAll();
  all.box ??= Object.assign(document.createElement("div"), {className: "allmap"}); place.append(all.box);
  const version = trips.map(d => d.version).join();
  if (version !== all.version && !all.loading) {
    all.loading = true;
    api("/api/ways").then(r => { all.ways = r.ways; all.version = version; }).catch(() => { all.version = version; }).finally(() => { all.loading = false; if (page() === "stats") renderPage(); });
  }
  if (!all.version) return;
  const found = rows.filter(d => all.ways[d.name]), shown = range + found.map(d => d.name + d.version).join(); if (shown === all.shown) return;
  all.shown = shown;
  if (!found.length) { all.map?.remove(); all.map = null; all.box.innerHTML = `<div class="empty">${T.noPosition}</div>`; return; }
  const data = {type: "FeatureCollection", features: found.toReversed().map(d => ({type: "Feature", properties: {name: d.name}, geometry: {type: "MultiLineString", coordinates: all.ways[d.name]}}))};
  const bounds = new maplibregl.LngLatBounds(); for (const d of found) for (const line of all.ways[d.name]) for (const p of line) bounds.extend(p);
  all.data = data;
  if (all.map) { all.map.getSource("ways")?.setData(data); if (range !== all.range) all.map.fitBounds(bounds, {padding: 40, maxZoom: 14, duration: 400}); all.range = range; return; }
  all.range = range; all.box.innerHTML = "";
  try {
    const map = all.map = newMap(all.box, bounds);
    map.on("load", () => {
      map.addSource("ways", {type: "geojson", data: all.data});
      const below = map.getStyle().layers.find(l => l.type === "symbol")?.id;
      map.addLayer({id: "ways", type: "line", source: "ways", layout: {"line-cap": "round", "line-join": "round"}, paint: {"line-color": "#5b9bd5", "line-width": ["interpolate", ["linear"], ["zoom"], 8, 2, 14, 5], "line-opacity": .55}}, below);
      document.body.dataset.allmap = "ready";
    });
    // the newest drive near the finger is drawn last and comes first
    const near = e => map.getLayer("ways") && map.queryRenderedFeatures([[e.point.x - 8, e.point.y - 8], [e.point.x + 8, e.point.y + 8]], {layers: ["ways"]})[0];
    map.on("click", e => { const d = near(e); if (d) location.hash = `#/drive/${d.properties.name}`; });
    map.on("mousemove", e => { map.getCanvas().style.cursor = near(e) ? "pointer" : ""; });
  } catch (e) { console.error(e); all.map = null; all.box.innerHTML = `<div class="empty">${T.noMap}</div>`; }
}

/* ---- Controls ---- */
function renderClip() {
  const box = $(".clip"), c = view.clip; box.hidden = !c; if (!c) return;
  const cams = [...new Set(trip.minutes.filter(m => m.t < c.to && m.t + m.length > c.from).flatMap(m => m.cameras))], length = c.to - c.from, ok = length > 0 && length <= 900 && cams.length;
  if (!cams.includes(c.cam)) c.cam = cams[0];
  box.innerHTML = `<h2 style="margin:0">${T.clipSave}</h2><p class="num">${T.clipRange(span(c.from), span(c.to))} · ${length > 0 ? mins(length) : T.clipWrong}</p>
    <div class="row"><button class="btn" data-clip="from">${T.clipFrom}</button><button class="btn" data-clip="to">${T.clipTo}</button>
    ${cams.length ? `<select aria-label="${T.camera}">${cams.map(k => `<option value="${k}" ${k === c.cam ? "selected" : ""}>${T.cameras[k]}</option>`).join("")}</select>` : ""}
    <a class="btn main" ${ok ? `href="/clip?name=${trip.name}&from=${c.from.toFixed(2)}&to=${c.to.toFixed(2)}&cam=${c.cam}" download` : 'aria-disabled="true" style="opacity:.45"'}>${icon("load")}${T.save}</a></div>
    <p class="soft">${T.clipNote}</p>`;
}
$("#detail").addEventListener("change", e => { if (e.target.matches(".clip select")) { view.clip.cam = e.target.value; renderClip(); } });
$("#detail").addEventListener("click", attempt(async e => {
  const b = e.target.closest("button,a"); if (!b || !trip) return;
  if (b.dataset.t) return player.seek(+b.dataset.t);
  if (b.matches(".tap")) return player.toggle();
  if (b.dataset.group) { view.hidden.has(b.dataset.group) ? view.hidden.delete(b.dataset.group) : view.hidden.add(b.dataset.group); view.now = -1; renderEvents(); drawLines(); return; }
  if (b.dataset.clip) { view.clip[b.dataset.clip] = player.time; return renderClip(); }
  switch (b.dataset.a) {
    case "play": return player.toggle();
    case "back": return player.seek(player.time - 10);
    case "fwd": return player.seek(player.time + 10);
    case "rate": player.rate = {1: 2, 2: 4, 4: 1}[player.rate]; player.now.playbackRate = player.rate; return sync();
    case "cam": { const cams = [...new Set(trip.minutes.flatMap(m => m.cameras))]; return player.setCamera(cams[(cams.indexOf(player.camera) + 1) % cams.length]); }
    case "full": return document.fullscreenElement ? document.exitFullscreen() : $(".stage").requestFullscreen();
    case "clip": view.clip = view.clip ? null : {from: Math.max(0, player.time - 30), to: Math.min(trip.length, player.time + 30), cam: player.camera}; return renderClip();
    case "keep": {
      const here = player.minute, on = !here.kept; // set: two before, one after. Remove: the whole connected part
      let chosen = trip.minutes.slice(Math.max(player.index - 2, 0), player.index + 2);
      if (!on) { const i = trip.minutes.indexOf(here); let a = i, z = i; while (trip.minutes[a - 1]?.kept) a--; while (trip.minutes[z + 1]?.kept) z++; chosen = trip.minutes.slice(a, z + 1); }
      await api("/api/keep", {minutes: chosen.map(m => m.key), on});
      chosen.forEach(m => m.kept = on); view.key = ""; drawLines(); renderFiles(); sync();
      toast(on ? T.keptToast(chosen.length) : T.unkeptToast); await refresh();
    }
  }
}));
document.addEventListener("keydown", e => {
  if (!trip || e.target.matches("input,select,button,summary") || e.ctrlKey || e.metaKey || $("#dialog").open) return;
  const go = {" ": () => player.toggle(), ArrowLeft: () => player.seek(player.time - 5), ArrowRight: () => player.seek(player.time + 5)}[e.key];
  if (go) { e.preventDefault(); go(); }
});
let resizing; addEventListener("resize", () => { clearTimeout(resizing); resizing = setTimeout(() => trip && drawLines(), 120); });

/* ---- Storage and device ---- */
// Codes to confirm, and the steps while a device may search for this server
const asking = () => status.pending.map(p => `<div class="card ask"><h2>${T.askTitle}</h2><p class="soft">${T.askText}</p><p class="code num">${esc(p.code)}</p>
  <div class="tools"><button class="btn main" data-allow="${esc(p.id)}">${T.askYes}</button><button class="btn" data-deny="${esc(p.id)}">${T.askNo}</button></div></div>`).join("");
const pairing = () => status.pairing_open ? `<p>${T.pairSearch(Math.ceil(status.pairing_open / 60))}</p><ol class="steps">${T.pairSteps.map(s => `<li>${s}</li>`).join("")}</ol><div class="tools"><button class="btn" data-pair="">${T.pairClose}</button></div>`
  : `<p class="soft">${T.pairText}</p><div class="tools"><button class="btn ${status.paired ? "" : "main"}" data-pair="1">${status.paired ? T.pairAgain : T.pairOpen}</button></div>`;
const inline = s => esc(s).replace(/\*\*(.+?)\*\*/g, "<b>$1</b>"), points = rows => `<ul class="points">${rows.map(p => `<li>${inline(p)}</li>`).join("")}</ul>`;
const updating = () => status.update ? `<div class="card ask"><h2>${T.updateTitle(esc(status.update.version))}</h2>${(status.update.changes || []).map(c => points(c.points)).join("")}<p class="soft">${status.update.rebuild ? T.updateRebuild : T.updateText}</p>${status.update.rebuild ? "" : `<div class="tools"><button class="btn main" data-update>${T.updateDo}</button></div>`}</div>` : "";
// How far the transfer is. Kept up to date in place, because drawing the whole page again would disturb
const syncBox = () => '<div data-sync hidden></div>';
function showSync() {
  const s = status.sync, share = s?.left ? Math.min(99, Math.floor(100 * s.done / (s.done + s.left))) : 0;
  document.querySelectorAll("[data-sync]").forEach(box => {
    box.hidden = !s; if (!s) return;
    box.className = `card sync${s.active ? " active" : ""}`;
    box.innerHTML = `<div class="heading"><h2><span class="dot" style="--c:var(--${s.active ? "on" : "off"})"></span>${s.active ? T.syncing : T.syncPaused}</h2>${s.left ? `<b class="num">${T.percent(share)}</b>` : ""}</div>
      ${s.left ? `<div class="usage" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${share}" aria-label="${T.syncing}"><i style="width:${share}%;background:var(--on)"></i></div><p class="soft num">${T.syncLeft(bytes(s.done), bytes(s.done + s.left), s.files)}</p>` : ""}`;
  });
}
const welcome = () => syncBox() + asking() + updating() + (status.paired && !status.pairing_open ? "" : `<div class="card ask"><h2>${status.paired ? T.device : T.notPaired}</h2>${pairing()}</div>`);
function renderMore() {
  const s = status, top = Math.max(Math.floor((s.used + s.free) / 1e9), Math.ceil(s.limit / 1e9), 10), whole = s.limit || s.used + s.free, pct = b => `${Math.min(100, 100 * b / Math.max(whole, 1))}%`;
  const label = gb => gb ? `${num(gb, 0)} GB` : T.never;
  $("#more").innerHTML = `<div class="sheet"><h1>${T.settings}</h1>${syncBox()}${asking()}${updating()}
    <div class="card"><h2>${T.storage}</h2><span class="big num">${bytes(s.used)}</span> <span class="soft">${T.used(s.limit && bytes(s.limit))}</span>
      <div class="usage">${s.kept ? `<i style="width:${pct(s.kept)};background:var(--star)"></i>` : ""}<i style="width:${pct(s.used - s.kept)};background:var(--on)"></i></div>
      <div class="legend num"><span><span class="dot" style="--c:var(--star)"></span>${T.bookmarks} ${bytes(s.kept)}</span><span><span class="dot" style="--c:var(--on)"></span>${T.others} ${bytes(s.used - s.kept)}</span><span><span class="dot" style="--c:var(--raised)"></span>${T.usable} ${bytes(s.free)}</span></div></div>
    <div class="card"><h2 style="margin:0 0 4px">${T.most}</h2><label for="limit" class="big num" id="limit-text">${label(s.limit / 1e9)}</label>
      <input type="range" id="limit" min="0" max="${top}" step="${top > 1000 ? 10 : 1}" value="${Math.round(s.limit / 1e9)}">
      <p class="soft">${T.limitNote(num(s.min_free / 1e9, 0))}</p>
      <div class="tools" style="margin-top:16px"><button class="btn main" data-limit disabled>${T.apply}</button></div></div>
    <div class="card"><h2>${T.device}</h2><p class="soft">${s.paired ? `${T.paired} ${s.received ? T.received(`${day(s.received)}, ${clock(s.received)}`) : T.nothingReceived}` : T.notPaired}</p><div class="pairing">${pairing()}</div></div>${users()}<div class="card"><h2>${T.clock}</h2><div class="chips">${["", "24", "12"].map(c => `<button class="chip" data-clock="${c}" aria-pressed="${c === s.clock}">${T.clocks[c || "auto"]}</button>`).join("")}</div><p class="soft small">${T.clockNote(esc(s.user))}</p></div><div class="card"><h2>${T.updates}</h2><p class="soft">${T.updatesText}</p><div class="tools" style="margin-top:14px"><button class="btn" data-search>${T.search}</button></div></div><p class="soft small">${T.version(esc(s.version))} · <a href="#/changelog">${T.changelog}</a> · <a href="https://github.com/psierra117/local-connect" target="_blank" rel="noopener noreferrer">${T.repository}</a></p></div>`;
  $("#limit").oninput = e => { $("#limit-text").textContent = label(+e.target.value); $("[data-limit]").disabled = +e.target.value === Math.round(status.limit / 1e9); };
}
// The changelog is written in Markdown: a headline for each version and its points
const order = v => v.split(".").reduce((a, n) => a * 1000 + +n, 0);
const renderLog = attempt(async () => {
  const box = $("#log"), head = `<header class="head"><a class="iconb back" href="#/settings" aria-label="${T.settings}">${icon("back")}</a><h1>${T.changelog}</h1></header>`;
  box.innerHTML = `<div class="sheet log">${head}<p class="soft">${T.loading}</p></div>`;
  const log = await api("/api/changelog");
  const cards = log.text.split(/^## /m).slice(1).map(part => {
    const [title, ...lines] = part.trim().split("\n"), v = title.trim(), now = v === status.version, rows = lines.filter(l => l.startsWith("* ")).map(l => l.slice(2));
    return `<div class="card"><div class="heading"><h2>${esc(v)}</h2>${now ? `<span class="tag">${T.installed}</span>` : order(v) > order(status.version) ? `<span class="tag">${T.newer}</span>` : ""}</div>${points(rows)}</div>`;
  }).join("");
  box.innerHTML = `<div class="sheet log">${head}${cards}<p class="soft small">${log.github ? T.logGithub : T.logOwn}</p></div>`;
});
const change = attempt(async e => {
  const b = e.target.closest("button"); if (!b) return;
  if (b.dataset.stats) { setRange(b.dataset.stats); return renderPage(); }
  if (b.dataset.user) return userForm(b.dataset.user, b.dataset.name);
  if ("logout" in b.dataset) { await api("/api/logout", {}); return location.reload(); }
  if ("clock" in b.dataset) { // the open drive is drawn again when somebody goes back to it
    await api("/api/clock", {clock: b.dataset.clock}); trip = null; await refresh(); renderList(); return renderPage();
  }
  if ("search" in b.dataset) {
    b.disabled = true; b.textContent = T.searching;
    try { await api("/api/search", {}); } catch { renderPage(); throw new Error(T.searchFailed); }
    await refresh(); renderPage(); toast(status.update ? T.updateTitle(status.update.version) : T.newest);
    if (status.update) { scrollTo(0, 0); $("#more").scrollTop = 0; } return;
  }
  if ("update" in b.dataset) {
    const wanted = status.update.version; b.disabled = true; b.textContent = T.updating;
    try { await api("/api/update", {}); } catch (e) { await refresh(); renderPage(); throw new Error(T.updateFailed); }
    for (let i = 0; i < 60; i++) { await new Promise(done => setTimeout(done, 2000)); const s = await api("/api/status").catch(() => null); if (s?.version === wanted) { toast(T.updated(wanted)); setTimeout(() => location.reload(), 1500); return; } if (s && s.token !== status.token) { await refresh(); renderPage(); throw new Error(T.updateFailed); } }
    throw new Error(T.offline);
  }
  if ("pair" in b.dataset) await api("/api/pairing", {open: !!b.dataset.pair});
  const id = b.dataset.allow ?? b.dataset.deny;
  if (id) { await api("/api/decide", {id, allow: "allow" in b.dataset}); toast("allow" in b.dataset ? T.allowed : T.denied); }
  if ("limit" in b.dataset) {
    const limit = +$("#limit").value * 1e9; let r = await api("/api/limit", {limit});
    while (r.ask) {
      const a = r.ask, ok = await ask(T.deleteTitle(a.minutes), T.deleteText(a.minutes, a.drives, bytes(a.size), a.enough), T.remove, true);
      if (!ok) return renderMore();
      r = await api("/api/limit", {limit, delete: a.minutes});
    }
    toast(T.limitSaved);
  }
  await refresh(); renderPage();
});
for (const id of ["#home", "#stats", "#more"]) $(id).addEventListener("click", change);

/* ---- Frame ---- */
// Load the open drive again once more of it is there or analysed, but not while it is being watched
async function renew() {
  const now = trips.find(d => d.name === trip?.name);
  if (!now || now.version === trip.version || player?.playing || view.clip) return;
  const d = await api(`/api/drive?name=${now.name}`), t = player?.time || 0, top = [scrollY, $("#detail").scrollTop];
  if (trip?.name !== d.name || player?.playing) return;
  trip = d; renderTrip(); if (t) player.seek(Math.min(t, d.length - .1)); scrollTo(0, top[0]); $("#detail").scrollTop = top[1];
}
async function refresh(all = true) {
  const s = await api("/api/status"), news = all || s.used !== status.used || s.kept !== status.kept || trips.some(d => !d.ready); status = s; setClock(s.clock);
  if (news) { const d = (await api("/api/drives")).drives, same = JSON.stringify(d) === JSON.stringify(trips); trips = d; if (!same) renderList(); }
  renderNav(); await renew();
}
const PAGES = {home: "#/", drives: "#/drives", stats: "#/stats", link: "#/link", settings: "#/settings"}, EXTRA = {changelog: "#/changelog"};
const page = () => location.hash.startsWith("#/drive/") ? "drives" : location.hash.startsWith("#/link") ? "link" : Object.entries({...PAGES, ...EXTRA}).find(p => p[1] === location.hash)?.[0] || "home";
function renderNav() {
  const now = page(), names = {home: T.home, drives: T.trips, stats: T.stats, link: T.link.title, settings: T.settings}, icons = {home: "home", drives: "trips", stats: "stats", link: "link", settings: "settings"};
  $("#nav").innerHTML = Object.keys(PAGES).map(p => `<a href="${PAGES[p]}" ${p === (now === "changelog" ? "settings" : now) ? 'aria-current="page"' : ""}>${icon(icons[p])}<span>${names[p]}</span>${p === "settings" && status.pending?.length ? '<i class="new"></i>' : ""}</a>`).join("");
}
function renderPage() {
  const now = page();
  if (now === "home") renderHome($("#home"), trips, status, welcome()); else if (now === "stats") showAll(...renderStats($("#stats"), trips)); else if (now === "settings") renderMore();
  showSync();
}
const route = attempt(async () => {
  const name = location.hash.match(/^#\/drive\/([\w-]+)$/)?.[1], now = page();
  document.body.dataset.page = now; document.body.classList.toggle("trip-open", !!name); renderNav();
  for (const [id, p] of [["#home", "home"], ["#stats", "stats"], ["#link", "link"], ["#more", "settings"], ["#log", "changelog"]]) $(id).hidden = p !== now;
  if (now !== "stats") closeAll();
  if (now !== "link") closeLink();
  if (now !== "drives") { player?.pause(); renderPage(); if (now === "changelog") renderLog(); if (now === "link") await openLink($("#link"), location.hash.split("/")[2] || "status", {api, ask, toast, attempt, token: () => status.token}); return scrollTo(0, 0); }
  if (name && trip?.name !== name) { trip = null; player?.stop(); const d = await api(`/api/drive?name=${name}`); trip = d; renderList(); renderTrip(); scrollTo(0, 0); $("#detail").scrollTop = 0; }
  else if (!name) { player?.stop(); player = null; view.map?.remove(); view = {}; trip = null; $("#detail").innerHTML = `<div class="empty"><h2>${T.chooseTrip}</h2><p>${T.chooseTripText}</p></div>`; renderList(); }
});
addEventListener("hashchange", route);
// What the open page shows, rounded like there: during a transfer the exact numbers change all the time
const shownState = () => JSON.stringify(page() === "stats" ? trips : [page() === "home" ? trips.map(d => [d.name, d.ready, d.kept, d.dist]) : 0, status.pending, status.update, status.users, status.clock, status.paired, status.map, Math.ceil(status.pairing_open / 60),
  ...["used", "kept", "limit", "free"].map(k => bytes(status[k])), status.received && clock(status.received)]);
// Keep the page up to date without getting in the way of somebody using it
const busy = () => document.activeElement?.id === "limit" || $("#dialog").open || (page() === "settings" && !$("[data-limit]")?.disabled);
let beats = 0;
async function poll() {
  const before = shownState();
  if (!document.hidden && status.sync?.active && ++beats % 3) await api("/api/status").then(s => { status.sync = s.sync; }).catch(() => {});
  else if (!document.hidden) await refresh(false).then(() => { if (!busy() && shownState() !== before) renderPage(); }).catch(() => {});
  showSync();
  setTimeout(poll, status.pairing_open || status.pending?.length ? 3000 : status.sync?.active ? 5000 : 15000);
}
attempt(async () => { document.documentElement.lang = LANG; $("#nav").setAttribute("aria-label", T.nav); if ((await fetch("/api/status")).status === 401) return door(); await refresh(); if (!shown().length && trips.length) { filter.range = "all"; renderList(); } await route(); document.body.dataset.ready = "1"; setTimeout(poll, 3000); })();
