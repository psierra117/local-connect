// Local Link: status, settings, backups, maps and signs of the device. The device decides what can be changed, this only shows it
import {T} from "./text.js";
import {$, esc, icon, clock, date, bytes, num, km, mins} from "./base.js";

const L = T.link, FILES = ["model.json", "detector.onnx", "classifier.onnx", "supplementary.onnx", "text.onnx"], OPTIONAL = "reference.npz";
const SUBS = {status: "#/link", settings: "#/link/settings", backups: "#/link/backups", maps: "#/link/maps", tsr: "#/link/tsr"};
const PART = {status: "", settings: "settings", backups: "backups", maps: "maps", tsr: "tsr"};
let env, box, sub = "status", state = null, drawn = "", find = "", open = new Set(), helps = new Set(), working = false, timer = 0, upload = "", turn = 0;

const when = s => s ? `${date(s, {day: "numeric", month: "short", year: "numeric"})}, ${clock(s)}` : L.unknown;
const fact = (name, value) => value === undefined || value === null || value === "" ? "" : `<div><dt>${name}</dt><dd class="num">${value}</dd></div>`;
const facts = rows => `<dl class="pairs">${rows.join("")}</dl>`;
const off = (also = false) => !state.online || working || also ? "disabled" : "";
const note = (kind, text) => `<p class="say ${kind}">${icon(kind === "good" ? "check" : kind === "busy" ? "load" : "warning")}<span>${text}</span></p>`;
const empty = text => `<div class="card"><p class="soft">${text}</p></div>`;
const bar = (share, label) => `<div class="usage" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${share}" aria-label="${label}"><i style="width:${share}%;background:var(--on)"></i></div>`;

