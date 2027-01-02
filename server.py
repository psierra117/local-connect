#!/usr/bin/env python3
"""Local Connect: receives the drives of a comma device. Needs only the Python standard library.

One address, one port, HTTPS only. /v1/... is for the device (key from the pairing), everything else is the web interface (users).
Files end up as <data>/<device>/<drive>/<minute>/<file>.
Nothing is deleted unless a limit is set on the page: then the oldest minutes without a bookmark go first. Their small logs stay
for the statistics as long as there is anything else to delete.
"""
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import ssl
import subprocess
import sys
import threading
import time
import urllib.request
from collections.abc import Callable
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import drives
import link
import places
import update

FOLDER = re.compile(r"[0-9A-Za-z_-]{1,100}")
NAME = re.compile(r"[0-9A-Za-z][0-9A-Za-z._-]{0,120}")
SEGMENT = re.compile(r"(.+)--([0-9]{1,5})")
DRIVE = re.compile(r"[0-9a-f]{8}--[0-9a-z]+")  # only such folders are ever deleted
KEEP_BEFORE, KEEP_AFTER = 2, 1  # minutes around a bookmark
MIN_PASSWORD, MAX_PASSWORD = 8, 200
SESSION_S = 90 * 86400
COOKIE = "local_connect"
GB = 10 ** 9
CHUNK = 1 << 20
MAX_FILE = 4 << 30
MAX_PENDING = 5
PENDING_S = 900
PAIRING_S = 600  # how long a device can find this server after "Pair comma"
PART = ".part"
SMALL_LOG = "qlog.zst"  # about 0.5 of the 80 MB of a minute


class Refuse(Exception):
  def __init__(self, status: int):
    self.status = status


def sync_folder(path: Path) -> None:
  fd = os.open(path, os.O_RDONLY)
  try:
    os.fsync(fd)
  finally:
    os.close(fd)


def write_private(file: Path, data: dict) -> None:
  tmp = file.with_suffix(".tmp")
  tmp.touch(0o600)
  with open(tmp, "w") as f:
    json.dump(data, f, indent=1)
    f.flush()
    os.fsync(f.fileno())
  tmp.replace(file)


def read_json(file: Path) -> dict:
  return json.loads(file.read_text()) if file.exists() else {}


class Users:
  """Who may use the page, and who is logged in. Only hashes of passwords and sessions are stored.
  Forgot the password? Delete users.json and restart, then the page asks for a new user"""
  def __init__(self, config: Path):
    self._file, self._sessions_file = config / "users.json", config / "sessions.json"
    self._users: dict[str, dict] = read_json(self._file)  # name in lower case: name, salt, hash
    self._sessions: dict[str, dict] = read_json(self._sessions_file)  # hash: user, until
    self._lock = threading.RLock()
    self._trying = threading.Lock()  # one password at a time: takes memory, and slows down guessing

  @staticmethod
  def _hash(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=1 << 14, r=8, p=1, dklen=32)

  def __len__(self) -> int:
    return len(self._users)

  def names(self) -> list[str]:
    with self._lock:
      return sorted((u["name"] for u in self._users.values()), key=str.casefold)

  def slow(self, right: Callable[[], bool]) -> bool:
    with self._trying:
      if right():
        return True
      time.sleep(1)
      return False

  def check(self, name: str, password: str) -> bool:
    def right() -> bool:
      user = self._users.get(name.strip().casefold(), {"salt": "00" * 16, "hash": ""})
      return hmac.compare_digest(self._hash(password, bytes.fromhex(user["salt"])).hex(), user["hash"])
    return len(password) <= MAX_PASSWORD and self.slow(right)

  def set(self, name: str, password: str, new: bool, first: bool = False) -> None:
    name = name.strip()
    key = name.casefold()
    if not 1 <= len(name) <= 40 or not name.isprintable() or not MIN_PASSWORD <= len(password) <= MAX_PASSWORD:
      raise Refuse(400)
    salt = secrets.token_bytes(16)
    digest = self._hash(password, salt)
    with self._lock:
      if (first and self._users) or new == (key in self._users):
        raise Refuse(409)
      users = {**self._users, key: {**self._users.get(key, {}), "name": name if new else self._users[key]["name"], "salt": salt.hex(), "hash": digest.hex()}}
      write_private(self._file, users)
      self._users = users
      self._log_out_all(key)

  def clock(self, name: str) -> str:
    """12 or 24 hours, or empty for what is usual in the browser's language"""
    return self._users.get(name.casefold(), {}).get("clock", "")

  def set_clock(self, name: str, clock: str) -> None:
    key = name.casefold()
    if clock not in ("", "12", "24"):
      raise Refuse(400)
    with self._lock:
      if key not in self._users:
        raise Refuse(409)
      users = {**self._users, key: {**self._users[key], "clock": clock}}
      write_private(self._file, users)
      self._users = users

  def remove(self, name: str) -> None:
    key = name.strip().casefold()
    with self._lock:
      if key not in self._users or len(self._users) == 1:
        raise Refuse(409)  # the last one stays
      users = {k: u for k, u in self._users.items() if k != key}
      write_private(self._file, users)
      self._users = users
      self._log_out_all(key)

  def _log_out_all(self, key: str) -> None:
    self._sessions = {s: v for s, v in self._sessions.items() if v["user"] != key}
    write_private(self._sessions_file, self._sessions)

  def log_in(self, name: str) -> str:
    session, now = secrets.token_urlsafe(32), time.time()
    with self._lock:
      self._sessions = {s: v for s, v in self._sessions.items() if v["until"] > now}
      self._sessions[hashlib.sha256(session.encode()).hexdigest()] = {"user": name.strip().casefold(), "until": int(now + SESSION_S)}
      write_private(self._sessions_file, self._sessions)
    return session

  def log_out(self, session: str) -> None:
    with self._lock:
      if self._sessions.pop(hashlib.sha256(session.encode()).hexdigest(), None):
        write_private(self._sessions_file, self._sessions)

  def who(self, session: str) -> str | None:
    found = self._sessions.get(hashlib.sha256(session.encode()).hexdigest())
    user = self._users.get(found["user"]) if found and found["until"] > time.time() else None
    return user["name"] if user else None


