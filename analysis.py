#!/usr/bin/env python3
"""Analyses the logs of one minute and stores the result as JSON. Runs as its own process next to server.py, which
sends the folders over stdin. All times t are seconds since the first frame of the minute.
Events carry a kind and values, the browser turns them into text."""
import json
import os
import sys
import time
from pathlib import Path

VERSION = 8
TRIES = 2
HIGHEST_SIGN = 130  # km/h, a higher value stands for "no speed limit"
FPS = 20
OFF, ON, OVERRIDE = 0, 1, 2
TOOK_OVER_S, ROLLING = .5, 1.  # braking counts up to that long after the cruise control went off, and from that speed in m/s
STEP_S = .5  # between two values of the speed chart

_log = None


def schema():
  global _log
  if _log is None:
    import capnp
    capnp.remove_import_hook()
    here = Path(__file__).parent / "schema"
    _log = capnp.load(str(here / "log.capnp"), imports=[str(here), str(here / "include")])
  return _log


def messages(path: Path):
  import zstandard
  data = zstandard.ZstdDecompressor().decompressobj().decompress(path.read_bytes())
  reader = iter(schema().Event.read_multiple_bytes(data))
  while True:
    try:
      event = next(reader)
      kind = event.which()
    except StopIteration:
      return
    except Exception as e:
      if "not in schema" in str(e) or "Member was null" in str(e):
        continue
      return  # cut off, for example after a power loss
    yield kind, event.logMonoTime / 1e9, event


def word(enum) -> str:
  """The name of a value. A newer device may send some that the schema here doesn't know"""
  try:
    return str(enum)
  except Exception:
    return "unknown"


def kmh(ms: float) -> int:
  return round(ms * 3.6)


class Edge:
  """Tells when something begins and bridges short gaps"""
  def __init__(self, gap: float):
    self._gap, self._last = gap, -1e9

  def begins(self, on: bool, t: float) -> bool:
    if not on:
      return False
    new = t - self._last > self._gap
    self._last = t
    return new


class Hands:
  """When the driver steers, accelerates or brakes although the system does it: [begin, end] of each time"""
  def __init__(self):
    self.spans: dict[str, list] = {"steer": [], "gas": [], "brake": []}
    self._on: set[str] = set()
    self._cruise_t, self._braking = -1e9, True  # a pedal that is already pressed when the log begins is no new one

  def update(self, t: float, cruise: bool, lateral: bool, steering: bool, gas: bool, braking: bool, v: float) -> None:
    if cruise:
      self._cruise_t = t
    # the brake turns the cruise control off at once, often before the log shows the pedal
    took_over = "brake" in self._on or (not self._braking and v > ROLLING and t - self._cruise_t <= TOOK_OVER_S)
    self._braking = braking
    for kind, on in (("steer", steering and (cruise or lateral)), ("gas", gas and cruise), ("brake", braking and took_over)):
      if on and kind in self._on:
        self.spans[kind][-1][1] = t
      elif on:
        self.spans[kind].append([t, t])
        self._on.add(kind)
      else:
        self._on.discard(kind)


