"""The real client from the fork against the real server, with TLS. How to run it: see run.sh"""
import json, hashlib, http.client, os, ssl, sys, threading, time, urllib.parse
from pathlib import Path
import pytest
sys.path.insert(0, str(Path(__file__).parents[1]))
import server as S
C = pytest.importorskip("openpilot.sunnypilot.local_connect.client", reason="needs a checkout of the fork, see run.sh")

@pytest.fixture(autouse=True)
def loopback(monkeypatch):
  monkeypatch.setattr(C, "parse_address", lambda a: (a.split(":")[0], int(a.split(":")[1])))

SESSIONS: dict[str, str] = {}

def start(tmp, name="a", min_free=0):
  (tmp/name/"data").mkdir(parents=True, exist_ok=True)
  s = S.Server(("127.0.0.1", 0), tmp/name/"config", tmp/name/"data", "", min_free)
  if not s.users: s.users.set("Me", "secret-123", new=True)
  SESSIONS[f"127.0.0.1:{s.server_address[1]}"] = s.users.log_in("me")
  threading.Thread(target=s.serve_forever, daemon=True).start()
  return s, f"127.0.0.1:{s.server_address[1]}"

def web(addr, method="GET", path="/", body=None, session=True, **h):
  c = http.client.HTTPSConnection(addr, context=ssl._create_unverified_context(), timeout=30)
  if session: h["Cookie"] = "local_connect=" + (SESSIONS[addr] if session is True else session)
  c.request(method, path, body, h); r = c.getresponse(); return r.status, r.read()

def post(s, addr, path, token=None, **k):
  st, b = web(addr, "POST", path, json.dumps(k), **{"X-Token": s.token if token is None else token}); return st, json.loads(b)

def status(addr): return json.loads(web(addr, path="/api/status")[1])

def paired(s, addr):
  p = C.new_pairing(addr); c = C.Client(p)
  assert not c.pair()
  (new,) = status(addr)["pending"]; assert new["code"] == C.pairing_code(p)
  assert post(s, addr, "/api/decide", token="wrong", id=new["id"], allow=True)[0] == 403 and not c.pair()
  assert post(s, addr, "/api/decide", id=new["id"], allow=True)[0] == 200
  assert c.pair(); return p, c

def test_pair_and_upload(tmp_path):
  s, addr = start(tmp_path); p, c = paired(s, addr)
  data = os.urandom(5_300_000); f = tmp_path/"f"; f.write_bytes(data); (tmp_path/"empty").write_bytes(b"")
  c.upload("00000001--ab--12", "fcamera.hevc", str(f)); c.upload("00000001--ab--12", "fcamera.hevc", str(f)); c.upload("boot", "x.zst", str(tmp_path/"empty"))
  root = tmp_path/"a/data/comma"
  assert (root/"00000001--ab/12/fcamera.hevc").read_bytes() == data and (root/"boot/x.zst").read_bytes() == b""
  assert sorted(x.name for x in root.rglob("*") if x.is_file()) == ["fcamera.hevc", "x.zst"]
  assert p["key"] not in (tmp_path/"a/config/devices.json").read_text()
  (d,) = json.loads(web(addr, path="/api/drives")[1])["drives"]; assert d["name"] == "00000001--ab" and d["dist"] == 0
  s2 = S.Devices(tmp_path/"a/config/devices.json", b""); assert s2.find(p["key"]) == "comma"   # after a restart

def test_goes_on_after_a_break(tmp_path):
  s, addr = start(tmp_path); p, c = paired(s, addr)
  data = os.urandom(4_000_000); f = tmp_path/"f"; f.write_bytes(data); h = hashlib.sha256(data).hexdigest()
  q = urllib.parse.urlencode(dict(folder="1--a--0", name="v.hevc", size=len(data), sha256=h, offset=0))
  k = http.client.HTTPSConnection(addr, context=ssl._create_unverified_context()); k.putrequest("PUT", "/v1/file?"+q)
  k.putheader("Authorization", "Bearer "+p["key"]); k.putheader("Content-Length", str(len(data))); k.endheaders(); k.send(data[:2_500_000])
  part = next(iter_wait(lambda: list((tmp_path/"a/data").rglob("*.part")))); t=time.time()
  while part.stat().st_size < 2_000_000 and time.time()-t < 5: time.sleep(.05)
  k.close()
  sent = []; real = C.Client._request
  C.Client._request = lambda self, m, path, body=None, length=0: (sent.append((m, length)), real(self, m, path, body, length))[1]
  try: c.upload("1--a--0", "v.hevc", str(f))
  finally: C.Client._request = real
  assert sent[1][0] == "PUT" and sent[1][1] < 2_100_000
  assert (tmp_path/"a/data/comma/1--a/0/v.hevc").read_bytes() == data

def iter_wait(fn):
  end = time.time()+5
  while time.time() < end:
    if (r := fn()): yield from r; return
    time.sleep(.05)
  raise AssertionError("nothing arrived")

def test_wrong_server_gets_nothing(tmp_path):
  s, addr = start(tmp_path); p, c = paired(s, addr); s2, addr2 = start(tmp_path, "b")
  asked = []; s2.devices.ask = lambda *a: asked.append(a)
  with pytest.raises(C.WrongServer): C.Client({**p, "address": addr2}).pair()
  assert not asked

