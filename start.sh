#!/bin/sh
# OpenDennik: Linux a macOS. Udaje su v ~/.opendennik/data, kniznice vo vlastnom prostredi ~/.opendennik/venv.
set -e
cd "$(dirname "$0")"
HOME_DIR="${OPENDENNIK_HOME:-$HOME/.opendennik}"
PY="${PYTHON:-python3}"
"$PY" -c 'import sys; sys.exit(sys.version_info < (3, 11))' || { echo "Treba Python 3.11 alebo novsi / Python 3.11 or newer is needed"; exit 1; }
mkdir -p "$HOME_DIR/data"
[ -x "$HOME_DIR/venv/bin/python" ] || "$PY" -m venv "$HOME_DIR/venv"
if ! cmp -s requirements.lock "$HOME_DIR/venv/installed.lock"; then
  echo "Instalujem kniznice / Installing libraries..."
  "$HOME_DIR/venv/bin/python" -m pip install --quiet --disable-pip-version-check -r requirements.lock
  cp requirements.lock "$HOME_DIR/venv/installed.lock"
fi
export DENNIK_DATA="${DENNIK_DATA:-$HOME_DIR/data}"
exec "$HOME_DIR/venv/bin/python" run.py "$@"
