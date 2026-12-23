#!/usr/bin/env bash
# Sets up the print reader on Linux. Safe to run again.  Usage: ./install.sh [JOBS FOLDER]
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
jobs="${1:-$HOME/takeoff-jobs}"

missing=()
python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null || { echo "Needs Python 3.10 or newer."; exit 1; }
python3 -c 'import ensurepip, venv' 2>/dev/null || missing+=("$(python3 -c 'import sys; print("python%d.%d-venv" % sys.version_info[:2])')")
command -v tesseract >/dev/null || missing+=(tesseract-ocr)
if [ ${#missing[@]} -gt 0 ]; then
    echo "First run this, then run install.sh again:"
    echo "    sudo apt-get install -y ${missing[*]}"
    echo "(On Linux without apt-get, install the same things with its own package tool.)"
    exit 1
fi

[ -x "$here/.venv/bin/python" ] || python3 -m venv "$here/.venv"
"$here/.venv/bin/python" -m pip install -q --disable-pip-version-check -r "$here/requirements.txt"
mkdir -p "$jobs"
jobs="$(cd "$jobs" && pwd)"
"$here/.venv/bin/python" "$here/connector.py" --jobs "$jobs" --check

echo
echo "Put PDFs in: $jobs"
echo "Then connect Claude Code, once:"
printf '    claude mcp add --scope user print-reader -- %q %q --jobs %q\n' "$here/.venv/bin/python" "$here/connector.py" "$jobs"
