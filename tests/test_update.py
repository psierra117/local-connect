"""Update from a folder, and back if it doesn't run. Needs nothing but Python, pycapnp and openssl"""
import http.client, json, os, shutil, signal, socket, ssl, subprocess, sys, time
from pathlib import Path
import pytest
ROOT = Path(__file__).parents[1]; sys.path.insert(0, str(ROOT))
import update

def copy(to, version, change=None):
  to.mkdir(parents=True)
  for f in update.files(ROOT): (to/f.relative_to(ROOT)).parent.mkdir(parents=True, exist_ok=True); shutil.copy(f, to/f.relative_to(ROOT))
  (to/"VERSION").write_text(version)
  if change: change(to)
  (to/"MANIFEST").write_text(update.manifest(to)); return to

def test_manifest_is_up_to_date():
  assert (ROOT/"MANIFEST").read_text() == update.manifest(ROOT), "run: python3 update.py"

class Running:
  def __init__(self, tmp):
    self.tmp = tmp; (tmp/"data").mkdir(); (tmp/"config").mkdir(); (tmp/"map").mkdir()
    with socket.socket() as s: s.bind(("127.0.0.1", 0)); self.port = s.getsockname()[1]
    env = {**os.environ, "CONFIG_DIR": str(tmp/"config"), "DATA_DIR": str(tmp/"data"), "MAP_DIR": str(tmp/"map"), "UPDATE_DIR": str(tmp/"new"), "PORT": str(self.port), "MIN_FREE_GB": "0"}
    self.p = subprocess.Popen([sys.executable, str(tmp/"image/start.py")], env=env, stderr=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
    self.cookie = ""; end = time.time()+15
    while time.time() < end and not self.cookie:
      try: self.ask("/api/setup", json.dumps({"name": "me", "password": "secret-123"}))
      except OSError: time.sleep(.1)
  def ask(self, path, body=None, token=""):
    c = http.client.HTTPSConnection("127.0.0.1", self.port, context=ssl._create_unverified_context(), timeout=30)
    c.request("POST" if body is not None else "GET", path, body, {"Cookie": self.cookie, "X-Local-Connect": "1", "X-Token": token}); r = c.getresponse(); self.cookie = (r.headers.get("Set-Cookie") or self.cookie).split(";")[0]; return r.status, json.loads(r.read())
  def status(self, version=None, token=None):
    end = time.time()+25
    while time.time() < end:
      try:
        s = self.ask("/api/status")[1]
        if (version is None or s["version"] == version) and s["token"] != token: return s
      except (OSError, http.client.HTTPException): pass
      time.sleep(.1)
    raise AssertionError(f"version {version} doesn't answer")
  def press(self, s): return self.ask("/api/update", "{}", s["token"])[0]

@pytest.fixture
def server(tmp_path):
  copy(tmp_path/"image", "2000.1.1"); r = Running(tmp_path); yield r
  r.p.send_signal(signal.SIGTERM); assert r.p.wait(10) == 0

def test_update_and_way_back(server):
  tmp = server.tmp; s = server.status("2000.1.1"); assert s["update"] is None and not s["map"] and server.press(s) == 404
  new = copy(tmp/"new", "2000.1.10"); assert server.status()["update"] == {"version": "2000.1.10", "rebuild": False}
  assert server.ask("/api/update", "{}", "wrong")[0] == 403
  (new/"web/app.js").write_text("half"); assert server.press(s) == 422 and server.status()["token"] == s["token"]       # still being copied
  shutil.rmtree(new); copy(new, "2000.1.10"); assert server.press(s) == 200; s2 = server.status("2000.1.10"); assert s2["update"] is None and s2["token"] != s["token"]
  shutil.rmtree(new); copy(new, "2000.1.11", lambda d: (d/"server.py").write_text("x = (")); assert server.press(s2) == 422                            # doesn't even start
  def dies(d): f = d/"server.py"; f.write_text(f.read_text().replace("  server.serve_forever()", "  sys.exit(3)"))
  shutil.rmtree(new); copy(new, "2000.1.12", dies); assert server.press(s2) == 200; s3 = server.status("2000.1.10", s2["token"])                       # starts and dies: back
  shutil.rmtree(new); copy(new, "2000.1.13", lambda d: (d/"IMAGE").write_text("99")); assert server.status()["update"]["rebuild"] and server.press(s3) == 404
  shutil.rmtree(new); copy(new, "2000.1.9"); assert server.status()["update"] is None                                                           # older

@pytest.mark.parametrize("line", ["../evil", "/etc/evil", "config/x", "web/../../evil"])
def test_only_own_files(tmp_path, line):
  new = copy(tmp_path/"new", "2000.1.2"); (tmp_path/"config").mkdir(); (new/"MANIFEST").write_text("0"*64 + "  " + line + "\n")
  assert not update.install(new, tmp_path/"config") and not list((tmp_path/"config").iterdir())
