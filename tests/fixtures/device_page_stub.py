"""A stand-in server for the printer page, for scripts/page_check.sh (Chromium headless).

python device_page_stub.py <port> <request log> '<json config>'

Serves custom_components/anycubic/device_page.html from this checkout with canned answers.
The good key is "good-key": any API call without it answers 401, as Home Assistant does
(and counts as a failed login). Each request is logged as "METHOD path key status".

Config keys:
  inject  how a fetch wrapper (OrcaSlicer's, verbatim but for the key) reaches the page:
          none (a plain browser), early (before the page's script, as on OrcaSlicer's
          reload), late (late_ms after load), early_bad (a wrong key), orca_flow (a keyless
          first load, then a reload with the wrapper), stale_flow (an earlier printer's
          wrapper on the first load, then the reload with this one's), moon_flow (a
          keyless first load, then a reload with a wrapper holding a Moonraker key, as
          when OrcaSlicer's API key field holds one)
  job     printing, paused or idle
  camera  the address the camera route gives (default: a camera proxy address)
  ace     the ACE unit the status route reports: ready (default), drying, none, badcolor
          (slot colors the page must not use)
  light   the chamber light: on (default), off, none (a printer without one)
  speed   what the status says of the print speed: standard (default), stuck (the printer
          never takes a change), slow (it shows it
          six status answers later), nopercent (a model
          whose modes were not measured), none (no speed in the status at all)
  look    the look the status names: mountain (default), dials or basic
  status500  the status route answers 500, the others as usual
  post401 the light, speed, drying and auto-feed routes answer 401
  post403 they answer 403 with the API's text for a user who is not an administrator
  post_delay_ms  the page gets each POST answer this many milliseconds late. Held in the
          page (a fetch wrapper on the page's timers), not by the server: headless
          Chromium's virtual time stands still while a request is open, so a server-side
          delay would also hold back the clicks meant to land during it.
  nocanvas  the browser cannot draw (getContext gives nothing)
  opened  a window the page opens is not opened: its address and options are written into a
          div#stub-opened
  probe   two seconds after load, the page's address is written into a div#stub-address,
          so the check can see that a #key= fragment was taken out of it
  reload_ms  on the first load only, the page reloads itself this long after load, as
          OrcaSlicer's reload() does (the address as it is then, fragment included)
  A Home Assistant token may also come in the address's fragment (#key=, set by the check):
  FRAGMENT is a second good key, as a token of another administrator would be.
  click   CSS selectors the page clicks, one every 700 ms from click_ms (default 6000)
          after load, as a user would ("<selector>=><text>" types the text, "=>!enter" presses
          Enter, "=>!held" repeats it). Each POST body is logged to <request
          log>.posts as "path json"; the light, speed, drying and auto-feed routes change what
          status reports.
"""
import importlib.util
import json
import sys
from pathlib import Path

from aiohttp import web

PORT, LOG, CFG = int(sys.argv[1]), Path(sys.argv[2]), json.loads(sys.argv[3])
NONCE = "c3R1Ym5vbmNlLTEyMzQ1Ng"
# The page and its policy, made by the integration's own code (it imports no Home Assistant).
_spec = importlib.util.spec_from_file_location("device_page", Path(__file__).resolve(
    ).parents[2] / "custom_components/anycubic/device_page.py")
_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_module)
PAGE, CSP = _module.page(NONCE), _module.policy(NONCE)
GOOD = "good-key"
FRAGMENT = "frag-token-0123456789abcdef"
BASE = "/api/anycubic/octoprint"
CAMERA = "/api/camera_proxy_stream/camera.stub?token=stub"
FRAME = (b'<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="720">'
         b'<rect width="1280" height="720" fill="#3b4148"/>'
         b'<circle cx="640" cy="380" r="140" fill="#596069"/></svg>')
loads = {"count": 0}
POSTS = Path(str(LOG) + ".posts")
STATE = {"light": CFG.get("light", "on"), "ace": CFG.get("ace", "ready"), "auto_feed": True,
         "speed": "standard", "speed_next": None, "left": 200,
         "look": CFG.get("look", "mountain")}


def orca(key: str) -> str:
    """OrcaSlicer's PrinterWebView::SendAPIKey script, but for the key."""
    return ("if (window.fetch) { const originalFetch = window.fetch;"
            " window.fetch = function(input, init = {}) { init.headers = init.headers || {};"
            f" init.headers['X-API-Key'] = '{key}'; return originalFetch(input, init); }}; }}")


RELOAD = "window.addEventListener('load', function () { window.location.reload(); });"


def tag(js: str) -> str:
    return f'<script nonce="{NONCE}">{js}</script>'


def log(request: web.Request, status: int) -> None:
    with LOG.open("a") as out:
        out.write(f"{request.method} {request.path} {request.headers.get('X-API-Key', '-')} "
                  f"{status}\n")


