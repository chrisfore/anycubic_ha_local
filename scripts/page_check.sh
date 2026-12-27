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
# Cases running at once, each with a stub, a port and a browser of its own.
slots="${PAGE_CHECK_SLOTS:-3}"
notice_text="Open this page from OrcaSlicer's Device tab, with the API key set, or add #key= and a Home Assistant token to the Device UI address."
rm -f "$out"/case-*.res
started=0

# case <name> <budget ms> '<stub json>' <check...>; checks: api=N api>=N r401=N keyless=N
# notice (the "Open this page…" text shown) nonotice camoff (the camera box says Camera
# unavailable) only-known (nothing asked outside the page, its API and the camera proxy)
# ace=N (ACE cards shown) dashed=N (slots with the empty dot) styled=N (slot dots given a
# color) lighton lightoff (the light switch shown, its state on aria-pressed, its text only
# "Light") lighthidden text=<s> notext=<s> (on the page, or not)
# posted=<s> (in the POST bodies the stub logged) noposts posts=N msg=<s> (the message
# bar's text) keyis=<k> (every API request carried key k, and there was one) nohash (the
# stub's probe saw the page's address, with no fragment left) notindom=<s> (not anywhere
# in the page as dumped, script and attributes included; the stub's probe div left out) lastkey=<k> (the last API request
# carried key k) hashkept (the probe saw the address still ending in the #key= fragment the
# case opened it with) loads=N (times the page itself was loaded)
# A case run as suffix='#key=...' case_run ... opens the page with that fragment.
# Every case but those named motion-* asks for reduced motion: the drawing is then made once
# per change, not 30 times a second.
suffix=""
case_run() {
    while [ "$(jobs -rp | wc -l)" -ge "$slots" ]; do wait -n; done
    case_one "$port" "$@" &
    port=$((port + 1))
    started=$((started + 1))
}
case_one() {
    local port=$1 name=$2 budget=$3 cfg=$4
    shift 4
    local motion=--force-prefers-reduced-motion
    case $name in motion-*) motion=--disable-gpu ;; esac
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
    : > "$req.posts"
    # Browsers that share a profile wait for each other.
    local profile
    profile=$(mktemp -d "${TMPDIR:-/tmp}/page-check-XXXXXX")
    timeout 240 "$chromium" --headless --no-sandbox --disable-gpu $motion \
        --user-data-dir="$profile" \
        --virtual-time-budget="$budget" --dump-dom \
        "http://127.0.0.1:$port/api/anycubic/octoprint/SER-1$suffix" > "$dom" 2> /dev/null
    kill "$pid"
    wait "$pid" 2> /dev/null
    rm -rf "$profile"

    local api r401 keyless unknown message camnote
    api=$(grep -c ' /api/anycubic/octoprint/SER-1/api/' "$req")
    r401=$(grep -c ' 401$' "$req")
    keyless=$(grep ' /api/anycubic/octoprint/SER-1/api/' "$req" | grep -c ' - [0-9]*$')
    unknown=$(grep -v -e ' /api/anycubic/octoprint/SER-1' -e ' /api/camera_proxy_stream/camera.stub ' \
        -e ' /favicon.ico ' "$req" | grep -c .)
    local keys address
    keys=$(grep ' /api/anycubic/octoprint/SER-1/api/' "$req" | awk '{print $3}' | sort -u | tr '\n' ' ')
    local lastkey
    lastkey=$(grep ' /api/anycubic/octoprint/SER-1/api/' "$req" | tail -1 | awk '{print $3}')
    address=$(grep -o 'id="stub-address"[^>]*>[^<]*' "$dom" | sed 's/.*>//')
    message=$(grep -o 'id="message"[^>]*>[^<]*' "$dom" | sed 's/.*>//')
    camnote=$(grep -o 'id="camnote"[^>]*>[^<]*' "$dom" | sed 's/.*>//')
    # The page as shown: without its script and style, which hold every label as source.
    "$python" -I -c 'import re, sys; d = open(sys.argv[1], encoding="utf-8").read(); sys.stdout.write(re.sub(r"<(script|style)\b.*?</\1>", "", d, flags=re.S))' \
        "$dom" > "$dom.shown"
    local ace dashed styled lamp posts
    ace=$(grep -o 'class="card ace"' "$dom" | wc -l)
    dashed=$(grep -o 'class="sw none"' "$dom" | wc -l)
    styled=$(grep -o 'class="sw" style="background-color' "$dom" | wc -l)
    # The light button's opening tag, and its text with the tags taken out.
    lamp=$(grep -o '<button[^>]*id="light"[^>]*>' "$dom")
    local lamptext
    lamptext=$("$python" -I -c 'import re, sys; d = open(sys.argv[1], encoding="utf-8").read(); m = re.search(r"<button[^>]*id=\"light\"[^>]*>(.*?)</button>", d, flags=re.S); sys.stdout.write(re.sub(r"<[^>]*>", "", m.group(1)).strip() if m else "")' \
        "$dom.shown")
    posts=$(wc -l < "$req.posts")
    local ok=1 check want
    for check in "$@"; do
        case $check in
            api=*) want=${check#api=}; [ "$api" -eq "$want" ] || ok=0 ;;
            api\>=*) want=${check#api>=}; [ "$api" -ge "$want" ] || ok=0 ;;
            r401=*) want=${check#r401=}; [ "$r401" -eq "$want" ] || ok=0 ;;
            keyless=*) want=${check#keyless=}; [ "$keyless" -eq "$want" ] || ok=0 ;;
            notice) [ "$message" = "$notice_text" ] || ok=0 ;;
            keyis=*) [ "$keys" = "${check#keyis=} " ] || ok=0 ;;
            lastkey=*) [ "$lastkey" = "${check#lastkey=}" ] || ok=0 ;;
            hashkept) case $address in *"$suffix") ;; *) ok=0 ;; esac
                [ -n "$address" ] || ok=0 ;;
            loads=*) [ "$(grep -c '^GET /api/anycubic/octoprint/SER-1 ' "$req")" -eq "${check#loads=}" ] || ok=0 ;;
            nohash) case $address in "http://127.0.0.1:$port/api/anycubic/octoprint/SER-1") ;;
                    *) ok=0 ;; esac ;;
            notindom=*) sed 's/<div id="stub-address">[^<]*<\/div>//' "$dom" \
                    | grep -qF -- "${check#notindom=}" && ok=0 ;;
            nonotice) case $message in "Open this page from OrcaSlicer"*) ok=0 ;; esac ;;
            camoff) [ "$camnote" = "Camera unavailable" ] || ok=0 ;;
            only-known) [ "$unknown" -eq 0 ] || ok=0 ;;
            ace=*) [ "$ace" -eq "${check#ace=}" ] || ok=0 ;;
            dashed=*) [ "$dashed" -eq "${check#dashed=}" ] || ok=0 ;;
            styled=*) [ "$styled" -eq "${check#styled=}" ] || ok=0 ;;
            lighton|lightoff)
                want=true; [ "$check" = lightoff ] && want=false
                case $lamp in *"aria-pressed=\"$want\""*) ;; *) ok=0 ;; esac
                case $lamp in *'aria-label="Light"'*) ;; *) ok=0 ;; esac
                case $lamp in *hidden*) ok=0 ;; esac
                [ "$lamptext" = Light ] || ok=0 ;;
            lighthidden) case $lamp in *hidden*) ;; *) ok=0 ;; esac ;;
            text=*) grep -qF -- "${check#text=}" "$dom.shown" || ok=0 ;;
            notext=*) grep -qF -- "${check#notext=}" "$dom.shown" && ok=0 ;;
            posted=*) grep -qF -- "${check#posted=}" "$req.posts" || ok=0 ;;
            noposts) [ "$posts" -eq 0 ] || ok=0 ;;
            posts=*) [ "$posts" -eq "${check#posts=}" ] || ok=0 ;;
            msg=*) [ "$message" = "${check#msg=}" ] || ok=0 ;;
            *) echo "unknown check $check" >&2; ok=0 ;;
        esac
    done
    echo "$name: api=$api r401=$r401 keyless=$keyless keys='$keys' address='$address'" \
        "other=$unknown message='$message'" \
        "camnote='$camnote' ace=$ace dashed=$dashed styled=$styled posts=$posts" \
        "light='$lamp' lighttext='$lamptext' expect: $* -> $([ $ok = 1 ] && echo OK || echo FAIL)" > "$out/case-$name.res"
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

