#!/usr/bin/env python3
"""Starts the server: an installed update if there is one, otherwise the version in the image.
If an update doesn't stay up, it is put aside and the version before runs again."""
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import update

IMAGE, CONFIG = Path(__file__).parent, Path(os.environ.get("CONFIG_DIR", "/config"))
TRIAL_S = 60


def choose() -> Path:
  installed = CONFIG / "app"
  return installed if update.version(installed) > update.version(IMAGE) else IMAGE


def main() -> int:
  stopping = False
  process: subprocess.Popen | None = None

  def stop(*_) -> None:
    nonlocal stopping
    stopping = True
    if process is not None:
      process.terminate()
  signal.signal(signal.SIGTERM, stop)
  signal.signal(signal.SIGINT, stop)
  while not stopping:
    folder, since = choose(), time.monotonic()
    process = subprocess.Popen([sys.executable, "-u", str(folder / "server.py")], env={**os.environ, "UPDATE_BASE": str(IMAGE)})
    if stopping:
      process.terminate()
    code = process.wait()
    if code == update.RESTART:
      continue
    if stopping or folder == IMAGE or time.monotonic() - since > TRIAL_S:
      return 0 if stopping else code or 1
    print(f"Version {update.text(folder)} doesn't run, going back", file=sys.stderr, flush=True)
    update.go_back(CONFIG)
  return 0


if __name__ == "__main__":
  sys.exit(main())
