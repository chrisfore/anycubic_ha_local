"""A stand-in dashboard for the card, for scripts/card_check.sh (Chromium headless).

python card_stub.py <port> [checks.js]

Serves a page with the card as the integration serves it (card.py's own text) and the checks
that run in it (card_checks.js, which plays Home Assistant), or any other script next to it.
"""
import sys
from base64 import b64decode
from pathlib import Path

from aiohttp import web

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))

from custom_components.anycubic.card import CARD_JS  # noqa: E402

CHECKS = HERE / (sys.argv[2] if len(sys.argv) > 2 else "card_checks.js")
PIXEL = b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==")
PAGE = """<!doctype html><html><head><meta charset="utf-8"><title>card</title></head>
<body><button id="outside">Outside</button><div id="place"></div><pre id="result"></pre>
<script type="module" src="/card.js"></script><script type="module" src="/checks.js"></script>
</body></html>"""


def _answer(body, content_type):
    async def handler(request):
        return web.Response(body=body() if callable(body) else body, content_type=content_type)
    return handler


app = web.Application()
app.router.add_get("/", _answer(PAGE.encode(), "text/html"))
app.router.add_get("/card.js", _answer(CARD_JS.encode(), "text/javascript"))
app.router.add_get("/checks.js", _answer(CHECKS.read_bytes, "text/javascript"))
app.router.add_get("/api/camera_proxy_stream/{entity}", _answer(PIXEL, "image/png"))
web.run_app(app, host="127.0.0.1", port=int(sys.argv[1]), print=None)
