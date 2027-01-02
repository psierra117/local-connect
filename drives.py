"""Puts the analysed minutes together as drives and prepares videos (only repackaged, never re-encoded)"""
import itertools
import json
import math
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

import analysis
from analysis import OFF, ON, OVERRIDE

CAMERAS = {"q": "qcamera.ts", "f": "fcamera.hevc", "e": "ecamera.hevc", "d": "dcamera.hevc"}
LOG_FILES = ("qlog.zst", "rlog.zst")
CACHE_BYTES = 3 * 10 ** 9
NUMBERED = re.compile(r"[0-9a-f]{8}--")
RECORDING = re.compile(r"[0-9a-f]{8}--[0-9a-f]{10}")
MAX_CLIP_S = 900
REPEATS = {"curve": 10., "junction": 10., "offer": 5., "limit": 5., "warning": 5., "critical": 5.}


def key(folder: Path) -> str:
  """What a minute is called in addresses and among the kept ones"""
  return f"{folder.parent.name}/{folder.name}"


class Analyst:
  """Hands new logs to the analysis process and reads its results"""
  def __init__(self, results: Path):
    self.results = results
    self._process: subprocess.Popen | None = None
    self._lock = threading.Lock()

  def add(self, folder: Path) -> None:
    with self._lock:
      for _ in range(2):
        if self._process is None or self._process.poll() is not None:
          self._process = subprocess.Popen([sys.executable, analysis.__file__, str(self.results)], stdin=subprocess.PIPE, text=True)
        try:
          assert self._process.stdin is not None
          self._process.stdin.write(f"{folder}\n")
          self._process.stdin.flush()
          return
        except OSError:
          self._process = None

  def stop(self) -> None:
    with self._lock:
      if self._process is not None:
        self._process.kill()
        self._process.wait()

  def catch_up(self, folders: list[Path]) -> None:
    for folder in folders:
      if any((folder / f).exists() for f in LOG_FILES):
        found = self.get(folder)
        again = found.get("failed") and found.get("tries", 0) < analysis.TRIES
        more = found.get("length") and not found.get("large") and (folder / "rlog.zst").exists()
        if found.get("v") != analysis.VERSION or again or more:
          self.add(folder)

  def get(self, folder: Path) -> dict:
    try:
      found = json.loads(analysis.target(self.results, folder).read_text())
    except (OSError, ValueError):
      return {}
    return found if found.get("v") == analysis.VERSION else {}  # another format, is analysed again

  def stamp(self, folder: Path) -> int:
    try:
      return analysis.target(self.results, folder).stat().st_mtime_ns
    except OSError:
      return 0

  def forget(self, folder: Path) -> None:
    path = analysis.target(self.results, folder)
    path.unlink(missing_ok=True)
    try:
      path.parent.rmdir()
    except OSError:
      pass


# How long a sign counts that the camera has read, as on the device's screen (speed_limit_ahead.py in the fork)
HOLD_MOTORWAY_M, HOLD_COUNTRY_M, HOLD_TOWN_M, TOWN_LIMIT = 1200., 800., 300., 50
SECOND_SIGN_S = 8.  # the lower one of two signs
MOTORWAY = re.compile(r"A ?\d")
TURN = math.radians(45)  # onto another road: the sign was for the old one
HEADING_M = 10.


def headings(track: list) -> list:
  """[t, direction], each time the car has moved far enough"""
  out, last = [], track[0] if track else None
  for p in track:
    east, north = (p[2] - last[2]) * math.cos(math.radians(p[1])) * 111_320, (p[1] - last[1]) * 111_320
    if math.hypot(east, north) > HEADING_M:
      out.append([p[0], math.atan2(east, north)])
      last = p
  return out


