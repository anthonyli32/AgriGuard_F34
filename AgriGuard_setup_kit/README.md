# AgriGuard setup-phase kit

Human-guided setup: verify firmware, read encoders, make short single steps, capture a photo with the
camera, run detection, click a detected box and press Select. The plant is created and auto-travel
starts. Auto-travel is off by default; `AGRIGUARD_TRAVEL=sim` enables the simulation. No patrol, pumps,
or gripper.

## Layout
- `firmware/agriguard_setup/` - Mega sketch (`config.h`, `gripper.h`, `.ino`)
- `backend/` - Flask app (`app.py`), `agriguard/` modules, `static/index.html`, `tests/`
- `tools/serial_smoke_test.py` - read-only serial check
- `docs/` - protocol, pins/conflicts, gripper plan

## Bring-up order (do not skip steps)
1. **Back up** your current Mega sketches and `app.py`. This kit replaces them; pump code is not included.
2. Disconnect pump/arm power. Disconnect the flame sensor from **A1**.
3. Wheels raised. Open `firmware/agriguard_setup/agriguard_setup.ino` in Arduino IDE (Mega 2560), upload.
4. Close the Serial Monitor. On the Jetson run `python3 tools/serial_smoke_test.py /dev/ttyUSB0`.
   Expect `READY,AGRIGUARD_SETUP,1` and `ENC,...`. No wheel should move.
5. `cd backend && pip3 install -r requirements.txt && python3 app.py` (set `AGRIGUARD_PORT` if needed;
   `AGRIGUARD_CAMERA=none` to disable CSI capture).
6. Open `http://<jetson-ip>:5000`. Banner must say "Setup firmware verified".
7. With wheels raised: Set HOME, Arm, then use "Step forward"/"Step back". One press = one fixed
   250 ms step (no press-and-hold); compare encoder movement. Then STOP and Reset latch.
8. Optional live view: the Setup card shows the robot camera (press "Back to live view" if it is
   paused). Preview is not used for detection or selection.
9. Place the robot so it can see every plant in the bed, then press **Capture & freeze view**. The
   photo replaces the live footage and detection runs automatically.
10. Click each detected box, type a name (pre-filled `Plant N`) and press **Save plant**. Plants are
    saved as `MAPPED`; nothing moves. Re-capturing is refused once plants are mapped.
11. Rename a plant while it travels if needed from the Operator Console; Abort travel (or STOP) ends
    the job as ABORTED. Restart the app and confirm the plant/status reloads.
12. Press **Finish Setup**, then open **2. Autonomous Patrol**.

Navigation and picking are **Operator Console** actions (`?operator=1` or Ctrl+Shift+O):
pick a mapped plant under **Autonomous Navigation** and press **Navigate to plant** (it starts a
travel job), or use the per-plant **Navigate** button. The pick card targets the selected plant.
Auto-travel is still off by default; `AGRIGUARD_TRAVEL=sim` enables the simulation, and mapping
works with travel off.

Preview and still capture share one lazy-started GStreamer camera owner. Preview uses a separate,
aspect-preserving reduced-size branch (1224×924 by default, the same 4:3 ratio as the still); still
photos retain the existing 3264×2464 source dimensions (the plant-capture canvas shows them at 1280 wide).
Both dashboard images use the same stage and sizing rules, so the live view and the captured photo are
framed identically; the 1-2 px difference at 1224 vs 1280 is below one display pixel.
The camera is not opened at backend startup, and preview frames never enter the saved-photo,
detection, or plant-selection workflow. Run one threaded Flask server process only; multiple worker
processes would each own a separate camera adapter.

## Observation-only dry run (no motor output)