# The ACE card and the light.
case_run ace-ready 12000 '{"inject": "early"}' ace=1 dashed=1 styled=3 lighton r401=0 \
    'notext=Light on' 'notext=Light off' \
    'text=28% humidity · 31° · not drying' text=LOADED 'text=Start drying' \
    'text=60°' 'text=>2 h</button>' 'text=>8 h</button>' 'text=h:mm' 'text=aria-label="Auto Feed" aria-pressed="true"' 'text=<span class="step"><button' \
    noposts only-known
case_run ace-drying 12000 '{"inject": "early", "ace": "drying", "light": "off"}' ace=1 \
    lightoff 'notext=Light on' 'notext=Light off' 'text=drying, 3 h 20 min left' \
    'text=Stop drying' 'text=60°' r401=0 'text=>Add time</button>' \
    'text=>+30 min</button>' 'text=>+1 h</button>' 'text=>+2 h</button>' \
    'text=<span class="step" hidden="">'
case_run ace-none 12000 '{"inject": "early", "ace": "none", "light": "none"}' ace=0 \
    lighthidden r401=0 nonotice
case_run ace-badcolor 12000 '{"inject": "early", "ace": "badcolor"}' ace=1 dashed=4 styled=0 \
    only-known
# The buttons, clicked: light off, temperature up, a time typed, start drying, auto-feed off.
case_run ace-clicks 16000 '{"inject": "early", "click": ["#light",
    "#aces .step:nth-child(4) button:last-child", "#aces .typed input=>1:35",
    "#aces button.small", "#aces button.switch"]}' r401=0 keyless=0 lightoff \
    'posted=/light {"on": false}' 'notext=Light on' 'notext=Light off' \
    'posted=/ace/drying {"action": "start", "box": 0, "minutes": 95, "temp": 65}' \
    'posted=/ace/auto_feed {"box": 0, "on": false}' 'text=Stop drying' \
    'text=aria-label="Auto Feed" aria-pressed="false"' only-known