async def page(request: web.Request) -> web.Response:
    loads["count"] += 1
    first = loads["count"] == 1
    inject = CFG.get("inject", "none")
    head = tail = ""
    if inject == "early":
        head = tag(orca(GOOD))
    elif inject == "early_bad":
        head = tag(orca("bad-key"))
    elif inject == "late":
        late_ms = int(CFG.get("late_ms", 1000))
        tail = tag("window.setTimeout(function () {" + orca(GOOD) + f"}}, {late_ms});")
    elif inject == "orca_flow":
        head = tag(RELOAD) if first else tag(orca(GOOD))
    elif inject == "moon_flow":
        head = tag(RELOAD) if first else tag(orca("moonraker-key"))
    elif inject == "stale_flow":
        head = tag(orca("old-key") + RELOAD) if first else tag(orca(GOOD))
    if CFG.get("post_delay_ms"):
        tail += tag("(function () { var inner = window.fetch; window.fetch = function (input,"
                    " init) { var answer = inner(input, init); if (!(init && init.method ==="
                    " 'POST')) { return answer; } return answer.then(function (resp) { return"
                    " new Promise(function (done) { window.setTimeout(function () {"
                    f" done(resp); }}, {int(CFG['post_delay_ms'])}); }}); }}); }}; }}());")
    if CFG.get("reload_ms") and first:
        tail += tag("window.addEventListener('load', function () { window.setTimeout(function () {"
                    f" window.location.reload(); }}, {int(CFG['reload_ms'])}); }});")
    if CFG.get("probe"):
        tail += tag("window.addEventListener('load', function () { window.setTimeout(function () {"
                    " var d = document.createElement('div'); d.id = 'stub-address';"
                    " d.textContent = window.location.href; document.body.appendChild(d);"
                    " }, 2000); });")
    if CFG.get("nocanvas"):
        head += tag("HTMLCanvasElement.prototype.getContext = function () { return null; };")
    if CFG.get("opened"):
        head += tag("window.open = function (url, name, options) { var d = document.createElement("
                    "'div'); d.id = 'stub-opened'; d.textContent = [url, name, options].join(' ');"
                    " document.body.appendChild(d); return null; };")
    html = PAGE.replace("<head>", "<head>" + head, 1)
    if CFG.get("click"):
        tail += tag("window.addEventListener('load', function () { var list = "
                    + json.dumps(CFG["click"]) + "; var i = 0; window.setTimeout(function next() {"
                    " var part = list[i].split('=>'), node = document.querySelector(part[0]);"
                    " if (node && /^!(enter|held)$/.test(part[1])) { node.dispatchEvent(new KeyboardEvent("
                    "'keydown', { key: 'Enter', repeat: part[1] === '!held', bubbles: true })); }"
                    " else if (node && part.length > 1) { node.value = part[1];"
                    " ['input', 'change'].forEach(function (name) {"
                    " node.dispatchEvent(new Event(name, { bubbles: true })); }); }"
                    " else if (node) { node.click(); }"
                    " i += 1; if (i < list.length) { window.setTimeout(next, 700); } }, "
                    + str(int(CFG.get("click_ms", 6000))) + "); });")
    html = html.replace("</body>", tail + "</body>", 1)
    log(request, 200)
    return web.Response(text=html, content_type="text/html",
                        headers={"Content-Security-Policy": CSP, "Cache-Control": "no-store"})


def refused(request: web.Request) -> web.Response | None:
    if request.headers.get("X-API-Key") not in (GOOD, FRAGMENT):
        log(request, 401)
        return web.Response(status=401,
                            text="The API key must be a Home Assistant access token.")
    log(request, 200)
    return None


async def job(request: web.Request) -> web.Response:
    if (answer := refused(request)) is not None:
        return answer
    if CFG.get("job", "printing") != "idle":
        return web.json_response({
            "job": {"file": {"name": "bracket_v3_PLA_0.2mm.gcode",
                             "display": "bracket_v3_PLA_0.2mm.gcode"}},
            "progress": {"completion": 42.0, "printTime": 3120, "printTimeLeft": 4320},
            "state": CFG.get("job", "printing").capitalize(),
            "anycubic": {"name": "Anycubic Kobra S1 Max", "layer": 61, "layers": 145,
                         "elapsed_minutes": 52, "left_minutes": 72}})
    return web.json_response({
        "job": {"file": {"name": None, "display": None}}, "progress": {"completion": None},
        "state": "Operational",
        "anycubic": {"name": "Anycubic Kobra S1 Max", "layer": None, "layers": None,
                     "elapsed_minutes": None, "left_minutes": None}})


async def printer(request: web.Request) -> web.Response:
    if (answer := refused(request)) is not None:
        return answer
    hot = CFG.get("job", "printing") != "idle"
    return web.json_response({"temperature": {
        "tool0": {"actual": 210 if hot else 24, "target": 210 if hot else 0},
        "bed": {"actual": 60 if hot else 23, "target": 60 if hot else 0},
        "chamber": {"actual": 34 if hot else 22, "target": 0}}})


