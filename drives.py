"""Puts the analysed minutes together as drives and prepares videos (only repackaged, never re-encoded)"""
import itertools
import json
import os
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


PAUSE = 2.  # s
SPEED_STEP, SPEED_STEPS, STANDING = 10, 20, 1.  # km/h


def combine(parts: list[tuple[int, float, float, dict]]) -> dict:
  """parts: minute, size, time stamp, analysis. From here on times count from the first minute there is"""
  minutes, speed, states, track, events = [], [], [], [], []
  offset = dist = 0.
  start, seen, last = None, set(), {}
  for number, size, stamp, a in parts:
    length = a.get("length") or 60.
    begin = a.get("start") or stamp - length
    start = begin if start is None else start
    minutes.append({"n": number, "t": round(offset, 2), "length": length, "start": begin, "size": size, "ready": bool(a.get("length")),
                    "failed": a.get("tries", 0) >= analysis.TRIES})
    speed += [[round(offset + s[0], 2), *s[1:]] for s in a.get("speed", [])]
    track += [[round(offset + s[0], 2), *s[1:]] for s in a.get("track", [])]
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
    dist += a.get("dist", 0.)
    offset += length
  if len(states) > 1 and states[1][0] == 0.:
    states.pop(0)
  ends = [s[0] for s in states[1:]] + [offset]
  times = {s: round(sum(e - b for (b, x), e in zip(states, ends, strict=True) if x == s), 1) for s in (OFF, ON, OVERRIDE)}
  stops = sum(a[1] != OFF and b[1] == OFF for a, b in itertools.pairwise(states))
  return {"start": start, "end": minutes[-1]["start"] + minutes[-1]["length"], "length": round(offset, 1), "dist": round(dist), "minutes": minutes,
          "speed": speed, "states": states, "track": track, "events": events,
          "engaged_s": times[ON], "override_s": times[OVERRIDE], "off_s": times[OFF],
          "overrides": count_overrides(states, offset), "disengages": stops,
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
          "top": round(max((s[1] for s in drive["speed"]), default=0)), "overrides": drive["overrides"], "disengages": drive["disengages"]}


def count_overrides(states: list, length: float) -> int:
  """Letting go for a moment while steering or accelerating is not a new override"""
  count, last = 0, -PAUSE - 1
  for (begin, state), end in zip(states, [s[0] for s in states[1:]] + [length], strict=True):
    if state == OVERRIDE:
      count += begin - last > PAUSE
      last = end
  return count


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
    out, kept, all_parts = [], self._store.kept, self._parts()
    for name, parts in all_parts.items():
      stamp = self._stamp(parts)
      if name not in self._summaries or self._summaries[name][0] != stamp:
        drive = self._combined(parts)
        short = {k: drive[k] for k in ("start", "end", "length", "dist", "engaged_s", "override_s", "alerts", "from", "to")}
        ready = all(m["ready"] or m["failed"] or not any((p[1] / f).exists() for f in LOG_FILES) for m, p in zip(drive["minutes"], parts, strict=True))
        short |= {"name": name, "states": coarse(drive["states"], drive["length"]), "minutes": len(parts), "size": sum(p[2] for p in parts),
                  "ready": ready, "version": str(hash(stamp)), "totals": totals(drive)}
        films = [p[0] for p in parts if (p[1] / CAMERAS["q"]).exists()]
        short["cover"] = films[len(films) // 2] if films else None  # the picture on the overview
        self._summaries[name] = stamp, short
      out.append(self._summaries[name][1] | {"kept": sum(f"{name}/{p[0]}" in kept for p in parts)})
    self._summaries = {n: s for n, s in self._summaries.items() if n in all_parts}
    return sorted(out, key=lambda d: d["start"], reverse=True)

  def drive(self, name: str) -> dict | None:
    parts = self._parts().get(name)
    if not parts:
      return None
    version = str(hash(self._stamp(parts)))
    drive = self._combined(parts)
    for m, (number, folder, _, _) in zip(drive["minutes"], parts, strict=True):
      files = {f.name: f.stat().st_size for f in os.scandir(folder) if f.is_file(follow_symlinks=False) and not f.name.endswith(".part")}
      m["kept"] = f"{name}/{number}" in self._store.kept
      m["cameras"] = [c for c, file in CAMERAS.items() if file in files]
      m["files"] = sorted(files.items())
    return drive | {"name": name, "version": version}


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