# The light switch from off: a click asks for on, and the switch shows on after the POST.
case_run light-click-on 12000 '{"inject": "early", "light": "off", "click": ["#light"]}' \
    'posted=/light {"on": true}' posts=1 lighton 'notext=Light on' 'notext=Light off' r401=0
case_run ace-stop-drying 12000 '{"inject": "early", "ace": "drying", "click": ["#aces button.small"]}' \
    'posted=/ace/drying {"action": "stop", "box": 0}' 'text=Start drying' r401=0
# The set times: before a start they fill in the box, while the dryer runs they are added at once.
case_run dry-preset-start 12000 '{"inject": "early", "click": ["#aces .three button:nth-child(3)",
    "#aces button.small"]}' posts=1 r401=0 'text=drying, 8 h 0 min left' \
    'posted=/ace/drying {"action": "start", "box": 0, "minutes": 480, "temp": 60}'
case_run dry-untouched-start 12000 '{"inject": "early", "click": ["#aces button.small"]}' posts=1 \
    'posted=/ace/drying {"action": "start", "box": 0, "minutes": 360, "temp": 60}'
case_run dry-preset-add 12000 '{"inject": "early", "ace": "drying",
    "click": ["#aces .three button:nth-child(1)"]}' posts=1 r401=0 'text=drying, 3 h 50 min left' \
    'posted=/ace/drying {"action": "add", "box": 0, "minutes": 30}'
