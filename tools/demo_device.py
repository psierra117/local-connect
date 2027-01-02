"""The device of the demo for Local Link: some settings, maps and networks. It does what is pressed, but everything is made up"""
import hashlib
import json
import threading
import time


def toggle(key: str, title: str, value: bool = False, text: str = "", **more) -> dict:
  return {"key": key, "title": title, "help": text, "toggle": True, "value": value, "enabled": True, "confirm": False, **more}


def choice(key: str, title: str, value, labels: dict, text: str = "", **more) -> dict:
  return {"key": key, "title": title, "help": text, "toggle": False, "value": value, "enabled": True, "confirm": False,
          "choices": [{"value": v, "label": name} for v, name in labels.items()], **more}


def groups() -> list[dict]:
  minutes = {m: "Off" if not m else f"{m} min" for m in range(0, 31, 5)}
  return [{"title": title, "sections": [{"title": name, "help": "", "items": items} for name, items in sections]} for title, sections in (
    ("Steering", [("Modular Assistive Driving System (MADS)", [toggle("Mads", "Enable MADS", True, "Steering can stay on while cruise is off.", confirm=True)]),
                  ("Blinker Control", [toggle("PauseBlinker", "Pause Lateral Control with Blinker", True),
                                       choice("PauseBelow", "Minimum Speed to Pause", 40, {s: f"{s} km/h" for s in range(0, 101, 10)})])]),
    ("Cruise", [("", [toggle("Intervals", "Custom ACC Speed Intervals", False, "Changes how much the speed changes with each press.")]),
                ("Speed Limits", [choice("LimitMode", "Speed Limit", 3, {0: "Off", 1: "Information", 2: "Warning", 3: "Assist"}),
                                  choice("Offset", "Offset", 0, {n: f"{n:+d} km/h" if n else "0 km/h" for n in range(-10, 11, 5)})])]),
    ("Display", [("", [choice("Brightness", "Brightness", 0, {0: "Auto", 25: "25 %", 50: "50 %", 75: "75 %", 100: "100 %"}),
                       choice("Timer", "Onroad Screen Off Timer", 5, minutes)])]),
    ("Visuals", [("HUD Elements", [toggle("RoadName", "Display Road Name", True), toggle("Rainbow", "Rainbow Mode"), toggle("TorqueBar", "Steering Arc", True)])]),
    ("Device", [("", [toggle("Quiet", "Quiet Mode"), choice("MaxOffline", "Max Time Offroad", 30, minutes)])]),
    ("Developer", [("Cruise", [toggle("AlphaLong", "sunnypilot Longitudinal Control (Alpha)", True, confirm=True),
                               toggle("Bsm", "Blind Spot Warnings", False, "This car has no blind spot sensors.", enabled=False)])]))]


