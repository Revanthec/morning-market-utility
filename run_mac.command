#!/bin/bash
# Morning Market Direction Utility - macOS one-click launcher
cd "$(dirname "$0")" || exit 1
PY=""
for c in python3 python; do
  if command -v "$c" >/dev/null 2>&1; then PY="$c"; break; fi
done
if [ -z "$PY" ]; then
  echo "Python 3 is not installed. Install it from https://www.python.org/downloads/ and run this again."
  read -r -p "Press Enter to close..."
  exit 1
fi
if [ ! -x ".venv/bin/python" ]; then
  echo "First run: creating virtual environment..."
  "$PY" -m venv .venv || { echo "Could not create .venv"; read -r -p "Press Enter to close..."; exit 1; }
fi
if [ ! -f ".venv/.deps_installed" ] || [ requirements.txt -nt ".venv/.deps_installed" ]; then
  echo "Installing required packages (first run only)..."
  .venv/bin/python -m pip install --upgrade pip >/dev/null 2>&1
  if .venv/bin/python -m pip install -r requirements.txt; then
    touch .venv/.deps_installed
  else
    echo "Package installation failed. Check your internet connection."
    read -r -p "Press Enter to close..."
    exit 1
  fi
fi
.venv/bin/python morning_brief.py --open "$@"
status=$?
echo
read -r -p "Done. Press Enter to close this window..."
exit $status
