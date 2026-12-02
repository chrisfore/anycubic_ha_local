#!/usr/bin/env bash
# Gate: ruff, then pytest. Usage: scripts/gate.sh <notes_dir> [pytest args...]
# Writes <notes_dir>/gate.log and <notes_dir>/gate.rc.
# Run as the normal user, never with sudo, so files in the notes dir stay ours.
set -u

if [ $# -lt 1 ]; then
    echo "usage: $0 <notes_dir> [pytest args...]" >&2
    exit 2
fi
notes_dir=$(realpath -m "$1")
shift

venv_bin="${GATE_VENV_BIN:-$HOME/.venvs/anycubic/bin}"
repo_root=$(cd "$(dirname "$0")/.." && pwd)
log="$notes_dir/gate.log"
rc_file="$notes_dir/gate.rc"

mkdir -p "$notes_dir"
# Delete the rc file first so a reader never mistakes a stale result from an
# earlier run for this one; it only reappears when this run finishes.
rm -f "$rc_file"
: > "$log"

cd "$repo_root" || exit 2

# Output goes straight into the log file, never through a pipe into tail or
# grep: a pipe would hand back the last command's exit code, not ruff's or
# pytest's, and a red gate could read as green.
echo "== ruff check . ($(date -Is))" >> "$log"
"$venv_bin/ruff" check . >> "$log" 2>&1
rc=$?

if [ "$rc" -eq 0 ]; then
    # pytest's temp files go on the local tmpfs, not the notes dir: the SMB NAS
    # gives "Input/output error" when tests make many small files there. The
    # dir is fixed per run (notes dir name plus our pid) so it is removed by
    # its exact path below, never by a wildcard under /tmp.
    tmp_dir="${GATE_TMP_ROOT:-${TMPDIR:-/tmp}}/anycubic-gate/$(basename "$notes_dir")-$$"
    mkdir -p "$tmp_dir"
    echo "== pytest ($(date -Is)) basetemp=$tmp_dir" >> "$log"
    "$venv_bin/python" -m pytest -p no:cacheprovider \
        --basetemp="$tmp_dir/pytest-tmp" "$@" >> "$log" 2>&1
    rc=$?
    rm -rf "$tmp_dir"
fi

echo "exit $rc $(date -Is)" >> "$log"
echo "$rc" > "$rc_file"
exit "$rc"
