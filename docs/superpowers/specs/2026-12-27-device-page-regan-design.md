# Device page: print speed and a new look

Approved by the owner 2026-12-27 from three mockups: directions A ("Regan") and C ("Grand tourer"), both built in, with
a switch between them. A third, plain look was added the same day. For the next beta.

**Goal.** The page OrcaSlicer opens in its Device tab shows the print speed, can change it, and looks the part.
No packages, nothing loaded from outside: one hand-written page.

**The look.** A 3D model of Mount Regan and Sawtooth Lake, cut into 54 print layers from public elevation data. It is
built up to the job's percent, with a nozzle on the outline of the current layer. The percent stands behind it. The camera, speed,
temperatures, buttons and ACE units are in a column beside it (below it on a phone). Fore Family palette and Barlow
Condensed. The page is public, so it carries no family badge or name.

**The other look.** Two large dials (speed and progress) and three small ones (temperatures) on a light page. In all
looks nothing is ever drawn over the video: the dials are laid out from the video's own place on the page.

**The plain look.** Basic (owner, 2026-12-27), for people who find the others too much: no drawing, no movement, system
fonts, light or dark as the computer is, a plain progress bar. Same controls.

**The switch.** Mountain, Dials and Basic, at the top of the page. The choice is kept per printer in the integration's own
store (`POST api/anycubic/look`, administrators only) and comes back in the status. The page may not use the browser's
storage: that rule keeps the key out of it.

**The video.** A click opens it large over the page, with a button for a window of its own. OrcaSlicer passes a new window to
the default browser in its newest code only, so a separate window alone could do nothing on a click.

**Buttons.** From direction C (owner, 2026-12-27): the speed switch is a recessed capsule with a brushed silver thumb
that slides to the mode, Pause and Light are raised silver buttons, Stop is raised red. The drying button matches.

**Speed.** `GET api/anycubic/status` gains `speed`: `mode` (silent, standard, sport or null), `available` (a job is
running) and `percent` (what each mode does; only for the S1 Max, where it was measured, else null). `POST
api/anycubic/speed {"mode": ...}`: administrators only, like the other buttons. It is not shown as done until the printer says
so: the printer's answer to a settings change carries the speed mode, and is now read.

**Kept as it is.** Everything about the key (`#key=`, OrcaSlicer's wrapper, stop on 401), the camera address guard, one
request at a time, refusals, and every control on the page today.

**Approaches not taken.** Camera wall (video fills the page): not chosen. A 3D library:
not needed for stacked outlines, and it would be a package.

**Limits.** Drawing stops while the page is hidden, is capped at 30 frames a second, and is still under
`prefers-reduced-motion`. The security policy gains `font-src data:` for the embedded font, nothing else.

## Units

1. Speed: report parsing, status, POST route (tests first).
2. Page: template, font, terrain, `device_page.py`; browser check `scripts/page_check.sh`.
3. A short, playful README (it is what HACS shows) and `docs/GUIDE.md` with everything else, license notes, version 1.7.0b1. One security review over the whole change, then the beta.