def test_broken_full_and_bad_names(tmp_path):
  s, addr = start(tmp_path); p, c = paired(s, addr); f = tmp_path/"f"; f.write_bytes(b"abc")
  def put(**k):
    q = dict(folder="1--a--0", name="q", size=3, sha256=hashlib.sha256(b"abc").hexdigest(), offset=0) | k
    try: return c._request("PUT", "/v1/file?"+urllib.parse.urlencode(q), b"abc", 3)
    except C.ServerError as e: return e.status
  assert put(sha256="0"*64) == 422 and not list((tmp_path/"a/data").rglob("q*"))
  for k in (dict(folder=".."), dict(folder="../x"), dict(folder="a/b"), dict(name="../q"), dict(name=".x"), dict(name="q.part"), dict(name="a/b"), dict(size=-1), dict(size=9), dict(offset=-1), dict(name="x\n")): assert put(**k) == 400, k
  assert put(size=5, offset=2) == 409
  s.store.min_free = 10**18
  with pytest.raises(C.ServerError) as e: c.upload("1--a--0", "q", str(f))
  assert e.value.status == 507
  s.store.min_free = 0; c.upload("1--a--0", "q", str(f)); f.write_bytes(b"abcd"); c.upload("1--a--0", "q", str(f))
  assert len(list((tmp_path/"a/data").rglob("q*"))) == 2   # other content: the old one stays
  assert sorted(x.name for x in (tmp_path/"a").iterdir()) == ["config", "data"]

def test_without_permission(tmp_path):
  s, addr = start(tmp_path); f = tmp_path/"f"; f.write_bytes(b"abc"); c = C.Client(C.new_pairing(addr))
  with pytest.raises(C.ServerError) as e: c.upload("1--a--0", "q", str(f))
  assert e.value.status == 403
  assert web(addr, path="/api/status", session=None)[0] == 401 and web(addr, path="/api/status", session="wrong")[0] == 401 and web(addr, path="/v1/file", session=None)[0] == 401
  for _ in range(5):
    try: C.Client(C.new_pairing(addr)).pair()
    except C.ServerError as e2: assert e2.status == 429
  assert len(s.devices.pending) <= S.MAX_PENDING

def test_whole_uploader(tmp_path, monkeypatch):
  """LocalUploader with main() against the real server, with a published deviceState"""
  from openpilot.cereal import log, messaging
  from openpilot.common.params import Params
  from openpilot.sunnypilot.local_connect import local_uploader as L
  s, addr = start(tmp_path); p = Params()
  for k in ("LocalConnectPairing", "LocalConnectCandidate", "ConnectSyncStatus", "ConnectPairingStatus"): p.remove(k)
  p.put("LocalConnectAddress", addr, block=True)
  monkeypatch.setattr(L, "parse_address", C.parse_address); monkeypatch.setattr(L, "directly_connected", lambda h, r: True)
  monkeypatch.setattr(L, "POLL_S", .1); monkeypatch.setattr(L, "IDLE_S", .1)
  root = tmp_path/"drives"; monkeypatch.setattr(L.Paths, "log_root", staticmethod(lambda: str(root)))
  content = {"00000001--a--0/qlog.zst": b"q"*999, "00000001--a--0/fcamera.hevc": os.urandom(3_000_000), "boot/1.zst": b"b"}
  for n, b in content.items():
    f = root/n; f.parent.mkdir(parents=True, exist_ok=True); f.write_bytes(b); os.utime(f, (time.time()-500,)*2)
  net = {"type": log.DeviceState.NetworkType.wifi, "metered": True}; stop = threading.Event()
  def publish():
    pm = messaging.PubMaster(["deviceState"])
    while not stop.is_set():
      m = messaging.new_message("deviceState"); m.deviceState.networkType = net["type"]; m.deviceState.networkMetered = net["metered"]
      pm.send("deviceState", m); time.sleep(.05)
  threading.Thread(target=publish, daemon=True).start(); threading.Thread(target=L.main, daemon=True).start()
  def wait(text, key="ConnectPairingStatus"):
    end = time.time()+10
    while not (p.get(key) or "").startswith(text):
      assert time.time() < end, (p.get(key), text); time.sleep(.05)
  wait("Not in home"); assert not s.devices.pending
  net["metered"] = False; wait("Code "); assert (p.get("ConnectPairingStatus")[5:]) == status(addr)["pending"][0]["code"]
  s.devices.decide(next(iter(s.devices.pending)), True); wait("All drives sent", "ConnectSyncStatus"); stop.set()
  there = tmp_path/"a/data/comma"
  assert {"00000001--a--0/"+n: (there/"00000001--a/0"/n).read_bytes() for n in ("qlog.zst", "fcamera.hevc")} | {"boot/1.zst": (there/"boot/1.zst").read_bytes()} == content


