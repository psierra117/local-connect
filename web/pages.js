// Overview and statistics. Everything is added up here from the totals of the drives
import {T, LOCALE} from "./text.js";
import {$, esc, icon, COLOR, HANDS, date, clock, day, mins, num, km, bytes, share, where, band} from "./base.js";

const DAY = 86400, ORDER = [1, 2, 0]; // engaged, override, off from the baseline up
const counted = trips => trips.filter(d => d.ready && d.dist >= 100);
const sum = (rows, f) => rows.reduce((a, d) => a + f(d), 0);
const engagedM = d => d.totals.meters[1] + d.totals.meters[2];
const WAYS = Object.keys(HANDS), overridesOf = d => WAYS.reduce((a, k) => a + d.totals.overrides[k], 0);
const part = (rows, ready = Math.max(sum(rows, d => d.length), 1)) => Math.round(100 * sum(rows, d => d.engaged_s + d.override_s) / ready);
const waiting = trips => { const n = trips.filter(d => !d.ready).length; return n ? `<p class="note soft">${T.analysingCount(n)}</p>` : ""; };

/* ---- Charts ---- */
function ticks(max) {
  const raw = Math.max(max, 1e-9) / 4, ten = 10 ** Math.floor(Math.log10(raw)), step = [1, 2, 5, 10].find(s => s * ten >= raw) * ten;
  return Array.from({length: Math.ceil(max / step - 1e-9) + 1}, (_, i) => i * step);
}
// rows: {label, tip, values}. colors: one per value, from the baseline up
function bars(rows, colors, {height = 190, every = Math.ceil(rows.length / 8), format = v => num(v, 0), name} = {}) {
  const marks = ticks(Math.max(...rows.map(r => r.values.reduce((a, b) => a + b, 0)), 0) || 1), top = marks.at(-1);
  return `<div class="chart" role="group" aria-label="${esc(name)}"><div class="plot" style="height:${height}px">
    ${marks.map(v => `<i class="grid-line" style="bottom:${100 * v / top}%"><span class="num">${format(v)}</span></i>`).join("")}
    <div class="cols">${rows.map(r => `<div class="c" tabindex="0" data-tip="${esc(r.tip)}" aria-label="${esc(r.tip.replaceAll("\n", ", "))}"><div class="stack">${
      r.values.map((v, i) => v > 0 ? `<b style="height:${100 * v / top}%;background:${colors[i]}"></b>` : "").reverse().join("")}</div></div>`).join("")}</div></div>
    <div class="x num">${rows.map((r, i) => `<span>${i % every ? "" : esc(r.label)}</span>`).join("")}</div><div class="tip num"></div></div>`;
}
const table = (head, rows) => `<details class="as-table"><summary>${T.table}${icon("down")}</summary><div class="inner"><table class="files num"><tr>${head.map(h => `<th>${esc(h)}</th>`).join("")}</tr>${rows.map(r => `<tr>${r.map(c => `<td>${esc(c)}</td>`).join("")}</tr>`).join("")}</table></div></details>`;
const legend = () => `<div class="legend">${ORDER.map(s => `<span><span class="dot" style="--c:${COLOR[s]}"></span>${T.states[s]}</span>`).join("")}</div>`;
function showTip(e) {
  const c = e.target.closest?.(".c"), chart = e.target.closest?.(".chart");
  document.querySelectorAll(".chart .tip").forEach(t => { if (!c || t.parentNode !== chart) t.style.display = "none"; });
  if (!c) return;
  const box = $(".tip", chart), a = chart.getBoundingClientRect(), b = c.getBoundingClientRect();
  box.innerHTML = c.dataset.tip.split("\n").map((l, i) => i ? esc(l) : `<b>${esc(l)}</b>`).join("<br>"); box.style.display = "block";
  box.style.left = `${Math.min(Math.max(b.left + b.width / 2 - a.left, box.offsetWidth / 2), a.width - box.offsetWidth / 2)}px`;
}
for (const on of ["pointerover", "pointerdown", "focusin"]) document.addEventListener(on, showTip);