def camera_limits(signs: list[dict], speed: list, roads: list, track: list) -> list:
  """[t, limit] each time it changes, 0: none. Until another sign, its end, the driven distance or a turn"""
  out, directions = [[0., 0]], headings(track)
  shown, second, second_until = None, 0, 0.
  driven = direction = now = 0.
  road = sign_road = ""
  i = r = h = 0
  before = 0.
  for row in speed:
    t, step = row[0], row[1] / 3.6 * min(row[0] - before, 2.)
    before = t
    driven += step
    while r < len(roads) and roads[r][0] <= t:
      road, r = roads[r][1], r + 1
    while h < len(directions) and directions[h][0] <= t:
      now, h = directions[h][1], h + 1
    while i < len(signs) and signs[i]["t"] <= t:
      s, i = signs[i], i + 1
      if {"other_lane", "implausible"} & set(s["notes"]):
        continue
      if s["sign"] == "end":
        shown, second = None, 0
      elif s["limit"] and s.get("second"):
        second, second_until = s["limit"], t + SECOND_SIGN_S
      elif s["limit"]:
        shown, second, driven, direction, sign_road = s, 0, 0., now, road
    if shown is not None:
      hold = HOLD_MOTORWAY_M if MOTORWAY.match(road) else HOLD_TOWN_M if shown["limit"] <= TOWN_LIMIT else HOLD_COUNTRY_M
      if shown.get("valid_m"):
        hold = min(hold, 1.1 * shown["valid_m"] + 30.)
      turned = abs(math.remainder(now - direction, 2 * math.pi))
      if driven > hold or (road != sign_road and turned > TURN):
        shown = None
    limit = second if second and t < second_until else shown["limit"] if shown else 0
    if out[-1][1] != limit:
      out.append([t, limit])
  return out


PAUSE = 2.  # s
SEAM_S = 3.  # the device starts a new recording when video stops or starts, for example at a protected area
STOP_S = 1.5 * 3600  # a shorter interruption belongs to the drive
DROVE_M = 100.
SAME_CLOCK_S = 2.
WAITS_S = 6.  # video starts a few seconds after the position is known
SPEED_STEP, SPEED_STEPS, STANDING = 10, 20, 1.  # km/h


def combine(parts: list[tuple[int, float, float, dict]]) -> dict:
  """parts: minute, size, time stamp, analysis. From here on times count from the first minute there is"""
  minutes, speed, states, track, events, limits, roads = [], [], [], [], [], [], []
  overrides, released = {k: [0, 0.] for k in ("steer", "gas", "brake")}, dict.fromkeys(("steer", "gas", "brake"), -1e9)
  offset = dist = 0.
  start, seen, last = None, set(), {}
  # A device without a battery for its clock starts with a wrong date. GPS tells it, often only after a few minutes
  clocks = [(a["start"] - a["mono"], a.get("gps", False)) for *_, a in parts if a.get("start") and "mono" in a]
  timed = any(gps for _, gps in clocks)
  clock = next((c for c, gps in clocks if gps), clocks[-1][0] if clocks else None)
  for number, size, stamp, a in parts:
    length = a.get("length") or 60.
    begin = a["mono"] + clock if clock is not None and "mono" in a else minutes[-1]["start"] + minutes[-1]["length"] if timed and minutes else a.get("start") or stamp - length
    start = begin if start is None else start
    minutes.append({"n": number, "t": round(offset, 2), "length": length, "start": begin, "size": size, "ready": bool(a.get("length")),
                    "failed": a.get("tries", 0) >= analysis.TRIES})
    speed += [[round(offset + s[0], 2), *s[1:]] for s in a.get("speed", [])]
    track += [[round(offset + s[0], 2), *s[1:]] for s in a.get("track", [])]
    for t, limit in a.get("map") or [[0., 0]]:
      if not limits or limits[-1][1] != limit:
        limits.append([round(offset + t, 2), limit])
    roads += [[offset + t, road] for t, road in a.get("roads", [])]
    if not states:
      states.append([0., OFF])
    for t, state in a.get("states") or [[0., OFF]]:
      t = offset + (0. if t < .5 else t)
      if states[-1][1] != state:
        states.append([round(t, 2), state])
    for e in a.get("events", []):
      t = offset + e["t"]
      same = (e["kind"], e.get("text") or e.get("code") if e["kind"] in ("warning", "critical") else "")
      repeat = t - last.get(same, -1e9) < REPEATS.get(e["kind"], 0.) or (e["kind"] in ("curve", "junction") and e["t"] < .5 and offset > 0 and same in last)
      if e["kind"] in REPEATS:
        last[same] = t
      if repeat or e.get("id") in seen:
        continue
      if e.get("id") is not None:
        seen.add(e["id"])
      events.append({k: v for k, v in e.items() if k != "id"} | {"t": round(t, 2)})
    for kind, spans in a.get("hands", {}).items():
      for begins, ends_at in spans:
        overrides[kind][0] += offset + begins - released[kind] > PAUSE  # letting go for a moment is not a new override
        overrides[kind][1] += ends_at - begins
        released[kind] = offset + ends_at
    dist += a.get("dist", 0.)
    offset += length
  if len(states) > 1 and states[1][0] == 0.:
    states.pop(0)
  ends = [s[0] for s in states[1:]] + [offset]
  times = {s: round(sum(e - b for (b, x), e in zip(states, ends, strict=True) if x == s), 1) for s in (OFF, ON, OVERRIDE)}
  stops = sum(a[1] != OFF and b[1] == OFF for a, b in itertools.pairwise(states))
  mark_paused(minutes, [a for *_, a in parts])
  camera = camera_limits([e for e in events if e["kind"] == "sign"], speed, roads, track) if any(a.get("camera") for *_, a in parts) else None
  return {"timed": timed, "breaks": [], "map": limits, "camera": camera, "start": start, "end": minutes[-1]["start"] + minutes[-1]["length"], "length": round(offset, 1), "dist": round(dist), "minutes": minutes,
          "speed": speed, "states": states, "track": track, "events": events,
          "engaged_s": times[ON], "override_s": times[OVERRIDE], "off_s": times[OFF],
          "overrides": {k: [n, round(s, 1)] for k, (n, s) in overrides.items()}, "disengages": stops,
          "alerts": sum(e["kind"] in ("warning", "critical") for e in events)}