def test_limit_and_bookmarks(tmp_path):
  s, addr = start(tmp_path); p, c = paired(s, addr); st = s.store; f = tmp_path/"f"; now = int(time.time())
  def put(m, drive="00000001--ab", mb=1, t=None):
    f.write_bytes(os.urandom(mb*1_000_000)); os.utime(f, (t or now-10000+m*60,)*2); c.upload(f"{drive}--{m}", "q", str(f))
  there = lambda d="00000001--ab": sorted(int(x.name) for x in (tmp_path/"a/data/comma"/d).iterdir()) if (tmp_path/"a/data/comma"/d).exists() else []
  c.bookmark("00000001--ab--5")                       # before the files, like the device does
  for m in range(10): put(m)
  assert there() == list(range(10)) and st.used() == 10_000_000
  st.set_limit(8_000_000); assert there() == [2, 3, 4, 5, 6, 7, 8, 9]      # oldest first
  for m in (0, 1): put(m, "00000002--cd", t=now-100+m)
  assert there() == [3, 4, 5, 6, 8, 9]                   # 3 to 6 are kept, 7 is the oldest other one
  for m in (2, 3): put(m, "00000002--cd", t=now-90+m)
  assert there() == [3, 4, 5, 6] and there("00000002--cd") == [0, 1, 2, 3]
  (tmp_path/"a/data/other/1").mkdir(parents=True); st2 = S.Store(tmp_path/"a/data", 0, tmp_path/"a/config/settings.json")
  assert st2.limit == 8_000_000 and st2.used() == st.used() and st2.kept == st.kept     # after a restart
  for m in range(4): st.keep([f"00000002--cd/{m}"], True)
  with pytest.raises(C.ServerError) as e: put(9, "00000003--ef")
  assert e.value.status == 507 and st.used() == 8_000_000                # everything is kept: nothing deleted, nothing accepted
  st.keep(["00000001--ab/3"], False); put(9, "00000003--ef"); assert there() == [4, 5, 6]
  for bad in ("x", "--1", "../a--1", "a/b--1"):
    with pytest.raises(C.ServerError) as e: c.bookmark(bad)
    assert e.value.status in (400,), bad

def test_other_folders_stay(tmp_path):
  (tmp_path/"a/data/comma/holiday/1").mkdir(parents=True); (tmp_path/"a/data/comma/holiday/1/picture").write_bytes(b"x"*1000)
  (tmp_path/"a/data/comma/boot").mkdir(); (tmp_path/"a/data/comma/boot/1.zst").write_bytes(b"x"*1000)
  s, addr = start(tmp_path); s.store.set_limit(1)
  assert (tmp_path/"a/data/comma/holiday/1/picture").exists() and (tmp_path/"a/data/comma/boot/1.zst").exists()

def test_page_asks_before_deleting(tmp_path):
  s, addr = start(tmp_path); p, c = paired(s, addr); f = tmp_path/"f"; f.write_bytes(b"x"*1_000_000)
  for m in range(5): os.utime(f, (time.time()-1000+m,)*2); c.upload(f"00000001--ab--{m}", "q", str(f))
  st, a = post(s, addr, "/api/limit", limit=3_000_000); assert a["ask"] | {"enough": 1} == {"minutes": 2, "drives": 1, "size": 2_000_000, "enough": 1} and s.store.used() == 5_000_000 and s.store.limit == 0
  assert "ask" in post(s, addr, "/api/limit", limit=3_000_000, delete=1)[1] and s.store.used() == 5_000_000     # outdated number: ask again
  assert post(s, addr, "/api/limit", limit=3_000_000, delete=2)[1] == {"ok": True} and s.store.used() == 3_000_000
  assert post(s, addr, "/api/limit", limit=-1)[0] == 400 and post(s, addr, "/api/limit", token="x", limit=1)[0] == 403 and post(s, addr, "/api/limit", limit="a")[0] == 400
  assert post(s, addr, "/api/keep", minutes=["00000001--ab/2"], on=True)[0] == 200 and post(s, addr, "/api/keep", minutes=["../x"], on=True)[0] == 404
  d = json.loads(web(addr, path="/api/drive?name=00000001--ab")[1]); assert [m["kept"] for m in d["minutes"]] == [True, False, False]
  assert web(addr, path="/api/drive?name=x")[0] == 404
  assert post(s, addr, "/api/limit", limit=0)[1] == {"ok": True} and s.store.used() == 3_000_000

def test_files_and_paths(tmp_path):
  s, addr = start(tmp_path); p, c = paired(s, addr); f = tmp_path/"f"; f.write_bytes(b"0123456789"); c.upload("00000001--ab--0", "qlog.zst", str(f))
  assert web(addr, path="/file/00000001--ab/0/qlog.zst") == (200, b"0123456789")
  for h, want in (("bytes=2-4", (206, b"234")), ("bytes=-3", (206, b"789")), ("bytes=8-99", (206, b"89")), ("bytes=10-", (416, b"")), ("nonsense", (200, b"0123456789"))):
    assert web(addr, path="/file/00000001--ab/0/qlog.zst", Range=h) == want, h
  for bad in ("/server.py", "/../server.py", "/%2e%2e/server.py", "/file/00000001--ab/0/..%2f..%2f..%2f..%2fconfig%2fkey.pem", "/file/../../config/key.pem", "/file/00000001--ab/0/", "/file/x/0/qlog.zst",
                "/video/00000001--ab/0/q.mp4", "/video/../config/q.mp4", "/clip?name=00000001--ab&from=0&to=9&cam=q", "/map/map.pmtiles", "/lib", "/lib/"):
    assert web(addr, path=bad)[0] == 404, bad
  for bad in ("from=0&to=9999&cam=q", "from=5&to=2&cam=q", "from=nan&to=9&cam=q", "from=0&to=9&cam=x", "to=9&cam=q"):
    assert web(addr, path="/clip?name=00000001--ab&"+bad)[0] == 400, bad
  for path_ in ("/map/map.pmtiles", "/api/users", "/api/status", "/api/drives", "/file/00000001--ab/0/qlog.zst", "/video/a/0/q.mp4", "/clip"): assert web(addr, path=path_, session=None)[0] == 401, path_
  assert web(addr)[0] == 200 and web(addr, path="/lib/maplibre-gl.mjs")[0] == 200 and web(addr, session=None)[0] == 200

