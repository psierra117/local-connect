#!/usr/bin/env python3
"""Shows the page with made-up drives, without a device: python3 tools/demo.py, then open https://127.0.0.1:8448
User "demo", password "demo-demo". Everything is in a temporary folder. The places don't exist, the track is in the open sea."""
import math
import random
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT))
import analysis  # noqa: E402
import demo_device  # noqa: E402
import server  # noqa: E402

PLACES = {"Oakfield": (.50, .50), "Milltown": (.62, .71), "Lakeside": (.20, .95), "Northgate": (.57, .47), "Harbour": (.85, .15)}
ROUTES = {("Oakfield", "Milltown"): 26, ("Oakfield", "Lakeside"): 58, ("Oakfield", "Northgate"): 9, ("Oakfield", "Harbour"): 74}  # km
DAYS = 75


def profile(km: float, rng: random.Random) -> list[tuple[float, int]]:
  """Every half second: speed and limit, both in km/h"""
  parts, left = [(.8, 50), (.4, 30)], km - 2.2
  while left > 0:
    length = min(left, rng.uniform(1.5, 7))
    parts.append((length, rng.choice([70, 100, 100, 100, 120] if km > 15 else [50, 70, 100])))
    left -= length
    if left > 2 and rng.random() < .5:
      parts.append((.9, 50))
  parts.append((1., 50))
  out, v, wobble = [], 0., 0.
  for i, (length, limit) in enumerate(parts):
    driven, pause = 0., rng.choice([0, 0, 0, 30]) if i else 0
    while driven < length:
      wobble += rng.uniform(-.4, .4) - wobble * .05
      goal = 0. if pause > 0 and driven > length * .9 else limit * .98 + wobble
      if goal == 0. and v < 1:
        pause -= 1
      v += max(-4., min(2.2, goal - v)) if abs(goal - v) > .2 else 0
      v = max(v, 0.)
      out.append((v, limit))
      driven += max(v, 0.) / 7200
      if goal == 0. and v < 1 and pause <= 0:
        driven = length
  while v > 0:
    v = max(0., v - 4)
    out.append((v, 50))
  return out


def drive(start: float, a: str, b: str, km: float, rng: random.Random, camera: bool) -> list[dict]:
  """The analysis of every minute, as analysis.py writes it. camera: whether the device reads signs"""
  rows = profile(km, rng)
  on_from, off_at = 2 * 25, len(rows) - 2 * rng.randint(10, 25)
  states, i = [0] * len(rows), on_from
  while i < off_at:
    for k in range(i, min(i + rng.randint(60, 420), off_at)):
      states[k] = 1
      i = k + 1
    for k in range(i, min(i + rng.randint(3, 14), off_at)):
      states[k] = 2
      i = k + 1
  total = sum(v for v, _ in rows) or 1
  bend = rng.uniform(-.25, .25)
  (y0, x0), (y1, x1) = PLACES[a], PLACES[b]
  minutes, driven, last_limit = [], 0., 0
  for first in range(0, len(rows), 120):
    part = rows[first:first + 120]
    m: dict = {"v": analysis.VERSION, "start": start + first / 2, "length": len(part) / 2, "dist": 0., "speed": [], "states": [], "hands": {"steer": [], "gas": [], "brake": []}, "track": [], "events": [], "large": True,
               "gps": True, "map": [], "roads": [], "camera": camera}
    for k, (v, limit) in enumerate(part):
      t, state = k / 2, states[first + k]
      m["speed"].append([t, round(v, 1), limit if state else 0, limit])
      m["dist"] += v / 7.2
      driven += v
      if not m["states"] or m["states"][-1][1] != state:
        m["states"].append([t, state])
        way = rng.choices(("steer", "gas"), (4, 1))[0]
        if state == 1 and k and rng.random() < .2:
          m["hands"]["brake"].append([t, t + 2.])
      if state == 2:
        spans = m["hands"][way]
        if spans and spans[-1][1] == t:
          spans[-1][1] = t + .5
        else:
          spans.append([t, t + .5])
      if k % 4 == 0:
        f = driven / total
        side = math.sin(f * math.pi) * bend + .012 * math.sin(f * 19) * math.sin(f * math.pi)
        m["track"].append([t, round(y0 + (y1 - y0) * f + (x1 - x0) * side, 6), round(x0 + (x1 - x0) * f - (y1 - y0) * side, 6)])
      if not m["map"] or m["map"][-1][1] != limit:
        m["map"].append([t, limit])
      if limit != last_limit and state:
        if camera:
          m["events"].append({"t": t, "kind": "sign", "limit": limit, "sign": "limit", "notes": []})
        m["events"].append({"t": min(t + 1.5, m["length"]), "kind": "limit", "limit": limit, "upto": limit, "source": "map"})
      last_limit = limit
    if states[first] == 1 and rng.random() < .25:
      m["events"].append({"t": 30., "kind": "curve", "speed": rng.randrange(45, 85, 5)})
    if states[first] == 1 and rng.random() < .03:
      m["events"].append({"t": 42., "kind": "warning", "text": "Pay Attention"})
    m["events"].sort(key=lambda e: e["t"])
    minutes.append(m)
  return minutes


