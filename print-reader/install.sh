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

# One short command that a Windows computer can start over SSH
mkdir -p "$HOME/.local/bin"
start="$HOME/.local/bin/print-reader-connector"
{
    echo '#!/usr/bin/env bash'
    echo '# Made by install.sh. Run install.sh again to change it.'
    printf 'here=%q\njobs=%q\n' "$here" "$jobs"
    cat <<'END'
if [ "${1:-}" = "--take" ]; then
    # Move a PDF that was just copied to the home folder into the jobs folder. Never writes over a print that is already there.
    name="${2:-}"
    [[ "$name" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*\.pdf$ ]] || { echo "Bad file name" >&2; exit 1; }
    from="$HOME/.takeoff-incoming-$name"
    [ "$(head -c 1024 "$from" | grep -ac '%PDF-')" -gt 0 ] || { rm -f "$from"; echo "$name is not a PDF" >&2; exit 1; }
    to="$name"; n=2
    until ln "$from" "$jobs/$to" 2>/dev/null || { [ ! -e "$jobs/$to" ] && cp "$from" "$jobs/$to"; }; do
        if cmp -s "$from" "$jobs/$to"; then break; fi
        [ -e "$jobs/$to" ] || { echo "Could not save in $jobs" >&2; exit 1; }
        to="${name%.pdf}-$n.pdf"; n=$((n + 1))
    done
    rm -f "$from"
    echo "$to"
    exit
fi
exec "$here/.venv/bin/python" "$here/connector.py" --jobs "$jobs" "$@"
END
} > "$start"
chmod +x "$start"

echo
echo "Put PDFs in: $jobs"
echo "Then connect Claude Code, once:"
printf '    claude mcp add --scope user print-reader -- %q %q --jobs %q\n' "$here/.venv/bin/python" "$here/connector.py" "$jobs"
echo
echo "To use it from the Claude app on a Windows computer, see README.md. That computer will ask for: $(id -un)@$(hostname -I 2>/dev/null | cut -d' ' -f1)"