case_run dry-typed-add 14000 '{"inject": "early", "ace": "drying", "click": ["#aces .typed input=>45",
    "#aces .three button:nth-child(6)"]}' posts=1 'text=drying, 4 h 5 min left' \
    'posted=/ace/drying {"action": "add", "box": 0, "minutes": 45}'
case_run dry-typed-wrong 9000 '{"inject": "early", "ace": "drying", "click": ["#aces .typed input=>13:00",
    "#aces .three button:nth-child(6)"]}' noposts 'msg=Type a time from 0:01 to 12:00, such as 1:30.'
# Enter starts the dryer; still held down, it adds nothing.
case_run dry-enter-held 13000 '{"inject": "early", "click": ["#aces .typed input=>1:35",
    "#aces .typed input=>!enter", "#aces .typed input=>!held", "#aces .typed input=>!held",
    "#aces .typed input=>!held", "#aces .typed input=>!held"]}' posts=1 'text=Stop drying' \
    'posted=/ace/drying {"action": "start", "box": 0, "minutes": 95, "temp": 60}'
# Adding time takes the printer some seconds: sent once, and Stop works meanwhile.
case_run dry-add-slow 9500 '{"inject": "early", "ace": "drying", "post_delay_ms": 6000,
    "click": ["#aces .three button:nth-child(1)", "#aces .three button:nth-child(2)", "#stop",
    "#stop-yes"]}' posts=2 'text=adding time' 'posted="command": "cancel"' 'text=>Stop drying</button>' \
    'posted=/ace/drying {"action": "add", "box": 0, "minutes": 30}'
# A start or a stop of the dryer can wait for it too: sent once, and Stop works meanwhile.
case_run dry-start-slow 9500 '{"inject": "early", "post_delay_ms": 6000,
    "click": ["#aces button.small", "#aces button.small", "#stop", "#stop-yes"]}' posts=2 \
    'posted="command": "cancel"' 'posted=/ace/drying {"action": "start", "box": 0, "minutes": 360, "temp": 60}'
# A refused button: its reason stays on screen (clicked at 6 s, read at 9 s).
case_run button-403 9000 '{"inject": "early", "post403": true, "click": ["#light"]}' \
    'msg=Only an administrator can control the printer.' posts=1 r401=0
# One request at a time: the first answer is held 3 s while four more clicks come.
case_run one-at-a-time 12000 '{"inject": "early", "post_delay_ms": 3000, "click": ["#light",
    "#light", "#aces button.switch", "#aces button.small", "#pause"]}' posts=1 r401=0
# A button refused with 401: the notice, and nothing more.
case_run button-401 16000 '{"inject": "early", "post401": true, "click": ["#light"]}' \
    r401=1 notice ace=0 lighthidden camoff

# A Home Assistant token in the address's fragment (#key=), for OrcaSlicer with Moonraker:
# no wrapper, so the page sends the token itself. A valid fragment stays in the address, so
# OrcaSlicer's reload keeps it; one that is not a token is taken out.
frag=frag-token-0123456789abcdef
suffix="#key=$frag" case_run fragment-only 12000 '{"inject": "none", "probe": true,
    "click": ["#light"]}' "api>=3" r401=0 keyless=0 "keyis=$frag" hashkept nonotice \
    "notindom=$frag" 'posted=/light {"on": false}' posts=1 only-known
# OrcaSlicer's reload(): the page loads again from the address it has, and still works.
suffix="#key=$frag" case_run fragment-reload 16000 '{"inject": "none", "probe": true,
    "reload_ms": 3000}' loads=2 "api>=4" r401=0 keyless=0 "keyis=$frag" lastkey=$frag \
    hashkept nonotice only-known
# No wrapper is coming, so no settle wait: requests within the first second.
suffix="#key=$frag" case_run fragment-at-once 1000 '{"inject": "none"}' "api>=1" r401=0 \
    "keyis=$frag"
