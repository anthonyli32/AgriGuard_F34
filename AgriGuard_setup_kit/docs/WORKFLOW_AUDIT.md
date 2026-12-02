# AgriGuard first-time setup workflow — audit vs NEW SPEC

Scope: `backend/` workflow only. No firmware, COM port, camera, model or hardware was touched.
Backup of the pre-audit backend: `backend_backup_before_workflow_audit/` (venv excluded).

Status meanings: **PASS** already matched the spec, **DIFF** differed and was corrected,
**BLOCKED** could not be implemented here.

| Requirement | Current behaviour before the audit (file · function) | Status | Change made | Test name |
|---|---|---|---|---|
| S1 manual positioning is single-step only | `static/index.html` `#b-fwd`/`#b-back` → `cmd('MOVE,F')`/`cmd('MOVE,B')` → `/api/command`; firmware `handleMove()` runs one 250 ms pulse and refuses a second while `moving`. No press-and-hold existed. | PASS (pulse) | Kept one-pulse firmware behaviour; UI now labels the buttons "Step forward/back". | `S1ManualStepTests.test_step_needs_setup_home_and_arm` |
| S1 step refused before HOME (409) and buttons disabled | `app.py` had no step route; `/api/command` accepted `MOVE,F` with no HOME check; buttons were enabled whenever the link was armed. | DIFF | New `POST /api/setup/step` (`setup_step`) returns 409 without an open setup, without HOME, while travelling, or when the link refuses; `STEP_PULSE_MS = 250` is the single named constant (reuses `MOVE,F,250` / `MOVE,B,250`, matching firmware `MOVE_MS_DEFAULT`). UI disables both buttons until HOME is set. | `S1ManualStepTests.test_step_needs_setup_home_and_arm`, `test_step_rejects_bad_direction`, `test_finished_setup_cannot_step` |
| S2 photos only from the camera | `app.py` `photo_upload()` stored any JPEG from the browser; `index.html` had an "Upload JPEG" button + file input; `camera.NoCamera` told the user to upload. | DIFF | Upload is now dev-only: 404 unless `AGRIGUARD_DEV_UPLOAD=1` (never shown in the UI). Upload button, file input and "use Upload" hints removed. Unit tests use an injected camera stub. Chosen option: **env-gated dev endpoint** (reported requirement). | `S2CameraOnlyTests.test_upload_returns_404_by_default`, `test_capture_comes_from_camera_adapter`, `test_ui_has_no_upload_and_no_drawing`; `AppTests.test_upload_dev_enabled_only` |
| S3 click-only plant selection, detection after capture | `index.html` `cv.onpointerdown/move/up` drew a free box; "Clear outline"; `detect_panel.js` offered "Use best"; `app.py` `plant_add()` stored any client `box`. Detection module was already integrated (`vision/adapter.py`, `service.py`, `routes.py`). | DIFF | Drawing/drag/typed-coordinate paths deleted; capture now auto-runs `/api/detect`; only a click on a rendered candidate selects it. `DetectionService.detect()` issues `cand_<hex>` ids and caches them per photo; `find_candidate()` is the only source for a plant. `/api/plants` (arbitrary box) removed. | `S3ClickOnlySelectionTests.test_candidates_get_server_ids`, `test_arbitrary_box_and_unknown_candidate_rejected`, `test_candidate_from_another_photo_rejected`, `test_detection_with_no_boxes_cannot_be_selected` |
| S3 empty detection / detector unavailable is clear and unsavable | UI silently allowed drawing; server had no concept of "no candidates". | DIFF | UI shows "Detector unavailable — retake… nothing can be saved" / "No plants detected — retake"; Select stays disabled. Server returns 503 from `/api/detect` and 400 from Select. | `S3ClickOnlySelectionTests.test_detector_unavailable_or_empty_blocks_saving` |
| S4 Select creates the plant immediately | `app.py` `plant_add()` required a typed name, `/api/plants`, no status, no job; `store.add_plant()` stored `photo_id`, placeholders `robot_pose`/`position`. | DIFF | `store.create_plant()` writes `name "Plant N"`, `selected_photo_id`, `box`, `class`, `confidence`, `status "TRAVELING"`; `POST /api/plants/select` creates it and starts a job. No typed name at selection time. | `S4SelectCreatesPlantTests.test_select_creates_plant_with_defaults_and_starts_job` |
| S4 plant ids never reused | `store._next_plant_id()` used `max(existing)+1`, so deleting the highest plant reused its id. | DIFF | Setup doc now carries a monotonic `next_plant` counter (legacy files migrated). | `StoreTests.test_ids_not_reused_after_deleting_highest`, `test_delete_persists_and_ids_not_reused` |
| S4 travel disabled by default | no travel concept. | DIFF | `travel.make_travel_controller()`: `off` (default) → `DisabledTravelController`; Select returns 409 "Auto travel not enabled" without creating a plant. | `S4SelectCreatesPlantTests.test_travel_off_select_returns_409_without_creating`, `TravelFrameworkTests.test_factory_env` |
| S5 rename works during travel | `store.rename_plant()` had no travel check; the new job now makes this testable. | PASS | Rename route remains deliberately unguarded; test proves it succeeds while the job is RUNNING. | `S5TravelLockTests.test_rename_during_travel_succeeds` |
| S5 capture/select/HOME/finish/steps blocked while travelling (UI + 409) | no travel lock; every action was allowed. | DIFF | `refuse_if_travelling()` guards capture, select, `/api/setup/home`, `/api/setup/finish`, `/api/setup/step`, dev upload. UI disables capture/select/HOME/finish/step from `/api/status.travel`. | `S5TravelLockTests.test_blocked_actions_return_409_while_travelling` |
| S5 STOP/abort ends the job; plant stays a deletable draft | `/api/command` STOP only wrote to serial; no job to end. | DIFF | `POST /api/travel/abort`; STOP aborts the job before the serial write (so it works even if the write fails). Plant becomes `ABORTED`; DELETE aborts first and removes it. | `S5TravelLockTests.test_abort_ends_job_and_plant_stays_a_draft`, `test_stop_aborts_the_job`, `test_deleting_travelling_plant_aborts_and_deletes` |
| S6 arrival photo + status + relative pose + approach | plant stored `robot_pose`/`position` as permanent `null`; no arrival photo. | DIFF | `SimulatedTravelController.poll()` captures a new camera photo at arrival, then `store.complete_travel()` stores `arrival_photo_id`, `status ARRIVED`, `relative_pose {x_mm,y_mm,heading_deg,source,valid}` and `approach {box,tof_mm}`. Camera failure → job/plant `FAILED`. | `S6ArrivalTests.test_simulated_arrival_stores_photo_pose_and_approach`, `test_no_pose_source_is_recorded_as_invalid_encoder_odometry`, `S6ArrivalFailureTests.test_arrival_camera_failure_marks_job_and_plant_failed` |
| S7 statuses TRAVELING → ARRIVED / ABORTED / FAILED | no plant status; `store.finish()` only required one plant. | DIFF | Status is written by create/complete/abort/fail; `finish()` and `/api/setup/finish` refuse 409 while a plant/job is `TRAVELING`; UI shows the status pill and arrival pose. Patrol is untouched (it will need to filter `ARRIVED`). | `S7StatusAndFinishTests.test_status_values_are_exactly_the_spec_set`, `test_finish_requires_a_plant`; `S5TravelLockTests.test_only_one_job_and_finish_refused` |
| Travel framework: controller + job + sim + disabled default + `real` fails | nothing existed. | DIFF | `agriguard/travel.py`: `TravelController`, `TravelJob` (`start/status/progress/abort/result`), `DisabledTravelController`, `SimulatedTravelController`, `make_travel_controller()`; `AGRIGUARD_TRAVEL=real` raises a "not implemented" `ValueError` at startup. | `TravelFrameworkTests.test_factory_env`, `test_job_lifecycle_and_result`, `test_disabled_controller_always_refuses` |
| Only one travel job at a time | n/a | DIFF | Controller refuses a second job (409) and the route refuses Select while a job is active. | `S5TravelLockTests.test_only_one_job_and_finish_refused` |
| Restart with a travelling plant | n/a | DIFF | `store.orphan_traveling()` marks leftover `TRAVELING` plants `FAILED` ("Server restarted during travel") at startup. | `StoreTests.test_abort_fail_and_orphan` |
| Existing safety behaviour (Origin, pump block, arm/latch, STOP, watchdog, no fake data) | present. | PASS | Unchanged; step/capture still go through `link.send()` gating and STOP still latches in firmware. | `LinkTests.*`, `AppTests.test_origin_required`, `test_pump_endpoint_and_commands_rejected` |

