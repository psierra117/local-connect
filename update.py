"""Updates from a folder: copy a new version there and press the button on the page.

MANIFEST lists every file with its hash, so a half-copied version is never installed."""
import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path, PurePosixPath

RESTART = 75  # exit code: start again, maybe with another version
TOP = {"VERSION", "IMAGE", "schema", "web"}


def belongs(name: str) -> bool:
  return name in TOP or name.endswith(".py")


def text(folder: Path) -> str:
  try:
    return (folder / "VERSION").read_text().strip()[:20]
  except (OSError, ValueError):
    return ""


def version(folder: Path) -> tuple[int, ...]:
  try:
    return tuple(int(n) for n in text(folder).split("."))
  except ValueError:
    return ()


def files(folder: Path) -> list[Path]:
  """What belongs to a version"""
  return sorted(f for name in sorted(filter(belongs, os.listdir(folder))) for f in ([folder / name] if (folder / name).is_file() else (folder / name).rglob("*"))
                if f.is_file() and "__pycache__" not in f.parts)


def manifest(folder: Path) -> str:
  return "".join(f"{hashlib.sha256(f.read_bytes()).hexdigest()}  {f.relative_to(folder).as_posix()}\n" for f in files(folder))


def available(source: Path, current: Path) -> dict | None:
  if version(source) <= version(current) or not (source / "MANIFEST").is_file():
    return None
  try:
    same = (source / "IMAGE").read_text().strip() == (base() / "IMAGE").read_text().strip()
  except OSError:
    return None  # still being copied
  return {"version": text(source), "rebuild": not same}


def base() -> Path:
  """The version in the image: it decides which Python packages there are"""
  return Path(os.environ.get("UPDATE_BASE", Path(__file__).parent))


def install(source: Path, config: Path) -> bool:
  """Copies, compares every hash and tries the new version before it takes the place of the old one"""
  new, now, old = config / "app.new", config / "app", config / "app.old"
  shutil.rmtree(new, ignore_errors=True)
  try:
    for line in (source / "MANIFEST").read_text().splitlines():
      digest, _, name = line.partition("  ")
      path = PurePosixPath(name)
      if path.is_absolute() or ".." in path.parts or not belongs(path.parts[0]) or (source / path).is_symlink():
        raise ValueError(name)
      data = (source / path).read_bytes()
      if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(name)
      (new / path).parent.mkdir(parents=True, exist_ok=True)
      (new / path).write_bytes(data)
    subprocess.run([sys.executable, str(new / "server.py"), "--check"], check=True, timeout=120, stdout=subprocess.DEVNULL)
  except (OSError, ValueError, IndexError, subprocess.SubprocessError) as e:
    print(f"Update not installed: {type(e).__name__}", file=sys.stderr, flush=True)
    shutil.rmtree(new, ignore_errors=True)
    return False
  shutil.rmtree(old, ignore_errors=True)
  if now.exists():
    now.rename(old)
  new.rename(now)
  os.sync()
  return True


def go_back(config: Path) -> None:
  shutil.rmtree(config / "app.broken", ignore_errors=True)
  (config / "app").rename(config / "app.broken")
  if (config / "app.old").exists():
    (config / "app.old").rename(config / "app")


if __name__ == "__main__":  # python3 update.py: write the manifest before a release
  here = Path(__file__).parent
  (here / "MANIFEST").write_text(manifest(here))
  print(f"{text(here)}: {len(files(here))} files")