def mark_paused(minutes: list[dict], parts: list[dict]) -> None:
  """Why there is no video. The log only says that it was off: if the position had been known for a while, it was because of the place"""
  for paused, group in itertools.groupby(zip(minutes, parts, strict=True), key=lambda m: bool(m[1].get("paused"))):
    found = list(group)
    fix = next((a["fix"] for _, a in found if a.get("fix") is not None), None)
    end = found[-1][1].get("mono", 0.) + found[-1][1].get("length", 0.)
    for m, _ in found:
      m["paused"] = "" if not paused else "position" if fix is None or end - fix < WAITS_S else "area"


def join(drives: list[dict]) -> dict:
  """One drive with interruptions. They don't take up time in it, "breaks" says where they are and how long they took"""
  out = drives[0] | {"breaks": []}
  for d in drives[1:]:
    t = out["length"]
    rows = {k: out[k] + [[round(r[0] + t, 2), *r[1:]] for r in d[k]] for k in ("speed", "states", "track", "map")}
    camera = None
    if out["camera"] is not None or d["camera"] is not None:
      camera = (out["camera"] or [[0., 0]]) + [[round(r[0] + t, 2), r[1]] for r in d["camera"] or [[0., 0]]]
    out |= rows | {"camera": camera, "end": d["end"], "timed": out["timed"] or d["timed"],
                   "minutes": out["minutes"] + [m | {"t": round(m["t"] + t, 2)} for m in d["minutes"]],
                   "events": out["events"] + [e | {"t": round(e["t"] + t, 2)} for e in d["events"]],
                   "overrides": {k: [a + b for a, b in zip(v, d["overrides"][k], strict=True)] for k, v in out["overrides"].items()},
                   "breaks": out["breaks"] + [[t, round(d["start"] - out["end"])]]}
    for k in ("length", "dist", "engaged_s", "override_s", "off_s", "disengages", "alerts"):
      out[k] = round(out[k] + d[k], 1)
  return out