**DIFF items found and fixed: 14. BLOCKED items: 0.**
S3 was not blocked: the detector adapter/service already existed; only a real model is unavailable on this machine (see below).

## Assumptions to confirm

1. The audited project is `.../OneDrive/Desktop/AgriGuard/AgriGuard_setup_kit` (the assembled copy with
   `app.py`, dashboard and tests), not the unapplied `Downloads/AgriGuard_*` patch kits.
2. S1 "one short fixed move" reuses `MOVE,F,250` / `MOVE,B,250` via `STEP_PULSE_MS = 250`, matching firmware
   `MOVE_MS_DEFAULT`/`MOVE_MS_MAX`. `ARM` and fresh serial data are still required (existing safety).
3. S2: the upload endpoint is kept but disabled by default (`AGRIGUARD_DEV_UPLOAD=1` to enable, 404
   otherwise, never in the UI), so the HTTP smoke test can still create a photo without a camera.
   Production behaviour is capture-only.
4. S3 candidate ids are in-memory (`cand_` + 12 hex). A backend restart invalidates them; Select then
   returns 400 and the user must re-detect (retake is allowed). Detection results are kept per photo
   (50 candidates/photo, 20 photos) so re-running detection does not invalidate an older click.
5. "Click-only" also removed the "Use best" shortcut; only a canvas click on a candidate box selects.
6. Default name "Plant N" follows the sequential plant number. If a user-renamed plant already owns
   that name, a " (2)" suffix is used instead of failing the Select.
