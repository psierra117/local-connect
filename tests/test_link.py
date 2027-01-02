"""The real device side of Local Link from the fork against the real server, with TLS. How to run it: see run.sh"""
import hashlib, json, os, threading, time
import pytest
import link as L
from test_server import C, loopback, paired, post, start, web  # noqa: F401
from openpilot.common.params import Params
D = pytest.importorskip("openpilot.sunnypilot.local_link.link", reason="needs a fork with local link")
from openpilot.sunnypilot.local_link.maps import Maps

class Device:
  """Asks like the process on the device, in a thread"""
  def __init__(self, tmp, pairing, make_tsr=lambda p: None):
    self.params = Params()
    for key in self.params.all_keys(): self.params.remove(key)
    self.params.put_bool("IsOffroad", True, block=True); self.params.put("LocalConnectPairing", pairing, block=True)
    self.link = D.Link(self.params, self.params, make_tsr=make_tsr, maps=Maps(self.params, self.params, tmp/"areas.npz", tmp/"signs.npz", lambda *a: 1., tmp/"maps.json"))
    self.link._at_home = lambda host: True; self.on, self.waits = True, []
    self.thread = threading.Thread(target=self.run, daemon=True); self.thread.start()
  def run(self):
    while self.on:
      self.waits.append(self.link.step(True, {"free": 5, "temp": 40, "volt": 12.1}, time.monotonic())); time.sleep(min(self.waits[-1], .05) + .01)
  def stop(self): self.on = False; self.thread.join(5)

def page(addr, part=""): return json.loads(web(addr, path=f"/api/link?part={part}")[1])
def until(fn, seconds=5):
  end = time.time() + seconds
  while time.time() < end:
    if (r := fn()): return r
    time.sleep(.03)
  raise AssertionError("didn't happen")
def item(addr, key): return next((i for g in page(addr, "settings")["data"] or [] for s in g["sections"] for i in s["items"] if i["key"] == key), None)

@pytest.fixture
def home(tmp_path, monkeypatch):
  monkeypatch.setattr(D, "parse_address", C.parse_address)
  s, addr = start(tmp_path); p, c = paired(s, addr); d = Device(tmp_path, p); until(lambda: page(addr)["online"]); yield s, addr, d, c; d.stop()

def test_status_settings_and_orders(home):
  s, addr, d, _ = home
  st = until(lambda: (p := page(addr)) and p["about"] and p); assert st["about"]["temp"] == 40 and st["about"]["volt"] == 12.1 and not st["tsr"]
  assert json.loads(web(addr, path="/api/status")[1])["link"] is True
  assert item(addr, "QuietMode")["value"] is False
  assert post(s, addr, "/api/link", do="set", key="QuietMode", value=True)[1]["ok"]
  assert d.params.get_bool("QuietMode"); until(lambda: item(addr, "QuietMode")["value"] is True)
  for k, v, error in (("QuietMode", "false", "value"), ("SshEnabled", True, "unknown"), ("LocalLink", False, "unknown"), ("../x", 1, "unknown")):
    assert post(s, addr, "/api/link", do="set", key=k, value=v)[1] == {"ok": False, "error": error}, k
  d.params.put_bool("IsOffroad", False, block=True)
  assert post(s, addr, "/api/link", do="set", key="QuietMode", value=False)[1]["error"] == "driving" and d.params.get_bool("QuietMode")
  assert post(s, addr, "/api/link", do="reload", what="mapd")[1]["error"] == "driving"
  assert post(s, addr, "/api/link", token="wrong", do="set", key="QuietMode", value=False)[0] == 403
  assert post(s, addr, "/api/link", do="set")[0] == 400 and post(s, addr, "/api/link", do="reboot")[1]["error"] == "unknown"
  for path in ("/api/link", "/api/link?part=settings"): assert web(addr, path=path, session=False)[0] == 401
  assert web(addr, "POST", "/v1/link", "{}", session=False)[0] == 401
  assert web(addr, "POST", "/v1/link", "{}", session=False, Authorization="Bearer " + "0"*64)[0] == 403

def test_nothing_waits_for_later(home, monkeypatch):
  s, addr, d, _ = home; monkeypatch.setattr(L, "ORDER_S", .3); d.stop()
  t = time.time(); assert post(s, addr, "/api/link", do="set", key="QuietMode", value=True)[1]["error"] == "offline" and time.time() - t < 3
  monkeypatch.setattr(L, "ONLINE_S", 0)
  assert post(s, addr, "/api/link", do="set", key="QuietMode", value=True)[1]["error"] == "offline" and post(s, addr, "/api/link", do="backup")[1]["error"] == "offline"
  for _ in range(4): d.link.step(True, {}, 0.)
  assert not d.params.get_bool("QuietMode") and item(addr, "QuietMode")["value"] is False  # the last state can still be seen