class Devices:
  """Paired devices. Only the hash of a key is stored"""
  def __init__(self, file: Path, cert_der: bytes):
    self._file, self._cert, self._lock = file, cert_der, threading.Lock()
    self.confirmed: dict[str, dict] = json.loads(file.read_text()) if file.exists() else {}
    self.pending: dict[str, dict] = {}
    self._open_until = 0.

  def open(self, on: bool) -> None:
    self._open_until = time.monotonic() + PAIRING_S if on else 0.

  def open_for(self) -> int:
    """Seconds left in which a searching device finds this server"""
    return max(0, round(self._open_until - time.monotonic()))

  def code(self, key: str) -> str:
    number = int.from_bytes(hashlib.sha256(self._cert + bytes.fromhex(key)).digest()[:8], "big") % 10 ** 8
    return f"{number // 10000:04d} {number % 10000:04d}"

  def _save(self) -> None:
    tmp = self._file.with_suffix(".tmp")
    tmp.write_text(json.dumps(self.confirmed, indent=1))
    tmp.chmod(0o600)
    tmp.replace(self._file)

  def find(self, key: str) -> str | None:
    device = self.confirmed.get(hashlib.sha256(key.encode()).hexdigest())
    return device["folder"] if device else None

  def ask(self, key: str, address: str) -> bool:
    if self.find(key):
      return True
    now, digest = time.monotonic(), hashlib.sha256(key.encode()).hexdigest()
    with self._lock:
      self.pending = {k: p for k, p in self.pending.items() if now - p["at"] < PENDING_S}
      if digest not in self.pending and len(self.pending) >= MAX_PENDING:
        raise Refuse(429)
      self.pending[digest] = {"code": self.code(key), "from": address, "at": now}
    return False

  def decide(self, digest: str, allow: bool) -> None:
    with self._lock:
      if self.pending.pop(digest, None) and allow:
        # there is one device per server, so pairing it again leads to the same folder
        self.confirmed[digest] = {"folder": "comma", "since": int(time.time())}
        self._save()
        self.open(False)


class Transfer:
  """How far the device is with sending. It says what is left, the server counts what arrives. Starts again once nothing is left"""
  ACTIVE_S = 45  # the device says it before every file, and every 30 s when it has nothing to send

  def __init__(self):
    self._lock = threading.Lock()
    self._left = self._files = self._done = 0
    self._known = False  # an older device doesn't say what is left
    self._at = -1e9

  def says(self, files: int, left: int) -> None:
    with self._lock:
      if not left or not self._left and self._known:
        self._done = 0
      self._files, self._left, self._known, self._at = files, left, True, time.monotonic()

  def got(self, length: int) -> None:
    with self._lock:
      self._at = time.monotonic()
      if self._known:
        length = min(length, self._left)
        self._left, self._done = self._left - length, self._done + length

  def state(self) -> dict | None:
    with self._lock:
      active = time.monotonic() - self._at < self.ACTIVE_S
      if not self._known:
        return {"active": True} if active else None
      return {"active": active, "left": self._left, "done": self._done, "files": self._files} if self._left else None


class Changelog:
  """The one on GitHub, which also knows versions that aren't installed yet. Only asked for when somebody opens the page"""
  URL = "https://raw.githubusercontent.com/psierra117/local-connect/main/web/CHANGELOG.md"
  KEEP_S, RETRY_S, TIMEOUT_S, MAX = 3600, 60, 5, 500_000

  def __init__(self, own: Path):
    self._own, self._lock = own, threading.Lock()
    self._text, self._next = "", -1e9

  def forget(self) -> None:
    with self._lock:
      self._next = -1e9

  def read(self) -> dict:
    with self._lock:
      if time.monotonic() >= self._next:
        try:
          with urllib.request.urlopen(urllib.request.Request(self.URL, headers={"User-Agent": "local-connect"}), timeout=self.TIMEOUT_S) as r:
            self._text = r.read(self.MAX).decode()
          self._next = time.monotonic() + self.KEEP_S
        except (OSError, ValueError):  # no internet
          self._next = time.monotonic() + self.RETRY_S
      return {"text": self._text or self._own.read_text(), "github": bool(self._text)}