REAL = Path(os.environ.get("LOCAL_CONNECT_TEST_DRIVE", "/nonexistent"))  # a drive with the minutes 1 and 2, all files

@pytest.mark.skipif(not REAL.exists(), reason="no test drive")
def test_real_drive(tmp_path):
  """Upload, analyse, watch, delete: after that the analysis is gone, too"""
  s, addr = start(tmp_path); p, c = paired(s, addr)
  for m in (1, 2):
    for n in ("qlog.zst", "qcamera.ts", "rlog.zst", "fcamera.hevc"): c.upload(f"{REAL.name}--{m}", n, str(REAL/str(m)/n))
  (tmp_path/"broken").write_bytes(b"not a log"); c.upload(f"{REAL.name}--3", "qlog.zst", str(tmp_path/"broken"))
  read = lambda: json.loads(web(addr, path=f"/api/drive?name={REAL.name}")[1]); end = time.time()+20
  while not all(s.analyst.get(f).get("large") for f in s.store.minutes if f.name != "3") or not s.analyst.get(next(f for f in s.store.minutes if f.name == "3")): assert time.time() < end; time.sleep(.1)
  d = read(); assert [m["ready"] for m in d["minutes"]] == [True, True, False] and d["length"] == 180 and 1900 < d["dist"] < 2000 and len(d["track"]) > 100
  assert {"sign", "limit", "curve"} <= {e["kind"] for e in d["events"]} and d["states"][0][0] == 0 and [e["t"] for e in d["events"]] == sorted(e["t"] for e in d["events"])
  for cam in "qf":
    st, v = web(addr, path=f"/video/{REAL.name}/1/{cam}.mp4"); assert st == 200 and v[4:8] == b"ftyp"
    st, v = web(addr, path=f"/clip?name={REAL.name}&from=50&to=70&cam={cam}"); assert st == 200 and v[4:8] == b"ftyp"
  assert web(addr, path=f"/clip?name={REAL.name}&from=100&to=140&cam=q")[0] == 404   # a minute without video
  s.store.set_limit(1); time.sleep(.3)
  assert not s.store.minutes and not list((tmp_path/"a/config/analysis").rglob("*.json")) and not list((tmp_path/"a/config/cache").iterdir())

def test_interrupted_analysis_is_tried_once_more(tmp_path):
  import analysis, drives
  f = tmp_path/"00000001--ab/0"; f.mkdir(parents=True); (f/"qlog.zst").write_bytes(b"x"); a = drives.Analyst(tmp_path/"r"); called = []; a.add = called.append
  for state, expected in (({"tries": 1}, 1), ({"tries": 2}, 0), ({"tries": 2, "v": 0}, 1)):
    analysis.store(analysis.target(a.results, f), {"v": analysis.VERSION, "failed": True} | state); called.clear(); a.catch_up([f]); assert len(called) == expected, state

def recorded(mono, length=60., dist=1000., wall=None, clock=0., **more):
  """One analysed minute. wall: what GPS time minus the device's own is"""
  return {"length": length, "mono": mono, "dist": dist, "gps": wall is not None, "start": mono + (clock if wall is None else wall), "clock": clock, **more}

def test_time_format_of_each_user(tmp_path):
  s, addr = start(tmp_path); s.users.set("Ben", "long-enough", new=True); ben = s.users.log_in("ben"); own = lambda session=True: json.loads(web(addr, path="/api/status", session=session)[1])["clock"]
  assert own() == "" and post(s, addr, "/api/clock", clock="24")[0] == 200 and own() == "24" and own(ben) == "" and post(s, addr, "/api/clock", clock="7")[0] == 400
  s.users.set("Me", "another-one", new=False); assert s.users.clock("Me") == "24" and S.Users(s.config).clock("Me") == "24" and s.users.check("me", "another-one")

def test_what_belongs_to_a_drive():
  import drives
  def groups(*rows): return [[len(chain) for chain in g] for g in drives.belonging({f"{i:08x}--{i}": drives.Recording([a]) for i, a in enumerate(rows)})]
  assert groups(recorded(100), recorded(161)) == [[2]] and groups(recorded(100), recorded(165), recorded(5000, clock=0.)) == [[1, 1, 1]]
  assert groups(recorded(100), recorded(100 + 60 + 5401)) == [[1], [1]] and groups(recorded(100), recorded(100 + 60 + 5399)) == [[1, 1]]
  assert groups(recorded(900), recorded(50)) == [[1], [1]] and groups(recorded(100), recorded(900, clock=9e6)) == [[1], [1]]               # switched off: nobody knows for how long
  assert groups(recorded(9000, wall=1e6), recorded(50, wall=1e6 + 9950)) == [[1, 1]] and groups(recorded(9000, wall=1e6), recorded(50, wall=1e6 + 19000)) == [[1], [1]]
  assert groups(recorded(100), recorded(500, dist=5.), recorded(900)) == [[1, 1], [1]] and groups(recorded(100), {}, recorded(165)) == [[1, 1], [1]]  # standing around, and not analysed yet
  assert groups(recorded(100, dist=2., length=5.), recorded(106), recorded(167, dist=3.), recorded(228)) == [[4]]                         # pieces without video
  a, b = f"{1:08x}--a", f"{3:08x}--b"; assert len(drives.belonging({a: drives.Recording([recorded(100)]), b: drives.Recording([recorded(161)])})) == 1

