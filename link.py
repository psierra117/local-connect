"""Local Link: what the device says about itself, what somebody presses on the page, backups of its settings, networks for its
Traffic Sign Recognition and maps.

The device asks, this server never connects to it. An order waits some seconds for that and is then forgotten, so nothing happens
later by surprise. The device checks every order again itself."""
import hashlib
import json
import re
import secrets
import shutil
import tarfile
import threading
import time
import zlib
from pathlib import Path

ONLINE_S = 20  # the device asks at least every 5 s
LOOKED_S = 20  # after somebody looked at the page, it asks more often
FAST_S, SLOW_S = 0.5, 5
ORDER_S = 12  # how long an order waits for the device
ANSWER_S, NETWORK_S = 30, 180  # and then for the answer
MAX_MESSAGE = 4_000_000
PARTS = ("settings", "backup", "maps")
SAVE_S = 10
KEEP_BACKUPS, AUTO_S = 30, 86400
KEEP_NETWORKS = 5
STATS_LINES, STATS_AGAIN_S = 500, 600
MODEL_FILES, OPTIONAL = ("model.json", "detector.onnx", "classifier.onnx", "supplementary.onnx", "text.onnx"), "reference.npz"
MAX_NETWORK_FILE = 60_000_000
KEEP_MAPS, MAX_MAP, MAX_SUMS, SPARE = 2, 3_000_000_000, 10_000_000, 2_000_000_000  # bytes
UPLOAD = re.compile(r"[0-9a-f]{16}")


class Problem(Exception):
  """A word the page knows"""


def write(file: Path, data) -> None:
  tmp = file.with_suffix(".tmp")
  tmp.touch(0o600)
  tmp.write_text(json.dumps(data))
  tmp.replace(file)


def read(file: Path) -> dict:
  try:
    data = json.loads(file.read_text())
    return data if isinstance(data, dict) else {}
  except (OSError, ValueError):
    return {}


def network_id(digests: dict[str, str]) -> str:
  """The same on the device"""
  return hashlib.sha256("".join(f"{name} {digests[name]}\n" for name in sorted(digests)).encode()).hexdigest()[:16]


def about_map(file: Path) -> dict:
  """The list of tiles comes first, and then from when the data is if the package says so"""
  try:
    with tarfile.open(file, "r|gz") as tar:
      first = tar.next()
      sums = tar.extractfile(first) if first is not None and first.isreg() and first.name == "SHA256SUMS" and first.size <= MAX_SUMS else None
      if sums is None or not re.match(rb"[0-9a-f]{64}  offline/", sums.read(80)):
        raise Problem("package")
      second = tar.next()
      about = tar.extractfile(second) if second is not None and second.isreg() and second.name == "offline/custom.json" and second.size < 10_000 else None
      found = json.loads(about.read()) if about is not None else {}
  except (tarfile.TarError, zlib.error, ValueError, EOFError, OSError):
    raise Problem("package") from None
  data = found.get("data") if isinstance(found, dict) else None
  return {"data": data if isinstance(data, (int, float)) else None}


def differing(a: dict, b: dict, ignore: tuple = ()) -> list[str]:
  """Which settings of two backups aren't the same. Never set and set to the default is the same"""
  def same(key: str) -> bool:
    x, y = a["values"][key], b["values"][key]
    labels = [((part.get("names") or {}).get(key) or {}).get("label") for part in (a, b)]
    return x == y or (None in (x, y) and labels[0] is not None and labels[0] == labels[1])
  return [k for k in a["values"] if k in b["values"] and k not in ignore and not same(k)]