class Store:
  """The files. Limit and kept minutes are in one file together: without it nothing is ever deleted"""
  def __init__(self, root: Path, min_free: int, settings: Path):
    self.root, self.min_free, self._settings = root, min_free, settings
    saved = json.loads(settings.read_text()) if settings.exists() else {}
    self.limit: int = int(saved.get("limit_bytes", 0))  # 0: never delete
    self.kept: set[str] = set(saved.get("kept", []))  # "<drive>/<minute>"
    self.minutes: dict[Path, tuple[int, float]] = {}  # folder: size and time
    self._small: dict[Path, int] = {}  # folder: size of the small log in it
    self._busy: dict[Path, int] = {}
    self.received = 0.  # when the last file arrived
    self.room = threading.RLock()
    self.arrived: Callable[[Path], None] = lambda path: None
    self.deleted: Callable[[Path], None] = lambda folder: None
    self.thinned: Callable[[Path], None] = lambda folder: None  # only the small log is left
    self.transfer = Transfer()
    for folder in (d for device in self._folders(root) for drive in self._folders(device) for d in (drive, *self._folders(drive))):
      self._measure(folder)
    self._locks: dict[Path, threading.Lock] = {}
    self._guard = threading.Lock()

  def path(self, device: str, folder: str, name: str) -> Path:
    if not FOLDER.fullmatch(folder) or not NAME.fullmatch(name) or name.endswith(PART):
      raise Refuse(400)
    segment = SEGMENT.fullmatch(folder)
    return self.root / device / (Path(segment[1]) / segment[2] if segment else folder) / name

  def lock(self, path: Path) -> threading.Lock:
    with self._guard:
      return self._locks.setdefault(path, threading.Lock())

  @staticmethod
  def _folders(path: Path) -> list[Path]:
    return [Path(f.path) for f in os.scandir(path) if f.is_dir(follow_symlinks=False)]

  def _measure(self, folder: Path) -> None:
    found = {f.name: f.stat(follow_symlinks=False) for f in os.scandir(folder) if f.is_file(follow_symlinks=False)} if folder.is_dir() else {}
    files = list(found.values())
    with self.room:
      if files:
        self._small[folder] = found[SMALL_LOG].st_size if SMALL_LOG in found else 0
        self.minutes[folder] = sum(f.st_size for f in files), max(f.st_mtime for f in files)
        self.received = max(self.received, *(f.st_ctime for f in files))  # the file got its name then
      else:
        self.minutes.pop(folder, None)
        self._small.pop(folder, None)

  def _save(self) -> None:
    tmp = self._settings.with_suffix(".tmp")
    with open(tmp, "w") as f:
      json.dump({"limit_bytes": self.limit, "kept": sorted(self.kept)}, f)
      f.flush()
      os.fsync(f.fileno())
    tmp.replace(self._settings)

  @staticmethod
  def key(folder: Path) -> str:
    return f"{folder.parent.name}/{folder.name}"

  def used(self) -> int:
    with self.room:
      return sum(size for size, _ in self.minutes.values())

  def bookmark(self, folder: str) -> None:
    segment = SEGMENT.fullmatch(folder)
    if not FOLDER.fullmatch(folder) or not segment:
      raise Refuse(400)
    with self.room:
      self.kept |= {f"{segment[1]}/{m}" for m in range(max(0, int(segment[2]) - KEEP_BEFORE), int(segment[2]) + KEEP_AFTER + 1)}
      self._save()

  def folder(self, key: str) -> Path | None:
    with self.room:
      return next((f for f in self.minutes if self.key(f) == key), None)

  def keep(self, keys: list[str], on: bool) -> None:
    with self.room:
      if not set(keys) <= {self.key(f) for f in self.minutes}:
        raise Refuse(404)
      self.kept = self.kept | set(keys) if on else self.kept - set(keys)
      self._save()

  def set_limit(self, limit: int) -> None:
    with self.room:
      self.limit = limit
      self._save()
      self._make_room(0, None)

  def too_much(self, limit: int, size: int = 0, target: Path | None = None) -> tuple[dict[Path, int], bool]:
    """What would be deleted for size more bytes as folder: bytes, the oldest first, and whether that is enough"""
    with self.room:
      over, out = (self.used() + size - limit if limit else 0), {}
      old = [f for f, _ in sorted(self.minutes.items(), key=lambda m: m[1][1]) if f != target and f not in self._busy and self.key(f) not in self.kept
             and f.name.isdecimal() and DRIVE.fullmatch(f.parent.name)]
      for with_log in (False, True):  # videos and large logs of all drives first
        for folder in old:
          length = self._small[folder] if with_log else self.minutes[folder][0] - self._small[folder]
          if over <= 0:
            break
          if length:
            out[folder] = out.get(folder, 0) + length
            over -= length
      return out, over <= 0

  def _make_room(self, size: int, target: Path | None) -> None:
    with self.room:
      old, enough = self.too_much(self.limit, size, target)
      if target is not None and not enough:
        raise Refuse(507)  # then don't delete anything in vain
      for folder, length in old.items():
        if length < self.minutes[folder][0]:
          for file in os.scandir(folder):
            if file.name != SMALL_LOG:
              os.unlink(file.path)
          self._measure(folder)
          self.thinned(folder)
          continue
        shutil.rmtree(folder)
        self.minutes.pop(folder, None)
        self._small.pop(folder, None)
        self.deleted(folder)
        try:
          folder.parent.rmdir()  # only if the whole drive is gone
        except OSError:
          pass

  def have(self, path: Path, size: int, digest: str) -> dict:
    if path.is_file() and path.stat().st_size == size and self.digest(path) == digest:
      return {"complete": True}
    part = self.part(path, digest)
    have = part.stat().st_size if part.is_file() else 0
    self.check_space(size - min(have, size))
    if not self.too_much(self.limit, size - min(have, size), path.parent)[1]:
      raise Refuse(507)
    return {"complete": False, "offset": have if have <= size else 0}

  def free(self) -> int:
    return max(0, shutil.disk_usage(self.root).free - self.min_free)

  def check_space(self, size: int) -> None:
    if shutil.disk_usage(self.root).free - size < self.min_free:
      raise Refuse(507)

  @staticmethod
  def part(path: Path, digest: str) -> Path:
    return path.with_name(f"{path.name}.{digest[:16]}{PART}")

  @staticmethod
  def digest(path: Path) -> str:
    with open(path, "rb") as f:
      return hashlib.file_digest(f, "sha256").hexdigest()

  def write(self, path: Path, size: int, digest: str, offset: int, length: int, stream, mtime: int = 0) -> None:
    with self.room:
      self._make_room(length, path.parent)
      self._busy[path.parent] = self._busy.get(path.parent, 0) + 1
    try:
      self._write(path, size, digest, offset, length, stream, mtime)
    finally:
      with self.room:
        self._busy[path.parent] -= 1
        if not self._busy[path.parent]:
          del self._busy[path.parent]
        self._measure(path.parent)
    self.arrived(path)

  def _write(self, path: Path, size: int, digest: str, offset: int, length: int, stream, mtime: int) -> None:
    if not 0 <= offset <= size <= MAX_FILE or offset + length != size:
      raise Refuse(400)
    path.parent.mkdir(parents=True, exist_ok=True)
    self.check_space(length)
    part = self.part(path, digest)
    have = part.stat().st_size if part.is_file() else 0
    if offset > have:
      raise Refuse(409)
    with open(part, "r+b" if part.exists() else "w+b") as f:
      f.seek(offset)
      f.truncate()
      left = length
      while left > 0:
        chunk = stream.read1(min(CHUNK, left))  # whatever is there, so that little is lost when it breaks off
        if not chunk:
          raise ConnectionError("upload interrupted")  # the beginning stays for later
        f.write(chunk)
        left -= len(chunk)
        self.transfer.got(len(chunk))
      f.flush()
      os.fsync(f.fileno())
    if self.digest(part) != digest:
      part.unlink()
      raise Refuse(422)
    if path.exists():  # same file, other content: the old one stays next to it
      path.rename(path.with_name(f"{path.name}.old-{int(time.time())}"))
    now = time.time()
    if 1_700_000_000 < mtime < now + 86400:  # otherwise the clock of the device was wrong and the arrival counts
      os.utime(part, (now, mtime))
    part.rename(path)
    sync_folder(path.parent)


