#!/usr/bin/env bash
# Card check: runs the dashboard card (custom_components/anycubic/card.py) in Chromium headless
# against tests/fixtures/card_checks.js, which plays Home Assistant. Run it after any change to
# the card or to the view it shares with the printer page; pytest does not run the script.
# Usage: scripts/card_check.sh <notes_dir>
# Needs: chromium (CHROMIUM, default /usr/bin/chromium), curl, the test venv's python.
# Writes <notes_dir>/card_check.log and <notes_dir>/card_check.rc (0 = every check OK).
set -u

if [ $# -ne 1 ]; then
    echo "usage: $0 <notes_dir>" >&2
    exit 2
fi
out=$(realpath -m "$1")
repo_root=$(cd "$(dirname "$0")/.." && pwd)
python="${GATE_VENV_BIN:-$HOME/.venvs/anycubic/bin}/python"
chromium="${CHROMIUM:-/usr/bin/chromium}"
mkdir -p "$out"
rm -f "$out/card_check.rc"
port=$((18950 + RANDOM % 400))
"$python" -B "$repo_root/tests/fixtures/card_stub.py" "$port" > "$out/card_stub.log" 2>&1 &
stub=$!
for _ in $(seq 60); do
    curl -s -o /dev/null "http://127.0.0.1:$port/" && break
    sleep 0.25
done
profile=$(mktemp -d "${TMPDIR:-/tmp}/card-check-XXXXXX")
timeout 240 "$chromium" --headless --no-sandbox --disable-gpu --force-prefers-reduced-motion \
    --window-size=1300,900 --user-data-dir="$profile" --virtual-time-budget=200000 --dump-dom \
    "http://127.0.0.1:$port/" > "$out/card_dom.html" 2> /dev/null
kill "$stub"
wait "$stub" 2> /dev/null
rm -rf "$profile"
"$python" -I -c 'import html, re, sys
found = re.search(r"<pre id=\"result\">(.*?)</pre>", open(sys.argv[1], encoding="utf-8").read(), re.S)
sys.stdout.write(html.unescape(found.group(1)) if found else "no result\n")' "$out/card_dom.html" > "$out/card_check.log"
rc=0
grep -q '^DONE$' "$out/card_check.log" || rc=1
grep -q '^FAIL' "$out/card_check.log" && rc=1
echo "$rc" > "$out/card_check.rc"
exit "$rc"
