"""The printer page's look: what is put into the served page (the font and the mountain), and
the print speed switch. What the page's script does is checked by scripts/page_check.sh."""
# ruff: noqa: F811  (the fixtures imported below are named again as test arguments)
import json
import re
from base64 import b64decode
from unittest.mock import AsyncMock, PropertyMock, patch

import pytest
from test_octoprint import BASE, _key, _slicer_api, api  # noqa: F401  (api: fixture)
from test_print_actions import env, quick_start  # noqa: F401  (fixtures)

from custom_components.anycubic import device_page as dp
from custom_components.anycubic.store import PrintState, PrintStore

ASSETS = dp.ASSETS
LOOK = "/api/anycubic/look"
STATUS = "/api/anycubic/status"


def _scripts(page: str) -> list[str]:
    return re.findall(r"<script\b[^>]*>(.*?)</script>", page, flags=re.S)


async def test_the_served_page_is_complete(api):
    resp = await api.client.get(BASE)
    body = await resp.text()
    assert not re.findall(r"__[A-Z0-9_]+__", body), "a placeholder was left in the page"
    fonts = re.findall(r"url\(data:font/woff2;base64,([A-Za-z0-9+/=]+)\)", body)
    assert len(fonts) == 2
    assert all(b64decode(font)[:4] == b"wOF2" for font in fonts)
    # Loaded anew each time the Device tab is opened: it stays small.
    assert len(body.encode()) < 200_000


async def test_the_policy_lets_in_the_embedded_font_and_nothing_else_new(api):
    csp = (await api.client.get(BASE)).headers["Content-Security-Policy"]
    directives = {p.split()[0]: p.split()[1:] for p in (x.strip() for x in csp.split(";")) if p}
    assert set(directives) == {"default-src", "script-src", "style-src", "connect-src",
                               "img-src", "media-src", "font-src", "base-uri", "form-action",
                               "frame-ancestors"}
    assert directives["font-src"] == ["data:"]
    assert [name for name, sources in directives.items() if "data:" in sources] == ["font-src"]


def test_the_mountain_is_only_numbers():
    """It is put into the page's script as it is."""
    text = (ASSETS / "mount-regan.json").read_text()
    assert re.fullmatch(r'[-0-9,\[\]{}":a-zA-Z]+', text)
    doc = json.loads(text)
    assert set(doc) == {"n", "lakeAt", "lake", "layers"}
    assert len(doc["layers"]) == doc["n"] and 0 <= doc["lakeAt"] < doc["n"]
    outlines = [doc["lake"], *(outline for layer in doc["layers"] for outline in layer)]
    for outline in outlines:
        assert len(outline) >= 6 and len(outline) % 2 == 0
        assert all(type(value) is int and -1000 <= value <= 1000 for value in outline)


def test_the_font_comes_with_its_license():
    text = (ASSETS / "OFL.txt").read_text()
    assert "SIL OPEN FONT LICENSE" in text and "Barlow" in text


def test_the_drawing_is_apart_from_the_controls():
    """The drawing has a script of its own: an error in it never takes the buttons away, and
    it holds nothing that reaches the API or the key."""
    drawing, page = _scripts(dp.DEVICE_PAGE)
    for name in ("fetch", "XMLHttpRequest", "Key", "location", "post("):
        assert name not in drawing, name
    assert "takeFragmentKey" in page and "getContext" not in page
    # Still when asked for, and nothing drawn while the page is hidden.
    assert "prefers-reduced-motion" in drawing and "document.hidden" in drawing


def test_the_page_text_for_the_speed():
    page = dp.DEVICE_PAGE
    for text in ("Print speed", "Silent", "Standard", "Sport", "Waiting for the printer",
                 "The printer has not confirmed the new speed."):
        assert text in page, text
    # Grey says it already, and so does Idle.
    assert "Available during a print" not in page and "No print running" not in page


def test_the_page_carries_no_family_mark():
    assert "Fore Family" not in dp.DEVICE_PAGE


# --- the looks: Mountain, Dials and Basic ----------------------------------------------


async def _look(api) -> str:
    resp = await api.client.get(f"{BASE}{STATUS}", headers=api.key)
    return (await resp.json())["look"]


