#!/usr/bin/env bash
# Tests the server with the real client of the fork: FORK=/path/to/openpilot tests/run.sh
# Without FORK only the update and the texts are tested
# LOCAL_CONNECT_OLD_CLIENT: client.py of an older version. LOCAL_CONNECT_TEST_DRIVE: folder of a real drive
cd "$(dirname "$0")/.." || exit
export PYTHONPATH="${FORK:-}:${PYTHONPATH:-}" PYTHONDONTWRITEBYTECODE=1
exec "${PYTHON:-python3}" -m pytest -q -p no:cacheprovider tests "$@"