After detection on a saved still, click a box and use **Start dry run for selected candidate**.
The backend validates the server-issued candidate, leases the same camera owner for fresh
full-resolution frames, runs the existing detector/post-processing through a temporary JPEG, and
associates the result with a dedicated pinned tracker. It does not change the normal picker tracker,
saved photo, candidate list, plant records, or serial link. Ambiguous first association and stale
inference frames fail closed; subsequent target ambiguity is reported instead of switching targets.
The first-frame association requires center distance <= 0.12 and IoU >= 0.20; later pinned-track
updates require center distance <= 0.08 and IoU >= 0.25. Distances use normalized box centers, both
gates must pass, and multiple matches are ambiguous. These provisional image-space thresholds are
not calibrated for a moving camera and do not distinguish visually identical plants. Class labels
are only a consistency filter, not identity evidence.

The dashboard labels this **NO MOTOR OUTPUT**. Arm/link/encoder readiness is observed from backend
telemetry, but there is no calibrated path-clear or arrival policy: `path_clear` remains unknown,
arrival remains unverified, the dry-run controller is not evaluated, and the reported intent remains
`STOP`. Front ToF is not used as an obstacle-clear signal. A frame timestamp is backend monotonic
receipt time, not sensor exposure time. The UI shows box coordinates as text rather than overlaying
them on an unsynchronized preview frame.

The observation endpoints are `GET /api/travel/dryrun/status`,
`POST /api/travel/dryrun/start` (only `photo_id` and `candidate_id`), and
`POST /api/travel/dryrun/abort`. Start requires an available configured detector and an existing
candidate; the camera remains lazy and is opened only after this explicit request. This feature is
not real auto-travel and does not create a `TravelJob` or plant-arrival record.

## Workflow settings
| Variable | Meaning |
|---|---|
| `AGRIGUARD_TRAVEL` | `off` (default), `manual` (manual remote-control travel), `sim` (deterministic simulated arrival) or `real` (fails at startup: not implemented) |
| `AGRIGUARD_TRAVEL_SECONDS` | simulated travel duration, default 3 s |
| `AGRIGUARD_DEV_UPLOAD` | `1` enables the dev-only JPEG upload endpoint; default off (404) |
| `AGRIGUARD_DEV_COMMANDS` | `1` allows `MOVE,*`/`GRIP,*` through `/api/command`; default off (403). STOP/RESET/ARM are always allowed |
| `AGRIGUARD_CAMERA` | `gstreamer` (default CSI) or `none` |
| `AGRIGUARD_CAMERA_WIDTH` / `HEIGHT` / `FPS` | CSI source dimensions and rate (default `3264x2464`, `21` FPS) |
| `AGRIGUARD_PREVIEW_WIDTH` | Preview maximum width, 160–1280 pixels (default 1280) |
| `AGRIGUARD_PREVIEW_HEIGHT` | Preview maximum height, 90–960 pixels (default 960; derived preview 1224×924 for the default source, exactly 1/8 of it and the same 4:3 ratio as the still photo) |
| `AGRIGUARD_PREVIEW_FPS` | Preview maximum frame rate, 1–5 FPS (default 5) |
| `AGRIGUARD_DETECTOR` | detector backend (default `subprocess` with the installed plant model; see `docs/DETECTION.md`) |
| `AGRIGUARD_ARM_BENCH` | Enables `POST /api/arm/init` from `DETACHED`, `PARTIAL`, or `INITIALIZED` (needs `confirm: true`, a passing preflight, no travel job). Default on; set `0` to disable. Only for a Mega built with `ENABLE_ARM=1` and `ENABLE_ARM_COMMISSIONING=1`. Detached INIT commands the travel pose directly and does not confirm physical arrival. There is no HOME route. |
| `AGRIGUARD_REQUIRE_ARM_POSE` | `1` makes `POST /api/plants/<id>/select` return 409 "Arm not in travel pose" unless the arm reports INITIALIZED at the measured pose. Default off; mapping is never gated |

Endpoints: `GET /api/camera/status`, `GET /api/camera/stream`,
`POST /api/setup/step`, `POST /api/plants/map`, `POST /api/plants/<id>/select`
(operator console only), `GET /api/travel/status`,
`POST /api/travel/abort`, `PATCH /api/plants/<id>` (rename). See `docs/WORKFLOW_AUDIT.md`.