def small_log(path: Path) -> dict:
  start = first = last = None
  frames = 0
  wall_gps = wall_clock = None
  cruise = mads = ""
  hands = Hands()
  limit = target = setting = 0
  source = ""
  speed, states, events = [], [], []
  limits, roads = [], []  # the map's limit (-1: none, the end of all limits) and the road, each time they change
  raw, fused = [], []
  encoder = set()  # whether the videos should have been recorded
  dist = 0.
  v_last = None
  alert = ""
  edges = {k: Edge(g) for k, g in (("junction", 5.), ("curve", 8.), ("offer", 4.), ("taken", 4.), ("fast", 10.))}

  def event(t: float, kind: str, **values) -> None:
    events.append({"t": t, "kind": kind, **values})

  for kind, t, e in messages(path):
    first, last = first if first is not None else t, t
    if kind == "qNarrowRoadEncodeIdx":
      if start is None:
        start = e.qNarrowRoadEncodeIdx.timestampSof / 1e9 or t
      frames += 1
    elif kind == "clocks" and wall_clock is None and e.clocks.wallTimeNanos > 1.7e18:
      wall_clock = e.clocks.wallTimeNanos / 1e9 - t
    elif kind in ("gpsLocationExternal", "gpsLocation"):
      g = getattr(e, kind)
      if g.hasFix:
        wall_gps = g.unixTimestampMillis / 1e3 - t if wall_gps is None else wall_gps
        raw.append([t, g.latitude, g.longitude])
    elif kind == "gpsLocationSP" and e.gpsLocationSP.hasFix:
      fused.append([t, e.gpsLocationSP.latitude, e.gpsLocationSP.longitude])
    elif kind == "carState":
      c = e.carState
      if v_last is not None:
        dist += c.vEgo * min(t - v_last, 1.)
      v_last = t
      hands.update(t, cruise in ("enabled", "overriding"), mads in ("enabled", "overriding"), c.steeringPressed, c.gasPressed, c.brakePressed, c.vEgo)
      setting = round(c.vCruiseCluster or c.vCruise) if c.cruiseState.enabled or cruise in ("enabled", "overriding") else 0
      if not speed or t - speed[-1][0] >= STEP_S - .05:
        speed.append([t, round(c.vEgo * 3.6, 1), setting if 0 < setting < 250 else 0, limit])
    elif kind == "selfdriveStateSP":
      mads = word(e.selfdriveStateSP.mads.state)
    elif kind == "selfdriveState":
      s = e.selfdriveState
      cruise = word(s.state)
      both = (cruise, mads)
      state = OVERRIDE if "overriding" in both else ON if cruise in ("enabled", "softDisabling", "preEnabled") or mads in ("enabled", "softDisabling") else OFF
      if not states or states[-1][1] != state:
        states.append([t, state])
      text = ": ".join(x.replace("\n", " ").strip() for x in (s.alertText1, s.alertText2) if x.strip())
      text = text[:1].upper() + text[1:]
      level = word(s.alertStatus)
      if level != "normal" and text and text != alert:
        event(t, "critical" if level == "critical" else "warning", text=text)
      alert = text if level != "normal" else ""
    elif kind == "longitudinalPlanSP":
      p = e.longitudinalPlanSP
      r, j = p.speedLimit.resolver, p.junction
      target = kmh(r.speedLimit) if r.speedLimitValid else 0
      limit = target if target <= HIGHEST_SIGN else 0
      source = word(r.source)
      if edges["junction"].begins(j.active, t):
        event(t, "junction", distance=round(j.distance), speed=kmh(j.speed))
      if edges["curve"].begins(word(p.longitudinalPlanSource) in ("sccVision", "sccMap"), t):
        event(t, "curve", speed=kmh(p.vTarget))
    elif kind == "onroadEventsSP":
      names = {word(x.name) for x in e.onroadEventsSP.events}
      if edges["offer"].begins("speedLimitPreActive" in names, t) and target:
        event(t, "offer", limit=limit, upto=target, source=source)
      if edges["taken"].begins(bool(names & {"speedLimitActive", "speedLimitChanged"}), t) and target:
        event(t, "limit", limit=limit, upto=target, source=source)
      if edges["fast"].begins("speedLimitTooFast" in names, t):
        event(t, "warning", code="too_fast")
    elif kind == "liveMapDataSP":
      m = e.liveMapDataSP
      here = kmh(m.speedLimit) if m.speedLimitValid else 0
      here = -1 if here > HIGHEST_SIGN else here
      if not limits or limits[-1][1] != here:
        limits.append([t, here])
      if m.roadName and (not roads or roads[-1][1] != m.roadName):
        roads.append([t, m.roadName])
    elif kind == "managerState":
      encoder |= {p.shouldBeRunning for p in e.managerState.processes if p.name == "encoderd"}
    elif kind == "userBookmark":
      event(t, "bookmark")
  if first is None:
    return {}

  start = start if start is not None else first
  length = frames / FPS if frames else last - start
  track = fused if len(fused) >= len(raw) * .5 and fused else raw

  def rel(items: list) -> list:
    return [[round(min(max(i[0] - start, 0.), length), 2), *i[1:]] for i in items]
  for e in events:
    e["t"] = round(min(max(e["t"] - start, 0.), length), 2)
  gps = wall_gps is not None and wall_gps + start > 1.7e9
  wall = wall_gps if gps else wall_clock
  return {"mono": start, "start": round(start + wall, 1) if wall is not None else None, "gps": gps, "clock": wall_clock, "paused": encoder == {False} and not frames, "fix": raw[0][0] if raw else None, "length": round(length, 2), "dist": round(dist, 1),
          "speed": rel(speed), "states": rel(states), "hands": {k: [[a[0], b[0]] for a, b in zip(rel(spans), rel([s[1:] for s in spans]), strict=True)] for k, spans in hands.spans.items()}, "map": rel(limits), "roads": rel(roads),
          "track": [[t, round(a, 6), round(o, 6)] for t, a, o in rel(track)], "events": events}