def test_joined_drives():
  import drives
  rows = {"speed": [[0., 50., 0, 50], [1., 50., 0, 50]], "states": [[0., 1]], "track": [[0., 50., 10.], [7., 50.01, 10.]], "map": [[0., 50]], "hands": {"gas": [[1., 2.]]}}
  one = drives.combine([(0, 1, 0., recorded(100, wall=1.8e9, events=[{"t": 3., "kind": "bookmark"}], **rows))]); two = drives.combine([(0, 1, 0., recorded(1360, wall=1.8e9, events=[{"t": 3., "kind": "bookmark"}], camera=True, **rows))])
  d = drives.join([one, two]); assert d["breaks"] == [[60., 1200]] and d["length"] == 120 and d["end"] - d["start"] == 1320 and d["dist"] == 2000 and d["engaged_s"] == 120
  assert [e["t"] for e in d["events"]] == [3., 63.] and d["overrides"]["gas"] == [2, 2.] and d["camera"] == [[0., 0], [60., 0]] and [m["t"] for m in d["minutes"]] == [0., 60.]
  assert len(drives.lines(d)) == 2 and drives.join([one]) == one and sum(drives.totals(d)["meters"]) == 2000
  straight = [[10. + i / 1e4, 50.] for i in range(50)]; assert drives.simplified(straight) == [straight[0], straight[-1]] and len(drives.simplified([*straight, [10.005, 50.01]])) == 3

def test_why_there_is_no_video():
  import drives
  def why(*rows): return [m["paused"] for m in drives.combine([(i, 1, 0., a) for i, a in enumerate(rows)])["minutes"]]
  assert why(recorded(100, 5., paused=True, fix=None), recorded(106), recorded(167, 16., paused=True, fix=167.), recorded(184, paused=False)) == ["position", "", "area", ""]
  assert why(recorded(100, 9., paused=True, fix=106.)) == ["position"] and why(recorded(100, paused=True, fix=100.), recorded(160, 3., paused=True, fix=160.)) == ["area"] * 2 and why({}) == [""]

def test_drive_of_several_recordings(tmp_path):
  import analysis, drives
  class Store: pass
  s = Store(); s.room, s.kept, s.minutes = threading.Lock(), {"00000003--c/0"}, {}; an = drives.Analyst(tmp_path/"r")
  for name, a in {"00000001--a": recorded(100), "00000002--b": recorded(161, 20., paused=True, fix=161., track=[[0., 50., 10.], [7., 50.1, 10.]]), "00000003--c": recorded(182)}.items():
    f = tmp_path/"d"/name/"0"; f.mkdir(parents=True); (f/"qlog.zst").write_bytes(b"x"); s.minutes[f] = (1, 1e9); analysis.store(analysis.target(an.results, f), {"v": analysis.VERSION} | a)
    if not a.get("paused"): (f/"qcamera.ts").write_bytes(b"x")
  d = drives.Drives(s, an, lambda *_: "X"); (row,) = d.summaries(); assert row["name"] == "00000001--a" and row["minutes"] == 3 and row["kept"] == 1 and row["dist"] == 3000 and row["cover"] == "00000003--c/0"
  for name in ("00000001--a", "00000003--c"):                                                                                    # any of them opens it
    x = d.drive(name); assert x["name"] == "00000001--a" and [m["key"] for m in x["minutes"]] == ["00000001--a/0", "00000002--b/0", "00000003--c/0"] and [m["kept"] for m in x["minutes"]] == [False, False, True]
  assert d.drive("00000009--x") is None and len(d.ways()["00000001--a"][0]) == 2
  del s.minutes[next(iter(s.minutes))]; assert d.summaries()[0]["name"] == "00000002--b" and d.drive("00000003--c")["version"] == d.summaries()[0]["version"]

def test_overrides_are_counted():
  import analysis, drives
  def minute(*rows):
    """rows: until when, cruise, lateral, steering, gas, brake, speed"""
    h, t = analysis.Hands(), 0.
    for until, *row in rows:
      while t < until: h.update(t, *row); t = round(t+.1, 1)
    return {"length": 60., "hands": h.spans}
  def count(*minutes): return {k: v[0] for k, v in drives.combine([(i, 1, 0., m) for i, m in enumerate(minutes)])["overrides"].items()}
  on, mads, off = (1, 1), (0, 1), (0, 0)
  assert count(minute((1, *on, 1, 0, 0, 20), (2, *on, 0, 0, 0, 20), (3, *on, 1, 1, 0, 20), (9, *on, 0, 0, 0, 20), (10, *mads, 1, 1, 0, 20), (20, *off, 1, 1, 1, 20))) == {"steer": 2, "gas": 1, "brake": 0}
  assert count(minute((1, *on, 0, 0, 0, 20), (1.2, *mads, 0, 0, 0, 20), (5, *mads, 0, 0, 1, 20)))["brake"] == 1                    # off before the pedal shows up
  assert count(minute((1, *on, 0, 0, 0, 20), (1.2, *on, 0, 0, 1, 20), (5, *mads, 0, 0, 1, 20), (9, *mads, 0, 0, 0, 20), (10, *mads, 0, 0, 1, 20)))["brake"] == 1
  assert count(minute((1, *on, 0, 0, 0, 0), (5, *on, 0, 0, 1, 0), (9, *on, 0, 0, 1, 5)))["brake"] == 0                           # holding it
  assert count(minute((3, *on, 0, 0, 1, 20)))["brake"] == 0                                                                       # pressed since the minute before
  end, start = minute((55, *on, 0, 0, 0, 20), (60, *on, 1, 0, 0, 20)), minute((3, *on, 1, 0, 0, 20)); assert count(end, start)["steer"] == 1