/* ---- Pages ---- */
function statusPage() {
  const a = state.about; if (!a) return `<div class="card"><h2>${L.never}</h2><ol class="steps">${L.steps.map(s => `<li>${s}</li>`).join("")}</ol></div>`;
  return `<div class="card"><h2>${T.device}</h2>${facts([fact(L.version, esc(a.version)), fact(L.branch, esc(a.branch)), fact(L.commit, esc(a.commit)), fact(L.free, a.free && bytes(a.free)),
    fact(L.temp, a.temp && `${num(a.temp, 0)} °C`), fact(L.volt, a.volt && `${num(a.volt)} V`)])}</div>${statsCard(state.stats)}<p class="soft small">${L.note}</p>`;
}
function statsCard(s) {
  const t = s?.totals; if (!t) return "";
  const engaged = t.engaged_s + t.override_s, o = t.overrides;
  return `<div class="card"><h2>${L.stats}</h2><p class="soft">${L.statsText}</p>${facts([fact(L.drives, num(t.drives, 0)), fact(L.distance, km(t.dist)), fact(L.time, mins(t.length)),
    fact(L.engaged, t.length ? `${mins(engaged)} · ${Math.round(100 * engaged / t.length)} %` : ""), fact(L.overrides, `${L.hands.map(([k, name]) => `${name} ${num(o[k][0], 0)}`).join(" · ")}`),
    fact(L.statsSince, t.since && date(t.since, {day: "numeric", month: "short", year: "numeric"}))])}${s.waiting ? note("busy", L.statsWaiting(s.waiting)) : ""}</div>`;
}
const choice = (i, c) => `<option value="${i}" ${c.off ? "disabled" : ""}>${esc(c.label)}</option>`;
function setting(item) {
  const same = c => c.value === item.value, now = item.toggle ? 0 : item.choices.findIndex(same), dead = off(!item.enabled), help = helps.has(item.key);
  return `<div class="setting ${item.enabled ? "" : "locked"}"><div class="what"><span id="t-${esc(item.key)}">${esc(item.title)}</span>${item.help ? `<button class="why" data-help="${esc(item.key)}" aria-expanded="${help}" aria-label="${L.help}">?</button>` : ""}</div>
    ${item.toggle ? `<button class="switch" role="switch" aria-checked="${!!item.value}" aria-labelledby="t-${esc(item.key)}" data-set="${esc(item.key)}" ${dead}></button>`
      : `<select data-choose="${esc(item.key)}" aria-labelledby="t-${esc(item.key)}" ${dead}>${now < 0 ? `<option value="-1" selected>${esc(item.label)}</option>` : ""}${item.choices.map((c, i) => choice(i, c).replace("<option", i === now ? "<option selected" : "<option")).join("")}</select>`}
    ${help ? `<p class="soft">${esc(item.help)}</p>` : ""}</div>`;
}
const allItems = () => (state.data || []).flatMap(g => g.sections.flatMap(s => s.items));
function settingsPage() {
  if (!state.data) return empty(L.nothing);
  const word = find.trim().toLowerCase(), fits = i => `${i.title} ${i.help}`.toLowerCase().includes(word);
  const groups = state.data.map(g => ({...g, sections: g.sections.map(s => ({...s, items: word ? s.items.filter(fits) : s.items})).filter(s => s.items.length)})).filter(g => g.sections.length);
  return `<input id="find" type="search" placeholder="${L.find}" aria-label="${L.find}" value="${esc(find)}">${groups.map(g => `<details class="card group" data-group="${esc(g.title)}" ${word || open.has(g.title) ? "open" : ""}><summary>${esc(g.title)}${icon("down")}</summary>
    ${g.sections.map(s => `${s.title ? `<h3>${esc(s.title)}</h3>` : ""}${s.items.map(setting).join("")}`).join("")}</details>`).join("") || empty(T.nothingSelected)}<p class="soft small">${L.settingsNote}</p>`;
}
function backupsPage() {
  const rows = state.backups || [];
  return `<div class="card"><h2>${L.backups}</h2><p class="soft">${L.backupsText}</p><div class="tools" style="margin-top:14px"><button class="btn main" data-backup ${off()}>${L.backupNow}</button></div></div>
    ${rows.length ? `<div class="card">${rows.map(b => `<div class="userrow"><span>${when(b.at)}<small class="soft">${[L.why[b.why] || "", esc(b.version), esc(b.branch), b.differs === null ? "" : L.differs(b.differs)].filter(Boolean).join(" · ")}</small></span>
      <button class="btn" data-restore="${esc(b.id)}" ${off(!b.differs)}>${L.restore}</button></div>`).join("")}</div>` : empty(L.noBackups)}`;
}
function mapsPage() {
  const d = state.data; if (!d) return empty(L.nothing);
  const m = d.mapd, newer = !m.custom && m.published && m.loaded && m.published > m.loaded, whole = m.complete || m.busy, share = m.total ? Math.floor(100 * m.done / m.total) : 0;
  const button = (what, busy, also) => `<div class="tools" style="margin-top:14px"><button class="btn ${what === "mapd" && newer ? "main" : ""}" data-reload="${what}" ${off(busy || also)}>${busy ? L.loading : L.reload}</button></div>`;
  const part = (what, p) => `<div class="card"><h2>${L[what]}</h2><p class="soft">${L[`${what}Text`]}</p>${facts([fact(L.region, esc(p.region)), fact(L.count, p.count === undefined ? "" : num(p.count, 0)), fact(L.loaded, p.loaded && when(p.loaded))])}
    ${!p.on ? note("warn", L.partOff) : p.busy ? note("busy", L.loading) : p.failed ? note("warn", p.loaded ? L.failedKept : L.failed) : p.loaded ? "" : note("warn", L.noneYet)}${button(what, p.busy, !p.on || !m.region)}</div>`;
  return `<div class="card"><h2>${L.mapd}</h2><p class="soft">${L.mapdText}</p>${facts([fact(L.region, esc(m.region) || L.noRegion), fact(whole ? L.loaded : L.startedAt, when(m.loaded)), fact(L.mapData, m.custom && m.data ? when(m.data) : ""), fact(L.published, m.region ? when(m.published) : "")])}
    ${m.busy ? `${note("busy", m.total ? L.mapProgress(m.done, m.total) : L.loading)}${m.total ? bar(share, L.loading) : ""}` : m.failed ? note("warn", L.mapIncomplete) : m.custom ? note("good", L.customMap) : newer ? note("busy", L.newer) : !m.loaded ? "" : !m.complete ? note("warn", L.maybe) : m.published ? note("good", L.newest) : ""}
    ${button("mapd", m.busy, !m.region)}<p class="soft small">${L.mapdNote}</p></div>${state.about?.own_map ? ownMap(d) : ""}${part("areas", d.areas)}${part("signs", d.signs)}<p class="soft small">© OpenStreetMap contributors</p>`;
}
function ownMap(d) {
  const i = d.install || {}, busy = !!i.stage || d.mapd.busy, has = d.mapd.package;
  return `<div class="card"><h2>${L.ownMap}</h2><p class="soft">${L.ownMapText}</p>${i.stage ? `${note("busy", L.stages[i.stage] + (i.stage === "installing" ? "" : ` ${i.share}%`))}${bar(i.share, L.stages[i.stage])}` : i.error ? note("warn", L.mapErrors[i.error] || L.mapErrors.failed) : ""}
    <div class="tools" style="margin:14px 0 4px"><label class="btn ${working ? "busy" : ""}" tabindex="0">${working && upload ? esc(upload) : L.uploadMap}<input type="file" accept=".gz,.tgz,application/gzip" data-map-file hidden ${working ? "disabled" : ""}></label></div>
    ${(state.packages || []).map(m => `<div class="userrow"><span>${m.data ? L.dataFrom(when(m.data)) : esc(m.id)}<small class="soft">${L.uploaded(when(m.added))} · ${bytes(m.size)}</small></span>${has === m.id && !busy ? `<span class="tag">${T.installed}</span>` : `<button class="btn" data-map="${esc(m.id)}" ${off(busy)}>${L.install}</button>`}</div>`).join("")}</div>`;
}
function tsrPage() {
  const d = state.data; if (!d) return empty(L.nothing);
  const c = d.compiler || {}, has = d.installed, names = d.networks || [], times = c.times || {}, step = n => c.state === "ready" ? 2 : c.state !== "compiling" ? 0 : n < c.done ? 2 : n === c.done ? 1 : 0;
  const text = c.state === "compiling" ? note("busy", c.done >= names.length ? L.checking : L.compiling(Math.min(c.done + 1, names.length), names.length)) : c.state === "waiting" ? note("busy", L.waiting)
    : c.state === "failed" ? note("warn", `${c.new ? L.compileFailedNew : L.compileFailed}<br><small>${esc(c.error)}</small>`) : c.state === "ready" ? note("good", L.ready) : note("warn", d.mode ? L.notYet : L.notYetOff);
  return `<div class="card"><h2>${L.tsr}</h2>${facts([fact(L.mode, L.modes[d.mode]), fact(L.network, has ? esc(has.created) || esc(has.id) : L.none), fact(L.since, has && when(has.since))])}</div>
    <div class="card"><h2>${L.compiler}</h2>${text}<ul class="plain nets">${names.map((n, i) => `<li><div class="s${step(i)}">${icon(["clock", "load", "check"][step(i)])}<span>${L.names[n] || esc(n)}</span><b class="num">${times[n] ? `${num(times[n])} ms` : ""}</b></div></li>`).join("")}</ul>
      ${Object.keys(times).length ? `<p class="soft small">${L.timesNote}</p>` : ""}</div>
    <div class="card"><h2>${L.networks}</h2><p class="soft">${L.networksText}</p><div class="tools" style="margin:14px 0 4px"><label class="btn ${working ? "busy" : ""}" tabindex="0">${working && upload ? esc(upload) : L.upload}<input type="file" multiple accept=".json,.onnx,.npz" data-files hidden ${working ? "disabled" : ""}></label></div>
      ${(state.networks || []).map(n => `<div class="userrow"><span>${esc(n.created) || esc(n.id)}<small class="soft">${L.uploaded(when(n.added))} · ${bytes(n.size)}</small></span>${has?.id === n.id ? `<span class="tag">${T.installed}</span>` : `<button class="btn" data-network="${esc(n.id)}" ${off(d.busy)}>${L.install}</button>`}</div>`).join("")}</div>`;
}
const PAGES = {status: statusPage, settings: settingsPage, backups: backupsPage, maps: mapsPage, tsr: tsrPage};