def recordings(minutes: list[dict], rng: random.Random, mono: float) -> list[list[dict]]:
  """As the device stores them: a new recording where video stops or starts, or after a stop on the way"""
  out, t = [[]], mono
  hidden = rng.randrange(2, len(minutes) - 2) if len(minutes) > 8 and rng.random() < .5 else None
  stop = rng.randrange(1, len(minutes) - 1) if len(minutes) > 8 and rng.random() < .3 else None
  late = 0.
  for i, m in enumerate(minutes):
    if i == stop and i != hidden:
      late = 60. * rng.randint(5, 40)
      t += late
    m["start"] += late
    if i in (stop, hidden, hidden + 1 if hidden else None):
      out.append([])
    m |= {"mono": t, "clock": m["start"] - t, "paused": i == hidden, "fix": t}
    t += m["length"]
    out[-1].append(m)
  return out


def film(path: Path) -> None:
  """A drawn road, so that there is something to play"""
  w, h = 526, 330
  picture = bytearray()
  for y in range(h):
    for x in range(w):
      depth = (y - 150) / 180
      if depth <= 0:
        color = (40 + y // 4, 62 + y // 3, 88 + y // 3)
      else:
        off = abs(x - w / 2)
        color = (225, 225, 220) if abs(off - 215 * depth) < 1 + 4 * depth or (off < 3 * depth and int(3 / (depth + .05)) % 2) else (52, 55, 60) if off < 215 * depth else (38, 62, 44)
      picture += bytes(color)
  subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-r", "20", "-s", f"{w}x{h}", "-i", "-", "-vf", f"loop=1199:1:0,fps=20,drawtext=fontfile={next((ROOT / 'web/fonts').rglob('*.ttf'))}:text='%{{eif\\:t\\:d\\:2}} s':x=w-90:y=16:fontsize=30:fontcolor=white@0.7", "-t", "60",
                  "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-g", "15", "-f", "mpegts", str(path)], input=bytes(picture), check=True)


def send(transfer: server.Transfer) -> None:
  """Looks like a transfer"""
  while True:
    left = files = 90
    transfer.says(files, left * 40_000_000)
    while left:
      for _ in range(10):
        transfer.got(4_000_000)
        time.sleep(.2)
      left -= 1
      transfer.says(left, left * 40_000_000)


def main() -> None:
  rng = random.Random(4)
  with tempfile.TemporaryDirectory() as tmp:
    data, config = Path(tmp) / "data", Path(tmp) / "config"
    (data / "comma").mkdir(parents=True)
    film(Path(tmp) / "film.ts")
    today = time.localtime()
    midnight, number = time.mktime((today.tm_year, today.tm_mon, today.tm_mday, 0, 0, 0, 0, 0, -1)), 0
    kept = []
    for ago in range(DAYS, 0, -1):
      day = midnight - ago * 86400
      work = time.localtime(day + 43200).tm_wday < 5
      goal = "Milltown" if work else rng.choice(["Lakeside", "Harbour", "Northgate", ""])
      plans = [(goal, 7.4 if work else 10.2, 17.1 if work else 18.3)] if goal and rng.random() < .85 else []
      if rng.random() < .3:
        plans.append(("Northgate", 19., 20.2))
      for goal, there, back in plans:
        for a, b, hour in (("Oakfield", goal, there), (goal, "Oakfield", back)):
          minutes = drive(day + hour * 3600 + rng.randint(-900, 900), a, b, ROUTES["Oakfield", goal] * rng.uniform(.97, 1.03), rng, number % 4 > 0)
          for k, part in enumerate(recordings(minutes, rng, 1000. * number)):
            name = f"{number:08x}--{rng.randrange(16 ** 10):010x}"
            for n, m in enumerate(part):
              folder = data / "comma" / name / str(n)
              folder.mkdir(parents=True)
              for file, size in (("qlog.zst", 460_000), ("rlog.zst", 9_000_000), *(() if m["paused"] else (("fcamera.hevc", 37_000_000), ("ecamera.hevc", 37_000_000)))):
                with open(folder / file, "wb") as f:
                  f.truncate(size)  # takes no space
              if not m["paused"]:
                (folder / "qcamera.ts").hardlink_to(Path(tmp) / "film.ts")
              analysis.store(config / "analysis" / name / f"{n}.json", m)
            if k == 0 and ago in (2, 9):
              kept += [f"{name}/{n}" for n in range(1, 5)]
            number += 1
    s = server.Server(("127.0.0.1", 8448), config, data, "", 0)
    s.drives._place = lambda lat, lon: min(PLACES, key=lambda p: math.dist(PLACES[p], (lat, lon)))
    s.users.set("demo", "demo-demo", new=True)
    s.devices.confirmed["demo"] = {"folder": "comma", "since": 0}
    s.store.keep([k for k in kept if s.store.folder(k)], True)
    threading.Thread(target=send, args=(s.store.transfer,), daemon=True).start()
    demo_device.start(s.link)
    print(f"{number} made-up drives: https://127.0.0.1:8448  user demo, password demo-demo", flush=True)
    s.serve_forever()


if __name__ == "__main__":
  try:
    main()
  except KeyboardInterrupt:
    pass