async def camera(request: web.Request) -> web.Response:
    if (answer := refused(request)) is not None:
        return answer
    return web.json_response({"url": CFG.get("camera", CAMERA), "source": "Rinkhals camera"})


def _slots(colors) -> list:
    materials = ("PLA", "PETG", "PLA", None)
    remaining = (72, 40, 95, None)
    return [{"index": i, "material": materials[i], "color": colors[i],
             "remaining": remaining[i], "loaded": materials[i] is not None}
            for i in range(4)]


def _status() -> dict:
    light = STATE["light"]
    doc = {"look": STATE["look"], "light": {"available": light != "none",
                     "on": None if light == "none" else light == "on"}, "ace": []}
    kind = CFG.get("speed", "standard")
    if STATE["speed_next"] and kind != "stuck":
        # Counted in answers, not seconds: the check's browser runs on virtual time.
        if STATE["speed_next"][1] == 0:
            STATE["speed"], STATE["speed_next"] = STATE["speed_next"][0], None
        else:
            STATE["speed_next"][1] -= 1
    if kind != "none":
        doc["speed"] = {"mode": STATE["speed"],
                        "available": CFG.get("job", "printing") != "idle",
                        "percent": None if kind == "nopercent" else
                        {"silent": 50, "standard": 100, "sport": 130}}
    kind = STATE["ace"]
    if kind == "none":
        return doc
    colors = ["#f2f2f2", "#1d1d1d", "#d64545", None]
    if kind == "badcolor":
        colors = ["red", "#12345", "#d64545;background:url(/x)", "javascript:x"]
    drying = kind == "drying"
    doc["ace"] = [{
        "id": 0, "name": "ACE 2", "humidity": 28 if not drying else 19, "temp": 31 if not drying
        else 54, "drying": {"active": drying, "target": 50 if drying else 0,
                            "remaining_minutes": STATE["left"] if drying else 0,
                            "set_temp": 60, "set_hours": 6},
        "auto_feed": STATE["auto_feed"], "loaded_slot": 0, "slots": _slots(colors)}]
    return doc


async def status(request: web.Request) -> web.Response:
    if (answer := refused(request)) is not None:
        return answer
    if CFG.get("status500"):
        return web.Response(status=500)
    return web.json_response(_status())


async def button(request: web.Request) -> web.Response:
    if CFG.get("post401"):
        # The key revoked between a poll and a button press.
        log(request, 401)
        return web.Response(status=401, text="The API key must be a Home Assistant access token.")
    if (answer := refused(request)) is not None:
        return answer
    body = await request.json()
    with POSTS.open("a") as out:
        out.write(f"{request.path} {json.dumps(body, sort_keys=True)}\n")
    if CFG.get("post403"):
        return web.Response(status=403, text="Only an administrator can control the printer.")
    # The printer's own path starts with /api/anycubic too: the last one is the route.
    route = request.path.rsplit("/api/anycubic/", 1)[1]
    if route == "light":
        STATE["light"] = "on" if body.get("on") else "off"
    elif route == "look":
        STATE["look"] = body.get("look")
    elif route == "speed":
        STATE["speed_next"] = [body.get("mode"), 6 if CFG.get("speed") == "slow" else 0]
    elif route == "ace/drying":
        if body.get("action") == "add":
            STATE["left"] += body["minutes"]
        else:
            STATE["ace"] = "drying" if body.get("action") == "start" else "ready"
            STATE["left"] = body.get("minutes", 0)
    elif route == "ace/auto_feed":
        STATE["auto_feed"] = bool(body.get("on"))
    return web.Response(status=204)


async def job_post(request: web.Request) -> web.Response:
    if (answer := refused(request)) is not None:
        return answer
    with POSTS.open("a") as out:
        out.write(f"{request.path} {json.dumps(await request.json(), sort_keys=True)}\n")
    return web.Response(status=204)


async def anything(request: web.Request) -> web.Response:
    """Every other path: the camera frame at the proxy address, 404 elsewhere."""
    if request.path == CAMERA.split("?")[0]:
        log(request, 200)
        return web.Response(body=FRAME, content_type="image/svg+xml")
    log(request, 404)
    return web.Response(status=404)


app = web.Application()
for base in (BASE, BASE + "/{printer}"):
    app.router.add_get(base, page)
    app.router.add_get(base + "/api/job", job)
    app.router.add_get(base + "/api/printer", printer)
    app.router.add_get(base + "/api/anycubic/camera", camera)
    app.router.add_get(base + "/api/anycubic/status", status)
    app.router.add_post(base + "/api/job", job_post)
    for route in ("light", "look", "speed", "ace/drying", "ace/auto_feed"):
        app.router.add_post(base + "/api/anycubic/" + route, button)
app.router.add_route("*", "/{tail:.*}", anything)
web.run_app(app, host="127.0.0.1", port=PORT, print=None)