/* ---- Frame ---- */
function draw() {
  const tabs = Object.keys(SUBS).filter(s => s !== "tsr" || state.tsr), top = box.scrollTop, focus = document.activeElement?.id === "find" ? $("#find").selectionStart : -1;
  box.innerHTML = `<div class="sheet"><h1>${L.title}</h1><div class="chips" role="navigation" aria-label="${L.title}">${tabs.map(s => `<a class="chip" href="${SUBS[s]}" ${s === sub ? 'aria-current="page"' : ""}>${L.tabs[s]}</a>`).join("")}</div>
    ${state.about ? `<p class="reach"><span class="dot" style="--c:var(--${state.online ? "on" : "off"})"></span>${state.online ? L.online : L.away(when(state.seen))}</p>` : ""}${PAGES[sub]()}</div>`;
  box.scrollTop = top; if (focus >= 0) { const f = $("#find"); f.focus(); f.setSelectionRange(focus, focus); }
  box.querySelectorAll("details[data-group]").forEach(d => { d.ontoggle = () => { if (find.trim()) return; d.open ? open.add(d.dataset.group) : open.delete(d.dataset.group); }; });
}
// Nothing is drawn again while somebody has a list open or something is being confirmed
async function load(force) {
  const mine = ++turn, asked = sub, got = await env.api(`/api/link?part=${PART[asked]}`); if (mine !== turn || asked !== sub) return;
  state = got; if (asked === "tsr" && !got.tsr && got.about) { location.hash = SUBS.status; return; }
  const text = JSON.stringify([{...got, seen: got.online || Math.floor(got.seen / 60)}, working, upload]);
  if (force || text !== drawn && !$("#dialog").open && document.activeElement?.tagName !== "SELECT") { drawn = text; draw(); }
}
async function beat() {
  clearTimeout(timer); if (box.hidden) return;
  if (!document.hidden && !working) await load().catch(() => {});
  clearTimeout(timer); timer = setTimeout(beat, 1500);
}
export async function openLink(element, name, tools) {
  env = tools; if (!box) { box = element; listen(); }
  if (sub !== name || !state) { sub = name in SUBS ? name : "status"; state = null; box.innerHTML = `<div class="sheet"><h1>${L.title}</h1><p class="soft">${T.loading}</p></div>`; }
  await load(true); beat();
}
export const closeLink = () => clearTimeout(timer);
// Runs one order after the other, and shows the device's own state afterwards, not what was wished for
async function send(order, done) {
  if (working) return; working = true; draw();
  try {
    const r = await env.api("/api/link", order);
    if (!r.ok) throw new Error(L.errors[r.error] || `${L.errors.failed} (${r.error})`);
    if (done) env.toast(typeof done === "function" ? done(r) : done);
    return r;
  } finally { working = false; upload = ""; if (order.do !== "compare") setTimeout(() => load(true).catch(() => {}), 700); await load(true).catch(() => {}); }
}
async function change(key, value) {
  const item = allItems().find(i => i.key === key), label = item.toggle ? (value ? L.on : L.off) : item.choices.find(c => c.value === value).label;
  if (item.confirm && !await env.ask(item.title, L.confirm(item.toggle ? (item.value ? L.on : L.off) : item.label, label), L.change)) return draw();
  await send({do: "set", key, value}, `${item.title}: ${label}`);
}
async function restore(id) {
  const diff = await send({do: "compare", backup: id}), d = $("#dialog");
  if (!diff.rows.length) return env.toast(L.same);
  d.innerHTML = `<h2>${L.restoreTitle}</h2><p>${L.restoreText(diff.rows.length)}</p><table class="files diff"><tr><th>${L.setting}</th><th>${L.now}</th><th>${L.then}</th></tr>${diff.rows.map(r => `<tr><td>${esc(r.title)}</td><td>${esc(r.now) || "–"}</td><td>${esc(r.then) || "–"}</td></tr>`).join("")}</table>
    ${diff.unknown ? `<p>${L.skipped(diff.unknown)}</p>` : ""}<div class="tools"><button class="btn" value="">${T.cancel}</button><button class="btn main" value="1">${L.restore}</button></div>`;
  d.returnValue = ""; d.showModal(); d.onclick = e => { const b = e.target.closest("button"); if (b) d.close(b.value); };
  if (!await new Promise(ok => { d.onclose = () => ok(d.returnValue === "1"); })) return;
  await send({do: "restore", backup: id, expected: diff.expected}, r => L.restored(r.changed, r.skipped.length));
}
async function sendFiles(list) {
  const files = [...list].filter(f => [...FILES, OPTIONAL].includes(f.name)), missing = FILES.filter(n => !files.some(f => f.name === n));
  if (missing.length) throw new Error(L.missing(missing.join(", ")));
  const id = [...crypto.getRandomValues(new Uint8Array(8))].map(b => b.toString(16).padStart(2, "0")).join("");
  working = true;
  try {
    for (const [i, f] of files.entries()) {
      upload = L.uploading(i + 1, files.length); draw();
      const r = await fetch(`/api/link/network?upload=${id}&name=${f.name}`, {method: "PUT", body: f, headers: {"X-Token": env.token()}});
      if (!r.ok) throw new Error(T.error(r.status));
    }
  } catch (e) { upload = ""; throw e; } finally { working = false; draw(); }
  await send({do: "save", upload: id}, L.saved);
}
// With fetch nobody would know how far it is
async function sendMap(file) {
  if (!file) return;
  working = true; let shown = -1;
  const show = text => { upload = text; draw(); };
  try {
    show(L.uploadingMap(0));
    await new Promise((done, failed) => {
      const r = new XMLHttpRequest(); r.open("PUT", "/api/link/map"); r.setRequestHeader("X-Token", env.token()); r.responseType = "json";
      r.upload.onprogress = e => { const p = Math.floor(100 * e.loaded / e.total); if (p !== shown) { shown = p; show(p < 100 ? L.uploadingMap(p) : L.checkingMap); } };
      r.onload = () => r.status === 200 ? done() : failed(new Error(L.mapErrors[r.response?.error] || T.error(r.status)));
      r.onerror = () => failed(new Error(L.mapErrors.transfer)); r.send(file);
    });
    env.toast(L.savedMap);
  } finally { working = false; upload = ""; await load(true).catch(() => {}); }
}
function listen() {
  box.addEventListener("click", env.attempt(async e => {
    const b = e.target.closest("button"); if (!b || b.disabled) return;
    if (b.dataset.help) { const k = b.dataset.help; helps.has(k) ? helps.delete(k) : helps.add(k); return draw(); }
    if (b.dataset.set) return change(b.dataset.set, b.getAttribute("aria-checked") !== "true");
    if ("backup" in b.dataset) return send({do: "backup"}, L.backedUp);
    if (b.dataset.restore) return restore(b.dataset.restore);
    if (b.dataset.reload) { const custom = state.data?.mapd?.custom;
      if (b.dataset.reload !== "mapd" || await env.ask(custom ? L.overwriteTitle : L.reloadTitle, custom ? L.overwriteText : L.reloadText, custom ? L.overwrite : L.reload, custom)) await send({do: "reload", what: b.dataset.reload}, L.started); return; }
    if (b.dataset.map && await env.ask(L.installMapTitle, L.installMapText, L.install)) return send({do: "map", map: b.dataset.map}, L.installsMap);
    if (b.dataset.network && await env.ask(L.installTitle, L.installText, L.install)) await send({do: "network", network: b.dataset.network}, L.sent);
  }));
  box.addEventListener("change", env.attempt(async e => {
    const t = e.target;
    if (t.dataset.choose) { t.blur(); if (+t.value >= 0) await change(t.dataset.choose, allItems().find(i => i.key === t.dataset.choose).choices[+t.value].value); }
    if ("mapFile" in t.dataset) return sendMap(t.files[0]);
    if ("files" in t.dataset) await sendFiles(t.files);
  }));
  box.addEventListener("input", e => { if (e.target.id === "find") { find = e.target.value; draw(); } });
  box.addEventListener("keydown", e => { if (e.target.matches("label.btn") && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); $("input", e.target).click(); } });
}
