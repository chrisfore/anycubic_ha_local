# OctoPrint-compatible API with Rinkhals support — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship PR #25's OctoPrint-compatible API, preheat and kept fault as our own 1.5.0, with the 10 review findings fixed and Rinkhals camera URLs, crediting the contributor.

**Architecture:** Bring the contributor's code (local branch `pr25-incoming`) onto `feature/octoprint-api` as our own commits, then fix in two parallel units: heaters/entities (U2) and the HTTP API/actions (U3). A bench probe (U0) on the owner's S1 Max decides what the heater and upload-only code may do.

**Tech Stack:** Python 3.13, Home Assistant custom integration, aiohttp views, pytest + pytest-homeassistant-custom-component, ruff. Venv the project's dev environment (`pip install --group dev`).

**Spec:** `docs/superpowers/specs/2026-12-01-octoprint-api-rinkhals-design.md`

## Global Constraints

- American English; no tool or assistant marks and no co-author trailers other than the contributor's in code, comments, commits, README, release notes.
- Commits carrying the contributor's code end with `Co-authored-by: Yunus Güngör <8339631+ynsgnr@users.noreply.github.com>`. Never his work email.
- Plain `git commit`; never override git identity. Do not push. Do not touch `/tmp` with wildcards.
- Behavior with the API unused is unchanged, except the number entities on S1/S1 Max may now set heater targets while idle.
- Idle preheat allow-list: model ids `"20025"` (Kobra S1) and `"20029"` (Kobra S1 Max), the latter only once U0 passes. Other models keep today's refusal text exactly.
- A heater command never sends 0 for a heater the user did not name.
- Upload with `print=false` never starts a print.
- Gates: `scripts/gate.sh` (ruff then pytest) must be green; every bug fix shows its new test red first.

## Review Focus

1. A slicer cooling down after a print sends target 0 to an idle printer: the heater turns off (U0 proves it; U2 test `test_idle_preheat_zero_turns_off_named_heater_only`).
2. HA restarted, printer status not yet received, slicer preheats the bed: refused with a retry message, nothing sent (U2 test `test_single_heater_preheat_refused_when_other_target_unknown`).
3. Two printers, one ignored at discovery, slicer on the plain URL: works (U3 test `test_plain_url_ignores_ignored_entries`).
4. Busy printer, slicer sends an 80 MB "Upload and Print": refused before the body is read when `print` comes first; when it comes after the file, refused and the file deleted (U3 tests `test_busy_start_refused_before_body`, `test_busy_start_after_file_part_removes_file`).
5. Rinkhals camera source set, printGuard reads `/api/settings`: gets the 8080 feed, not 18088 (U3 test `test_settings_webcam_follows_rinkhals_option`).

---

### Task G+U1: Gate scripts and import of the contributor's code

**Files:**
- Create: `scripts/gate.sh`, `scripts/chain.sh`
- Bring in (from `pr25-incoming`, diff vs `main`): every file in `git diff --stat main pr25-incoming` except `manifest.json` and `pyproject.toml` version lines (stay 1.4.2).

**Interfaces:**
- Produces: `scripts/gate.sh <notes_dir> [pytest args...]` → writes `<notes_dir>/gate.log` and `<notes_dir>/gate.rc` (deleted at start; final line `exit N <iso time>`); runs `ruff check .` then `pytest -p no:cacheprovider --basetemp=<notes_dir>/pytest-tmp "$@"` with the venv's python. `scripts/chain.sh <notes_dir> <targeted test paths...>` → runs gate on targeted tests then full suite, writes `<notes_dir>/chain.status` (one line per step) and `<notes_dir>/chain.rc`, stops at first red.
- Produces (from his code, names kept): `octoprint.async_setup_octoprint(hass)`, `octoprint.state_flags(coordinator) -> tuple[str, dict]`, `octoprint.webcam_urls(coordinator) -> tuple[str, str] | None`, `actions.async_print_path(hass, coordinator, path, *, start=True)`, `coordinator.async_set_heater_target(command: str, value: int)`, `coordinator.last_error: JobReason | None`, command `"preheat"` in `commands.build(..., nozzle_temp=None, bed_temp=None)`.

- [ ] **Step 1:** Write `scripts/gate.sh` and `scripts/chain.sh` as above; comments say why: rc file deleted first (stale rc), no pipes into tail/grep (exit code), basetemp in the notes dir (no wildcard /tmp cleanup), normal user.
- [ ] **Step 2:** Run `scripts/gate.sh <notes>` on the branch before import. Expected: `gate.rc` = 0 (baseline).
- [ ] **Step 3:** `git checkout pr25-incoming -- <files>`; restore version lines to 1.4.2; read README additions and fix house style (American English, no tool mentions).
- [ ] **Step 4:** Run gate. Expected: rc 0, his tests (`tests/test_octoprint.py` etc.) pass.
- [ ] **Step 5:** Commit as two commits: "Gate scripts" and "Add an OctoPrint-compatible API, idle preheat and the last fault (from PR #25)" with the co-author trailer.