# A valid fragment wins over any wrapper: its calls go by XMLHttpRequest, which a fetch
# wrapper cannot touch.
suffix="#key=$frag" case_run fragment-and-wrapper 12000 '{"inject": "early", "probe": true,
    "click": ["#light"]}' "api>=3" r401=0 "keyis=$frag" hashkept nonotice "notindom=$frag" \
    posts=1 only-known
# A wrapper that comes after the page started does not take over.
suffix="#key=$frag" case_run fragment-then-wrapper 12000 '{"inject": "late", "late_ms": 1000}' \
    "api>=3" r401=0 keyless=0 "keyis=$frag" "lastkey=$frag" nonotice only-known
# A wrapper left from another printer (another key), which OrcaSlicer never replaces when this
# printer's API key is empty: the fragment's token still goes, and no 401.
suffix="#key=$frag" case_run fragment-leftover-wrapper 12000 '{"inject": "early_bad",
    "probe": true}' "api>=3" r401=0 keyless=0 "keyis=$frag" hashkept nonotice only-known
# A Moonraker key left in OrcaSlicer's API key field: its wrapper comes with the reload.
suffix="#key=$frag" case_run fragment-moon-flow 15000 '{"inject": "moon_flow", "probe": true}' \
    loads=2 "api>=4" r401=0 keyless=0 "keyis=$frag" "lastkey=$frag" hashkept nonotice \
    only-known
# The buttons with the fragment's token: a refusal's text, and a 401 that stops the page.
suffix="#key=$frag" case_run fragment-button-403 9000 '{"inject": "none", "post403": true,
    "click": ["#light"]}' 'msg=Only an administrator can control the printer.' posts=1 r401=0 \
    "keyis=$frag"
suffix="#key=$frag" case_run fragment-button-401 16000 '{"inject": "none", "post401": true,
    "click": ["#light"]}' r401=1 notice ace=0 lighthidden camoff
suffix="#key=$frag" case_run fragment-and-orca-flow 15000 '{"inject": "orca_flow"}' \
    "api>=3" r401=0 keyless=0 "keyis=$frag" nonotice only-known
# Fragments that are not a token: nothing asked, the notice, and a #key= still removed.
suffix='#key=<script>' case_run fragment-bad-script 15000 '{"inject": "none", "probe": true}' \
    api=0 notice nohash only-known
suffix='#key=' case_run fragment-empty 15000 '{"inject": "none", "probe": true}' \
    api=0 notice nohash only-known
suffix='#key=short' case_run fragment-short 15000 '{"inject": "none", "probe": true}' \
    api=0 notice nohash only-known
suffix='#other=x' case_run fragment-other 15000 '{"inject": "none"}' api=0 notice only-known
# A wrong token: one refused call, then nothing.
suffix='#key=wrong-token-0123456789abcd' case_run fragment-wrong 20000 \
    '{"inject": "none", "probe": true}' api=1 r401=1 notice camoff hashkept \
    notindom=wrong-token

# The print speed: the switch moves when the printer says so, not on the click.
case_run speed-click 12000 '{"inject": "early", "click": ["#speed-sport"]}' posts=1 r401=0 \
    'posted=/speed {"mode": "sport"}' 'text=class="capsule sport"' 'notext=Waiting for the printer' \
    'text=130%' nonotice only-known
case_run speed-slow 7500 '{"inject": "early", "speed": "slow", "click": ["#speed-sport"]}' posts=1 \
    'text=class="capsule standard"' 'text=Waiting for the printer'
case_run speed-slow-done 16000 '{"inject": "early", "speed": "slow", "click": ["#speed-sport"]}' posts=1 \
    'text=class="capsule sport"' 'notext=Waiting for the printer' msg=