def simplified(line: list, tolerance: float = 8.) -> list:
  """Without the points that hardly change the line, in metres (Douglas-Peucker)"""
  if len(line) < 3:
    return line
  scale = math.cos(math.radians(line[0][1])) * 111_320
  flat = [(p[0] * scale, p[1] * 111_320) for p in line]
  keep, stack = {0, len(line) - 1}, [(0, len(line) - 1)]
  while stack:
    a, b = stack.pop()
    (ax, ay), (bx, by) = flat[a], flat[b]
    dx, dy = bx - ax, by - ay
    square, far, at = dx * dx + dy * dy, tolerance, 0
    for i in range(a + 1, b):
      x, y = flat[i][0] - ax, flat[i][1] - ay
      f = min(max((x * dx + y * dy) / square, 0.), 1.) if square else 0.
      off = math.hypot(x - f * dx, y - f * dy)
      if off > far:
        far, at = off, i
    if at:
      keep.add(at)
      stack += [(a, at), (at, b)]
  return [line[i] for i in sorted(keep)]


def lines(drive: dict) -> list:
  """The way as [longitude, latitude], in pieces where the position is missing for a while"""
  out: list[list] = []
  cuts, before = {t for t, _ in drive["breaks"]}, None
  for t, lat, lon in drive["track"]:
    if abs(lat) < .01:
      continue
    if before is None or t - before > 8. or any(before < c <= t for c in cuts):
      out.append([])
    out[-1].append([round(lon, 5), round(lat, 5)])
    before = t
  return [simplified(line) for line in out if len(line) > 1]