Review: Fable security review of the imported API surface (auth, upload parsing, path handling).

---

### Task U0: Bench probe on the owner's S1 Max (lead, not a coder)

**Files:** Create `research/probe/pr25/preheat_probe.py` and `research/probe/pr25/RESULTS.md`.

- [ ] Tell the owner before anything heats; printer idle, bed empty.
- [ ] Idle `tempature/set` type 0 nozzle 150 (bed field = current bed target): record nozzle target, bed target unchanged?
- [ ] Type 1 bed 50 (nozzle field = current): record. Type 2 both. Then type 0 with 0 and type 1 with 0: heater off?
- [ ] Type 0 nozzle 150 with `target_hotbed_temp: 0` while bed at 50: does the bed drop? (Does firmware honor `type`?)
- [ ] During a print (owner's next job): `:18910/gcode_upload` of a small file, no start message. Accepted? Job unaffected? File then startable?
- [ ] Write RESULTS.md: one line per check, PASS/FAIL with the read-back values. Gates the allow-list entry for 20029 and fix 4.

---

### Task U2: Heaters and the Pause reason sensor (fixes 1, 2, 3, 8, 10)

**Files:**
- Modify: `custom_components/anycubic/const.py` (add `PREHEAT_MODELS: frozenset[str] = frozenset({"20025", "20029"})`)
- Modify: `custom_components/anycubic/coordinator.py` (`async_set_heater_target`)
- Modify: `custom_components/anycubic/anycubic_local/commands.py` (preheat payload)
- Modify: `custom_components/anycubic/number.py`, `custom_components/anycubic/sensor.py`, `custom_components/anycubic/octoprint.py` (HeaterView only)
- Test: `tests/test_controls.py`, `tests/test_commands.py`, `tests/test_job_reason.py`, `tests/test_octoprint.py`

**Interfaces:**
- Produces: `coordinator.async_set_heater_target(command: str, value: int) -> None` — sends a job setting when `status in JOB_PHASES`; else a preheat if `model_id in PREHEAT_MODELS`; else raises `HomeAssistantError` with today's exact number.py refusal text. Applies the optimistic `setattr(data.printer, attr, value)` + `async_notify_write()` itself on success. Raises `HomeAssistantError("The printer has not reported its temperatures yet. Try again in a few seconds.")` when the other heater's target is None.
- `commands.build(..., "preheat", nozzle_temp=int|None, bed_temp=int|None, other_nozzle=int|None, other_bed=int|None)`: payload carries the named heater's value and the other heater's current target (never a default 0).

- [ ] **Step 1: failing tests**
  - `test_preheat_single_heater_carries_other_target`: build preheat bed 60 with other_nozzle 200 → `data == {"type": 1, "target_hotbed_temp": 60, "target_nozzle_temp": 200}`.
  - `test_heater_write_in_starting_phase_is_job_setting`: status `"preheating"` (in JOB_PHASES, not printing) → published action `update`, not `tempature/set`.
  - `test_idle_preheat_refused_on_unlisted_model`: model `"20024"` idle → `HomeAssistantError` with the existing refusal text; nothing published; entity value unchanged.
  - `test_single_heater_preheat_refused_when_other_target_unknown`: idle S1 Max, `nozzle_target=None`, set bed → refused with the retry text; nothing published.
  - `test_idle_preheat_zero_turns_off_named_heater_only`: idle S1 Max bed 50/nozzle 0, set nozzle 0 → payload type 0, bed field 50.
  - `test_optimistic_write_in_one_place`: number entity and HeaterView both end with the same `data.printer` value via the coordinator; HeaterView no longer calls `setattr`.
  - `test_pause_reason_hides_kept_fault_while_printing`: `last_error` set, status `"printing"`, reason not paused → sensor unknown; status `"free"` → shows the fault.
- [ ] **Step 2:** Run `scripts/chain.sh <notes> tests/test_controls.py tests/test_commands.py tests/test_job_reason.py tests/test_octoprint.py`. Expected: the new tests FAIL.
- [ ] **Step 3:** Implement the interfaces above. number.py picks heaters by `entity_description.attr in ("nozzle_target", "bed_target")`, not a command-string tuple.
- [ ] **Step 4:** Chain green. Mutation spot checks (script in notes dir): drop the PREHEAT_MODELS check; replace the other-target with 0; use `job_active` instead of JOB_PHASES — each turns its test red.
- [ ] **Step 5:** Commit "Preheat only where proven, never zero the other heater" with the co-author trailer.

---

### Task U3: API and actions (fixes 4, 5, 6, 7, 9 and Rinkhals camera)

**Files:**
- Modify: `custom_components/anycubic/octoprint.py` (everything except HeaterView), `custom_components/anycubic/actions.py`
- Test: `tests/test_octoprint.py`, `tests/test_print_actions.py`

**Interfaces:**
- Consumes: `actions._coordinator(hass, device_id)` filtering; add `actions.printer_entries(hass) -> list[ConfigEntry]` (enabled, not ignored) used by both `_coordinator` and `octoprint._printer`.
- Produces: `actions.OUTCOME_UPLOADED = "uploaded"`; `async_print_path(..., start=False)` sets `last_guard_outcome = OUTCOME_UPLOADED`. `actions.async_precheck(coordinator, *, start: bool) -> None` raising the same refusals as `_async_submit_file`'s pre-file checks (model, reachable, submit lock; idle and bed only when `start`).
- `_check_idle` runs only when `start` (if U0 showed upload during a print works; otherwise upload-only while busy is refused with key `printer_busy_upload`, new translation "The printer accepts files only when it is not printing.").
- `webcam_urls(coordinator)`: when `entry.options.get(CONF_CAMERA_SOURCE) == CAMERA_SOURCE_RINKHALS` return the stream and snapshot URLs built the same way as `AnycubicRinkhalsCamera._url` (shared helper `rinkhals_camera.rinkhals_url(host: str, path: str) -> str`), for any model.
- `state_flags`: kept fault → text "Operational", `error` flag False, `operational/ready` per status, `closedOrError = not reachable`; the fault text exposed in `/api/job`'s `error` field only. Fault-paused → "Paused".

- [ ] **Step 1: failing tests**
  - `test_plain_url_ignores_ignored_entries`: one loaded entry + one `SOURCE_IGNORE` entry → `/api/version` 200.
  - `test_busy_start_refused_before_body`: printer printing, multipart with `print=true` field first then a 5 MB file → 409, no temp file was ever written (patch `_receive` writer to record calls).
  - `test_busy_start_after_file_part_removes_file`: `print` field after the file → 409, temp dir removed.
  - `test_upload_only_while_printing` (per U0): either 201 + no start message published, or 409 with the new text.
  - `test_upload_only_outcome_is_uploaded`: `print=false` → `coordinator.last_guard_outcome == "uploaded"`.
  - `test_settings_webcam_follows_rinkhals_option`: option Rinkhals → `streamUrl == "http://<host>:8080/?action=stream"`, `snapshotUrl == "http://<host>:8080/?action=snapshot"`; option printer → unchanged 18088 behavior.
  - `test_state_after_fault_is_operational`: `last_error` set, status free → state text "Operational", `flags["error"] is False`, `flags["closedOrError"] is False`; `/api/job` `error` carries the fault text.
- [ ] **Step 2:** Chain on `tests/test_octoprint.py tests/test_print_actions.py`. Expected: new tests FAIL.
- [ ] **Step 3:** Implement. `UploadView.post` calls `async_precheck(start=False)` before `_receive`; `_receive` gets an `on_field(name, value)` hook so the `print` field triggers `async_precheck(start=True)` as soon as it is read.
- [ ] **Step 4:** Chain green; mutation spot checks: remove the SOURCE_IGNORE filter; move precheck after `_receive`; drop the Rinkhals branch — each test goes red.
- [ ] **Step 5:** Commit "OctoPrint API: refuse early, upload-only, Rinkhals camera, honest fault state" with the co-author trailer.

Review: Fable security review (HTTP surface changed).

---

### Task R: Release 1.5.0 (docs worker on Sonnet, then lead)

- [ ] Version 1.5.0 in `manifest.json` and `pyproject.toml`; README: OctoPrint section names the idle preheat models and the Rinkhals camera behavior.
- [ ] Release notes thank @ynsgnr for the OctoPrint API (written for GitHub; owner OKs before posting).
- [ ] Full chain green on the merged tree.
- [ ] Owner bench on his HA (HACS branch install): OrcaSlicer "Upload and Print" through HA, upload-only, preheat and cool-down from OrcaSlicer, `/api/settings` camera = Rinkhals feed.
- [ ] On owner go: merge, tag v1.5.0, GitHub release; comment on PR #25 with the release link and close it; push notification to owner.