# A printer that ignores the change: said so, and the switch still where the printer is. One
# change at a time meanwhile.
case_run speed-stuck 19000 '{"inject": "early", "speed": "stuck", "click": ["#speed-sport",
    "#speed-silent"]}' posts=1 'text=class="capsule standard"' 'notext=Waiting for the printer' \
    'msg=The printer has not confirmed the new speed.'
case_run speed-same 12000 '{"inject": "early", "click": ["#speed-standard"]}' noposts
case_run speed-idle 12000 '{"inject": "early", "job": "idle", "click": ["#speed-sport"]}' noposts \
    'notext=Available during a print' 'notext=No print running'
case_run speed-nopercent 12000 '{"inject": "early", "speed": "nopercent"}' 'notext=130%' text=Sport
case_run speed-none 12000 '{"inject": "early", "speed": "none"}' 'text=id="speed" hidden=""' \
    'notext=Available during a print</p><p' r401=0
case_run speed-403 9000 '{"inject": "early", "post403": true, "click": ["#speed-sport"]}' \
    'msg=Only an administrator can control the printer.' 'text=class="capsule standard"' \
    'notext=Waiting for the printer' posts=1

# The three looks.
case_run look-first 12000 '{"inject": "early"}' 'text=<body class="mountain">' noposts
case_run look-kept 12000 '{"inject": "early", "look": "dials"}' 'text=<body class="dials">' noposts
case_run look-click 12000 '{"inject": "early", "click": ["#look-dials"]}' posts=1 \
    'posted=/look {"look": "dials"}' 'text=<body class="dials">' r401=0
case_run look-basic 12000 '{"inject": "early", "click": ["#look-basic", "#speed-sport", "#zoom"]}' posts=2 \
    'posted=/look {"look": "basic"}' 'posted=/speed {"mode": "sport"}' 'text=class="capsule sport"' \
    'text=<body class="basic big">' 'text=<progress id="bar"' r401=0
case_run look-403 9000 '{"inject": "early", "post403": true, "click": ["#look-dials"]}' \
    'msg=Only an administrator can control the printer.' 'text=<body class="mountain">'
# No status from the first poll on: the default look, not a page whose buttons cannot be seen.
case_run look-no-status 12000 '{"inject": "early", "status500": true}' \
    'text=<body class="mountain">' noposts r401=0
# With the drawing moving, and in a browser that cannot draw: the buttons work all the same.
case_run motion-mountain 8000 '{"inject": "early", "click": ["#light"]}' \
    'text=<body class="mountain">' posts=1 lightoff
case_run motion-dials 8000 '{"inject": "early", "look": "dials", "click": ["#light"]}' \
    'text=<body class="dials">' posts=1 lightoff
case_run no-canvas 12000 '{"inject": "early", "nocanvas": true, "click": ["#light"]}' \
    'text=<body class="flat mountain">' 'text=id="percent">42%' posts=1 lightoff

# The video: a click opens it large, Escape or a click closes it, and a window of its own gets
# the same guarded address.
case_run video-large 9000 '{"inject": "early", "click": ["#zoom"]}' 'text=<body class="mountain big">' \
    noposts
case_run video-closed 9000 '{"inject": "early", "click": ["#zoom", "#zoom"]}' \
    'text=<body class="mountain">'
case_run video-window 9000 '{"inject": "early", "opened": true, "click": ["#zoom", "#viewer-window"]}' \
    'text=/api/camera_proxy_stream/camera.stub?token=stub _blank noopener,width=1280,height=760' \
    'text=<body class="mountain">' only-known
case_run video-none 9000 '{"inject": "early", "camera": "/api/states", "click": ["#zoom"]}' camoff \
    'text=<body class="mountain">' only-known

wait
cat "$out"/case-*.res >> "$log"
# A case that wrote no line counts as failed.
good=$(grep -l -- '-> OK$' "$out"/case-*.res | wc -l)
bad=$((started - good))
echo "done, $bad failed of $started" >> "$log"
echo "$bad" > "$out/page_check.rc"
[ "$bad" -eq 0 ]