HERE = Path(__file__).parent
WEB = HERE / "web"
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".mjs": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
         ".json": "application/json", ".png": "image/png", ".svg": "image/svg+xml", ".ttf": "font/ttf", ".pbf": "application/x-protobuf",
         ".webmanifest": "application/manifest+json"}
POLICY = ("default-src 'none'; script-src 'self'; worker-src 'self' blob:; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self'; "
          "media-src 'self'; connect-src 'self'; manifest-src 'self'; form-action 'none'; base-uri 'none'; frame-ancestors 'none'")


class Handler(BaseHTTPRequestHandler):
  protocol_version = "HTTP/1.1"
  timeout = 60
  server: "Server"
  user: str | None = None

  def log_message(self, format, *args):  # noqa: A002
    pass  # don't log requests: they contain the names of the drives

  def _send(self, status: int, body: bytes, kind: str, **headers: str) -> None:
    self.send_response(status)
    self.send_header("Content-Type", kind)
    self.send_header("Content-Length", str(len(body)))
    self.send_header("Cache-Control", "no-store")
    self.send_header("X-Content-Type-Options", "nosniff")
    self.send_header("Content-Security-Policy", POLICY)
    for key, value in headers.items():
      self.send_header(key.replace("_", "-"), value)
    if status >= 400:
      self.close_connection = True
      self.send_header("Connection", "close")
    self.end_headers()
    self.wfile.write(body)
    if status >= 400 and self.command in ("PUT", "POST"):
      # read on for a moment: otherwise the connection breaks before the answer is read
      self.wfile.flush()
      self.connection.settimeout(2)
      end = time.monotonic() + 5
      try:
        while time.monotonic() < end and self.rfile.read1(CHUNK):
          pass
      except OSError:
        pass

  def _json(self, status: int, data: dict, **headers: str) -> None:
    self._send(status, json.dumps(data).encode(), "application/json", **headers)

  def _length(self) -> int:
    try:
      length = int(self.headers.get("Content-Length") or 0)
    except ValueError:
      raise Refuse(400) from None
    if length < 0 or self.headers.get("Transfer-Encoding"):
      raise Refuse(400)
    return length

  def _device(self) -> str:
    device = self.server.devices.find(self._key())
    if device is None:
      raise Refuse(403)
    return device

  def _key(self) -> str:
    kind, _, key = (self.headers.get("Authorization") or "").partition(" ")
    if kind != "Bearer" or not re.fullmatch(r"[0-9a-f]{64}", key):
      raise Refuse(401)
    return key

  def _digest(self) -> str:
    return hashlib.sha256(self._key().encode()).hexdigest()

  def _file(self, url) -> tuple[Path, int, str, int, int]:
    device = self._device()  # first: without pairing there are no other answers
    query = {k: v[0] for k, v in parse_qs(url.query).items()}
    try:
      size, offset, digest, mtime = int(query["size"]), int(query.get("offset", 0)), query["sha256"], int(query.get("mtime", 0))
      path = self.server.store.path(device, query["folder"], query["name"])
    except (KeyError, ValueError):
      raise Refuse(400) from None
    if size < 0 or not re.fullmatch(r"[0-9a-f]{64}", digest):
      raise Refuse(400)
    return path, size, digest, offset, mtime

  def _session(self) -> str:
    try:
      found = SimpleCookie(self.headers.get("Cookie") or "").get(COOKIE)
    except CookieError:
      found = None
    return found.value if found else ""

  def _logged_in(self) -> None:
    self.user = self.server.users.who(self._session())
    if self.user is None:
      raise Refuse(401)

  def _body(self, most: int = 65536) -> dict:
    length = self._length()
    if length > most:
      raise Refuse(400)
    try:
      data = json.loads(self.rfile.read(length))
    except ValueError:
      raise Refuse(400) from None
    if not isinstance(data, dict):
      raise Refuse(400)
    return data

  def _door(self, method: str, path: str) -> bool:
    """What works without being logged in: the page itself, logging in and the first user"""
    users, old = self.server.users, self.server.password
    if method == "GET" and path == "/api/door":
      self._json(200, {"setup": not users, "old_password": bool(old) and not users})
    elif method == "GET" and not path.startswith(("/api/", "/file/", "/video/", "/clip", "/map/map.pmtiles")):
      self._web("index.html" if path == "/" else unquote(path)[1:])
    elif method == "POST" and path in ("/api/login", "/api/setup"):
      if self.headers.get("X-Local-Connect") != "1":  # other websites can't send this
        raise Refuse(403)
      data = self._body()
      name, password = str(data.get("name", "")), str(data.get("password", ""))
      if path == "/api/setup":
        # drives may be here already, so the password of an older version is asked for once
        if users:
          raise Refuse(409)
        if old and not users.slow(lambda: hmac.compare_digest(str(data.get("old", "")).encode(), old.encode())):
          raise Refuse(403)
        users.set(name, password, new=True, first=True)
      elif not users.check(name, password):
        raise Refuse(403)
      self._json(200, {"ok": True}, Set_Cookie=self._cookie(users.log_in(name), SESSION_S))
    else:
      return False
    return True

  @staticmethod
  def _cookie(value: str, seconds: int) -> str:
    return f"{COOKIE}={value}; Max-Age={seconds}; Path=/; Secure; HttpOnly; SameSite=Lax"

  def _change_users(self, data: dict) -> None:
    """Everybody has the same rights, but has to enter their own password again"""
    users, name, action = self.server.users, str(data["name"]), data["action"]
    assert self.user is not None
    if action not in ("add", "password", "remove"):
      raise Refuse(400)
    if not users.check(self.user, str(data["mine"])):
      raise Refuse(403)
    if action == "remove":
      users.remove(name)
    else:
      users.set(name, str(data["password"]), new=action == "add")
    own = action == "password" and name.strip().casefold() == self.user.casefold()
    self._json(200, {"ok": True}, **({"Set_Cookie": self._cookie(users.log_in(name), SESSION_S)} if own else {}))

  def _handle(self, method: str) -> None:
    url = urlsplit(self.path)
    try:
      if url.path.startswith("/v1/"):
        self._api(method, url)
      elif not self._door(method, url.path):
        self._logged_in()
        self._page(method, url)
    except Refuse as e:
      self._json(e.status, {"error": e.status})
    except (ConnectionError, TimeoutError, ssl.SSLError):
      self.close_connection = True
    except OSError as e:
      print(f"{type(e).__name__}: {os.strerror(e.errno or 0)}", file=sys.stderr, flush=True)
      self._json(507 if e.errno == 28 else 500, {"error": "storage"})

  def _api(self, method: str, url) -> None:
    length = self._length()
    if (method, url.path) == ("GET", "/v1/hello"):
      self._json(200, {"service": "local-connect", "pairing": self.server.devices.open_for() > 0})
    elif (method, url.path) == ("POST", "/v1/pair"):
      if length:
        raise Refuse(400)
      self._json(200, {"confirmed": self.server.devices.ask(self._key(), self.client_address[0])})
    elif (method, url.path) == ("POST", "/v1/bookmark"):
      self._device()
      if length:
        raise Refuse(400)
      self.server.store.bookmark(parse_qs(url.query).get("folder", [""])[0])
      self._json(200, {"kept": True})
    elif (method, url.path) == ("POST", "/v1/progress"):
      self._device()
      query = parse_qs(url.query)
      values = [query.get(k, [""])[0] for k in ("files", "bytes")]
      if length or not all(re.fullmatch(r"[0-9]{1,15}", v) for v in values):
        raise Refuse(400)
      self.server.store.transfer.says(*map(int, values))
      self._json(200, {"ok": True})
    elif (method, url.path) == ("POST", "/v1/link"):
      self._device()
      try:
        self._json(200, self.server.link.says(self._digest(), self._body(link.MAX_MESSAGE)))
      except ValueError:
        raise Refuse(400) from None
    elif (method, url.path) == ("GET", "/v1/link/network"):
      self._device()
      query = parse_qs(url.query)
      path = self.server.link.network_file(query.get("id", [""])[0], query.get("name", [""])[0])
      if path is None:
        raise Refuse(404)
      self.server.link.here(self._digest())
      self._send_file(path, "application/octet-stream")
    elif (method, url.path) == ("GET", "/v1/link/map"):
      self._device()
      path = self.server.link.map_file(parse_qs(url.query).get("id", [""])[0])
      if path is None:
        raise Refuse(404)
      self._send_file(path, "application/octet-stream")
    elif url.path == "/v1/file" and method in ("GET", "PUT"):
      path, size, digest, offset, mtime = self._file(url)
      with self.server.store.lock(path):
        if method == "GET":
          self._json(200, self.server.store.have(path, size, digest))
        else:
          self.server.store.write(path, size, digest, offset, length, self.rfile, mtime)
          self._json(201, {"complete": True})
    else:
      raise Refuse(404)

  def _send_file(self, path: Path, kind: str, download: str = "", cache: str = "no-cache") -> None:
    """Also parts of it, videos and the map need that"""
    with open(path, "rb") as f:
      stat = os.fstat(f.fileno())
      tag = f'"{stat.st_size:x}-{stat.st_mtime_ns:x}"'
      size = stat.st_size
      begin, end, status = 0, size - 1, 200
      if self.headers.get("If-None-Match") == tag:
        self.send_response(304)
        self.send_header("ETag", tag)
        self.end_headers()
        return
      if wanted := re.fullmatch(r"bytes=([0-9]*)-([0-9]*)", self.headers.get("Range") or ""):
        if wanted[1]:
          begin, end = int(wanted[1]), min(int(wanted[2] or size - 1), size - 1)
        elif wanted[2]:
          begin = max(size - int(wanted[2]), 0)
        if begin > end:
          self.send_response(416)
          self.send_header("Content-Range", f"bytes */{size}")
          self.send_header("Content-Length", "0")
          self.end_headers()
          return
        status = 206
      self.send_response(status)
      if status == 206:
        self.send_header("Content-Range", f"bytes {begin}-{end}/{size}")
      self.send_header("Accept-Ranges", "bytes")
      self.send_header("Content-Type", kind)
      self.send_header("Content-Length", str(end - begin + 1))
      self.send_header("ETag", tag)
      self.send_header("Cache-Control", cache)
      self.send_header("X-Content-Type-Options", "nosniff")
      self.send_header("Content-Security-Policy", POLICY)
      self.send_header("Referrer-Policy", "no-referrer")
      if download:
        self.send_header("Content-Disposition", f'attachment; filename="{download}"')
      self.end_headers()
      f.seek(begin)
      left = end - begin + 1
      while left > 0 and (chunk := f.read(min(CHUNK, left))):
        self.wfile.write(chunk)
        left -= len(chunk)

  def _page(self, method: str, url) -> None:
    query = {k: v[0] for k, v in parse_qs(url.query).items()}
    if method == "POST":
      self._change(url.path)
    elif (method, url.path) == ("PUT", "/api/link/network"):
      self._check_token()
      try:
        self.server.link.receive(query.get("upload", ""), query.get("name", ""), self._length(), self.rfile)
      except link.Problem:
        raise Refuse(400) from None
      self._json(200, {"ok": True})
    elif (method, url.path) == ("PUT", "/api/link/map"):
      self._check_token()
      try:
        self._json(200, {"ok": True, "map": self.server.link.receive_map(self._length(), self.rfile)})
      except link.Problem as e:
        self._json(400, {"ok": False, "error": str(e)}, Connection="close")
    elif method != "GET":
      raise Refuse(404)
    elif url.path == "/api/status":
      self._json(200, self._status())
    elif url.path == "/api/changelog":
      self._json(200, self.server.changelog.read())
    elif url.path == "/api/link":
      self._json(200, self.server.link.page(query.get("part", "")))
    elif url.path == "/api/drives":
      self._json(200, {"drives": self.server.drives.summaries()})
    elif url.path == "/api/ways":
      self._json(200, {"ways": self.server.drives.ways()})
    elif url.path == "/api/drive":
      drive = self.server.drives.drive(query.get("name", ""))
      if drive is None:
        raise Refuse(404)
      self._json(200, drive)
    elif url.path == "/map/map.pmtiles" and self.server.map_file is not None:
      self._send_file(self.server.map_file, "application/octet-stream")
    elif url.path.startswith("/video/"):
      self._video(url.path)
    elif url.path == "/clip":
      self._clip(query)
    elif url.path.startswith("/file/"):
      _, _, drive, minute, name = (unquote(url.path).split("/") + [""] * 5)[:5]
      path = self._minute(drive, minute) / name
      if not NAME.fullmatch(name) or name.endswith(PART) or not path.is_file() or path.is_symlink():
        raise Refuse(404)
      self._send_file(path, "application/octet-stream", f"{drive}--{minute}--{name}")
    else:
      raise Refuse(404)

  def _web(self, name: str) -> None:
    path = self.server.web.get(name)
    if path is None:
      raise Refuse(404)
    self._send_file(path, TYPES[path.suffix])

  def _minute(self, drive: str, minute: str) -> Path:
    """Only folders that are in the index"""
    folder = self.server.store.folder(f"{drive}/{minute}")
    if folder is None:
      raise Refuse(404)
    return folder

  def _video(self, path: str) -> None:
    wanted = re.fullmatch(r"/video/([0-9A-Za-z_-]+)/([0-9]+)/([qfed])\.mp4", path)
    video = self.server.videos.minute(self._minute(wanted[1], wanted[2]), wanted[3]) if wanted else None
    if video is None:
      raise Refuse(404)
    self._send_file(video, "video/mp4", cache="private, max-age=3600")

  def _clip(self, query: dict[str, str]) -> None:
    try:
      begin, end, camera = float(query["from"]), float(query["to"]), query["cam"]
      drive = self.server.drives.drive(query["name"])
    except (KeyError, ValueError):
      raise Refuse(400) from None
    if drive is None:
      raise Refuse(404)
    if camera not in drives.CAMERAS or not 0 <= begin < end <= begin + drives.MAX_CLIP_S:
      raise Refuse(400)
    used = [m for m in drive["minutes"] if m["t"] < end and m["t"] + m["length"] > begin and not m["paused"]]
    pieces = [(self._minute(*m["key"].split("/")), m["length"]) for m in used]
    length = sum(min(end, m["t"] + m["length"]) - max(begin, m["t"]) for m in used)  # without the parts where no video was recorded
    clip = self.server.videos.clip(pieces, camera, max(begin - used[0]["t"], 0.), length) if used else None
    if clip is None:
      raise Refuse(404)
    try:
      when = time.strftime("%Y-%m-%d_%H-%M-%S", time.localtime(used[0]["start"] + max(begin - used[0]["t"], 0.)))
      self._send_file(clip, "video/mp4", f"{when}.mp4")
    finally:
      clip.unlink(missing_ok=True)

  def _status(self) -> dict:
    store, devices = self.server.store, self.server.devices
    with store.room:
      minutes, kept, limit = dict(store.minutes), set(store.kept), store.limit
    now = time.monotonic()
    used = sum(size for size, _ in minutes.values())
    return {"used": used, "kept": sum(size for f, (size, _) in minutes.items() if store.key(f) in kept), "free": store.free(), "limit": limit,
            "min_free": store.min_free, "paired": bool(devices.confirmed), "map": self.server.map_file is not None, "token": self.server.token,
            "received": store.received or None, "sync": store.transfer.state(), "pairing_open": devices.open_for(),
            "version": update.text(HERE), "user": self.user, "link": self.server.link.online(), "clock": self.server.users.clock(self.user or ""), "users": self.server.users.names(), "update": self.server.offer(),
            "pending": [{"id": k, "code": p["code"], "from": p["from"]} for k, p in list(devices.pending.items()) if now - p["at"] < PENDING_S]}

  def _check_token(self) -> None:
    if not hmac.compare_digest((self.headers.get("X-Token") or "").encode(), self.server.token.encode()):
      raise Refuse(403)

  def _change(self, path: str) -> None:
    data = self._body()
    self._check_token()
    store = self.server.store
    try:
      if path == "/api/users":
        self._change_users(data)
        return
      if path == "/api/logout":
        self.server.users.log_out(self._session())
        self._json(200, {"ok": True}, Set_Cookie=self._cookie("", 0))
        return
      if path == "/api/link":
        try:
          self._json(200, {"ok": True, **self.server.link.do(data)})
        except link.Problem as e:
          self._json(200, {"ok": False, "error": str(e)})
        return
      if path == "/api/decide":
        self.server.devices.decide(str(data["id"]), data["allow"] is True)
      elif path == "/api/pairing":
        self.server.devices.open(data["open"] is True)
      elif path == "/api/search":
        if not self.server.search():
          raise Refuse(502)
      elif path == "/api/update":
        source = self.server.update_source()
        if source is None or update.available(source, HERE)["rebuild"]:
          raise Refuse(404)
        if not update.install(source, self.server.config):
          raise Refuse(422)
        threading.Thread(target=self.server.restart, daemon=True).start()
      elif path == "/api/clock":
        self.server.users.set_clock(self.user or "", str(data["clock"]))
      elif path == "/api/keep":
        store.keep([str(m) for m in data["minutes"]], data["on"] is True)
      elif path == "/api/limit":
        limit, agreed = int(data["limit"]), data.get("delete", 0)
        if limit < 0:
          raise Refuse(400)
        with store.room:
          old, enough = store.too_much(limit)
          if len(old) != agreed:  # show first what would go. If it has become more since, ask again
            self._json(200, {"ask": {"minutes": len(old), "drives": len({f.parent for f in old}), "size": sum(old.values()), "enough": enough}})
            return
          store.set_limit(limit)
      else:
        raise Refuse(404)
    except (KeyError, TypeError, ValueError):
      raise Refuse(400) from None
    self._json(200, {"ok": True})

  def do_GET(self):
    self._handle("GET")

  def do_POST(self):
    self._handle("POST")

  def do_PUT(self):
    self._handle("PUT")


