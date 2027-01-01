"""Reads place names from the map file (PMTiles v3 with vector tiles), so nobody else learns where you drove."""
import gzip
import math
import struct
import threading
from functools import lru_cache
from pathlib import Path

ZOOM = 13
MAX_M = 6000


def varints(data: bytes, pos: int = 0):
  size = len(data)
  while pos < size:
    value = shift = 0
    while True:
      b = data[pos]
      pos += 1
      value |= (b & 127) << shift
      if b < 128:
        break
      shift += 7
    yield value, pos


def fields(data: bytes):
  """A protobuf: (number, value)"""
  pos, size = 0, len(data)
  while pos < size:
    key, pos = next(varints(data, pos))
    kind = key & 7
    if kind == 0:
      value, pos = next(varints(data, pos))
    elif kind == 2:
      length, pos = next(varints(data, pos))
      value, pos = data[pos:pos + length], pos + length
    else:
      length = 8 if kind == 1 else 4
      value, pos = data[pos:pos + length], pos + length
    yield key >> 3, value


def places_of(tile: bytes) -> list[tuple[str, float, float, bool]]:
  """Name and position in the tile (0 to 1)"""
  out = []
  for number, layer in fields(tile):
    if number != 3:
      continue
    name, extent, keys, values, features = "", 4096, [], [], []
    for n, v in fields(layer):
      if n == 1:
        name = v.decode()
      elif n == 2:
        features.append(v)
      elif n == 3:
        keys.append(v.decode())
      elif n == 4:
        values.append(next((x.decode() if i == 1 else x for i, x in fields(v)), None))
      elif n == 5:
        extent = v
    if name != "places":
      continue
    for feature in features:
      tags, geometry = {}, b""
      for n, v in fields(feature):
        if n == 2:
          numbers = [x for x, _ in varints(v)]
          tags = {keys[a]: values[b] for a, b in zip(numbers[::2], numbers[1::2], strict=False)}
        elif n == 4:
          geometry = v
      point = [x for x, _ in varints(geometry)]
      if tags.get("kind") == "locality" and isinstance(tags.get("name"), str) and len(point) >= 3:
        x, y = ((p >> 1) ^ -(p & 1) for p in point[1:3])
        out.append((tags["name"], x / extent, y / extent, tags.get("kind_detail") in ("city", "town", "village")))
  return out


def tile_id(z: int, x: int, y: int) -> int:
  number, size = ((1 << 2 * z) - 1) // 3, 1 << z
  s = size >> 1
  while s:
    rx, ry = int(x & s > 0), int(y & s > 0)
    number += s * s * ((3 * rx) ^ ry)
    if not ry:
      if rx:
        x, y = size - 1 - x, size - 1 - y
      x, y = y, x
    s >>= 1
  return number


class Map:
  def __init__(self, path: Path):
    self._file, self._lock = open(path, "rb"), threading.Lock()
    head = self._read(0, 127)
    if head[:7] != b"PMTiles" or head[7] != 3:
      raise ValueError("not a PMTiles file")
    root, root_size, _, _, self._leaves, _, self._tiles, _ = struct.unpack("<8Q", head[8:72])
    self._max_zoom = head[101]
    self._root = self._directory(root, root_size)

  def _read(self, offset: int, length: int) -> bytes:
    with self._lock:
      self._file.seek(offset)
      return self._file.read(length)

  def _directory(self, offset: int, length: int) -> list[tuple[int, int, int, int]]:
    numbers = [v for v, _ in varints(gzip.decompress(self._read(offset, length)))]
    n = numbers[0]
    ids, runs, sizes, offsets = (numbers[1 + i * n:1 + (i + 1) * n] for i in range(4))
    out, number, end = [], 0, 0
    for i in range(n):
      number += ids[i]
      start = end if offsets[i] == 0 else offsets[i] - 1
      end = start + sizes[i]
      out.append((number, runs[i], start, sizes[i]))
    return out

  def tile(self, z: int, x: int, y: int) -> bytes:
    wanted, directory = tile_id(z, x, y), self._root
    for _ in range(4):
      entry = None
      low, high = 0, len(directory)
      while low < high:
        middle = (low + high) // 2
        if directory[middle][0] <= wanted:
          entry, low = directory[middle], middle + 1
        else:
          high = middle
      if entry is None:
        return b""
      number, run, offset, size = entry
      if run:
        return gzip.decompress(self._read(self._tiles + offset, size)) if wanted < number + run else b""
      directory = self._leaf(self._leaves + offset, size)
    return b""

  @lru_cache(maxsize=64)  # noqa: B019
  def _leaf(self, offset: int, size: int):
    return self._directory(offset, size)

  @lru_cache(maxsize=512)  # noqa: B019
  def _places(self, z: int, x: int, y: int) -> list[tuple[str, float, float, bool]]:
    return [(name, x + a, y + b, large) for name, a, b, large in places_of(self.tile(z, x, y))]

  @lru_cache(maxsize=4096)  # noqa: B019
  def place(self, lat: float, lon: float) -> str:
    """The nearest place"""
    z = min(ZOOM, self._max_zoom)
    n = 1 << z
    x = (lon + 180) / 360 * n
    y = (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n
    near = [(math.hypot(px - x, py - y), name, large) for dx in (-1, 0, 1) for dy in (-1, 0, 1) for name, px, py, large in self._places(z, int(x) + dx, int(y) + dy)]
    reach = MAX_M / (40075016 * math.cos(math.radians(lat)) / n)
    found = [p for p in near if p[0] < reach]
    return min([p for p in found if p[2]] or found, default=(0, ""))[1]  # a hamlet only if there is nothing else