def test_only_once_and_only_for_the_paired_device(tmp_path):
  l = L.Link(tmp_path); m = {"about": {}, "answers": [], "settings": [], "backup": {}, "maps": {}}
  l.says("a", m); out = []
  t = threading.Thread(target=lambda: out.append(l.order({"do": "x"}))); t.start(); until(lambda: l._orders)
  (o,) = l.says("a", m)["orders"]; assert l.says("a", m)["orders"] == []
  l.says("a", m | {"answers": [{"id": "other", "ok": True}, {"id": o["id"], "ok": True}, 3]}); t.join(2); assert out == [{"id": o["id"], "ok": True}]
  assert l.says("a", {"about": {}, "answers": []})["want"] == []
  assert sorted(l.says("b", {"about": {"tsr": True}, "answers": []})["want"]) == ["backup", "maps", "settings", "tsr"]
  for bad in ({}, {"about": 1, "answers": []}, {"about": {}, "answers": 3}):
    with pytest.raises(ValueError): l.says("a", bad)

def test_last_state_after_a_restart(home, tmp_path):
  s, addr, d, _ = home; until(lambda: item(addr, "QuietMode")); d.stop()
  again = L.Link(tmp_path/"a/config"); p = again.page("settings"); assert p["data"] and p["seen"] and not p["online"]

def test_backups(home, monkeypatch):
  s, addr, d, _ = home; names = lambda: page(addr, "backups")["backups"]
  (first,) = until(names); assert first["why"] == "auto" and first["differs"] == 0
  d.params.put_bool("QuietMode", True, block=True); until(lambda: names()[0]["differs"] == 1); assert len(names()) == 1  # once a day
  d.params.put("LongitudinalPersonality", 2, block=True); until(lambda: names()[0]["differs"] == 2)
  diff = post(s, addr, "/api/link", do="compare", backup=first["id"])[1]
  assert {"title": "Quiet Mode", "now": "On", "then": "Off"} in diff["rows"] and len(diff["rows"]) == 2
  d.params.put_bool("RainbowMode", True, block=True); until(lambda: names()[0]["differs"] == 3)
  assert post(s, addr, "/api/link", do="restore", backup=first["id"], expected=diff["expected"])[1]["error"] == "changed" and d.params.get_bool("QuietMode")
  diff = post(s, addr, "/api/link", do="compare", backup=first["id"])[1]
  r = post(s, addr, "/api/link", do="restore", backup=first["id"], expected=diff["expected"])[1]; assert r["ok"] and r["changed"] == 3 and not r["skipped"]
  assert d.params.get("QuietMode") is None and [b["why"] for b in names()] == ["before", "auto"]
  for bad in ("../../users", "1", ""): assert post(s, addr, "/api/link", do="compare", backup=bad)[1]["error"] == "gone"
  d.params.put_bool("QuietMode", False, block=True); time.sleep(.4); assert names()[1]["differs"] == 0  # never set is the same as off
  monkeypatch.setattr(L, "KEEP_BACKUPS", 3)
  for _ in range(4): assert post(s, addr, "/api/link", do="backup")[1]["ok"]
  assert len(names()) == 3 and len({b["id"] for b in names()}) == 3
  s.link.state["backup"]["values"]["QuietMode"] = True; monkeypatch.setattr(L, "AUTO_S", 0); s.link._back_up_by_itself(); assert names()[0]["why"] == "auto"
  s.link._back_up_by_itself(); assert [b["why"] for b in names()].count("auto") == 1  # nothing changed