/* ---- Periods ---- */
const begin = (s, unit) => { const d = new Date(s * 1000); d.setHours(0, 0, 0, 0); if (unit === "week") d.setDate(d.getDate() - (d.getDay() + 6) % 7); if (unit === "month") d.setDate(1); return d; };
const next = (d, unit, n = 1) => { const x = new Date(d); unit === "month" ? x.setMonth(x.getMonth() + n) : x.setDate(x.getDate() + n * (unit === "week" ? 7 : 1)); return x; };
function buckets(rows, unit, first, least = 7) {
  const now = Date.now() / 1000, out = new Map(), last = begin(now, unit);
  let d = begin(Math.min(first, now), unit);
  while (next(d, unit, least - 1) > last) d = next(d, unit, -1);
  for (; d <= last; d = next(d, unit)) out.set(d.getTime(), []);
  for (const r of rows) out.get(begin(r.start, unit).getTime())?.push(r);
  return [...out].map(([at, found]) => ({at: at / 1000, found}));
}
const bucketName = (at, unit, short) => unit === "month" ? date(at, short ? {month: "short"} : {month: "long", year: "numeric"}) : unit === "week" && !short ? T.weekOf(date(at, {day: "numeric", month: "long"})) : date(at, short ? {day: "numeric", month: "numeric"} : {weekday: "short", day: "numeric", month: "long"});
const distances = (list, unit, short) => list.map(({at, found}) => {
  const v = ORDER.map(s => sum(found, d => d.totals.meters[s]) / 1000);
  return {label: short ? short(at) : bucketName(at, unit, true), name: bucketName(at, unit), values: v, tip: [bucketName(at, unit), found.length ? `${km(1000 * v.reduce((a, b) => a + b, 0))} · ${T.drives(found.length)}` : T.noTrips7, ...(found.length ? ORDER.map((s, i) => `${T.states[s]}: ${km(1000 * v[i])}`) : [])].join("\n")};
});

/* ---- Overview ---- */
const row = d => `<a class="trip" href="#/drive/${d.name}"><span class="top num"><span>${date(d.start, {weekday: "short", day: "numeric", month: "short"})}, ${clock(d.start)}</span><span>${km(d.dist)}</span></span><p class="where soft">${esc(where(d))}</p>${band(d.states, d.length)}</a>`;
export function renderHome(box, trips, status, cards) {
  const all = counted(trips), last = all[0], now = Date.now() / 1000, today = begin(now, "day"), from = next(today, "day", -6) / 1000, before = next(today, "day", -13) / 1000;
  const week = all.filter(d => d.start >= from), old = all.filter(d => d.start >= before && d.start < from), dist = sum(week, d => d.dist), diff = dist - sum(old, d => d.dist);
  const starred = trips.filter(d => d.kept).slice(0, 4), whole = status.limit || status.used + status.free, pct = b => `${Math.min(100, 100 * b / Math.max(whole, 1))}%`;
  const facts = d => `<div class="facts num"><div><b>${km(d.dist)}</b><span>${T.distance}</span></div><div><b>${mins(d.length)}</b><span>${T.duration}</span></div><div><b>${T.percent(share(d))}</b><span>${T.engaged}</span></div><div><b>${overridesOf(d)}</b><span>${T.overrides}</span></div></div>`;
  box.innerHTML = `<div class="wide"><h1>${T.home}</h1>${cards}${waiting(trips)}
    ${last ? `<div class="home"><div class="col">
      <a class="card last" href="#/drive/${last.name}">${last.cover === null ? "" : `<video muted playsinline preload="metadata" tabindex="-1" aria-hidden="true" src="/video/${last.cover}/q.mp4#t=5"></video>`}
        <div class="body"><h2>${T.lastTrip}</h2><p class="lead">${esc(where(last))}</p><p class="soft num">${day(last.start)}, ${clock(last.start)} – ${clock(last.end)}</p>${band(last.states, last.length)}${facts(last)}</div></a>
      ${all.length > 1 ? `<div><div class="heading"><h2>${T.recent}</h2><a href="#/drives">${T.allTrips}</a></div>${all.slice(1, 5).map(row).join("")}</div>` : ""}
    </div><div class="col">
      <div class="card"><div class="heading"><h2>${T.last7}</h2><a href="#/stats">${T.allStats}</a></div>
        <p class="hero">${km(dist)}</p><p class="soft">${!old.length ? T.none7 : Math.abs(diff) < 1000 ? T.same7 : T.before7(km(Math.abs(diff)), diff > 0)}</p>
        ${bars(distances(buckets(week, "day", from), "day", at => date(at, {weekday: "short"})), ORDER.map(s => COLOR[s]), {height: 130, every: 1, name: T.last7})}${legend()}
        ${week.length ? `<div class="facts num"><div><b>${week.length}</b><span>${T.trips}</span></div><div><b>${mins(sum(week, d => d.length))}</b><span>${T.drivingTime}</span></div><div><b>${T.percent(part(week))}</b><span>${T.engaged}</span></div></div>` : ""}</div>
      <div class="card"><h2>${T.bookmarks}</h2>${starred.length ? `<ul class="plain">${starred.map(d => `<li><a href="#/drive/${d.name}"><span class="star">★</span><span>${esc(where(d))}<small class="soft num">${date(d.start, {day: "numeric", month: "long"})}, ${clock(d.start)} · ${T.keptMinutes(d.kept)}</small></span></a></li>`).join("")}</ul>` : `<p class="soft">${T.noBookmarks}</p>`}</div>
      <div class="card"><div class="heading"><h2>${T.storage}</h2><a href="#/settings">${T.storageLink}</a></div><p class="num"><b>${bytes(status.used)}</b> <span class="soft">${T.used(status.limit && bytes(status.limit))}</span></p>
        <div class="usage"><i style="width:${pct(status.used)};background:var(--on)"></i></div><p class="soft">${status.received ? T.received(`${day(status.received)}, ${clock(status.received)}`) : T.nothingReceived}</p></div>
    </div></div>` : trips.length || !status.paired ? "" : `<p class="soft">${T.nothingYet}</p>`}</div>`;
}

