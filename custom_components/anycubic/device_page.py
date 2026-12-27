"""The printer page (device_page.html) as it is served, and the policy it is served with.

Hand-written, in parts. device_page.html is what only this page has: the key it is opened with
and how it asks the API. The view itself (page_assets: view.css, view.html, view.js, and the
drawing in drawing.js) is shared with the dashboard card (card.py). All of it, the font and
the mountain it draws are put together here, so the browser loads nothing else. No Home
Assistant import: scripts/page_check.sh serves the page with this same code.
"""
from __future__ import annotations

from base64 import b64encode
from pathlib import Path

ASSETS = Path(__file__).parent / "page_assets"
_NONCE = "__NONCE__"


def asset(name: str) -> str:
    return (ASSETS / name).read_text(encoding="utf-8")


# As written: static, with no printer data of its own.
DEVICE_PAGE = ((Path(__file__).parent / "device_page.html").read_text(encoding="utf-8")
               .replace("__VIEW_CSS__", asset("view.css"))
               .replace("__VIEW_HTML__", asset("view.html"))
               .replace("__DRAWING_JS__", asset("drawing.js"))
               .replace("__VIEW_JS__", asset("view.js")))


def font(name: str) -> str:
    return "data:font/woff2;base64," + b64encode((ASSETS / name).read_bytes()).decode()


# Put together once.
_FILLED = (DEVICE_PAGE
           .replace("__FONT_600__", font("barlow-condensed-600.woff2"))
           .replace("__FONT_800__", font("barlow-condensed-800.woff2"))
           .replace("__MOUNTAIN__", asset("mount-regan.json")))


def page(nonce: str) -> str:
    return _FILLED.replace(_NONCE, nonce)


def policy(nonce: str) -> str:
    """The page's Content-Security-Policy: its own script and style, this server, and the
    font embedded in it. Nothing else."""
    return (f"default-src 'none'; script-src 'nonce-{nonce}'; "
            f"style-src 'nonce-{nonce}'; connect-src 'self'; img-src 'self'; "
            "media-src 'self'; font-src data:; base-uri 'none'; form-action 'none'; "
            "frame-ancestors 'self'")