class Device:
  def __init__(self, link, model: dict[str, bytes]):
    self._link, self._groups, now = link, groups(), time.time()
    self._answers: list[dict] = []
    self._maps = {
      "mapd": {"region": "Exampleland", "loaded": now - 20 * 86400, "published": now - 6 * 86400, "busy": False, "total": 42, "done": 42, "failed": False, "complete": True},
      "install": {"stage": "", "share": 0, "error": ""},
      "areas": {"on": True, "busy": False, "failed": False, "count": 1284, "region": "Exampleland", "loaded": now - 20 * 86400},
      "signs": {"on": True, "busy": False, "failed": False, "count": 90417, "region": "Exampleland", "loaded": now - 20 * 86400}}
    for name, data in model.items():
      link.receive("0" * 16, name, len(data), Once(data))
    self._network = link.save_network("0" * 16)
    self._tsr = {"mode": 2, "installed": {"id": self._network, "created": "2026-05-04 18:20", "since": now - 9 * 86400},
                 "networks": ["detector", "classifier", "supplementary", "text"], "busy": False,
                 "compiler": {"state": "ready", "times": {"detector": 9.4, "classifier": 1.2, "supplementary": 0.9, "text": 2.1}}}

    self._stats = {"waiting": 2, "known": {}, "totals": {"drives": 148, "dist": 3_412_000, "length": 201_600., "engaged_s": 151_200., "override_s": 9_100., "since": now - 120 * 86400,
                                                         "overrides": {"steer": [612, 2100.], "gas": [174, 910.], "brake": [96, 240.]}}}

  def _items(self) -> dict:
    return {i["key"]: i for g in self._groups for s in g["sections"] for i in s["items"]}

  def _backup(self) -> dict:
    items = self._items()
    for i in items.values():
      i["label"] = ("On" if i["value"] else "Off") if i["toggle"] else next(c["label"] for c in i["choices"] if c["value"] == i["value"])
    values = {k: i["value"] for k, i in items.items()}
    return {"values": values, "names": {k: {"title": i["title"], "label": i["label"]} for k, i in items.items()}, "ignore": [],
            "digest": hashlib.sha256(json.dumps(values).encode()).hexdigest()[:16]}

  def _do(self, order: dict) -> dict:
    items = self._items()
    if order["do"] == "set":
      items[order["key"]]["value"] = order["value"]
    elif order["do"] == "restore":
      changed = [k for k, v in order["values"].items() if items[k]["value"] != v]
      for key in changed:
        items[key]["value"] = order["values"][key]
      return {"changed": len(changed), "skipped": []}
    elif order["do"] == "reload":
      threading.Thread(target=self._reload, args=(self._maps[order["what"]],), daemon=True).start()
    elif order["do"] == "network":
      self._tsr = self._tsr | {"busy": True}
      threading.Thread(target=self._compile, args=(order["network"],), daemon=True).start()
    return {}

  def _reload(self, part: dict) -> None:
    part["busy"] = True
    for part["done"] in range(part.get("total", 20) + 1):
      time.sleep(.3)
    part.update(busy=False, loaded=time.time())

  def _compile(self, network: str) -> None:
    for done in range(5):
      self._tsr = self._tsr | {"compiler": {"state": "compiling", "new": True, "done": done}}
      time.sleep(4)
    self._tsr = self._tsr | {"busy": False, "installed": {"id": network, "created": "", "since": time.time()},
                             "compiler": {"state": "ready", "times": {"detector": 9.1, "classifier": 1.2, "supplementary": .9, "text": 2.0}}}

  def step(self) -> float:
    about = {"version": "2027.001.000", "branch": "TSR-MQB", "commit": "0123456ab", "free": 61_400_000_000, "temp": 47, "volt": 12.4, "tsr": True, "stats": True, "own_map": True}
    backup = self._backup()  # also brings the labels up to date
    answer = self._link.says("demo", {"about": about, "answers": self._answers, "settings": self._groups, "backup": backup, "maps": self._maps, "tsr": self._tsr, "stats": self._stats})
    self._answers = [{"id": o["id"], "ok": True, **self._do(o)} for o in answer["orders"]]
    return 0. if self._answers else answer["wait"]

  def run(self) -> None:
    while True:
      time.sleep(self.step())


class Once:
  """Bytes to be read like an upload"""
  def __init__(self, data: bytes):
    self._data = data

  def read(self, size: int) -> bytes:
    out, self._data = self._data[:size], self._data[size:]
    return out


def start(link) -> None:
  model = {"model.json": json.dumps({"classes": [], "supplementary": [], "threshold": .6, "created": "2026-05-04 18:20"}).encode(),
           **{f"{n}.onnx": n.encode() * 90_000 for n in ("detector", "classifier", "supplementary", "text")}}
  device = Device(link, model)
  device.step()
  device._items()["Quiet"]["value"] = device._items()["Rainbow"]["value"] = True  # so that the first backup differs
  threading.Thread(target=device.run, daemon=True).start()
