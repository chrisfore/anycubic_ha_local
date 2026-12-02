#!/usr/bin/env bash
# Chain: the gate on the targeted tests, then the gate on the full suite,
# stopping at the first red step.
# Usage: scripts/chain.sh <notes_dir> <targeted test paths...>
# Writes <notes_dir>/chain.status (one line per step) and <notes_dir>/chain.rc.
# Run as the normal user, never with sudo.
set -u

if [ $# -lt 2 ]; then
    echo "usage: $0 <notes_dir> <targeted test paths...>" >&2
    exit 2
fi
notes_dir=$(realpath -m "$1")
shift

gate="$(cd "$(dirname "$0")" && pwd)/gate.sh"
status="$notes_dir/chain.status"
rc_file="$notes_dir/chain.rc"

mkdir -p "$notes_dir"
# Delete the rc file first so a stale result from an earlier run is never read
# as this run's.
rm -f "$rc_file"
: > "$status"

# Each step gets its own notes subdir so the targeted log is not overwritten by
# the full run. The gate's exit code is taken directly, never through a pipe.
"$gate" "$notes_dir/targeted" "$@"
rc=$?
echo "targeted rc=$rc $(date -Is) log=$notes_dir/targeted/gate.log" >> "$status"

if [ "$rc" -eq 0 ]; then
    "$gate" "$notes_dir/full"
    rc=$?
    echo "full rc=$rc $(date -Is) log=$notes_dir/full/gate.log" >> "$status"
fi

echo "$rc" > "$rc_file"
exit "$rc"