def test_statistics(tmp_path, monkeypatch):
  R = pytest.importorskip("openpilot.sunnypilot.drive_statistics.recordings", reason="needs a fork with drive statistics")
  from openpilot.sunnypilot.drive_statistics.link import Statistics
  import drives as V
  monkeypatch.setattr(D, "parse_address", C.parse_address); monkeypatch.setattr(L, "STATS_LINES", 2); monkeypatch.setattr(L, "STATS_AGAIN_S", 1)
  name = lambda n: f"{n:08x}--0123456789"
  minute = lambda t, **more: {"length": 60., "mono": t, "start": 1.8e9 + t, "gps": True, "clock": 1.8e9, "dist": 1000., "speed": [[x/2, 60., 0, 0] for x in range(120)], "states": [[0., 1]],
                              "hands": {"steer": [[5., 6.]], "gas": [], "brake": []}, "events": [], "map": [], "roads": [], "track": [], **more}
  parts = {(n, m): minute(n*10000. + m*60) for n in range(1, 6) for m in range(3)} | {(6, 0): {"failed": True}}
  s, addr = start(tmp_path); p, c = paired(s, addr)
  monkeypatch.setattr(s.drives, "_parts", lambda: {name(n): [(m, (n, m), 1, 1.8e9) for k, m in parts if k == n] for n in range(1, 7)} | {"test": [(0, (1, 0), 1, 0.)]})
  monkeypatch.setattr(s.drives, "_analyst", type("A", (), {"get": staticmethod(parts.get), "stamp": staticmethod(lambda f: 1)}))
  root, kept = tmp_path/"realdata", R.Recordings(tmp_path/"stats"); (root/f"{name(5)}--0").mkdir(parents=True); (root/f"{name(5)}--0"/"qlog.zst").write_bytes(b"x")
  kept.add([V.record(name(1), [(0, 1, 1.8e9, parts[1, 0])])])  # only one minute of it is known
  stats = Statistics(kept, str(root)); d = Device(tmp_path, p); d.stop(); d.link._statistics = stats; d.on = True; d.thread = threading.Thread(target=d.run, daemon=True); d.thread.start()
  try:
    until(lambda: (x := page(addr).get("stats")) and x["totals"]["dist"] == 12000)
    assert {n: x["minutes"] for n, x in kept.lines().items()} == {name(n): 3 for n in range(1, 5)}  # not the one that is still evaluated there, nor an unreadable one
    now = page(addr)["stats"]; assert now["waiting"] == 1 and now["totals"]["drives"] == 4 and now["totals"]["overrides"]["steer"][0] == 12 and "known" not in now
    size = kept.file.stat().st_size; time.sleep(1.5); assert kept.file.stat().st_size == size  # nothing twice
  finally: d.stop()
  assert "want" in L.Link(tmp_path/"x").says("a", {"about": {}, "answers": []}) and "stats" not in L.Link(tmp_path/"x").says("a", {"about": {}, "answers": []})["want"]  # an older device

def put(s, addr, upload, files):
  return [web(addr, "PUT", f"/api/link/network?upload={upload}&name={n}", b, **{"X-Token": s.token, "Content-Length": str(len(b))})[0] for n, b in files.items()]

def test_networks(tmp_path, monkeypatch):
  T = pytest.importorskip("openpilot.sunnypilot.tsr.link", reason="needs the branch with Traffic Sign Recognition")
  from openpilot.sunnypilot import tsr
  from openpilot.sunnypilot.tsr.rules import CHARACTERS, CLASSES, SUPPLEMENTARY
  box = tmp_path/"tsr"; monkeypatch.setattr(D, "parse_address", C.parse_address)
  for k, v in dict(MODELS=box/"models", NEW_MODELS=box/"new", RECEIVED=box/"receiving", read_state=dict, models_present=lambda: tsr.models_present(box/"models")).items(): monkeypatch.setattr(T, k, v)
  s, addr = start(tmp_path); p, c = paired(s, addr); d = Device(tmp_path, p, T.TsrLink)
  try:
    until(lambda: page(addr)["tsr"]); info = {"classes": list(CLASSES), "supplementary": list(SUPPLEMENTARY), "characters": CHARACTERS, "threshold": .6, "created": "2026-12-30"}
    files = lambda n: {"model.json": json.dumps(info).encode()} | {f"{x}.onnx": os.urandom(300_000 + n) for x in tsr.NETWORKS}
    a = files(1); assert put(s, addr, "a"*16, a) == [200]*5
    assert web(addr, "PUT", f"/api/link/network?upload={'a'*16}&name=text.onnx", b"x")[0] == 403  # without the token
    for bad in (("a"*16, {"x.onnx": b"1"}), ("../x", {"text.onnx": b"1"})): assert put(s, addr, *bad) == [400]
    made = post(s, addr, "/api/link", do="save", upload="a"*16)[1]; assert made["network"] == L.network_id({n: hashlib.sha256(b).hexdigest() for n, b in a.items()})
    assert post(s, addr, "/api/link", do="network", network=made["network"])[1]["ok"]
    assert {f.name: f.read_bytes() for f in (box/"new").iterdir()} == a
    assert until(lambda: (x := page(addr, "tsr")) and x["data"]["busy"] and x)["data"]["compiler"]["state"] == "waiting"
    assert post(s, addr, "/api/link", do="network", network=made["network"])[1]["error"] == "busy"
    (box/"new").rename(box/"models"); until(lambda: (page(addr, "tsr")["data"]["installed"] or {}).get("id") == made["network"])
    for n in range(2, 9): put(s, addr, f"{n:016x}", files(n)); assert post(s, addr, "/api/link", do="save", upload=f"{n:016x}")[1]["ok"]
    have = [n["id"] for n in page(addr, "tsr")["networks"]]; assert len(have) == 6 and made["network"] in have  # the installed one stays
    put(s, addr, "b"*16, {"model.json": b"{}"}); assert post(s, addr, "/api/link", do="save", upload="b"*16)[1]["error"] == "files"
    put(s, addr, "b"*16, files(1) | {"model.json": b"{}"}); assert post(s, addr, "/api/link", do="save", upload="b"*16)[1]["error"] == "network"
    other = files(1) | {"model.json": json.dumps(info | {"classes": ["x"]}).encode()}; put(s, addr, "c"*16, other)
    n = post(s, addr, "/api/link", do="save", upload="c"*16)[1]["network"]; assert post(s, addr, "/api/link", do="network", network=n)[1]["error"] == "network" and not (box/"new").exists()
    f = s.link.networks/n/"text.onnx"; f.write_bytes(b"x" * f.stat().st_size); assert post(s, addr, "/api/link", do="network", network=n)[1]["error"] == "network"
    assert web(addr, path=f"/v1/link/network?id={n}&name=text.onnx", session=False)[0] == 401
    for q in (f"id={n}&name=info.json", "id=..&name=text.onnx", ""): assert web(addr, path=f"/v1/link/network?{q}", session=False, Authorization="Bearer "+p["key"])[0] == 404
  finally: d.stop()