class Link:
  def __init__(self, config: Path, records=lambda known: []):
    """records: lines for the device's statistics, of drives it doesn't know"""
    self._records = records
    self.folder = config / "link"
    self.backups, self.networks = self.folder / "backups", self.folder / "networks"
    self.maps, self._receiving = self.folder / "maps", threading.Lock()
    for folder in (self.backups, self.networks, self.maps):
      folder.mkdir(parents=True, exist_ok=True)
    for left in self.networks.glob("*.part"):  # an upload that never ended
      shutil.rmtree(left, ignore_errors=True)
    for left in self.maps.glob("*.part"):
      left.unlink()
    self._changed = threading.Condition()
    saved = read(self.folder / "state.json")
    self.state: dict = saved.get("state") or {}  # the last known one, to look at while the device is away
    self.seen: float = saved.get("seen") or 0.
    self._device: str | None = None  # the key it has, not where its drives are: that is the same for all
    self._at = self._looked = -1e9
    self._unsaved, self._saved = False, -1e9
    self._orders: list[dict] = []
    self._answers: dict[str, dict] = {}
    self._looking, self._looked_up, self._lines = False, -1e9, []  # for the statistics

  # *** the device ***

  def says(self, device: str, message: dict) -> dict:
    about, answers = message.get("about"), message.get("answers")
    if not isinstance(about, dict) or not isinstance(answers, list):
      raise ValueError
    names = (*PARTS, *(k for k in ("tsr", "stats") if about.get(k) is True))
    with self._changed:
      if first := device != self._device:  # also after this server was started
        self._device, self.state, self._orders = device, {}, []
      now = time.monotonic()
      news = {name: message[name] for name in names if name in message}
      self.state = {k: v for k, v in self.state.items() if k in names} | news | {"about": about}
      self._at, self.seen = now, time.time()
      self._unsaved = self._unsaved or first or bool(news)
      if self._unsaved and now - self._saved >= SAVE_S:  # a download changes it every second
        write(self.folder / "state.json", {"state": self.state, "seen": round(self.seen)})
        self._unsaved, self._saved = False, now
      for answer in answers:
        if isinstance(answer, dict) and answer.get("id") in self._answers:
          self._answers[answer["id"]] = answer
      self._orders = [o for o in self._orders if now < o["until"]]
      orders, self._orders = self._orders, []
      for order in orders:
        order["sent"].set()
      if "backup" in news:
        self._back_up_by_itself()
      self._changed.notify_all()
      given = [{"id": secrets.token_hex(8), "do": "stats", "lines": self._lines}] if self._lines else []
      self._lines = []
      if "stats" in self.state and not given and ("stats" in news or now - self._looked_up >= STATS_AGAIN_S):
        self._look_up(device)
      return {"orders": [o["order"] for o in orders] + given, "want": [n for n in names if n not in self.state],
              "wait": FAST_S if now - self._looked < LOOKED_S else SLOW_S}

  def _look_up(self, device: str) -> None:
    """Which drives from before are missing in the device's statistics. Takes a while with many, so the device doesn't wait for it"""
    known = (self.state.get("stats") or {}).get("known")
    if self._looking or not isinstance(known, dict):
      return
    self._looking, self._looked_up = True, time.monotonic()

    def look() -> None:
      lines: list[dict] = []
      try:
        lines = self._records(known)[:STATS_LINES]
      finally:
        with self._changed:
          self._looking = False
          self._lines = lines if device == self._device else []
    threading.Thread(target=look, daemon=True).start()

  def here(self, device: str) -> None:
    """It is loading something and may not ask meanwhile"""
    with self._changed:
      if device == self._device:
        self._at, self.seen = time.monotonic(), time.time()

  def online(self) -> bool:
    return time.monotonic() - self._at < ONLINE_S

  def order(self, what: dict, answer_s: float = ANSWER_S) -> dict:
    """Waits until the device has done it. Every order is handed out once at most"""
    number, sent = secrets.token_hex(8), threading.Event()
    with self._changed:
      self._looked = time.monotonic()
      if not self.online():
        raise Problem("offline")
      waiting = {"order": {"id": number, **what}, "until": time.monotonic() + ORDER_S, "sent": sent}
      self._orders.append(waiting)
      self._answers[number] = {}
      try:
        self._changed.wait_for(sent.is_set, ORDER_S)
        if not sent.is_set():
          self._orders = [o for o in self._orders if o is not waiting]
          raise Problem("offline")
        self._changed.wait_for(lambda: self._answers[number], answer_s)
        answer = self._answers[number]
      finally:
        del self._answers[number]
    if not answer:
      raise Problem("silent")
    if answer.get("ok") is not True:
      raise Problem(str(answer.get("error"))[:40])
    return answer

  # *** the page ***

  def page(self, part: str) -> dict:
    with self._changed:
      self._looked = time.monotonic()
      out = {"online": self.online(), "seen": round(self.seen) or None, "about": self.state.get("about"), "tsr": "tsr" in self.state}
      if not part and (stats := self.state.get("stats")):
        out["stats"] = {k: stats.get(k) for k in ("totals", "waiting")}
      if part == "backups":
        out["backups"] = self._list_backups()
      elif part == "tsr":
        out |= {"data": self.state.get("tsr"), "networks": self._list_networks()}
      elif part in ("settings", "maps"):
        out["data"] = self.state.get(part)
        if part == "maps":
          out["packages"] = self._list_maps()
      return out

  def do(self, data: dict) -> dict:
    what = data.get("do")
    if what == "set":
      return self.order({"do": "set", "key": str(data["key"]), "value": data["value"]})
    if what == "reload":
      return self.order({"do": "reload", "what": str(data["what"])})
    if what == "backup":
      return self._back_up_now()
    if what == "compare":
      return self.compare(str(data["backup"]))
    if what == "restore":
      return self.restore(str(data["backup"]), str(data["expected"]))
    if what == "save":
      return {"network": self.save_network(str(data["upload"]))}
    if what == "network":
      name = str(data["network"])
      info = self._network(name)
      return self.order({"do": "network", "network": name, "files": info["files"]}, NETWORK_S)
    if what == "map":
      name = str(data["map"])
      if self.map_file(name) is None:
        raise Problem("gone")
      info = read(self.maps / f"{name}.json")
      return self.order({"do": "map", "map": name, "size": info["size"], "sha256": info["sha256"]})
    raise Problem("unknown")

  # *** backups ***

  def _backup(self, name: str) -> dict:
    found = read(self.backups / f"{name}.json") if re.fullmatch(r"[0-9]{1,12}", name) else {}
    if not isinstance(found.get("values"), dict):
      raise Problem("gone")
    return found

  def _names(self) -> list[str]:
    """Newest first"""
    return sorted((f.stem for f in self.backups.glob("*.json") if f.stem.isdecimal()), key=int, reverse=True)

  def _list_backups(self) -> list[dict]:
    now = self.state.get("backup")
    out = []
    for name in self._names():
      b = read(self.backups / f"{name}.json")
      if isinstance(b.get("values"), dict):
        differs = len(differing(b, now)) if now else None
        out.append({"id": name, **{k: b.get(k) for k in ("at", "why", "version", "branch")}, "count": len(b["values"]), "differs": differs})
    return out

  def _store_backup(self, why: str) -> str:
    made, about = self.state["backup"], self.state.get("about") or {}
    number = max([int(time.time()), *(int(n) + 1 for n in self._names()[:1])])
    write(self.backups / f"{number}.json", {"at": round(time.time()), "why": why, "version": about.get("version"), "branch": about.get("branch"),
                                          "values": made["values"], "names": made.get("names") or {}})
    for old in self._names()[KEEP_BACKUPS:]:
      (self.backups / f"{old}.json").unlink()
    return str(number)

  def _is_backed_up(self, ignore: tuple = ()) -> bool:
    newest = self._names()[:1]
    last, now = read(self.backups / f"{newest[0]}.json") if newest else {}, self.state["backup"]
    return "values" in last and last["values"].keys() == now["values"].keys() and not differing(last, now, ignore)

  def _back_up_by_itself(self) -> None:
    """Once a day at most, and only if something has changed"""
    made = self.state.get("backup")
    if not isinstance(made, dict) or not isinstance(made.get("values"), dict) or not made["values"]:
      return
    last = next((b["at"] for b in (read(self.backups / f"{n}.json") for n in self._names()) if b.get("why") == "auto"), 0)
    if time.time() - last >= AUTO_S and not self._is_backed_up(tuple(made.get("ignore") or ())):
      self._store_backup("auto")

  def _back_up_now(self) -> dict:
    with self._changed:
      if not self.online():
        raise Problem("offline")
      if "backup" not in self.state:
        raise Problem("silent")
      return {"backup": self._store_backup("hand")}

  def compare(self, name: str) -> dict:
    """What would change, and the digest of what it was compared with"""
    backup = self._backup(name)
    with self._changed:
      now = self.state.get("backup")
      if not now:
        raise Problem("offline")

    def text(part: dict, key: str) -> str:
      value = part["values"][key]
      return str((part.get("names") or {}).get(key, {}).get("label", "" if value is None else json.dumps(value)))[:80]
    names = (backup.get("names") or {}) | (now.get("names") or {})
    both = [k for k in backup["values"] if k in now["values"]]
    return {"expected": now["digest"], "unknown": len(backup["values"]) - len(both),
            "rows": [{"title": names.get(k, {}).get("title") or k, "now": text(now, k), "then": text(backup, k)}
                     for k in differing(backup, now)]}

  def restore(self, name: str, expected: str) -> dict:
    """What is there now is backed up first"""
    backup = self._backup(name)
    with self._changed:
      if not self.online():
        raise Problem("offline")
      if (self.state.get("backup") or {}).get("digest") != expected:
        raise Problem("changed")
      if not self._is_backed_up():
        self._store_backup("before")
      known = self.state["backup"]["values"]
    return self.order({"do": "restore", "values": {k: v for k, v in backup["values"].items() if k in known}, "expected": expected})

  # *** networks ***

  def _network(self, name: str) -> dict:
    info = read(self.networks / name / "info.json") if UPLOAD.fullmatch(name) else {}
    if not info:
      raise Problem("gone")
    return info

  def _list_networks(self) -> list[dict]:
    found = [{"id": f.parent.name, **read(f)} for f in self.networks.glob("*/info.json") if UPLOAD.fullmatch(f.parent.name)]
    found.sort(key=lambda n: n.get("added") or 0, reverse=True)
    return [{"id": n["id"], "added": n.get("added"), "created": n.get("created"), "size": sum(f["size"] for f in (n.get("files") or {}).values())} for n in found]

  def network_file(self, name: str, file: str) -> Path | None:
    path = self.networks / name / file
    return path if UPLOAD.fullmatch(name) and file in (*MODEL_FILES, OPTIONAL) and path.is_file() else None

  def receive(self, upload: str, file: str, length: int, stream) -> None:
    if not UPLOAD.fullmatch(upload) or file not in (*MODEL_FILES, OPTIONAL) or not 0 < length <= MAX_NETWORK_FILE:
      raise Problem("files")
    folder = self.networks / f"{upload}.part"
    for old in self.networks.glob("*.part"):  # only one at a time, an older one was given up
      if old != folder and time.time() - old.stat().st_mtime > 600:
        shutil.rmtree(old, ignore_errors=True)
    folder.mkdir(exist_ok=True)
    left = length
    with open(folder / file, "wb") as f:
      while left > 0:
        chunk = stream.read(min(1 << 20, left))
        if not chunk:
          raise ConnectionError("upload interrupted")
        f.write(chunk)
        left -= len(chunk)

  def save_network(self, upload: str) -> str:
    """Only checks whether it can be one at all, the device looks at it closely"""
    folder = self.networks / f"{upload}.part"
    if not UPLOAD.fullmatch(upload) or not all((folder / name).is_file() for name in MODEL_FILES):
      raise Problem("files")
    about = read(folder / "model.json")
    if not all(isinstance(about.get(k), list) for k in ("classes", "supplementary")) or "threshold" not in about:
      shutil.rmtree(folder)
      raise Problem("network")
    files = {f.name: {"size": f.stat().st_size, "sha256": hashlib.sha256(f.read_bytes()).hexdigest()} for f in folder.iterdir()}
    name = network_id({n: a["sha256"] for n, a in files.items()})
    write(folder / "info.json", {"added": round(time.time(), 3), "created": str(about.get("created") or "")[:40], "files": files})
    with self._changed:
      shutil.rmtree(self.networks / name, ignore_errors=True)  # the same one again
      folder.rename(self.networks / name)
      used = (((self.state.get("tsr") or {}).get("installed")) or {}).get("id")
      for old in [n["id"] for n in self._list_networks()][KEEP_NETWORKS:]:
        if old != used:  # the one on the device stays
          shutil.rmtree(self.networks / old)
    return name

  # *** maps ***

  def _list_maps(self) -> list[dict]:
    found = [{"id": f.stem, **read(f)} for f in self.maps.glob("*.json") if self.map_file(f.stem) is not None]
    return sorted(({k: m.get(k) for k in ("id", "added", "size", "data")} for m in found), key=lambda m: m["added"] or 0, reverse=True)

  def map_file(self, name: str) -> Path | None:
    path = self.maps / f"{name}.tar.gz"
    return path if UPLOAD.fullmatch(name) and path.is_file() and "sha256" in read(self.maps / f"{name}.json") else None

  def receive_map(self, length: int, stream) -> str:
    """Only checks whether it can be one at all, the device checks every tile"""
    if not 0 < length <= MAX_MAP:
      raise Problem("package")
    if shutil.disk_usage(self.maps).free < length + SPARE:
      raise Problem("space")
    if not self._receiving.acquire(blocking=False):
      raise Problem("uploading")
    part = self.maps / "upload.part"
    try:
      digest, left = hashlib.sha256(), length
      with open(part, "wb") as f:
        while left > 0:
          chunk = stream.read(min(1 << 20, left))
          if not chunk:
            raise ConnectionError("upload interrupted")
          digest.update(chunk)
          f.write(chunk)
          left -= len(chunk)
      about = about_map(part)
      name = digest.hexdigest()[:16]
      with self._changed:
        part.replace(self.maps / f"{name}.tar.gz")
        write(self.maps / f"{name}.json", {"added": round(time.time(), 3), "size": length, "sha256": digest.hexdigest(), **about})
        for old in self._list_maps()[KEEP_MAPS:]:
          (self.maps / f"{old['id']}.json").unlink()
          (self.maps / f"{old['id']}.tar.gz").unlink()
      return name
    finally:
      part.unlink(missing_ok=True)
      self._receiving.release()