def old_client():
  """The client of the version before the search, from a file: see run.sh"""
  path = os.environ.get("LOCAL_CONNECT_OLD_CLIENT", "")
  if not path: pytest.skip("no older client")
  import importlib.util
  spec = importlib.util.spec_from_file_location("old_client", path); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
  m.parse_address = C.parse_address
  return m

def test_older_device_with_this_server(tmp_path):
  O = old_client(); s, addr = start(tmp_path); c = O.Client(O.new_pairing(addr)); assert not c.pair() and not s.devices.open_for()
  s.devices.decide(next(iter(s.devices.pending)), True); assert c.pair()
  f = tmp_path/"f"; f.write_bytes(b"abc"); c.upload("00000001--ab--3", "qlog.zst", str(f)); c.bookmark("00000001--ab--3")
  assert (tmp_path/"a/data/comma/00000001--ab/3/qlog.zst").read_bytes() == b"abc" and "00000001--ab/3" in s.store.kept

def test_search_finds_the_server_only_while_it_is_open(tmp_path):
  s, addr = start(tmp_path); host, port = addr.split(":"); found = lambda: C.open_for_pairing(host, int(port))
  assert not found() and web(addr, path="/v1/hello", session=None) == (200, b'{"service": "local-connect", "pairing": false}')
  assert post(s, addr, "/api/pairing", token="x", open=True)[0] == 403 and web(addr, "POST", "/api/pairing", b"{}", session=None)[0] == 401 and not found()
  assert post(s, addr, "/api/pairing", open=True)[0] == 200 and found() and 590 < status(addr)["pairing_open"] <= 600
  assert post(s, addr, "/api/pairing", open=False)[0] == 200 and not found()
  s.devices.open(True); paired(s, addr); assert not found()          # closed once somebody is paired
  s.devices.open(True); s.devices._open_until = time.monotonic()-1; assert not found()

def test_old_analysis_counts_as_missing(tmp_path):
  import analysis, drives
  f = tmp_path/"00000001--ab/0"; f.mkdir(parents=True); (f/"qlog.zst").write_bytes(b"x"); a = drives.Analyst(tmp_path/"r"); added = []; a.add = added.append
  analysis.store(analysis.target(a.results, f), {"v": analysis.VERSION-1, "length": 60, "events": [{"t": 1, "kind": "curve", "text": "old"}]})
  assert a.get(f) == {}; a.catch_up([f]); assert added == [f]

def test_totals():
  import drives
  a = {"length": 60., "start": 1e9, "dist": 1000., "states": [[0, 0], [10, 1], [40, 2]], "speed": [[t/2, 60 if t >= 20 else 0, 0, 0] for t in range(120)],
       "events": [{"t": 1, "kind": "warning", "code": "too_fast"}, {"t": 2, "kind": "warning", "text": "Steer"}, {"t": 3, "kind": "sign", "limit": 50}]}
  d = drives.combine([(0, 1, 0., a)]); t = drives.totals(d)
  assert d["alerts"] == 2 and t["events"] == {"warning": 2, "sign": 1} and sum(t["meters"]) == 1000 and t["meters"][0] == 0 and 590 < t["meters"][1] < 620
  assert t["standing"] == 10 and t["speeds"][6] == sum(t["speeds"]) and t["top"] == 60 and drives.totals(drives.combine([(0, 1, 0., {})]))["meters"] == [0, 0, 0]

def test_small_logs_stay_for_the_statistics(tmp_path):
  s, addr = start(tmp_path); p, c = paired(s, addr); f = tmp_path/"f"; now = int(time.time()); st = s.store; gone, thin = [], []
  for m in range(4):
    for name, size in (("qlog.zst", 10_000), ("fcamera.hevc", 1_000_000)): f.write_bytes(os.urandom(size)); os.utime(f, (now-1000+m,)*2); c.upload(f"00000001--ab--{m}", name, str(f))
  st.deleted = lambda x: gone.append(x.name); st.thinned = lambda x: thin.append(x.name)
  files = lambda: {int(x.name): sorted(y.name for y in x.iterdir()) for x in (tmp_path/"a/data/comma/00000001--ab").iterdir()}
  a = post(s, addr, "/api/limit", limit=2_100_000)[1]["ask"]; assert a["minutes"] == 2 and a["size"] == 2_000_000 and a["enough"]
  assert post(s, addr, "/api/limit", limit=2_100_000, delete=2)[1] == {"ok": True} and files() == {0: ["qlog.zst"], 1: ["qlog.zst"], 2: ["fcamera.hevc", "qlog.zst"], 3: ["fcamera.hevc", "qlog.zst"]}
  assert thin == ["0", "1"] and not gone and st.used() == 2_040_000
  st.keep(["00000001--ab/1"], True); st.set_limit(15_000)                 # nothing else is left: now the logs, too
  assert files() == {1: ["qlog.zst"]} and st.used() == 10_000 and sorted(set(gone)) == ["0", "2", "3"]
  assert S.Store(tmp_path/"a/data", 0, tmp_path/"a/config/settings.json").used() == 10_000

def door(addr, path, origin=True, **data):
  c = http.client.HTTPSConnection(addr, context=ssl._create_unverified_context(), timeout=30)
  c.request("POST", path, json.dumps(data), {"X-Local-Connect": "1"} if origin else {}); r = c.getresponse(); r.read()
  cookie = r.headers.get("Set-Cookie", ""); return r.status, cookie.split("=", 1)[-1].split(";")[0], cookie