def package(text, data=1_795_000_000):
  import io, tarfile
  name, out = "offline/10/20/10.000000_20.000000_10.250000_20.250000", io.BytesIO(); tile = text.encode() * 99
  with tarfile.open(fileobj=out, mode="w:gz") as tar:
    for n, b in (("SHA256SUMS", f"{hashlib.sha256(tile).hexdigest()}  {name}\n".encode()), ("offline/custom.json", json.dumps({"data": data}).encode()), (name, tile)):
      i = tarfile.TarInfo(n); i.size = len(b); tar.addfile(i, io.BytesIO(b))
  return out.getvalue(), tile

def test_own_maps(tmp_path, monkeypatch):
  P = pytest.importorskip("openpilot.sunnypilot.local_link.map_package", reason="needs a fork with maps from here")
  from openpilot.sunnypilot.mapd import custom_map as M
  osm = tmp_path/"osm"; monkeypatch.setattr(M.Paths, "mapd_root", lambda: str(osm)); monkeypatch.setattr(P, "SPARE", 0); monkeypatch.setattr(L, "SPARE", 0); monkeypatch.setattr(D, "parse_address", C.parse_address)
  s, addr = start(tmp_path); p, c = paired(s, addr); d = Device(tmp_path, p)
  def send(b, **h): r = web(addr, "PUT", "/api/link/map", b, **{"X-Token": s.token, "Content-Length": str(len(b)), **h}); return r[0], r[1]
  try:
    until(lambda: (page(addr).get("about") or {}).get("own_map")); data, tile = package("a")
    assert send(data, **{"X-Token": "wrong"})[0] == 403 and web(addr, "PUT", "/api/link/map", data, session=False)[0] == 401
    for bad in (b"x", data[:60], b"x"*3_000_000): assert json.loads(send(bad)[1])["error"] == "package" and page(addr, "maps")["packages"] == []
    status, answer = send(data); name = json.loads(answer)["map"]; assert status == 200 and name == hashlib.sha256(data).hexdigest()[:16]
    (m,) = page(addr, "maps")["packages"]; assert m["id"] == name and m["data"] == 1_795_000_000 and m["size"] == len(data)
    assert post(s, addr, "/api/link", do="map", map=name)[1]["ok"]; until(M.ready_folder().exists); M.exchange_maps()
    assert (osm/"offline/10/20/10.000000_20.000000_10.250000_20.250000").read_bytes() == tile
    now = until(lambda: (x := page(addr, "maps")["data"]["mapd"]).get("package") and x); assert now["package"] == name and now["custom"]
    for n in "bcd": assert send(package(n)[0])[0] == 200
    have = [x["id"] for x in page(addr, "maps")["packages"]]; assert len(have) == 2 and len(list(s.link.maps.iterdir())) == 4 and name not in have
    for bad in (name, "../x", ""): assert post(s, addr, "/api/link", do="map", map=bad)[1]["error"] == "gone"
    f = s.link.maps/f"{have[0]}.tar.gz"; f.write_bytes(b"x" * f.stat().st_size); assert post(s, addr, "/api/link", do="map", map=have[0])[1]["ok"]
    until(lambda: page(addr, "maps")["data"]["install"]["error"] == "package"); assert not M.ready_folder().exists() and M.custom_map()["package"] == name
    assert web(addr, path=f"/v1/link/map?id={have[1]}", session=False)[0] == 401
    for q in ("id=..", "id=" + "0"*16, ""): assert web(addr, path=f"/v1/link/map?{q}", session=False, Authorization="Bearer "+p["key"])[0] == 404
    monkeypatch.setattr(L, "SPARE", 1 << 60); assert json.loads(send(data)[1])["error"] == "space"
    (s.link.maps/"upload.part").write_bytes(b"1"); L.Link(tmp_path/"a/config"); assert not (s.link.maps/"upload.part").exists()
  finally: d.stop()