### Jetson preview deployment after review
1. Back up the current backend files, then copy the reviewed backend changes to the Jetson.
2. Keep the existing CSI sensor mode, GStreamer plugins, and Python environment; this change adds no
   Python package dependency. Do not start multiple app worker processes.
3. Optionally set the validated `AGRIGUARD_PREVIEW_*` variables, then start the normal app once with
   `cd backend && python3 app.py`.
4. Open the dashboard and check `/api/camera/status`. Start preview explicitly, verify live/stale
   status, stop preview, then use the existing Capture photo action and confirm its still dimensions.
5. If preview reports a startup error, verify the existing `gst-launch-1.0`, CSI, `nvjpegenc`,
   `nvvidconv`, and `videorate` plugins on the Jetson. No hardware or performance claim is implied
   until tested there.

### Observation-only deployment after review
1. Back up `backend/agriguard/camera.py`, `backend/agriguard/vision/service.py`,
   `backend/agriguard/link.py`, `backend/agriguard/travel_observation.py`,
   `backend/app.py`, and `backend/static/index.html` on the Jetson.
2. Copy the reviewed versions of those six files into the matching backend paths. Keep the existing
   data directory, camera configuration, detection model/configuration, and Python environment;
   this change adds no dependency.
3. Stop the existing Flask process manually, install no packages, and start exactly one normal
   threaded backend process using the existing launch command. Do not start a second camera-owning
   process.
4. First verify the existing capture/detection/selection workflow. Then select a detected candidate,
   start **Auto-travel observation**, and verify it reports `STOP`,
   `BLOCKED_UNCALIBRATED_PATH_POLICY`, `controller_evaluated: false`, and
   `arrival_verified: false`. Abort the observation and confirm the normal still photo and candidate
   remain unchanged.
5. This validates only read-only observations. Keep the real travel executor disabled; there is no
   path-clear or arrival calibration in this phase.

## What was and was not tested
Reported but **unverified**: a firmware syntax check against a mock Arduino header (default build and
gripper-enabled-calibrated build; uncalibrated gripper build correctly fails). The harness is not included
in this kit, so the compile claim cannot be reproduced here and no firmware compile result is claimed.
Tested here (no hardware): **249 Python unit tests, 1 skipped**, including synthetic camera, detector,
target-association, dry-run, workflow, and safety cases. The earlier **52 HTTP smoke checks**
(`smoke_http_test.py`, camera=none, travel off/sim, the `real` startup refusal and the in-process
detect/pick guards) were not rerun for this observation phase.
**Not tested:** the dashboard in a real browser, the real Arduino, serial timing, the CSI capture
command, a real detection model, and the Jetson's Python 3.6 environment.

## Known limits
- Encoder values are wheel-travel estimates, not a verified robot position. `relative_pose` comes from the
  travel controller; the simulated controller reports source `simulated`, and no pose is invented when a
  controller cannot provide one (`encoder_odometry`, `valid: false`).
- Set HOME requires fresh `ENC` lines; the app refuses (409) rather than storing an empty snapshot.
- Only forward/back steps exist. Rotation/strafe directions are unverified, so they are not exposed.
- Detection runs only when `AGRIGUARD_DETECTOR` is configured; without it the UI says "detector
  unavailable" and nothing can be selected. Boxes are never drawn or typed by hand.
- Auto travel is a framework: `AGRIGUARD_TRAVEL=off` (default) or `sim`; `real` fails at startup
  ("not implemented"). Only one job at a time; capture/home/finish/steps/select are locked while it runs.
- Photo upload is a dev-only endpoint (`AGRIGUARD_DEV_UPLOAD=1`, default 404) and is not in the UI.
- STOP is a software stop. Keep a physical motor-power switch reachable.
- Setup data lives in `backend/data/` (JSON + JPEG); finished setups are read-only.
