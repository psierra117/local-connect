import {T, LOCALE} from "./text.js";

export const $ = (s, e = document) => e.querySelector(s);
export const esc = s => String(s ?? "").replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`);
export const ICONS = {
  trips: '<path d="M6 19a2 2 0 1 0 0-.01M18 5a2 2 0 1 0 0-.01M8 19h7a3.5 3.5 0 0 0 0-7H9a3.5 3.5 0 0 1 0-7h7"/>',
  home: '<path d="M4 11 12 4l8 7v8a1 1 0 0 1-1 1h-4v-6H9v6H5a1 1 0 0 1-1-1z"/>', stats: '<path d="M5 20v-7M12 20V5M19 20v-10"/>',
  settings: '<path d="M4 7h10M18 7h2M4 17h2M10 17h10"/><circle cx="16" cy="7" r="2"/><circle cx="8" cy="17" r="2"/>',
  back: '<path d="M19 12H5M11 6l-6 6 6 6"/>', play: '<path d="M8 5.5v13l11-6.5z" fill="currentColor"/>',
  pause: '<path d="M8 5v14M16 5v14" stroke-width="3.4"/>', full: '<path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5"/>',
  star: '<path d="m12 3.8 2.5 5.2 5.7.8-4.1 4 1 5.7-5.1-2.7-5.1 2.7 1-5.7-4.1-4 5.7-.8z"/>', clip: '<circle cx="6" cy="6.5" r="2.5"/><circle cx="6" cy="17.5" r="2.5"/><path d="M8 8l12 9M8 16l12-9"/>',
  load: '<path d="M12 4v11M7 11l5 5 5-5M5 20h14"/>', down: '<path d="m6 9 6 6 6-6"/>',
  back10: '<path d="M11 7 6 12l5 5M18 7l-5 5 5 5"/>', fwd10: '<path d="m13 7 5 5-5 5M6 7l5 5-5 5"/>',
  warning: '<path d="M12 4 3 19.5h18zM12 10v4M12 17v.01"/>', curve: '<path d="M7 20v-6a7 7 0 0 1 7-7h4M15 4l3 3-3 3"/>',
  link: '<rect x="4" y="5" width="16" height="10" rx="2"/><path d="M9 19h6M12 15v4M8.5 10h.01M12 10h3.5"/>', check: '<path d="m5 12.5 4.5 4.5L19 7.5"/>', clock: '<circle cx="12" cy="12" r="8"/><path d="M12 7.5V12l3 2"/>',
  junction: '<path d="M12 20v-9M5 11h14M8 8l-3 3 3 3M16 8l3 3-3 3"/>', coast: '<path d="M4 8h9a3 3 0 1 0-3-3M4 12h14a3 3 0 1 1-3 3M4 16h7"/>',
};
export const icon = n => `<svg class="i" viewBox="0 0 24 24" aria-hidden="true">${ICONS[n]}</svg>`;
export const COLOR = ["#56616a", "#3fa35a", "#5b9bd5"];
// Groups for the filter and the color of the marks
export const HANDS = {steer: "#5b9bd5", gas: "#c98500", brake: "#d55181"};  // how the driver overrides
export const GROUPS = {
  sign: {color: "#e0484a", kinds: ["sign"]}, limit: {color: "#c98a2b", kinds: ["limit", "offer"]},
  slow: {color: "#9887ef", kinds: ["curve", "junction"]}, coast: {color: "#00a888", kinds: ["coast"]},
  warning: {color: "#fbb315", kinds: ["warning", "critical"]}, bookmark: {color: "#f0c04f", kinds: ["bookmark"]},
};
export const groupOf = kind => Object.keys(GROUPS).find(g => GROUPS[g].kinds.includes(kind));

export const date = (s, o) => new Intl.DateTimeFormat(LOCALE, o).format(new Date(s * 1000));
let cycle = {};
export const setClock = c => { cycle = {12: {hourCycle: "h12"}, 24: {hourCycle: "h23"}}[c] || {}; }; // each user has their own
export const clock = s => date(s, {hour: "2-digit", minute: "2-digit", ...cycle});
export const day = s => date(s, {weekday: "long", day: "numeric", month: "long"});
export const span = s => { s = Math.max(0, Math.floor(s)); const h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60, x = String(s % 60).padStart(2, "0"); return h ? `${h}:${String(m).padStart(2, "0")}:${x}` : `${m}:${x}`; };
export const mins = s => s < 90 ? `${Math.round(s)} s` : s < 5400 ? `${Math.round(s / 60)} min` : `${Math.floor(s / 3600)} h ${Math.round(s % 3600 / 60)} min`;
export const num = (n, d = 1) => n.toLocaleString(LOCALE, {maximumFractionDigits: d, minimumFractionDigits: n < 100 ? d : 0});
export const km = m => `${num(m / 1000)} km`;
export const bytes = b => b >= 1e12 ? `${num(b / 1e12, 2)} TB` : b >= 1e9 ? `${num(b / 1e9)} GB` : `${Math.round(b / 1e6)} MB`;
export const share = d => Math.round(100 * (d.engaged_s + d.override_s) / Math.max(d.length, 1));
export const where = d => d.from ? (d.from === d.to || !d.to ? T.around(d.from) : `${d.from} → ${d.to}`) : T.nowhere;
export const eventText = e => [T.event[e.kind]?.(e) ?? e.kind, ...(e.notes || []).map(n => T.notes[n] || n)].join(" · ");
export function band(states, length) {
  const stops = states.map(([t, s], i) => { const a = 100 * t / length, b = 100 * (states[i + 1]?.[0] ?? length) / length; return `${COLOR[s]} ${a.toFixed(2)}% ${b.toFixed(2)}%`; });
  return `<span class="band" style="background:linear-gradient(90deg,${stops.join(",")})"></span>`;
}