7. Simulated arrivals use `source: "simulated"`, `valid: true`. A controller without a pose records
   `source: "encoder_odometry"`, `valid: false`, zeros (per spec).
8. Simulated travel duration defaults to 3 s (`AGRIGUARD_TRAVEL_SECONDS`); progress advances whenever the
   dashboard/status/action guards poll, so no background thread or fake timer is used.
9. Deleting the travelling plant aborts its job first. STOP aborts the job even if the serial write
   fails; the serial error is still returned.
10. Arrival capture failure ends the job and plant as `FAILED` (no photo/pose invented).
11. Pre-audit plants keep loading: `photo_id` is migrated to `selected_photo_id`; a missing status is
    displayed as "incomplete" (patrol must only use `ARRIVED`).
12. The pick panel is out of scope; it still receives the transient clicked box via `S.box`.

## Needs firmware / hardware

- **No firmware change is required for this task.** Single steps reuse `MOVE,<F|B>,250`; STOP/latch,
  heartbeat and encoder reporting already exist.
- Real `TravelController` is intentionally not implemented (algorithm being designed separately).
- Encoder-odometry pose from HOME (`x_mm`, `y_mm`, `heading_deg`): firmware sends raw `ENC` counts, but
  wheel geometry/kinematics are unverified, so the real pose is still `valid: false`.
- Real CSI capture at arrival and a real detector model/labels (`AGRIGUARD_DETECTOR`, `AGRIGUARD_CAMERA`).
- Physical verification with wheels raised: one press = one 250 ms pulse, no overlap, STOP during travel.
- ToF approach values (firmware sends `TOF`, but sensor mounting/scale are unverified).
- Browser check of the rewritten dashboard (not performed here).

## Addendum: simplified setup + operator-only navigation (A1)

Setup no longer picks-and-travels. It captures **one frozen frame**, saves each
clicked box as a **named** plant, and then hands over to the patrol tab. Navigation
and the pick sequence now live in the Operator Console.

| Requirement | Status | Where |
|---|---|---|
| Setup shows the live robot camera and asks the operator to place the robot so it can see every plant | DONE | `static/index.html` `#b-cap` + `#place-note` "Place the robot where it can see every plant in the bed…" |
| Capture replaces the live footage with the current photo and detection result | DONE | `showPhoto()` calls `setFrozen(true)`: the stream URL is dropped, the still is drawn into `#cv`, `Frozen frame — not live` tag, `Back to live view` restores the stream |
| Each detected box is clicked and named individually | DONE | `cv.onclick` → `showNamePop()` popover pre-filled `Plant N` → `#b-save-plant` → `POST /api/plants/map` |
| Setup finishes when the plants are mapped, then Patrol starts | DONE | `POST /api/setup/finish` accepts `MAPPED` plants; `steps()` says "press Finish Setup, then open 2. Autonomous Patrol" |
| One frame for the whole setup (boxes stay aligned) | DONE | setup doc `capture {photo_id,width,height}`; `SetupStore.set_capture()` refuses a new frame while plants exist (409); `create_plant()` refuses an off-frame photo |
| Mapping never drives the robot | DONE | `store.create_plant()` writes `status "MAPPED"`; `POST /api/plants/map` does not touch the travel controller and works with `AGRIGUARD_TRAVEL=off` |
| Navigation moved out of the setup tab | DONE | card with the same ids (`t-state`, `t-plant`, `t-prog`, `t-prog-bar`, `t-pose`, `t-hint`, `b-abort`) now sits in `#operator-workspace` with `#nav-plant` + `#b-nav-select` |
| Pick sequence moved to the console | DONE | `pick_panel.js` mounts into `#pick-mount`; target is the operator-selected plant box (`S.opPlant`), not a transient canvas click |
| Mapped plants are read-only during setup | DONE | setup list has no Rename/Delete; edits, navigation, picking are operator-only |
| Operator-only routes are enforced server-side | DONE (mode marker) | `operator_route()` requires `X-AgriGuard-Operator: 1`; otherwise `403 Operator console required` |
| Old one-shot select/travel route | REMOVED | `POST /api/plants/select` returns `410` pointing to `/api/plants/map` and `/api/plants/<id>/select` |