def totals(drive: dict) -> dict:
  """What the statistics need of a drive: metres per state, seconds per speed range, number of events"""
  states, meters, speeds, standing, i = drive["states"], [0., 0., 0.], [0.] * SPEED_STEPS, 0., 0
  for a, b in itertools.pairwise(drive["speed"]):
    seconds = b[0] - a[0]
    if not 0 < seconds < 2:
      continue  # a gap in the log
    while i < len(states) - 1 and states[i + 1][0] <= a[0]:
      i += 1
    meters[states[i][1]] += a[1] / 3.6 * seconds
    if a[1] < STANDING:
      standing += seconds
    else:
      speeds[min(int(a[1] // SPEED_STEP), SPEED_STEPS - 1)] += seconds
  scale = drive["dist"] / max(sum(meters), 1.)
  kinds: dict[str, int] = {}
  for e in drive["events"]:
    kinds[e["kind"]] = kinds.get(e["kind"], 0) + 1
  return {"meters": [round(m * scale) for m in meters], "speeds": [round(s) for s in speeds], "standing": round(standing), "events": kinds,
          "top": round(max((s[1] for s in drive["speed"]), default=0)), "overrides": {k: v[0] for k, v in drive["overrides"].items()}, "disengages": drive["disengages"]}


def record(name: str, parts: list[tuple[int, int, float, dict]]) -> dict:
  """parts: as for combine, but only analysed minutes"""
  drive, r = combine(parts), Recording([a for *_, a in parts])
  t = totals(drive)
  return {"name": name, "minutes": len(parts), "start": round(drive["start"]), **{k: drive[k] for k in ("timed", "length", "dist", "engaged_s", "override_s", "off_s")},
          **{k: t[k] for k in ("meters", "standing", "speeds", "top")}, **{k: drive[k] for k in ("overrides", "disengages", "alerts")},
          **{k: None if (v := getattr(r, k)) is None else round(v, 2) for k in ("begin", "end", "gps", "clock")}}


def coarse(states: list, length: float, parts: int = 160) -> list:
  """For the narrow band in the list: the most frequent state of each section"""
  out: list = []
  ends, i = [s[0] for s in states[1:]] + [length], 0
  for k in range(parts):
    begin, end, shares = length * k / parts, length * (k + 1) / parts, {}
    while i < len(states) - 1 and ends[i] <= begin:
      i += 1
    for j in range(i, len(states)):
      if states[j][0] >= end:
        break
      shares[states[j][1]] = shares.get(states[j][1], 0.) + min(ends[j], end) - max(states[j][0], begin)
    state = max(shares, key=shares.__getitem__, default=OFF)
    if not out or out[-1][1] != state:
      out.append([round(begin, 1), state])
  return out


def in_order(drives: list[dict]) -> dict[str, float]:
  """Better starts for drives without GPS: if the device's clock contradicts the numbers of the drives, they belong right after the one before"""
  out: dict[str, float] = {}
  numbered = sorted((d for d in drives if NUMBERED.match(d["name"])), key=lambda d: d["name"])
  after = None  # the end of the drive before
  for i, d in enumerate(numbered):
    start = d["start"]
    if not d["timed"]:
      before = next((n["start"] for n in numbered[i + 1:] if n["timed"]), math.inf)
      if after is not None and not after <= start <= before and after <= before:
        start = out[d["name"]] = after + 1.
    after = start + d.get("end", d["start"] + d["length"]) - d["start"]
  return out


class Recording:
  """What is needed of one recording of the device to see what belongs together"""
  def __init__(self, parts: list[dict]):
    known = [a for a in parts if a.get("length") and "mono" in a]
    self.begin = known[0]["mono"] if known else None
    self.end = known[-1]["mono"] + known[-1]["length"] if known else None
    self.dist = sum(a.get("dist", 0.) for a in known)
    self.gps = next((a["start"] - a["mono"] for a in known if a.get("gps")), None)
    self.clock = next((a["clock"] for a in known if a.get("clock") is not None), None)


def belonging(recordings: dict[str, Recording]) -> list[list[list[str]]]:
  """The names of the recordings of each drive, one list for each part between two interruptions.
  Only what the logs prove is put together: the time since the device was switched on, or GPS time"""
  chains: list[list[str]] = []
  for name in sorted(recordings):
    r, before = recordings[name], recordings[chains[-1][-1]] if chains else None
    numbered = before is not None and NUMBERED.match(name) and NUMBERED.match(chains[-1][-1]) and int(name[:8], 16) == int(chains[-1][-1][:8], 16) + 1
    if numbered and before is not None and None not in (r.begin, before.end) and -.5 <= r.begin - before.end <= SEAM_S:
      chains[-1].append(name)
    else:
      chains.append([name])

  def first(chain: list[str], what: str):
    return next((v for n in chain if (v := getattr(recordings[n], what)) is not None), None)

  def interruption(a: list[str], b: list[str]) -> float | None:
    end, begin = recordings[a[-1]].end, recordings[b[0]].begin
    if end is None or begin is None:
      return None
    gps, clocks = (first(a, "gps"), first(b, "gps")), (first(a[::-1], "clock"), first(b, "clock"))
    if None not in gps:
      return begin + gps[1] - end - gps[0]
    same = None not in clocks and abs(clocks[0] - clocks[1]) < SAME_CLOCK_S  # not switched off in between
    return begin - end if same else None

  out: list[list[list[str]]] = []
  drove = None  # the last one that wasn't only standing around
  for chain in chains:
    if sum(recordings[n].dist for n in chain) < DROVE_M:
      out.append([chain])
      continue
    gap = interruption(drove[-1], chain) if drove else None
    if drove is not None and gap is not None and 0 <= gap <= STOP_S:
      drove.append(chain)
    else:
      drove = [chain]
      out.append(drove)
  return out


class Drives:
  def __init__(self, store, analyst: Analyst, place):
    self._store, self._analyst, self._place = store, analyst, place
    self._recordings: dict[str, tuple[tuple, Recording]] = {}
    self._summaries: dict[tuple, tuple[dict, list]] = {}
    self._records: dict[str, tuple[tuple, dict | None]] = {}

  def _parts(self) -> dict[str, list[tuple[int, Path, int, float]]]:
    with self._store.room:
      found = [(f, size, when) for f, (size, when) in self._store.minutes.items() if f.name.isdecimal()]
    out: dict[str, list] = {}
    for f, size, when in found:
      out.setdefault(f.parent.name, []).append((int(f.name), f, size, when))
    return {name: sorted(parts) for name, parts in out.items()}

  def _stamp(self, parts: list) -> tuple:
    return tuple((n, size, self._analyst.stamp(f)) for n, f, size, _ in parts)

  def _groups(self) -> list[tuple[tuple, list[list]]]:
    """For each drive a stamp that changes with its files, and the minutes of each part of it"""
    parts, recordings = self._parts(), {}
    for name, found in parts.items():
      stamp, known = self._stamp(found), self._recordings.get(name)
      recordings[name] = known if known and known[0] == stamp else (stamp, Recording([self._analyst.get(f) for _, f, _, _ in found]))
    self._recordings = recordings
    return [(tuple(tuple((n, recordings[n][0]) for n in chain) for chain in group), [[p for n in chain for p in parts[n]] for chain in group])
            for group in belonging({n: r for n, (_, r) in recordings.items()})]

  def _combined(self, chains: list[list]) -> dict:
    drive = join([combine([(n, size, when, self._analyst.get(f)) for n, f, size, when in parts]) for parts in chains])
    track = [p for p in drive["track"] if abs(p[1]) > .01]
    drive["from"], drive["to"] = (self._place(p[1], p[2]) if track else "" for p in ((track[0], track[-1]) if track else (None, None)))
    return drive

  def _all(self) -> list[tuple[dict, list, list]]:
    """Of each drive what the lists show, its way and its minutes, the newest first"""
    out, kept, groups = [], self._store.kept, self._groups()
    for stamp, chains in groups:
      parts = [p for chain in chains for p in chain]
      if stamp not in self._summaries:
        drive = self._combined(chains)
        short = {k: drive[k] for k in ("start", "end", "timed", "length", "dist", "engaged_s", "override_s", "alerts", "from", "to")}
        ready = all(m["ready"] or m["failed"] or not any((p[1] / f).exists() for f in LOG_FILES) for m, p in zip(drive["minutes"], parts, strict=True))
        short |= {"name": stamp[0][0][0], "states": coarse(drive["states"], drive["length"]), "minutes": len(parts), "size": sum(p[2] for p in parts),
                  "ready": ready, "totals": totals(drive)}
        films = [key(p[1]) for p in parts if (p[1] / CAMERAS["q"]).exists()]
        short["cover"] = films[len(films) // 2] if films else None  # the picture on the overview
        self._summaries[stamp] = short, lines(drive)
      short, way = self._summaries[stamp]
      out.append((short | {"kept": sum(key(p[1]) in kept for p in parts)}, way, chains))
    better = in_order([d for d, _, _ in out])
    for (d, _, _), (stamp, _) in zip(out, groups, strict=True):
      start = better.get(d["name"], d["start"])
      d |= {"start": start, "end": d["end"] + start - d["start"], "version": str(hash((stamp, start)))}
    current = {stamp for stamp, _ in groups}
    self._summaries = {s: v for s, v in self._summaries.items() if s in current}
    return sorted(out, key=lambda d: d[0]["start"], reverse=True)

  def summaries(self) -> list[dict]:
    return [d for d, _, _ in self._all()]

  def records(self, known: dict) -> list[dict]:
    """One line for each recording, as the device keeps them for its statistics (recordings.py in the fork). Of those with more minutes than
    it knows, and none of those it still evaluates itself"""
    out = []
    for name, found in self._parts().items():
      if not RECORDING.fullmatch(name) or (name in known and known[name] is None):
        continue
      stamp = self._stamp(found)
      if name not in self._records or self._records[name][0] != stamp:
        ready = [(n, size, when, a) for n, f, size, when in found if (a := self._analyst.get(f)).get("length")]
        self._records[name] = stamp, record(name, ready) if ready else None
      line = self._records[name][1]
      if line is not None and line["minutes"] > known.get(name, 0):
        out.append(line)
    return out

  def ways(self) -> dict[str, list]:
    return {d["name"]: way for d, way, _ in self._all() if way}

  def drive(self, name: str) -> dict | None:
    """name: of any of its recordings"""
    found = next((d for d in self._all() if any(p[1].parent.name == name for chain in d[2] for p in chain)), None)
    if found is None:
      return None
    short, _, chains = found
    drive = self._combined(chains)
    later = short["start"] - drive["start"]
    drive |= {"start": drive["start"] + later, "end": drive["end"] + later}
    for m, (_, folder, _, _) in zip(drive["minutes"], [p for chain in chains for p in chain], strict=True):
      files = {f.name: f.stat().st_size for f in os.scandir(folder) if f.is_file(follow_symlinks=False) and not f.name.endswith(".part")}
      m["start"] += later
      m["key"] = key(folder)
      m["kept"] = m["key"] in self._store.kept
      m["cameras"] = [c for c, file in CAMERAS.items() if file in files]
      m["files"] = sorted(files.items())
    return drive | {"name": short["name"], "version": short["version"]}


class Videos:
  """Repackages minutes as MP4, so that every browser understands them. Nothing is re-encoded"""
  def __init__(self, cache: Path):
    self._cache = cache
    cache.mkdir(parents=True, exist_ok=True)
    for old in cache.glob("*.tmp.mp4"):
      old.unlink()
    self._guard, self._locks = threading.Lock(), {}
    self._slots = threading.BoundedSemaphore(2)

  def _ffmpeg(self, *args: str, out: Path) -> bool:
    with self._slots:
      result = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", *args, "-c", "copy", "-movflags", "+faststart", str(out)],
                              stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=300, check=False)
    return result.returncode == 0 and out.exists() and out.stat().st_size > 0

  def minute(self, folder: Path, camera: str) -> Path | None:
    source = folder / CAMERAS[camera]
    try:
      stamp = source.stat()
    except OSError:
      return None
    path = self._cache / f"{folder.parent.name}--{folder.name}--{camera}-{stamp.st_size}.mp4"
    with self._guard:
      lock = self._locks.setdefault(path.name, threading.Lock())
    with lock:
      if not path.exists():
        tmp = path.with_suffix(".tmp.mp4")
        raw = ["-framerate", "20", "-f", "hevc", "-i", str(source), "-tag:v", "hvc1"] if camera != "q" else ["-f", "mpegts", "-i", str(source)]
        if not self._ffmpeg(*raw, out=tmp):
          tmp.unlink(missing_ok=True)
          return None
        tmp.replace(path)
        self._tidy(path)
      os.utime(path)
    return path

  def _tidy(self, keep: Path) -> None:
    files = sorted(((f.stat().st_mtime, f.stat().st_size, f) for f in self._cache.glob("*.mp4") if ".tmp" not in f.name), reverse=True)
    total = 0
    for when, size, f in files:
      total += size
      if total > CACHE_BYTES and f != keep and time.time() - when > 600:
        f.unlink(missing_ok=True)

  def forget(self, folder: Path) -> None:
    for f in self._cache.glob(f"{folder.parent.name}--{folder.name}--*.mp4"):
      f.unlink(missing_ok=True)

  def clip(self, pieces: list[tuple[Path, float]], camera: str, begin: float, length: float) -> Path | None:
    """pieces: folder and length. Begins at the key frame before, so up to a few seconds early"""
    videos = [(self.minute(folder, camera), seconds) for folder, seconds in pieces]
    if not videos or any(v is None for v, _ in videos):
      return None
    name = self._cache / f"clip-{os.getpid()}-{threading.get_ident()}-{time.monotonic_ns()}"
    listing, out = name.with_suffix(".txt"), name.with_suffix(".tmp.mp4")
    listing.write_text("".join(f"file '{v}'\nduration {s}\n" for v, s in videos))
    try:
      tag = ["-tag:v", "hvc1"] if camera != "q" else []
      done = self._ffmpeg("-ss", f"{begin:.2f}", "-f", "concat", "-safe", "0", "-i", str(listing), "-t", f"{length:.2f}", *tag,
                          "-avoid_negative_ts", "make_zero", out=out)
      if not done:
        out.unlink(missing_ok=True)
      return out if done else None
    finally:
      listing.unlink(missing_ok=True)