SIGN_NOTES = ("uncertain", "implausible", "other_lane", "wet", "time")


def large_log(path: Path, start: float, length: float) -> tuple[list[dict], bool]:
  """Signs seen by the camera and coasting are only in here. Also returns whether the device reads signs at all"""
  out, seen, camera = [], set(), False
  coast_since = None
  coasts = {}  # by message: the older way to ask for it, and the newer one

  def rel(t: float) -> float:
    return round(min(max(t - start, 0.), length), 2)

  def coast_ends(t: float) -> None:
    if coast_since is not None and t - coast_since >= 1.:
      out.append({"t": rel(coast_since), "kind": "coast", "seconds": round(t - coast_since)})

  t = start
  for kind, t, e in messages(path):
    if kind == "customReservedRawData0":
      try:
        signs = json.loads(bytes(e.customReservedRawData0))["signs"]
      except (ValueError, KeyError, TypeError):
        continue
      camera = True
      for s in signs:
        if s.get("id") in seen:
          continue
        seen.add(s.get("id"))
        if t - s.get("t", t) > 15.:  # already in the minute before
          continue
        limit = int(s.get("limit") or 0)
        out.append({"t": rel(t), "kind": "sign", "limit": limit, "sign": str(s.get("kind") or ""), "notes": [n for n in SIGN_NOTES if s.get(n)], "id": s.get("id"),
                    "second": bool(s.get("second")), "valid_m": round(s.get("length") or 0)})
    elif kind == "sendcan":
      for c in e.sendcan:
        if c.address in (290, 302) and len(c.dat) > 3:
          # ACC_06: ACC_Freilaufstrategie_TSK, ACC_07: ACC_Freilauf_Anf
          coasts[c.address] = bool(c.dat[1] & 0x80 if c.address == 290 else c.dat[3] & 0x02)
          on = any(coasts.values())
          if on and coast_since is None:
            coast_since = t
          elif not on and coast_since is not None:
            coast_ends(t)
            coast_since = None
  coast_ends(t)
  return out, camera


def analyse(folder: Path) -> dict:
  small, large = folder / "qlog.zst", folder / "rlog.zst"
  result = small_log(small) if small.exists() else small_log(large) if large.exists() else {}
  if result and large.exists():
    more, result["camera"] = large_log(large, result["mono"], result["length"])
    result["events"] = sorted(result["events"] + more, key=lambda e: e["t"])
    result["large"] = True
  return {"v": VERSION, **result}


def target(results: Path, folder: Path) -> Path:
  return results / folder.parent.name / f"{folder.name}.json"


def store(path: Path, data: dict) -> None:
  path.parent.mkdir(parents=True, exist_ok=True)
  tmp = path.with_suffix(".tmp")
  tmp.write_text(json.dumps(data, separators=(",", ":"), ensure_ascii=False))
  tmp.replace(path)


def main() -> None:
  results = Path(sys.argv[1])
  os.nice(10)
  for line in sys.stdin:
    folder = Path(line.strip())
    if not folder.is_dir():
      continue
    path = target(results, folder)
    try:
      before = json.loads(path.read_text())
    except (OSError, ValueError):
      before = {}
    if before.get("v") != VERSION or not before.get("length"):  # if the log crashes this process or the power fails, there is exactly one more try
      store(path, {"v": VERSION, "failed": True, "tries": before.get("tries", 0) + 1 if before.get("v") == VERSION else 1})
    try:
      store(path, analyse(folder))
    except Exception as e:
      store(path, {"v": VERSION, "failed": True, "tries": TRIES})
      print(f"Analysis: {type(e).__name__}", file=sys.stderr, flush=True)
    time.sleep(.01)


if __name__ == "__main__":
  main()
