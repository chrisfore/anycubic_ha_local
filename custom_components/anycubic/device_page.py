"""The printer page (device_page.html) as it is served, and the policy it is served with.

The page is one hand-written file. Its font and the mountain it draws are kept beside it
(page_assets) and put into it here, so the browser loads nothing else. No Home Assistant
import: scripts/page_check.sh serves the page with this same code.
"""
from __future__ import annotations

from base64 import b64encode
from pathlib import Path

ASSETS = Path(__file__).parent / "page_assets"
# As written: static, with no printer data of its own.
DEVICE_PAGE = (Path(__file__).parent / "device_page.html").read_text(encoding="utf-8")
_NONCE = "__NONCE__"


def _font(name: str) -> str:
    return "data:font/woff2;base64," + b64encode((ASSETS / name).read_bytes()).decode()


# Put together once.
_FILLED = (DEVICE_PAGE
           .replace("__FONT_600__", _font("barlow-condensed-600.woff2"))
           .replace("__FONT_800__", _font("barlow-condensed-800.woff2"))
           .replace("__MOUNTAIN__", (ASSETS / "mount-regan.json").read_text(encoding="utf-8")))


def page(nonce: str) -> str:
    return _FILLED.replace(_NONCE, nonce)


def policy(nonce: str) -> str:
    """The page's Content-Security-Policy: its own script and style, this server, and the
    font embedded in it. Nothing else."""
    return (f"default-src 'none'; script-src 'nonce-{nonce}'; "
            f"style-src 'nonce-{nonce}'; connect-src 'self'; img-src 'self'; "
            "media-src 'self'; font-src data:; base-uri 'none'; form-action 'none'; "
            "frame-ancestors 'self'")
