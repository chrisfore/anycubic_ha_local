# Dashboard card

**Goal.** The printer page's view as a card on a Home Assistant dashboard, for every user of the integration: added from
the normal card list, nothing else to install, using the login the dashboard already has.

**Approved (2026-12-27, from mockups).** Three looks with a switch; everything the page has, plus nozzle and bed targets,
the fans, filament used, "Bed is clear", "Print again" (in the place of Pause when nothing prints) and the cool-down.
Both ask first. The video is never covered and opens large. Each device keeps its own look. Mountain takes a third of the
width, the video the rest, on the page too.

**One view, two shells.** `page_assets/view.*` and `drawing.js` are shared. The shell gives them `root`, `host`, `NO_KEY`
and `call(path, options)`; `device_page.html` answers from the API, `card.js` from Home Assistant. Widths are classes
measured on the element, as a card is narrower than its window.

**Script.** `card.py` puts it together once and serves it at `/api/anycubic/card.js?v=<hash>` without a login (dashboards
load their scripts that way); it holds no data. In the shadow root `body` becomes an element of the card's own, a tag name
too, so no rule changes its weight. Fonts go to the document, as `@font-face` does nothing in a shadow root. The element is
registered only once Home Assistant's app is up: the app puts another registry in the browser's place while it starts, and a
card registered before that is never found ("Custom element doesn't exist").

**Data.** WebSocket command `anycubic/card`, every 3 seconds, and only for a user who may read every enabled entity of
the printer: the answer is about all of it. The camera address goes only to a user who may read the camera.

**Buttons.** Each is a service call on an entity, so Home Assistant's rights and the integration's own admin checks decide.
Drying needed two actions: `anycubic.start_drying` and `anycubic.add_drying_time`, on the Drying switch.

**Not taken.** A separate card repository (a second thing to install), a page in a frame (needs a key and "Allow slicer
uploads"), the entity states alone (they lack slot order, box ids and speed percentages).

**Checks.** `tests/test_card.py`, `scripts/card_check.sh` (the real script in a browser, with a stand-in Home Assistant), and
by hand in Home Assistant's own frontend: panel, masonry and sections views, a phone, a view-only user.