/* ---- Statistics ---- */
const RANGES = {r30: [30, "day"], r90: [91, "week"], r365: [365, "month"], rAll: [0, ""]};
let range = "r30";
export function renderStats(box, trips) {
  const open = [...box.querySelectorAll("details")].map(d => d.open), all = counted(trips), now = Date.now() / 1000, [days, fixed] = RANGES[range], since = days ? next(begin(now, "day"), "day", 1 - days) / 1000 : 0, rows = all.filter(d => d.start >= since);
  const first = Math.min(...rows.map(d => d.start), now), age = (now - first) / DAY, unit = fixed || (age <= 45 ? "day" : age <= 270 ? "week" : "month");
  const chips = `<div class="chips">${Object.keys(RANGES).map(r => `<button class="chip" data-stats="${r}" aria-pressed="${r === range}">${T[r]}</button>`).join("")}</div>`;
  if (!rows.length) { box.innerHTML = `<div class="wide"><h1>${T.stats}</h1>${chips}${waiting(trips)}<p class="soft">${T.statsEmpty}</p></div>`; return [[], range]; }
  const list = buckets(rows, unit, first), dist = distances(list, unit), total = sum(rows, d => d.dist), engaged = sum(rows, engagedM);
  const rate = (found, f = overridesOf) => { const m = sum(found, engagedM); return m >= 5000 ? sum(found, f) / (m / 1e5) : null; }, one = v => num(v, 1);
  const rates = list.map(({at, found}) => { const r = rate(found), by = WAYS.map(k => rate(found, d => d.totals.overrides[k]) ?? 0); return {label: bucketName(at, unit, true), name: bucketName(at, unit), rate: r, values: by, tip: [bucketName(at, unit), ...(r === null ? ["–"] : [one(r), ...WAYS.map((k, i) => `${T.ways[k]}: ${one(by[i])}`)])].join("\n")}; });
  const speeds = rows[0].totals.speeds.map((_, i) => sum(rows, d => d.totals.speeds[i])), end = speeds.findLastIndex(s => s > 0) + 1, moving = Math.max(speeds.reduce((a, b) => a + b, 0), 1), top = Math.max(...speeds, 1), hours = top > 7200;
  const speedRows = speeds.slice(0, Math.max(end, 1)).map((s, i) => ({label: String(i * 10), name: T.range(i * 10, i < speeds.length - 1 ? i * 10 + 10 : 0), seconds: s, values: [s / (hours ? 3600 : 60)], tip: `${T.range(i * 10, i < speeds.length - 1 ? i * 10 + 10 : 0)}\n${mins(s)} · ${T.percent(Math.round(100 * s / moving))}`}));
  const kinds = Object.keys(T.kinds).map(k => [T.kinds[k], sum(rows, d => d.totals.events[k] || 0)]).filter(k => k[1]);
  const routes = new Map(); for (const d of rows) if (d.from && d.dist >= 1000) { const r = routes.get(where(d)) || []; r.push(d); routes.set(where(d), r); }
  const often = [...routes].sort((a, b) => b[1].length - a[1].length).slice(0, 6), best = (from, f) => from.length ? from.reduce((a, d) => f(d) > f(a) ? d : a) : null, long = rows.filter(d => d.dist >= 10000);
  const records = [[T.longest, best(rows, d => d.dist), d => km(d.dist)], [T.longestTime, best(rows, d => d.length), d => mins(d.length)], [T.fastest, best(rows, d => d.totals.top), d => `${d.totals.top} km/h`], [`${T.handsFree} (${T.handsFreeNote})`, best(long, share), d => `${T.percent(share(d))}`]].filter(r => r[1]);
  const tile = (value, label) => `<div class="card tile"><span>${label}</span><b>${value}</b></div>`;
  box.innerHTML = `<div class="wide"><h1>${T.stats}</h1>${chips}${waiting(trips)}
    <div class="tiles">${tile(km(total), T.distance)}${tile(mins(sum(rows, d => d.length)), T.drivingTime)}${tile(`${T.percent(part(rows))}`, T.engaged)}${tile(rate(rows) === null ? "–" : one(rate(rows)), T.per100)}${tile(rows.length, T.trips)}</div>
    <div class="card"><h2>${T.allWays}</h2><div id="allways"></div><p class="soft small">${T.allWaysNote}</p></div>
    <div class="card"><h2>${T.per[unit]} <small class="soft">km</small></h2>${bars(dist, ORDER.map(s => COLOR[s]), {name: T.per[unit]})}${legend()}
      ${table([T.when, T.total, ...ORDER.map(s => T.states[s])], dist.filter(r => r.values.some(Boolean)).map(r => [r.name, km(1000 * r.values.reduce((a, b) => a + b, 0)), ...r.values.map(v => km(1000 * v))]))}</div>
    <div class="two"><div class="card"><h2>${T.speeds} <small class="soft">${hours ? "h" : "min"}</small></h2>${bars(speedRows, ["#5b9bd5"], {name: T.speeds, every: speedRows.length > 9 ? 2 : 1, format: v => num(v, v % 1 ? 1 : 0)})}
        <p class="soft small">km/h. ${T.speedsNote(mins(sum(rows, d => d.totals.standing)))}</p>${table([T.speed, T.duration, T.share], speedRows.map(r => [r.name, mins(r.seconds), `${T.percent(Math.round(100 * r.seconds / moving))}`]))}</div>
      <div class="card"><h2>${T.per100}</h2>${bars(rates, Object.values(HANDS), {name: T.per100, format: v => num(v, v % 1 ? 1 : 0)})}
        <div class="legend num">${WAYS.map(k => `<span><span class="dot" style="--c:${HANDS[k]}"></span>${T.ways[k]} ${rate(rows) === null ? "" : one(rate(rows, d => d.totals.overrides[k]))}</span>`).join("")}</div>
        <p class="soft small">${T.per100Note}</p>${table([T.when, T.total, ...WAYS.map(k => T.ways[k])], rates.filter(r => r.rate !== null).map(r => [r.name, one(r.rate), ...r.values.map(one)]))}</div></div>
    <div class="two"><div class="col"><div class="card"><h2>${T.events}</h2><table class="files num"><tr><th></th><th>${T.count}</th><th>/ 100 km</th></tr>${kinds.map(([n, c]) => `<tr><td>${n}</td><td>${num(c, 0)}</td><td class="soft">${one(c / (total / 1e5))}</td></tr>`).join("")}</table><p class="soft small">${T.eventsNote}</p></div>
        <div class="card"><h2>${T.records}</h2><ul class="plain">${records.map(([n, d, f]) => `<li><a href="#/drive/${d.name}"><span>${n}<small class="soft num">${date(d.start, {day: "numeric", month: "long"})} · ${esc(where(d))}</small></span><b class="num">${f(d)}</b></a></li>`).join("")}</ul></div></div>
      <div class="card"><h2>${T.routes}</h2>${often.length ? `<ul class="plain">${often.map(([n, r]) => `<li><div><span>${esc(n)}<small class="soft num">${km(sum(r, d => d.dist) / r.length)} · ${mins(sum(r, d => d.length) / r.length)} ${T.average}</small></span><b class="num">${r.length}×</b></div></li>`).join("")}</ul>` : `<p class="soft">${T.noRoutes}</p>`}</div></div>
    <p class="soft small">${T.statsNote}</p></div>`;
  box.querySelectorAll("details").forEach((d, i) => { d.open = !!open[i]; });
  return [rows, range];
}
export const setRange = r => { range = r; };
