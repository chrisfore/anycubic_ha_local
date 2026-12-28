#!/usr/bin/env bash
# WebKit check, on a Mac: the printer page in the engine OrcaSlicer shows it in there. Chromium
# ends a picture's stream when its address changes; WebKit does not, and after six nothing else
# gets through. Run it after any change to the video or to how the page sends its requests.
# Usage: scripts/webkit_check.sh <notes_dir>
# Needs: a Mac with Xcode's swiftc and python3. Takes about 30 s.
# Writes <notes_dir>/webkit_check.log, .rc (0 = both cases OK) and a picture of the page.
set -u

if [ $# -ne 1 ]; then
    echo "usage: $0 <notes_dir>" >&2
    exit 2
fi
mkdir -p "$1"
out=$(cd "$1" && pwd)
fixtures=$(cd "$(dirname "$0")/../tests/fixtures/webkit" && pwd)
rm -f "$out/webkit_check.rc"
work=$(mktemp -d "${TMPDIR:-/tmp}/webkit-check-XXXXXX")
rc=0
if swiftc -swift-version 5 "$fixtures/page.swift" -o "$work/anycubic-webkit-check" > "$out/webkit_check.log" 2>&1; then
    port=$((18600 + RANDOM % 400))
    servers=() pages=()
    for case in ok hang; do
        port=$((port + 1))
        python3 -B "$fixtures/server.py" "$port" "$case" 2> "$out/server-$case.log" &
        servers+=($!)
        (sleep 1; "$work/anycubic-webkit-check" "$port" "$case" "$out/webkit-$case.png" >> "$out/webkit_check.log" 2> /dev/null) &
        pages+=($!)
    done
    for page in "${pages[@]}"; do wait "$page" || rc=1; done
    kill "${servers[@]}"
    wait "${servers[@]}" 2> /dev/null
else
    rc=1
fi
rm -rf "$work"
echo "$rc" > "$out/webkit_check.rc"
exit "$rc"