async def test_the_look_is_kept_over_a_restart(hass, api, hass_storage):
    assert await _look(api) == "mountain"
    resp = await api.client.post(f"{BASE}{LOOK}", json={"look": "dials"}, headers=api.key)
    assert resp.status == 204
    assert await _look(api) == "dials"
    assert await hass.config_entries.async_unload(api.entry.entry_id)
    # What the next start reads (the integration's own store, as the last file is).
    stored = hass_storage[f"anycubic.print.{api.entry.entry_id}"]["data"]
    assert PrintState.from_dict(stored).look == "dials"
    loaded = await PrintStore(hass, api.entry.entry_id).async_load()
    assert loaded.look == "dials"


@pytest.mark.parametrize("look", ["dials", "basic", "mountain"])
async def test_each_look_can_be_chosen(api, look):
    resp = await api.client.post(f"{BASE}{LOOK}", json={"look": look}, headers=api.key)
    assert resp.status == 204 and await _look(api) == look
    assert PrintState.from_dict(api.coord.print_state.as_dict()).look == look
    assert f'id="look-{look}"' in dp.DEVICE_PAGE


def test_dials_is_dark_when_the_computer_is():
    page = dp.DEVICE_PAGE
    assert "body.dials.dark {" in page
    assert 'window.matchMedia("(prefers-color-scheme: dark)")' in page
    assert 'dark.addEventListener("change", follow);' in page


def test_basic_is_still_and_has_no_drawing():
    """For those who want none of it: no drawing, and nothing that moves."""
    page = dp.DEVICE_PAGE
    assert "body.basic #scene { display: none; }" in page
    assert ("body.basic *, body.basic *::before, body.basic *::after "
            "{ transition: none !important; animation: none !important; }") in page
    assert 'S.look === "basic"' in _scripts(page)[0]


async def test_the_look_can_be_chosen_with_the_printer_off(api):
    """Nothing goes to the printer for it."""
    api.coord.async_send_command = AsyncMock(return_value=False)
    with patch.object(type(api.coord), "reachable", new_callable=PropertyMock,
                      return_value=False):
        resp = await api.client.post(f"{BASE}{LOOK}", json={"look": "dials"}, headers=api.key)
        assert resp.status == 204 and await _look(api) == "dials"
    api.coord.async_send_command.assert_not_awaited()


async def test_the_look_route_is_guarded_like_the_buttons(hass, api, hass_read_only_user):
    url, body = f"{BASE}{LOOK}", {"look": "dials"}
    assert (await api.client.post(url, json=body)).status == 401
    key = await _key(hass, hass_read_only_user)
    assert (await api.client.post(url, json=body, headers=key)).status == 403
    assert await _look(api) == "mountain"
    _slicer_api(hass, api.entry, False)
    await hass.async_block_till_done()
    assert (await api.client.post(url, json=body, headers=api.key)).status == 404


@pytest.mark.parametrize("body", [{}, {"look": "Dials"}, {"look": None}, {"look": ["dials"]},
                                  {"look": 1}, {"look": "<b>"}, []])
async def test_an_unknown_look_is_refused(api, body):
    resp = await api.client.post(f"{BASE}{LOOK}", json=body, headers=api.key)
    assert resp.status == 400
    assert await _look(api) == "mountain"


@pytest.mark.parametrize("stored", [None, {}, {"look": "x"}, {"look": ["dials"]}, {"look": 3}, []])
def test_a_damaged_stored_look_reads_as_the_first(stored):
    assert PrintState.from_dict(stored).look == "mountain"


def test_the_stored_file_is_unchanged_until_a_look_is_chosen():
    assert PrintState().as_dict() == {"last_file": None, "armed": None}
    chosen = PrintState(look="dials").as_dict()
    assert chosen == {"last_file": None, "armed": None, "look": "dials"}
    assert PrintState.from_dict(chosen).look == "dials"


# --- the video -------------------------------------------------------------------------


def test_the_video_opens_larger_and_in_a_window_of_its_own():
    page = dp.DEVICE_PAGE
    for text in ("Open in a separate window", "Close", 'id="zoom"', 'id="viewer"'):
        assert text in page, text
    assert page.count("window.open(") == 1
    begin = page.index("  function cameraWindow(")
    body = page[begin:page.index("\n  }\n", begin)]
    # Only an address the camera guard took, and the new window cannot reach this one.
    assert "if (!cameraAddress(url)) { return; }" in body
    assert "noopener" in body