New/changed endpoints:

- `POST /api/plants/map {photo_id, candidate_id, name?}` → `201 {plant (MAPPED), capture}` (setup, any tab).
- `POST /api/plants/<plant_id>/select` → `201 {plant, travel}` (**operator header required**) — starts a travel job for an existing `MAPPED`/`ARRIVED`/`FAILED`/`ABORTED` plant, marks it `TRAVELING` first.
- `POST /api/setup/capture {photo_id}` → re-freezes the frame on an existing photo (refused while plants exist).
- `POST /api/photo/capture` now also freezes the setup frame and returns `capture` (or `capture_note` when refusing).

Tests: `S2…test_ui_has_no_upload_and_no_drawing`, `S4SelectCreatesPlantTests` (map + duplicate name + travel-off + legacy 410), `OperatorNavigationTests` (header gate, job start, 404, finish), `ArmApiCase` travel-pose gate, plus `smoke_http_test.py` (54/54) and `tests/test_all.py` store cases.

### Limits you should know

1. **`X-AgriGuard-Operator` is a mode marker, not authentication.** The console is
   hidden in the browser unless `?operator=1` / Ctrl+Shift+O is used, but anyone who
   can reach the Jetson can send the header. Do not treat this as access control.
2. **The frozen frame is one photo.** Detection boxes are normalised against it, so
   a new capture is refused once plants exist; delete the plants to start over.
   `POST /api/setup/capture` exists for the "same photo, re-freeze" edge case.
3. **Patrol is untouched.** `FullMissionPlayer` still runs its own presentation state
   machine and does not read `MAPPED` plants; making patrol consume mapped plants is
   a separate task.
4. **Frozen-frame alignment** assumes the still and the live branch share the 4:3
   framing the README describes. The live stream is never overlaid with boxes; boxes
   are only drawn on the still, and remember the *full* photo is shown (not a crop).
5. **No browser was available here.** UI behaviour was verified by static HTML
   assertions plus the HTTP flow (capture → map → finish → 403 navigation); a real
   phone/tablet pass is still required.

## Two-monitor live demo (Demo View + Operator Console)

Use two browser windows on the same PC against the same Jetson address:

| Monitor | URL | Shows |
|---|---|---|
| 1 (audience) | `http://<jetson>:5000/` | Live Robot Camera, Setup naming flow, Auto Patrol with the **Current Robot Action** banner, Mapped Plants with live badges |
| 2 (operator) | `http://<jetson>:5000/?operator=1` | Everything manual: Live Patrol Controls, Remote Control, Autonomous Navigation, Arm presets/sliders, Travel Overrides, Pick sequence; debug panels collapsed |

They share state through `BroadcastChannel('agriguard_demo_sync')` with a
`localStorage` + `storage` event fallback. No backend endpoint or socket is involved,
so both windows must be in the **same browser profile** (different browsers are
separate storage partitions; only same-origin BroadcastChannel does not cross them).

### Operator actions and what the audience sees

| Operator presses | Monitor 1 shows |
|---|---|
| `Soil` / `Soil insert` arm preset (sent OK) | "Collecting soil moisture data" |
| Any `Grip A`…`Grip G` preset (sent OK) | "Harvesting" |
| `Water pump` (started OK) | "Watering plant" |
| `Treat pump` (started OK) | "Applying treatment" |
| `Both pumps` (started OK) | "Watering & applying treatment" |
| A plant button under Live Patrol Controls | that card gets a green border + **Active** badge |
| `Sick` / `Partially Sick` / `Healthy` | the matching **Health** badge |
| `Ripe` checkbox | **Ripe · Ready** badge appears/disappears |
| `Needs Water` / `Moisture OK` | the matching **Soil** badge |
| `Capture & Detect` → `Use Detection Result` | the best detection's class is mapped to Health/Ripe (strawberry/tomato/ripe → Healthy + Ripe; partial/spot/lesion → Partially Sick; sick/disease/pest → Sick); manual buttons still override |
| `Clear Action / Idle` | banner returns to "Idle" |

An action banner is only published when the robot **accepted** the command; a refused
preset or a locked pump leaves the banner unchanged.

### Manual verification for the two-monitor pass

1. Open `/` and `/ ?operator=1` in two windows; on `/` confirm there is no remote
   pad, no pump buttons, no arm presets, no pick card and **no patrol progress bar**.
2. Press each row of the table above on the operator window and confirm Monitor 1
   updates within a moment, without reloading.
3. Switch Monitor 1 between `1. First-Time Setup` and `2. Autonomous Patrol` and
   confirm the camera stream does not restart or blank.
4. Reload Monitor 1: the last action, active plant and badges are restored from
   `localStorage`.

