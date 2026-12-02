# OctoPrint-compatible API, with Rinkhals support (from PR #25) — design

Date: 2026-12-01. Status: APPROVED by owner 2026-12-01.

## Intent

PR #25 (ynsgnr) adds an OctoPrint-compatible API inside Home Assistant, slicer preheat, and a
kept "last fault". Slicers (OrcaSlicer, Cura) and print watchers (printGuard) already speak
OctoPrint, so this lets them send files to, read, and control an Anycubic printer through the
integration, with no cloud. The owner wants it in the integration as our own release, with the
review findings fixed and working properly on printers running Rinkhals (the owner's S1 Max does),
and with the contributor credited. It ships for every user, stock firmware and Rinkhals alike.

## Goals

1. The PR's features: OctoPrint API at `/api/anycubic/octoprint` (version, server, connection,
   settings, printer profile, printer state, job, job commands start/cancel/pause, tool and bed
   targets, upload with or without print), idle preheat, last fault kept and shown.
2. All 10 review findings fixed (list in "Fixes").
3. Rinkhals: when the entry's Camera source option is Rinkhals, `/api/settings` advertises the
   Rinkhals feed, not the stock FLV stream that Rinkhals turns off.
4. Credit: each commit carrying his code has
   `Co-authored-by: Yunus Güngör <8339631+ynsgnr@users.noreply.github.com>`; release notes thank
   him; PR #25 gets a link to the release and is closed then.

## Non-goals

- No file listing, no SD card, no G-code terminal, no OctoPrint plugins or websocket push.
- No change to how Rinkhals' own OctoPrint port (71) or Moonraker behaves; we do not talk to them.
- No new camera code: the Rinkhals camera entity and option exist already (rinkhals_camera.py).

## Anti-goals (a failure even if it works)

