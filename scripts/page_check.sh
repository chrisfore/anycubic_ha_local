#!/usr/bin/env bash
# Page check: runs the printer page (custom_components/anycubic/device_page.html) in Chromium
# headless against tests/fixtures/device_page_stub.py and checks what it asks of the API.
# A call without the right key is a failed login in Home Assistant (and can ban the PC), so
# run this after any change to the page; pytest does not run the page's script.
# Usage: scripts/page_check.sh <notes_dir>
# Needs: chromium (CHROMIUM, default /usr/bin/chromium), curl, the test venv's python.
# Writes <notes_dir>/page_check.log and <notes_dir>/page_check.rc (0 = every case as expected).
set -u

if [ $# -ne 1 ]; then
    echo "usage: $0 <notes_dir>" >&2
    exit 2
fi
out=$(realpath -m "$1")
repo_root=$(cd "$(dirname "$0")/.." && pwd)
python="${GATE_VENV_BIN:-$HOME/.venvs/anycubic/bin}/python"
chromium="${CHROMIUM:-/usr/bin/chromium}"
stub="$repo_root/tests/fixtures/device_page_stub.py"
log="$out/page_check.log"
mkdir -p "$out"
rm -f "$out/page_check.rc"
: > "$log"
port=$((18500 + RANDOM % 400))
bad=0

# case <name> <budget ms> '<stub json>' <check...>; checks: api=N api>=N r401=N keyless=N
# notice (the "Open this page…" text shown) nonotice camoff (the camera box says Camera
# unavailable) only-known (nothing asked outside the page, its API and the camera proxy)
case_run() {
    local name=$1 budget=$2 cfg=$3
    shift 3
    local req="$out/req-$name.txt" dom="$out/dom-$name.html"
    : > "$req"
    "$python" -I "$stub" "$port" "$req" "$cfg" > "$out/stub-$name.log" 2>&1 &
    local pid=$!
    local i
    for i in $(seq 40); do
        curl -s -o /dev/null "http://127.0.0.1:$port/ready" && break
        sleep 0.25
    done
    : > "$req"
    timeout 240 "$chromium" --headless --no-sandbox --disable-gpu \
        --virtual-time-budget="$budget" --dump-dom \
        "http://127.0.0.1:$port/api/anycubic/octoprint/SER-1" > "$dom" 2> /dev/null
    kill "$pid"
    wait "$pid" 2> /dev/null
    port=$((port + 1))

    local api r401 keyless unknown message camnote
    api=$(grep -c ' /api/anycubic/octoprint/SER-1/api/' "$req")
    r401=$(grep -c ' 401$' "$req")
    keyless=$(grep ' /api/anycubic/octoprint/SER-1/api/' "$req" | grep -c ' - [0-9]*$')
    unknown=$(grep -v -e ' /api/anycubic/octoprint/SER-1' -e ' /api/camera_proxy_stream/camera.stub ' \
        -e ' /favicon.ico ' "$req" | grep -c .)
    message=$(grep -o 'id="message"[^>]*>[^<]*' "$dom" | sed 's/.*>//')
    camnote=$(grep -o 'id="camnote"[^>]*>[^<]*' "$dom" | sed 's/.*>//')
    local ok=1 check want
    for check in "$@"; do
        case $check in
            api=*) want=${check#api=}; [ "$api" -eq "$want" ] || ok=0 ;;
            api\>=*) want=${check#api>=}; [ "$api" -ge "$want" ] || ok=0 ;;
            r401=*) want=${check#r401=}; [ "$r401" -eq "$want" ] || ok=0 ;;
            keyless=*) want=${check#keyless=}; [ "$keyless" -eq "$want" ] || ok=0 ;;
            notice) case $message in "Open this page from OrcaSlicer"*) ;; *) ok=0 ;; esac ;;
            nonotice) case $message in "Open this page from OrcaSlicer"*) ok=0 ;; esac ;;
            camoff) [ "$camnote" = "Camera unavailable" ] || ok=0 ;;
            only-known) [ "$unknown" -eq 0 ] || ok=0 ;;
            *) echo "unknown check $check" >> "$log"; ok=0 ;;
        esac
    done
    echo "$name: api=$api r401=$r401 keyless=$keyless other=$unknown message='$message'" \
        "camnote='$camnote' expect: $* -> $([ $ok = 1 ] && echo OK || echo FAIL)" >> "$log"
    [ $ok = 1 ] || bad=$((bad + 1))
}

# A plain browser: no wrapper, so not one API call.
case_run plain-browser 15000 '{"inject": "none"}' api=0 notice only-known
# OrcaSlicer: a keyless first load, then its reload with the wrapper.
case_run orca-flow 15000 '{"inject": "orca_flow"}' "api>=3" r401=0 keyless=0 nonotice only-known
# The wrapper before the page's script, and one that comes a second after load.
case_run early-wrapper 15000 '{"inject": "early", "job": "idle"}' "api>=3" r401=0 nonotice
case_run late-wrapper 15000 '{"inject": "late", "late_ms": 1000}' "api>=3" r401=0 nonotice
# Switching from a printer with another key: its wrapper is still there on the first load.
case_run stale-wrapper 15000 '{"inject": "stale_flow"}' "api>=3" r401=0 keyless=0 nonotice
# A wrong key: one refused call, then nothing.
case_run wrong-key 20000 '{"inject": "early_bad"}' api=1 r401=1 notice camoff
# Camera addresses the page must not load.
n=0
for url in '/api/camera_proxy_stream/../states' '/api/camera_proxy_stream/%2E%2e/states' \
        '/api/camera_proxy_stream/a\\b' '/api/camera_proxy_stream/a\tb' \
        '/api/camera_proxy_stream/a b' '//evil.example/x' '/api/states'; do
    n=$((n + 1))
    case_run "bad-camera-$n" 8000 "{\"inject\": \"early\", \"camera\": \"$url\"}" camoff only-known r401=0
done

echo "done, $bad failed" >> "$log"
echo "$bad" > "$out/page_check.rc"
[ "$bad" -eq 0 ]