def test_first_user(tmp_path):
  (tmp_path/"d").mkdir(); s = S.Server(("127.0.0.1", 0), tmp_path/"c", tmp_path/"d", "old-secret", 0); threading.Thread(target=s.serve_forever, daemon=True).start(); addr = f"127.0.0.1:{s.server_address[1]}"
  ask = lambda: json.loads(web(addr, path="/api/door", session=None)[1])
  assert ask() == {"setup": True, "old_password": True} and web(addr, path="/api/status", session=None)[0] == 401
  new = dict(name="Anna", password="long-enough"); assert door(addr, "/api/setup", **new)[0] == 403 and door(addr, "/api/setup", old="wrong", **new)[0] == 403
  assert door(addr, "/api/setup", False, old="old-secret", **new)[0] == 403 and door(addr, "/api/setup", old="old-secret", name="Anna", password="short")[0] == 400 and door(addr, "/api/login", name="x", password="")[0] == 403
  st, session, cookie = door(addr, "/api/setup", old="old-secret", **new); assert st == 200 and all(x in cookie for x in ("Secure", "HttpOnly", "SameSite=Lax"))
  assert ask() == {"setup": False, "old_password": False} and door(addr, "/api/setup", old="old-secret", **new)[0] == 409 and web(addr, path="/api/status", session=session)[0] == 200
  for f in ("users.json", "sessions.json"): t = (tmp_path/"c"/f); assert "long-enough" not in t.read_text() and session not in t.read_text() and t.stat().st_mode & 0o77 == 0
  assert S.Users(tmp_path/"c").who(session) == "Anna"                # after a restart

def test_only_one_first_user(tmp_path):
  u = S.Users(tmp_path); out = []
  def go(n):
    try: u.set(n, "long-enough", new=True, first=True); out.append(n)
    except S.Refuse: pass
  t = [threading.Thread(target=go, args=(f"n{i}",)) for i in range(6)]; [x.start() for x in t]; [x.join() for x in t]
  assert len(out) == len(u) == 1

def test_users_and_sessions(tmp_path):
  s, addr = start(tmp_path); ok = lambda session: web(addr, path="/api/status", session=session)[0] == 200; do = lambda **k: post(s, addr, "/api/users", **({"mine": "secret-123"} | k))[0]
  assert do(action="add", name="Ben", password="long-enough", mine="wrong") == 403 and do(action="add", name="me", password="long-enough") == 409 and do(action="add", name=" ", password="long-enough") == 400
  assert do(action="remove", name="me") == 409 and do(action="nonsense", name="x") == 400 and do(action="password", name="nobody", password="long-enough") == 409
  assert do(action="add", name="Ben", password="long-enough") == 200 and status(addr)["users"] == ["Ben", "Me"]
  ben, me2 = door(addr, "/api/login", name="BEN ", password="long-enough")[1], door(addr, "/api/login", name="me", password="secret-123")[1]; assert ok(ben) and ok(me2)
  assert do(action="password", name="Ben", password="another-one") == 200 and not ok(ben) and ok(me2)
  ben = door(addr, "/api/login", name="ben", password="another-one")[1]; assert ok(ben) and do(action="remove", name="Ben") == 200 and not ok(ben) and door(addr, "/api/login", name="ben", password="another-one")[0] == 403
  assert web(addr, "POST", "/api/logout", b"{}", session=me2, **{"X-Token": s.token})[0] == 200 and not ok(me2) and ok(True)
  s.users._sessions = {k: v | {"until": 1} for k, v in s.users._sessions.items()}; assert not ok(True)

def minute(**k): return {"v": 0, "length": 60., "dist": 1000., "speed": [[t/2, 72, 0, 0] for t in range(120)], "states": [[0, 1]], "track": [], "events": []} | k

def test_gps_corrects_the_clock_of_the_whole_drive():
  import drives
  wrong, right = 1_790_000_000., 1_798_000_000.
  a = [minute(mono=100., start=wrong, gps=False), minute(mono=160., start=right+60, gps=True), minute(mono=220., start=wrong+120, gps=False)]
  d = drives.combine([(n, 1, 5., m) for n, m in enumerate(a)])
  assert d["timed"] and [m["start"] for m in d["minutes"]] == [right, right+60, right+120] and d["end"] == right+180 and d["dist"] == 3000

def test_drives_without_gps_follow_their_numbers():
  import drives
  def d(n, start, timed): return {"name": f"{n:08x}--a", "start": start, "timed": timed, "length": 60.}
  rows = [d(1, 1000., True), d(2, 50., False), d(3, 50., False), d(4, 5000., True), d(5, 5500., False), d(6, 9999., False), d(7, 6000., True)]
  assert drives.in_order(rows[::-1]) == {"00000002--a": 1061., "00000003--a": 1122., "00000006--a": 5561.}
  assert drives.in_order([d(1, 50., False), d(2, 1000., True)]) == {}     # nothing before it