class Server(ThreadingHTTPServer):
  daemon_threads = True

  def __init__(self, address, config: Path, data: Path, password: str, min_free: int, map_file: Path | None = None, updates: Path | None = None):
    self.password, self.token = password, secrets.token_hex(16)
    self.config, self.updates, self.download, self._searching = config, updates, config / "download", threading.Lock()
    if not update.available(self.download, HERE):  # installed by now
      shutil.rmtree(self.download, ignore_errors=True)
    cert, key = make_certificate(config)
    self._tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    self._tls.load_cert_chain(cert, key)
    self.users = Users(config)
    self.devices = Devices(config / "devices.json", ssl.PEM_cert_to_DER_cert(cert.read_text()))
    self.store = Store(data, min_free, config / "settings.json")
    self.web = {str(f.relative_to(WEB)): f for f in WEB.rglob("*") if f.is_file() and f.suffix in TYPES}
    self.changelog = Changelog(WEB / "CHANGELOG.md")
    self.link = link.Link(config, lambda known: self.drives.records(known))
    self.videos = drives.Videos(config / "cache")
    self.analyst = drives.Analyst(config / "analysis")
    shutil.rmtree(config / "auswertung", ignore_errors=True)  # what an older version analysed, done again
    self.map_file, place = map_file if map_file is not None and map_file.is_file() else None, None
    if self.map_file is not None:
      try:
        place = places.Map(self.map_file).place
      except (OSError, ValueError, IndexError) as e:
        print(f"Map not readable: {type(e).__name__}", file=sys.stderr, flush=True)
        self.map_file = None
    self.drives = drives.Drives(self.store, self.analyst, place or (lambda lat, lon: ""))
    self.store.arrived = lambda path: self.analyst.add(path.parent) if path.name in drives.LOG_FILES else None
    self.store.deleted = lambda folder: (self.analyst.forget(folder), self.videos.forget(folder))
    self.store.thinned = self.videos.forget
    threading.Thread(target=self.analyst.catch_up, args=(sorted((f for f in self.store.minutes if f.name.isdecimal()), reverse=True),), daemon=True).start()
    super().__init__(address, Handler)

  def update_source(self) -> Path | None:
    """Where the newest version is, from GitHub or in the update folder. None if there is nothing new"""
    found = [s for s in (self.download, self.updates) if s is not None and update.available(s, HERE)]
    return max(found, key=update.version, default=None)

  def offer(self) -> dict | None:
    source = self.update_source()
    found = update.available(source, HERE) if source else None
    return found | {"changes": update.changes(source, HERE)} if found else None

  def search(self) -> bool:
    """Only when somebody presses the button"""
    with self._searching:
      try:
        update.download(self.download)
      except (OSError, ValueError) as e:
        print(f"Search for updates: {type(e).__name__}", file=sys.stderr, flush=True)
        return False
      self.changelog.forget()
      return True

  def restart(self) -> None:
    """start.py then starts the installed version. An interrupted file goes on where it stopped"""
    time.sleep(1)  # the answer goes out first
    with self.store.room:
      self.analyst.stop()  # otherwise it goes on next to the one of the new version
      os._exit(update.RESTART)

  def finish_request(self, request, client_address):
    # in the thread of the connection: a slow handshake only holds up itself
    request.settimeout(15)
    try:
      tls = self._tls.wrap_socket(request, server_side=True)
    except OSError:
      return
    try:
      super().finish_request(tls, client_address)
    finally:
      tls.close()

  def handle_error(self, request, client_address):
    if isinstance(sys.exc_info()[1], ConnectionError | TimeoutError | ssl.SSLError):
      return  # browsers keep aborting videos when seeking
    print(f"Error: {sys.exc_info()[0].__name__}", file=sys.stderr, flush=True)


