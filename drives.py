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
MAX_CLIP_S = 900
REPEATS = {"curve": 10., "junction": 10., "offer": 5., "limit": 5., "warning": 5., "critical": 5.}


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
  camera = camera_limits([e for e in events if e["kind"] == "sign"], speed, roads, track) if any(a.get("camera") for *_, a in parts) else None
  return {"timed": timed, "map": limits, "camera": camera, "start": start, "end": minutes[-1]["start"] + minutes[-1]["length"], "length": round(offset, 1), "dist": round(dist), "minutes": minutes,
          "speed": speed, "states": states, "track": track, "events": events,
          "engaged_s": times[ON], "override_s": times[OVERRIDE], "off_s": times[OFF],
          "overrides": {k: [n, round(s, 1)] for k, (n, s) in overrides.items()}, "disengages": stops,
          "alerts": sum(e["kind"] in ("warning", "critical") for e in events)}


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
    after = start + d["length"]
  return out


class Drives:
  def __init__(self, store, analyst: Analyst, place):
    self._store, self._analyst, self._place = store, analyst, place
    self._summaries: dict[str, tuple[tuple, dict]] = {}

  def _parts(self) -> dict[str, list[tuple[int, Path, int, float]]]:
    with self._store.room:
      found = [(f, size, when) for f, (size, when) in self._store.minutes.items() if f.name.isdecimal()]
    out: dict[str, list] = {}
    for f, size, when in found:
      out.setdefault(f.parent.name, []).append((int(f.name), f, size, when))
    return {name: sorted(parts) for name, parts in out.items()}

  def _stamp(self, parts: list) -> tuple:
    return tuple((n, size, self._analyst.stamp(f)) for n, f, size, _ in parts)

  def _combined(self, parts: list) -> dict:
    drive = combine([(n, size, when, self._analyst.get(f)) for n, f, size, when in parts])
    track = [p for p in drive["track"] if abs(p[1]) > .01]
    drive["from"], drive["to"] = (self._place(p[1], p[2]) if track else "" for p in ((track[0], track[-1]) if track else (None, None)))
    return drive

  def summaries(self) -> list[dict]:
    out, stamps, kept, all_parts = [], {}, self._store.kept, self._parts()
    for name, parts in all_parts.items():
      stamp = stamps[name] = self._stamp(parts)
      if name not in self._summaries or self._summaries[name][0] != stamp:
        drive = self._combined(parts)
        short = {k: drive[k] for k in ("start", "end", "timed", "length", "dist", "engaged_s", "override_s", "alerts", "from", "to")}
        ready = all(m["ready"] or m["failed"] or not any((p[1] / f).exists() for f in LOG_FILES) for m, p in zip(drive["minutes"], parts, strict=True))
        short |= {"name": name, "states": coarse(drive["states"], drive["length"]), "minutes": len(parts), "size": sum(p[2] for p in parts),
                  "ready": ready, "totals": totals(drive)}
        films = [p[0] for p in parts if (p[1] / CAMERAS["q"]).exists()]
        short["cover"] = films[len(films) // 2] if films else None  # the picture on the overview
        self._summaries[name] = stamp, short
      out.append(self._summaries[name][1] | {"kept": sum(f"{name}/{p[0]}" in kept for p in parts)})
    better = in_order(out)
    for d in out:
      start = better.get(d["name"], d["start"])
      d |= {"start": start, "end": d["end"] + start - d["start"], "version": str(hash((stamps[d["name"]], start)))}
    self._summaries = {n: s for n, s in self._summaries.items() if n in all_parts}
    return sorted(out, key=lambda d: d["start"], reverse=True)

  def drive(self, name: str) -> dict | None:
    parts = self._parts().get(name)
    if not parts:
      return None
    drive = self._combined(parts)
    found = next((d for d in self.summaries() if d["name"] == name), None)
    if found is None:  # deleted meanwhile
      return None
    later = found["start"] - drive["start"]
    drive |= {"start": drive["start"] + later, "end": drive["end"] + later}
    for m, (number, folder, _, _) in zip(drive["minutes"], parts, strict=True):
      files = {f.name: f.stat().st_size for f in os.scandir(folder) if f.is_file(follow_symlinks=False) and not f.name.endswith(".part")}
      m["start"] += later
      m["kept"] = f"{name}/{number}" in self._store.kept
      m["cameras"] = [c for c, file in CAMERAS.items() if file in files]
      m["files"] = sorted(files.items())
    return drive | {"name": name, "version": found["version"]}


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