- A heater command that turns a heater off or changes it in a way the user did not ask for.
- Any heater command sent to a model where it has not been seen to work, while the entity shows
  it as applied (the issue #10 trap).
- Any tool mark, the contributor's work email, or any secret in what is pushed.
- Any extra add-on required for users.
- A print started that the user did not ask for (upload-only must never start).

## Constraints

- House rules: American English; no tool marks or personal emails in commits; plain `git commit`
  with the repo's identity; owner's existing behavior unchanged when the API is not used.
- Toolchain as CI: Python 3.13, `ruff check .`, `pytest` (pytest-homeassistant-custom-component),
  venv the project's dev environment (`pip install --group dev`). Minimum HA version stays as it is.
- Auth stays as in the PR: an HA access token (`X-Api-Key` or Bearer); admin for any change; HA's
  ban and network-location rules apply.
- Owner hardware for bench checks: Kobra S1 Max with Rinkhals, on the owner's HA.

## Approaches

- A. Merge his PR, fix on `main` afterwards. Rejected: pushes 13 commits under another author name with
  generated trailers plus a work email, and puts untested heater changes on `main`.
- B. Rewrite the feature ourselves. Rejected: throws away working, tested code.
- **C. Chosen (lead's call; owner handed over the how):** take his code onto our own branch, cut
  from `main` (65d5bd9, v1.4.2 — his branch's base, so no conflicts), as our own commits with his
  co-author line; fix and extend in reviewed units; release as 1.5.0.

## Fixes (the 10 review findings)

1. Preheat proven before use. Bench probe on the owner's S1 Max (unit U0) first. Idle preheat is
   allowed only on models where it has been seen to work (an allow-list in const.py, starting
   with what U0 proves). Owner ruling 12-01: the list is Kobra S1 Max (20029, any firmware, once
   U0 passes) and Kobra S1 (20025, on the cloud library's confirmation). The contributor is
   asked which model he has; it is added if he confirms it works. Every other model keeps
   today's refusal message for idle writes.
2. A single-heater preheat must not touch the other heater. U0 records whether the firmware honors
   `type`. Either way the message carries the other heater's current reported target, never 0.
3. Preheat vs. job setting picks on "is a job in any phase" (status in JOB_PHASES), not
   printing-or-paused. During a starting phase, a heater write is a job setting.
4. Upload-only (`print=false`) is accepted while the printer is busy, if U0 shows the printer
   accepts a file transfer during a print; otherwise it is refused with a clear message saying so.
5. Printer lookup leaves out ignored entries (`source == SOURCE_IGNORE`), by reusing the actions'
   lookup, not a second copy.
6. Cheap checks (model, reachable, idle when starting, bed clear when starting, submit lock) run
   before the body is read; a refused upload is answered before any file is written.
7. State document: after a fault, report Operational with `error` text kept for display only, and
   valid flag combinations; an Error state only while the printer itself reports a fault. The
   kept fault clears at the next start or resume (as in the PR).
8. Pause reason sensor shows the kept fault only when no job is printing (paused, stopped,
   or idle after a fault), never during a normal print.
9. Diagnostics: an upload-only records its own outcome ("uploaded"), not "started".
10. One place applies the optimistic heater update (the coordinator), used by both the number
    entities and the API.

## Units (agent cap 3; product testing YES: full test gates)

- U0 bench probe (lead, on owner's printer, owner told before heating): idle preheat nozzle only,
  bed only, both; read back targets; check the other heater; upload a file during a print
  (upload-only) and confirm no start. Results to `research/probe/pr25/`. Gates U2 and part of U3.
- G gate scripts (first, small): `scripts/gate.sh` running ruff then pytest with log + rc files,
  stale rc removed first, tmp on a RAM-disk path; a chain script (targeted tests, full suite).
  No race step (Python/HA, no real concurrency to race-test); mutation spot checks per unit.
- U1 import: his code as our commits with co-author line, version left at 1.4.2 (bump at release),
  his tests passing; README text reviewed for house style.
- U2 heaters (after U0): fixes 1, 2, 3, 10.
- U3 API (parallel with U2): fixes 4 (per U0), 5, 6, 7, and the Rinkhals camera URL.
- U4 sensors/diagnostics (parallel with U2/U3): fixes 8, 9.
- R release: version 1.5.0, release notes crediting him, bench pass on owner HA (slicer send from
  OrcaSlicer through HA, preheat, Rinkhals camera URL), then merge/tag/release on owner go.

Each unit: one Opus coder, test-first, own worktree; one fresh Fable review (U1 and U3 get a
security review: they expose an HTTP surface); fixes back to the same coder.

## Lead's calls after the builder check (open to owner veto)

- Fix 7 state table: a job paused by a fault is "Paused" (with the fault in `error`); a job
  stopped by a fault, and the idle printer after it, is "Operational" with the fault text in
  `error`. "Error"/`closedOrError` is never reported (the protocol has no fault status, and
  clients treat Error as offline).
- Heater off: U0 also probes an idle preheat to 0. If 0 does not turn the heater off on a model,
  idle preheat is not enabled for that model (a remote preheat must have a remote off).
- Fix 2 with the other heater's target unknown (not yet reported since start or reconnect): the
  single-heater preheat is refused with a "printer status not received yet, try again" message.
- Fix 6 order: start-independent checks (model, reachable, submit lock, size header) run before
  the body is read; start-dependent checks (idle, bed clear) run as soon as the `print` field is
  seen, which may be after the file part, so those refusals may come after the file is written
  (the file is then removed).
- Upload-only during a print: the file is transferred and becomes the "last file" used by
  `POST /api/job start` and Print again (OctoPrint's select behavior); the running job is not
  touched.

## Left to the builder

- Exact Rinkhals URLs reuse rinkhals_camera.py's builder (stream `/?action=stream`, snapshot
  `/?action=snapshot` on port 8080).
- Exact wording of refusal messages, in the repo's existing plain style.
- How the allow-list is keyed (model id), following reference_anycubic_model_ids.