def test_camera_limit_ends():
  import drives
  def sign(t, limit=50, kind="limit", notes=(), **k): return {"t": t, "kind": "sign", "limit": limit, "sign": kind, "notes": list(notes), **k}
  speed = [[t/2, 72, 0, 0] for t in range(400)]                           # 20 m/s
  def run(*signs, roads=(), track=()): return drives.camera_limits(list(signs), speed, list(roads), list(track))
  assert run(sign(10)) == [[0., 0], [10., 50], [25.5, 0]]                  # 300 m in town, also into the next minute
  assert run(sign(10, 80)) == [[0., 0], [10., 80], [50.5, 0]] and run(sign(10, 80), roads=[[0, "A 9"]])[-1] == [70.5, 0]
  assert run(sign(10, 80), sign(20, 0, "end")) == [[0., 0], [10., 80], [20., 0]] and run(sign(10, 80), sign(20, 60))[2] == [20., 60]
  assert run(sign(10, notes=["other_lane"])) == run(sign(10, notes=["implausible"])) == [[0., 0]] and run(sign(10, 80, valid_m=100))[-1] == [17.5, 0]
  assert run(sign(10, 80), sign(10, 30, second=True))[1:3] == [[10., 30], [18., 80]]
  bend = [[t, t*2e-4, 0.] for t in range(20)] + [[t, 20*2e-4, (t-19)*2e-4] for t in range(20, 60)]
  assert run(sign(10, 80), roads=[[0, "a"], [20, "b"]], track=bend)[-1][0] < 23 and run(sign(10, 80), track=bend)[-1] == [50.5, 0]

def test_camera_only_if_the_device_has_it():
  import drives
  d = drives.combine([(0, 1, 0., minute(map=[[0, 50]])), (1, 1, 0., minute(map=[[0, 50], [30, -1]]))])
  assert d["camera"] is None and d["map"] == [[0., 50], [90., -1]]
  assert drives.combine([(0, 1, 0., minute(camera=True))])["camera"] == [[0., 0]]

def test_new_signals_in_the_log(tmp_path):
  import subprocess, zstandard
  from openpilot.cereal import messaging
  def message(kind, t, size=None):
    m = messaging.new_message(kind, size) if size else messaging.new_message(kind); m.logMonoTime = int(t*1e9); return m
  out = []
  for i in range(100):
    t = 100 + i/10; m = message("sendcan", t, 2)
    for c, (address, dat) in zip(m.sendcan, ((290, bytes(8)), (302, bytes([0, 0, 0, 2 if 20 <= i < 60 else 0, 0, 0, 0, 0])))): c.address, c.dat, c.src = address, dat, 0
    out.append(m)
  m = messaging.new_message(None); m.logMonoTime = int(101e9)
  m.customReservedRawData0 = json.dumps({"v": 1, "signs": [{"id": 1, "t": 100., "kind": "limit", "limit": 70, "length": 200}]}).encode(); out.append(m)
  for t, limit in ((100.5, 50), (101.5, 50), (102.5, 300)):
    m = message("liveMapDataSP", t); m.liveMapDataSP.speedLimitValid, m.liveMapDataSP.speedLimit, m.liveMapDataSP.roadName = True, limit/3.6, "x"; out.append(m)
  f = tmp_path/"rlog.zst"; f.write_bytes(zstandard.compress(b"".join(m.to_bytes() for m in sorted(out, key=lambda m: m.logMonoTime))))
  # in its own process: it has its own copy of the message definitions
  a = json.loads(subprocess.run([sys.executable, "-c", "import json, pathlib, sys, analysis; print(json.dumps(analysis.analyse(pathlib.Path(sys.argv[1]))))", str(tmp_path)],
                                cwd=Path(__file__).parents[1], capture_output=True, text=True, check=True).stdout); coast, sign = (next(e for e in a["events"] if e["kind"] == k) for k in ("coast", "sign"))
  assert coast["seconds"] == 4 and sign["valid_m"] == 200 and a["camera"] and a["map"] == [[.5, 50], [2.5, -1]] and a["roads"] == [[.5, "x"]] and not a["gps"]

def test_changelog(tmp_path, monkeypatch):
  s, addr = start(tmp_path); read = lambda: json.loads(web(addr, path="/api/changelog")[1]); own = (S.WEB/"CHANGELOG.md").read_text()
  assert f"## {(S.HERE/'VERSION').read_text().strip()}\n" in own and web(addr, path="/api/changelog", session=None)[0] == 401
  monkeypatch.setattr(S.Changelog, "RETRY_S", 0); monkeypatch.setattr(S.Changelog, "URL", "https://127.0.0.1:1/x"); assert read() == {"text": own, "github": False}
  there = tmp_path/"c.md"; there.write_text("## 9999.1.1\n* x"); monkeypatch.setattr(S.Changelog, "URL", there.as_uri()); assert read() == {"text": "## 9999.1.1\n* x", "github": True}
  there.unlink(); assert read()["github"]   # asked once an hour

def test_progress(tmp_path, monkeypatch):
  s, addr = start(tmp_path); p, c = paired(s, addr); sync = lambda: status(addr)["sync"]
  assert sync() is None
  c.progress(2, 4_000_000); assert sync() == {"active": True, "left": 4_000_000, "done": 0, "files": 2}
  f = tmp_path/"f"; f.write_bytes(os.urandom(3_000_000)); c.upload("00000001--ab--1", "a.hevc", str(f))
  assert sync()["done"] == 3_000_000 and sync()["left"] == 1_000_000
  c.progress(1, 1_000_000); assert sync()["done"] == 3_000_000 and sync()["files"] == 1
  monkeypatch.setattr(S.Transfer, "ACTIVE_S", -1); assert sync()["active"] is False; monkeypatch.undo()
  c.progress(0, 0); assert sync() is None
  c.progress(1, 5); assert sync()["done"] == 0
  assert web(addr, "POST", "/v1/progress?files=1&bytes=1")[0] == 401
  auth = {"Authorization": "Bearer "+p["key"]}; assert web(addr, "POST", "/v1/progress?files=-1&bytes=x", **auth)[0] == 400