def make_certificate(config: Path) -> tuple[Path, Path]:
  config.mkdir(parents=True, exist_ok=True)
  cert, key = config / "cert.pem", config / "key.pem"
  if not (cert.exists() and key.exists()):
    subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-days", "7300",
                    "-subj", "/CN=local-connect", "-keyout", str(key), "-out", str(cert)], check=True, stderr=subprocess.DEVNULL)
  key.chmod(0o600)
  return cert, key


def find_map(folder: Path) -> Path | None:
  """The newest map in the folder, whatever its name"""
  return max(folder.glob("*.pmtiles"), key=lambda f: f.stat().st_mtime, default=None)


if __name__ == "__main__":
  if sys.argv[1:] == ["--check"]:  # before an update is installed
    drives.analysis.schema()
    sys.exit(not (WEB / "index.html").is_file())
  os.nice(10)
  os.umask(0o022)
  env = os.environ
  server = Server(("", int(env.get("PORT", 8448))), Path(env.get("CONFIG_DIR", "/config")), Path(env.get("DATA_DIR", "/data")),
                  env.get("LOCAL_CONNECT_PASSWORD", ""), int(env.get("MIN_FREE_GB", 100)) * 10 ** 9,
                  find_map(Path(env.get("MAP_DIR", "/map"))), Path(env.get("UPDATE_DIR", "/update")))
  if server.updates.exists() and not os.access(server.updates, os.R_OK | os.X_OK):
    print("The update folder is not readable, check its permissions", file=sys.stderr, flush=True)
  print("Local Connect is running" + ("" if server.map_file else " without a map"), flush=True)
  server.serve_forever()
