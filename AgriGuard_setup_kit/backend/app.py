"""AgriGuard setup-phase dashboard backend (Python 3.6 compatible)."""
import os
import time
from urllib.parse import urlsplit

from flask import (
    Flask,
    Response,
    jsonify,
    request,
    send_file,
    send_from_directory,
)

from agriguard.camera import CameraError, NullDetector, make_camera
from agriguard.link import ArduinoLink
from agriguard.commissioning import commissioning_status
from agriguard.sensors import sensor_status
from agriguard.preflight import arm_in_travel_pose, command_is_gated, failing_blockers, run_preflight
from agriguard.protocol import ARM_JOINT_LIMITS, FIRMWARE_ID, FIRMWARE_PROTO
from agriguard.store import SetupStore, StoreError
from agriguard.pick.routes import register_pick
from agriguard.travel import (DisabledTravelController, TravelError,
                              make_travel_controller)
from agriguard.vision.adapter import NullDetector as VisionNullDetector, make_detector
from agriguard.vision.routes import register_vision
from agriguard.travel_observation import ObservationError, TravelObservationService
from agriguard.test_scan import TestScanController, SCAN_POSE, SECOND_POSE
from agriguard.mission import FullMissionPlayer, MissionError
from agriguard.demo import (DemoStore, DemoPlayer, DemoError,
                            ThreePlantScenarioStore, ThreePlantScenarioPlayer,
                            three_plant_scenario, validate_three_plant_scenario)

HERE = os.path.dirname(os.path.abspath(__file__))
STEP_PULSE_MS = 250     # one button press = one firmware pulse (MOVE_MS_DEFAULT)
# /api/command is a narrow control channel. Motion/arm commands have dedicated
# guarded routes (/api/setup/step, /api/pick/*); they are refused here unless the
# operator explicitly enables the dev escape hatch.
SAFE_COMMANDS = frozenset(["STOP", "RESET", "ARM"])
DEV_COMMAND_PREFIXES = frozenset(["MOVE", "GRIP"])


def create_app(link, store, camera, detector=None, vision_detector=None,
               travel=None, dev_upload=None, dev_commands=None):
    vision_detector = vision_detector or VisionNullDetector()
    app = Flask(__name__, static_folder=None)
    app.config["MAX_CONTENT_LENGTH"] = 16 * 1024 * 1024
    detector = detector or NullDetector()
    travel = travel or DisabledTravelController()
    if dev_upload is None:
        dev_upload = os.getenv("AGRIGUARD_DEV_UPLOAD", "0") == "1"
    if dev_commands is None:
        dev_commands = os.getenv("AGRIGUARD_DEV_COMMANDS", "0") == "1"
    arm_bench = os.getenv("AGRIGUARD_ARM_BENCH", "1") == "1"
    arm_first_attach = os.getenv("AGRIGUARD_ARM_FIRST_ATTACH", "0") == "1"
    arm_calibration = os.getenv("AGRIGUARD_ARM_CALIBRATION", "0") == "1"
    require_arm_pose = os.getenv("AGRIGUARD_REQUIRE_ARM_POSE", "0") == "1"
    camera_status = {"last_error": None}
    remote_state = {
        "mode": "REAL",
        "active": False,
        "unlocked": True,
        "command": "STOP",
        "heading_deg": 0,
        "speed": 0,
    }
    full_mission = FullMissionPlayer(clock=time.time)

    def same_origin():
        origin = request.headers.get("Origin")
        return bool(origin) and urlsplit(origin).netloc == request.host

    def guarded(fn):
        def wrapper(*a, **kw):
            if not same_origin():
                return jsonify(error="Same origin required"), 403
            try:
                return fn(*a, **kw)
            except (StoreError, TravelError, ObservationError, DemoError, MissionError) as e:
                return jsonify(error=str(e)), e.status
        wrapper.__name__ = fn.__name__
        return wrapper

    def travel_busy():
        travel.poll()
        return travel.active()

    def refuse_if_travelling(action):
        if travel_busy():
            return jsonify(error="Auto travel in progress: %s is disabled until it ends" % action), 409
        return None

    OPERATOR_HEADER = "X-AgriGuard-Operator"

    def operator_route(fn):
        """Operator-console-only route.

        The dashboard hides the console behind ?operator=1 / Ctrl+Shift+O and
        sends ``X-AgriGuard-Operator: 1`` from it. This is a mode marker, NOT
        authentication: anyone who can reach the Jetson can send the header.
        """
        def wrapper(*a, **kw):
            if request.headers.get(OPERATOR_HEADER) != "1":
                return jsonify(error="Operator console required (%s: 1)" % OPERATOR_HEADER), 403
            try:
                return fn(*a, **kw)
            except (StoreError, TravelError, ObservationError, DemoError, MissionError) as e:
                return jsonify(error=str(e)), e.status
        wrapper.__name__ = fn.__name__
        return wrapper

    def setup_summary():
        s = store.current()
        if not s:
            return None
        return {"id": s["id"], "name": s["name"], "status": s["status"],
                "home": s["home"], "capture": s.get("capture"), "plants": s["plants"]}

    def camera_snapshot():
        status_fn = getattr(camera, "status", None)
        if not callable(status_fn):
            return {
                "running": False,
                "latest_frame_age_s": None,
                "width": None,
                "height": None,
                "viewer_count": 0,
                "last_error": camera_status["last_error"],
                "frame_sequence": None,
            }
        result = status_fn()
        if not result.get("last_error"):
            result["last_error"] = camera_status["last_error"]
        return result

    def _preflight(snap=None):
        """Read-only checks. Uses the snapshot it is given (never the HTTP route)."""
        d = dict(snap) if snap is not None else link.snapshot()
        cam = {"kind": camera.name, "last_error": camera_snapshot()["last_error"]}
        return run_preflight(d, cam, time.time())

    def refuse_if_preflight_fails():
        pf = _preflight()
        if not pf["blocking_ok"]:
            blockers = failing_blockers(pf)
            return jsonify(error="Preflight failed: " + ", ".join(blockers),
                           failing=blockers), 409
        return None

    @app.route("/")
    def index():
        return send_from_directory(os.path.join(HERE, "static"), "index.html")

    @app.route("/api/status")
    def status():
        d = link.snapshot()
        d["setup"] = setup_summary()
        d["camera"] = camera.name
        d["camera_preview"] = camera_snapshot()
        d["detector_available"] = bool(vision_detector.available)
        d["travel"] = travel.snapshot()
        pf = _preflight(d)
        d["preflight"] = {"ok": pf["ok"], "blocking_ok": pf["blocking_ok"]}
        d["test_scan"] = test_scan.poll()
        d["demo"] = demo_player.snapshot()
        d["mission"] = full_mission.snapshot()
        return jsonify(d)

    @app.route("/api/serial/diagnostic")
    def serial_diagnostic():
        snapshot = link.snapshot()
        return jsonify(
            expected_id=FIRMWARE_ID,
            expected_proto=FIRMWARE_PROTO,
            connected=snapshot.get("connected"),
            verified=snapshot.get("firmware_verified"),
            firmware=snapshot.get("firmware"),
            last_rx_age=snapshot.get("last_rx_age"),
            last_open_error=snapshot.get("last_open_error"),
            events=snapshot.get("events"),
        )

    @app.route("/api/caps/refresh", methods=["POST"])
    @guarded
    def caps_refresh():
        ok, msg = link.send("CAPS")
        if not ok:
            return jsonify(error=msg), 409
        return jsonify(status="SENT", command="CAPS", note="wait for fresh CAPS telemetry"), 202

    @app.route("/api/serial/reconnect", methods=["POST"])
    @guarded
    def serial_reconnect():
        link.reconnect()
        return jsonify(status="RECONNECTING",
                       note="serial port will reopen automatically"), 202

    @app.route("/api/sensors/status")
    def sensors_status():
        return jsonify(sensor_status(link.snapshot()))

    @app.route("/api/camera/status")
    def camera_status_get():
        return jsonify(camera_snapshot())

    @app.route("/api/camera/stream")
    def camera_stream():
        origin = request.headers.get("Origin")
        fetch_site = request.headers.get("Sec-Fetch-Site")
        if (origin and not same_origin()) or (
            fetch_site and fetch_site != "same-origin"
        ):
            return jsonify(error="Same origin required"), 403
        camera_status["last_error"] = None
        try:
            token = camera.open_preview()
        except CameraError as e:
            camera_status["last_error"] = str(e)
            return jsonify(error=str(e)), 503
        camera_status["last_error"] = None

        def generate():
            try:
                for frame in camera.preview_frames(token):
                    headers = (
                        b"--frame\r\n"
                        b"Content-Type: image/jpeg\r\n"
                        b"Content-Length: %d\r\n"
                        b"X-Frame-Sequence: %d\r\n"
                        b"X-Capture-Monotonic: %.6f\r\n\r\n"
                        % (
                            len(frame.data),
                            frame.sequence,
                            frame.timestamp,
                        )
                    )
                    yield headers + frame.data + b"\r\n"
            except CameraError as e:
                camera_status["last_error"] = str(e)
            finally:
                camera.close_preview(token)

        response = Response(
            generate(),
            mimetype="multipart/x-mixed-replace; boundary=frame",
        )
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
        response.headers["X-Accel-Buffering"] = "no"
        response.call_on_close(lambda: camera.close_preview(token))
        return response

    @app.route("/api/preflight")
    def api_preflight():
        return jsonify(_preflight())

    # ---- arm: bench INIT, including detached startup positioning ----------
    # DETACH is bench-serial only. Both routes need
    # AGRIGUARD_ARM_BENCH=1 and only talk to a Mega built with ENABLE_ARM=1.
    # Firmware still rejects INIT while ENABLE_ARM_COMMISSIONING is 0.
    def arm_post(kind, command, allowed_states, note="written to serial; not confirmed executed"):
        snap = link.snapshot()
        pf = _preflight(snap)
        if not pf["blocking_ok"]:
            blockers = failing_blockers(pf)
            return jsonify(error="Preflight failing: " + ", ".join(blockers),
                           failing=blockers), 409
        busy = refuse_if_travelling("Arm %s" % kind)
        if busy:
            return busy
        arm = snap.get("arm") or {}
        if arm.get("state") not in allowed_states:
            return jsonify(error="Arm state %s does not allow %s" % (arm.get("state") or "unknown", kind)), 409
        ok, msg = link.send(command)
        if not ok:
            return jsonify(error=msg), 409
        return jsonify(status="SENT", command=command, note=note), 202

    @app.route("/api/arm/teach-start", methods=["POST"])
    @guarded
    def arm_teach_start():
        if not arm_bench:
            return jsonify(error="Arm bench mode is off (set AGRIGUARD_ARM_BENCH=1)"), 409
        body = request.get_json(silent=True) or {}
        if body.get("confirm") is not True:
            return jsonify(error="confirm=true required"), 400
        angles = body.get("angles")
        if (not isinstance(angles, list) or len(angles) != 5 or
                any(isinstance(angle, bool) or not isinstance(angle, int)
                    for angle in angles)):
            return jsonify(error="angles must be five integer degrees"), 400
        for angle, (low, high) in zip(angles, ARM_JOINT_LIMITS):
            if not low <= angle <= high:
                return jsonify(error="angles out of configured joint bounds %s" % (ARM_JOINT_LIMITS,)), 400
        command = "ARMPOSE,TEACH," + ",".join(str(angle) for angle in angles)
        return arm_post(
            "teach-start", command, ("DETACHED",),
            note=("written to serial; position the unpowered arm at the supplied angles first; "
                  "these are user-taught commands, not measured position feedback"))

    @app.route("/api/arm/commissioning/status")
    def arm_commissioning_status():
        snap = link.snapshot()
        travel_active = bool(travel.active())
        return jsonify(commissioning_status(
            snap,
            arm_bench=arm_bench,
            first_attachment=arm_first_attach,
            calibration_motion=arm_calibration,
            travel_active=travel_active,
        ))

    @app.route("/api/arm/init", methods=["POST"])
    @guarded
    def arm_init():
        if not arm_bench:
            return jsonify(error="Arm bench mode is off (set AGRIGUARD_ARM_BENCH=1)"), 409
        if (request.get_json(silent=True) or {}).get("confirm") is not True:
            return jsonify(error="confirm=true required"), 400
        return arm_post(
            "init",
            "ARMPOSE,INIT",
            ("DETACHED", "PARTIAL", "INITIALIZED"),
            note=("startup positioning requested; written to serial, "
                  "not confirmed executed or physically measured"),
        )

    @app.route("/api/arm/target", methods=["POST"])
    @guarded
    def arm_target():
        if not arm_bench:
            return jsonify(error="Arm bench mode is off (set AGRIGUARD_ARM_BENCH=1)"), 409
        body = request.get_json(silent=True) or {}
        if body.get("confirm") is not True:
            return jsonify(error="confirm=true required"), 400
        angles = body.get("angles")
        if (not isinstance(angles, list) or len(angles) != 5 or
                any(isinstance(angle, bool) or not isinstance(angle, int)
                    for angle in angles)):
            return jsonify(error="angles must be five integer degrees"), 400
        for angle, (low, high) in zip(angles, ARM_JOINT_LIMITS):
            if not low <= angle <= high:
                return jsonify(error="angles out of configured joint bounds %s" % (ARM_JOINT_LIMITS,)), 400
        command = "ARMPOSE,TARGET," + ",".join(str(angle) for angle in angles)
        return arm_post(
            "target",
            command,
            ("DETACHED", "PARTIAL", "INITIALIZED"),
            note="target pose requested; written to serial, not confirmed physically reached",
        )

    @app.route("/api/arm/joint", methods=["POST"])
    @guarded
    def arm_joint():
        if not arm_bench:
            return jsonify(error="Arm bench mode is off (set AGRIGUARD_ARM_BENCH=1)"), 409
        body = request.get_json(silent=True) or {}
        if body.get("confirm") is not True:
            return jsonify(error="confirm=true required"), 400
        index = body.get("index")
        angle = body.get("angle")
        if (isinstance(index, bool) or not isinstance(index, int) or
                isinstance(angle, bool) or not isinstance(angle, int)):
            return jsonify(error="index and angle must be integers"), 400
        if not 0 <= index < 5:
            return jsonify(error="index must be from 0 to 4"), 400
        low, high = ARM_JOINT_LIMITS[index]
        if not low <= angle <= high:
            return jsonify(error="angle out of configured joint bounds [%d,%d]" % (low, high)), 400
        command = "J%d %d" % (index + 1, angle)
        return arm_post(
            "joint",
            command,
            ("DETACHED", "PARTIAL", "INITIALIZED"),
            note="joint test command written to serial; movement not confirmed",
        )

    @app.route("/api/arm/detach", methods=["POST"])
    @guarded
    def arm_detach():
        if not arm_bench:
            return jsonify(error="Arm bench mode is off (set AGRIGUARD_ARM_BENCH=1)"), 409
        if (request.get_json(silent=True) or {}).get("confirm") is not True:
            return jsonify(error="confirm=true required"), 400
        return arm_post(
            "detach",
            "ARMPOSE,DETACH",
            ("PARTIAL", "INITIALIZED"),
            note="arm servos detached; support the arm before releasing servo torque",
        )

    @app.route("/api/arm/preset", methods=["POST"])
    @guarded
    def arm_preset():
        if not arm_bench:
            return jsonify(error="Arm bench mode is off (set AGRIGUARD_ARM_BENCH=1)"), 409
        body = request.get_json(silent=True) or {}
        if body.get("confirm") is not True:
            return jsonify(error="confirm=true required"), 400
        angles = body.get("angles")
        if (not isinstance(angles, list) or len(angles) != 5 or
                any(isinstance(angle, bool) or not isinstance(angle, int)
                    for angle in angles)):
            return jsonify(error="angles must be five integer degrees"), 400
        for angle, (low, high) in zip(angles, ARM_JOINT_LIMITS):
            if not low <= angle <= high:
                return jsonify(error="angles out of configured joint bounds %s" % (ARM_JOINT_LIMITS,)), 400
        snap = link.snapshot()
        pf = _preflight(snap)
        if not pf["blocking_ok"]:
            blockers = failing_blockers(pf)
            return jsonify(error="Preflight failed: " + ", ".join(blockers),
                           failing=blockers), 409
        sent = []
        for index, angle in enumerate(angles):
            command = "J%d %d" % (index + 1, angle)
            ok, msg = link.send(command)
            if not ok:
                return jsonify(error=msg, sent=sent), 409
            sent.append(command)
        return jsonify(status="SENT", sent=sent,
                       note="five joint targets written sequentially"), 202

    @app.route("/api/command", methods=["POST"])
    @guarded
    def command():
        cmd = (request.get_json(silent=True) or {}).get("command")
        if not isinstance(cmd, str):
            return jsonify(error="command must be a string"), 400
        cmd = cmd.strip()
        if not cmd:
            return jsonify(error="command must be a non-empty string"), 400
        prefix = cmd.split(",", 1)[0]
        if cmd not in SAFE_COMMANDS and not (dev_commands and prefix in DEV_COMMAND_PREFIXES):
            return jsonify(error="Command not allowed on /api/command: %s. Use /api/setup/step "
                                 "or the pick panel." % cmd), 403
        if command_is_gated(cmd):
            # ARM and MOVE only; STOP/RESET are never gated (abort must always work).
            blocked = refuse_if_preflight_fails()
            if blocked:
                return blocked
        if cmd == "STOP":
            # STOP always ends an auto-travel job, even if the serial write fails.
            try:
                travel.abort()
            except TravelError:
                pass
            test_scan.abort("STOP requested")
            demo_player.abort("STOP requested")
        ok, msg = link.send(cmd)
        if not ok:
            return jsonify(error=msg), 409
        return jsonify(status="SENT", command=cmd, note="written to serial; not confirmed executed"), 202

    @app.route("/api/encoders/zero", methods=["POST"])
    @guarded
    def zero():
        if not link.zero_encoders():
            return jsonify(error="No fresh encoder data"), 409
        return jsonify(status="ZEROED")

    @app.route("/api/setups")
    def setups():
        return jsonify(store.list_setups())

    @app.route("/api/setup", methods=["POST"])
    @guarded
    def setup_create():
        name = (request.get_json(silent=True) or {}).get("name")
        store.create_setup(name)
        return jsonify(setup_summary()), 201

    @app.route("/api/setup/load", methods=["POST"])
    @guarded
    def setup_load():
        store.load_setup((request.get_json(silent=True) or {}).get("id"))
        return jsonify(setup_summary())

    @app.route("/api/setup/home", methods=["POST"])
    @guarded
    def setup_home():
        busy = refuse_if_travelling("Set HOME")
        if busy:
            return busy
        snap = link.encoder_snapshot()
        # A HOME record with no encoder data is a false record: refuse it
        # instead of storing null and reporting success.
        if not snap or not snap.get("fresh"):
            return jsonify(error="No fresh encoder data: connect the Mega and wait for ENC lines"), 409
        return jsonify(store.set_home(snap))

    @app.route("/api/setup/step", methods=["POST"])
    @guarded
    def setup_step():
        direction = (request.get_json(silent=True) or {}).get("direction")
        if direction not in ("F", "B"):
            return jsonify(error="direction must be F or B"), 400
        busy = refuse_if_travelling("manual step")
        if busy:
            return busy
        s = store.current()
        if not s:
            return jsonify(error="No active setup"), 409
        if s["status"] != "in_progress":
            return jsonify(error="Setup is finished (read-only)"), 409
        if not s.get("home"):
            return jsonify(error="Set HOME before using step buttons"), 409
        blocked = refuse_if_preflight_fails()
        if blocked:
            return blocked
        cmd = "MOVE,%s,%d" % (direction, STEP_PULSE_MS)
        ok, msg = link.send(cmd)
        if not ok:
            return jsonify(error=msg), 409
        return jsonify(status="SENT", command=cmd, step_ms=STEP_PULSE_MS,
                       note="one fixed pulse; written to serial, not confirmed executed"), 202

    @app.route("/api/setup/finish", methods=["POST"])
    @guarded
    def setup_finish():
        busy = refuse_if_travelling("Finish setup")
        if busy:
            return busy
        job = (travel.snapshot() or {}).get("job") or {}
        # Belt and braces: pass the active job's plant id so a stale stored
        # status cannot let finish() succeed while a job is still in memory.
        pid = job.get("plant_id") if job.get("state") in ("RUNNING", "ARRIVING") else None
        store.finish([pid] if pid else None)
        return jsonify(setup_summary())

    @app.route("/api/photo/capture", methods=["POST"])
    @guarded
    def photo_capture():
        busy = refuse_if_travelling("Capture")
        if busy:
            return busy
        try:
            data = camera.capture()
        except CameraError as e:
            camera_status["last_error"] = str(e)
            return jsonify(error=str(e)), 503
        camera_status["last_error"] = None
        photo = store.save_photo(data, camera.name)
        # The first capture of a setup becomes the frozen setup frame that every
        # mapped plant box is normalised against. Failing to freeze must not
        # discard the photo, so the reason is reported instead.
        capture_note = None
        if store.current():
            try:
                photo["capture"] = store.set_capture(photo["photo_id"])
            except StoreError as e:
                photo["capture"] = None
                capture_note = str(e)
        if capture_note:
            photo["capture_note"] = capture_note
        return jsonify(photo), 201

    @app.route("/api/setup/capture", methods=["POST"])
    @guarded
    def setup_capture():
        """Re-freeze the setup frame on an already captured photo."""
        busy = refuse_if_travelling("Capture")
        if busy:
            return busy
        photo_id = (request.get_json(silent=True) or {}).get("photo_id")
        return jsonify(capture=store.set_capture(photo_id))

    @app.route("/api/photo/upload", methods=["POST"])
    @guarded
    def photo_upload():
        # Dev-only backdoor, default off: photos come from the camera.
        if not dev_upload:
            return jsonify(error="Photo upload is disabled (dev only; set AGRIGUARD_DEV_UPLOAD=1)"), 404
        busy = refuse_if_travelling("Photo upload")
        if busy:
            return busy
        if request.mimetype != "image/jpeg":
            return jsonify(error="Send Content-Type: image/jpeg"), 415
        return jsonify(store.save_photo(request.get_data(cache=False), "dev_upload")), 201

    @app.route("/api/photo/<photo_id>")
    def photo_get(photo_id):
        try:
            return send_file(store.photo_path(photo_id), mimetype="image/jpeg")
        except StoreError as e:
            return jsonify(error=str(e)), e.status

    @app.route("/api/plants/map", methods=["POST"])
    @guarded
    def plant_map():
        """Save a clicked detection box as a MAPPED plant. Never moves the robot."""
        b = request.get_json(silent=True) or {}
        photo_id, candidate_id = b.get("photo_id"), b.get("candidate_id")
        if not photo_id or not candidate_id:
            return jsonify(error="photo_id and candidate_id are required (click a detected box)"), 400
        busy = refuse_if_travelling("Plant mapping")
        if busy:
            return busy
        if not store.current():
            return jsonify(error="No active setup"), 409
        candidate = detect_svc.find_candidate(photo_id, candidate_id)
        if candidate is None:
            return jsonify(error="Unknown detection candidate for this photo: run detection "
                                 "again and click a detected box"), 400
        plant = store.create_plant(photo_id, candidate, name=b.get("name"))
        return jsonify(plant=plant, capture=(store.current() or {}).get("capture")), 201

    @app.route("/api/plants/select", methods=["POST"])
    @guarded
    def plant_select_deprecated():
        return jsonify(error="Mapping no longer travels: use /api/plants/map during setup, "
                             "then /api/plants/<plant_id>/select from the Operator Console"), 410

    @app.route("/api/plants/<plant_id>/select", methods=["POST"])
    @operator_route
    def plant_select(plant_id):
        """Operator console: begin autonomous travel to an already mapped plant."""
        busy = refuse_if_travelling("Plant selection")
        if busy:
            return busy
        if not travel.enabled:
            return jsonify(error="Auto travel not enabled"), 409
        current = store.current()
        if not current:
            return jsonify(error="No active setup"), 409
        plant = [p for p in current["plants"] if p["id"] == plant_id]
        if not plant:
            return jsonify(error="Plant not found"), 404
        if plant[0].get("status") not in ("MAPPED", "ARRIVED", "ABORTED", "FAILED"):
            return jsonify(error="Plant %s is %s; wait for travel to end"
                                 % (plant_id, plant[0].get("status"))), 409
        if require_arm_pose and not arm_in_travel_pose(link.snapshot().get("arm")):
            return jsonify(error="Arm not in travel pose"), 409
        plant = store.mark_mapped(plant_id)
        try:
            job = travel.start(plant)
        except TravelError as e:
            store.fail_travel(plant["id"], str(e))
            return jsonify(error=str(e)), e.status
        return jsonify(plant=plant, travel=job.status()), 201

    @app.route("/api/plants/<plant_id>", methods=["PATCH"])
    @guarded
    def plant_rename(plant_id):
        # Rename is intentionally allowed while a travel job runs (S5).
        name = (request.get_json(silent=True) or {}).get("name")
        return jsonify(plant=store.rename_plant(plant_id, name))

    @app.route("/api/plants/<plant_id>", methods=["DELETE"])
    @guarded
    def plant_delete(plant_id):
        travel.abort_for_plant(plant_id)
        store.delete_plant(plant_id)
        return jsonify(status="DELETED", id=plant_id)

    @app.route("/api/travel/status")
    def travel_status():
        return jsonify(travel.snapshot())

    @app.route("/api/travel/abort", methods=["POST"])
    @guarded
    def travel_abort():
        job = travel.abort()
        return jsonify(status="ABORTED", plant_id=job.plant_id, travel=job.status())

    @app.route("/api/pump/test", methods=["POST"])
    @guarded
    def pump_test():
        body = request.get_json(silent=True) or {}
        pump = str(body.get("pump", "")).upper()
        commands = {
            "WATER": "PUMP_WATER",
            "TREAT": "PUMP_TREAT",
            "BOTH": "PUMP_BOTH",
        }
        if pump not in commands:
            return jsonify(error="pump must be WATER, TREAT, or BOTH"), 400
        if not remote_state["unlocked"]:
            return jsonify(error="Remote control is locked"), 409
        blocked = refuse_if_preflight_fails()
        if blocked:
            return blocked
        command = commands[pump]
        ok, msg = link.send(command)
        if not ok:
            return jsonify(error=msg), 409
        return jsonify(status="SENT", command=command,
                       note="standalone recorder pump pulse; firmware controls 3-second timeout"), 202

    @app.route("/api/pump", methods=["POST"])
    def pump_disabled():
        return jsonify(error="Pumps are disabled in setup mode"), 403

    @app.route("/api/mission/status")
    def mission_status():
        full_mission.poll()
        return jsonify(full_mission.snapshot())

    @app.route("/api/mission/start", methods=["POST"])
    @guarded
    def mission_start():
        try:
            result = full_mission.start()
        except MissionError as e:
            return jsonify(error=str(e)), e.status
        return jsonify(status="STARTED", mission=result), 202

    @app.route("/api/mission/pause", methods=["POST"])
    @guarded
    def mission_pause():
        try:
            result = full_mission.pause()
        except MissionError as e:
            return jsonify(error=str(e)), e.status
        return jsonify(status="PAUSED", mission=result), 202

    @app.route("/api/mission/continue", methods=["POST"])
    @guarded
    def mission_continue():
        try:
            result = full_mission.continue_mission()
        except MissionError as e:
            return jsonify(error=str(e)), e.status
        return jsonify(status="CONTINUED", mission=result), 202

    @app.route("/api/mission/step", methods=["POST"])
    @guarded
    def mission_step():
        """Operator step: advance exactly one stage, ignoring the timer."""
        try:
            result = full_mission.advance()
        except MissionError as e:
            return jsonify(error=str(e)), e.status
        return jsonify(status="STEPPED", mission=result), 202

    @app.route("/api/mission/autoplay", methods=["POST"])
    @guarded
    def mission_autoplay():
        """{on: false} switches the mission to operator-stepped mode."""
        body = request.get_json(silent=True) or {}
        on = body.get("on", True)
        if not isinstance(on, bool):
            return jsonify(error="on must be true or false"), 400
        manual = full_mission.set_manual(not on)
        return jsonify(manual=manual, autoplay=not manual, mission=full_mission.snapshot())

    @app.route("/api/mission/abort", methods=["POST"])
    @guarded
    def mission_abort():
        body = request.get_json(silent=True) or {}
        reason = body.get("reason") if isinstance(body.get("reason"), str) else "Mission aborted"
        return jsonify(status="ABORTED", mission=full_mission.abort(reason)), 202

    @app.route("/api/mission/report")
    def mission_report():
        snapshot = full_mission.snapshot()
        return jsonify(report={
            "mission_id": snapshot["mission_id"],
            "state": snapshot["state"],
            "progress": snapshot["progress"],
            "plants": snapshot["plants"],
            "summary": snapshot["summary"],
            "mode": "PRESENTATION_ONLY",
            "hardware_commands": 0,
            "disclosure": "This report is from a presentation state machine. Navigation, sensors and actuators were not executed.",
        })

    @app.route("/api/remote/status")
    def remote_status():
        return jsonify(remote_state)

    @app.route("/api/remote/unlock", methods=["POST"])
    @guarded
    def remote_unlock():
        body = request.get_json(silent=True) or {}
        if body.get("confirm") is not True:
            return jsonify(error="confirm=true required"), 400
        blocked = refuse_if_preflight_fails()
        if blocked:
            return blocked
        remote_state["unlocked"] = True
        remote_state["active"] = False
        remote_state["mode"] = "REAL"
        remote_state["command"] = "STOP"
        return jsonify(remote_state), 202

    @app.route("/api/remote/lock", methods=["POST"])
    @guarded
    def remote_lock():
        remote_state["unlocked"] = False
        remote_state["active"] = False
        remote_state["mode"] = "LOCKED"
        remote_state["command"] = "STOP"
        ok, msg = link.send("STOP")
        if not ok:
            return jsonify(error=msg), 409
        return jsonify(remote_state), 202

    @app.route("/api/travel/manual/confirm", methods=["POST"])
    @guarded
    def manual_travel_confirm():
        if not hasattr(travel, "confirm_arrival"):
            return jsonify(error="Manual travel is not enabled"), 409
        try:
            job = travel.confirm_arrival()
        except TravelError as e:
            return jsonify(error=str(e)), e.status
        return jsonify(travel=job.status())

    @app.route("/api/remote/command", methods=["POST"])
    @guarded
    def remote_command():
        body = request.get_json(silent=True) or {}
        command = str(body.get("command", "")).upper()
        action = str(body.get("action", "press")).lower()
        if command not in ("F", "B", "L", "R", "SPIN_L", "SPIN_R", "STOP"):
            return jsonify(error="Unknown remote command"), 400
        if action == "release" and command == "STOP":
            if not remote_state["unlocked"]:
                return jsonify(error="Remote control is locked"), 409
            ok, msg = link.send("DRIVE,STOP")
            if not ok:
                return jsonify(error=msg), 409
            remote_state["active"] = False
            remote_state["command"] = "STOP"
            remote_state["speed"] = 0
            return jsonify(remote_state), 202
        if command != "STOP":
            if not remote_state["unlocked"]:
                return jsonify(error="Remote control is locked"), 409
            blocked = refuse_if_preflight_fails()
            if blocked:
                return blocked
            if action == "release":
                ok, msg = link.send("DRIVE,STOP")
                if not ok:
                    return jsonify(error=msg), 409
            else:
                ok, msg = link.send("DRIVE,START," + command)
                if not ok:
                    return jsonify(error=msg), 409
        else:
            ok, msg = link.send("STOP")
            if not ok:
                return jsonify(error=msg), 409
        remote_state["active"] = command != "STOP"
        remote_state["command"] = command
        remote_state["speed"] = 0 if command == "STOP" else 1
        if command == "SPIN_L":
            remote_state["heading_deg"] = (remote_state["heading_deg"] - 15) % 360
        elif command == "SPIN_R":
            remote_state["heading_deg"] = (remote_state["heading_deg"] + 15) % 360
        return jsonify(remote_state), 202

    detect_svc = register_vision(app, store, guarded, store.root, vision_detector,
                                 travel_check=refuse_if_travelling)
    demo_store = DemoStore(store.root)
    scenario_store = ThreePlantScenarioStore(store.root)
    demo_player = DemoPlayer(
        link, store, camera, detect_svc, travel, ARM_JOINT_LIMITS,
        clock=time.time, simulation=False, preflight=_preflight,
        arm_bench=arm_bench,
        commissioning_status=lambda snap: commissioning_status(
            snap, arm_bench=arm_bench, travel_active=bool(travel.active())
        ),
    )

    @app.route("/api/demos")
    def demos_list():
        return jsonify(demos=demo_store.list())

    @app.route("/api/demos/save", methods=["POST"])
    @guarded
    def demos_save():
        body = request.get_json(silent=True) or {}
        from agriguard.demo import validate_draft
        recipe = body.get("recipe")
        if not isinstance(recipe, dict):
            return jsonify(error="recipe must be an object"), 400
        if not isinstance(recipe.get("id"), str) or not recipe.get("id"):
            return jsonify(error="recipe id is required"), 400
        validate_draft(recipe, ARM_JOINT_LIMITS)
        saved = demo_store.save(recipe)
        return jsonify(demo=saved), 200

    @app.route("/api/demos/<demo_id>", methods=["DELETE"])
    @guarded
    def demos_delete(demo_id):
        demo_store.delete(demo_id)
        return jsonify(status="DELETED", id=demo_id)

    @app.route("/api/demos/validate", methods=["POST"])
    @guarded
    def demos_validate():
        from agriguard.demo import validate_demo
        recipe = (request.get_json(silent=True) or {}).get("recipe")
        validate_demo(recipe, ARM_JOINT_LIMITS)
        return jsonify(valid=True)

    @app.route("/api/demos/simulate", methods=["POST"])
    @guarded
    def demos_simulate():
        from agriguard.demo import validate_demo
        body = request.get_json(silent=True) or {}
        recipe = body.get("recipe")
        validate_demo(recipe, ARM_JOINT_LIMITS)
        return jsonify(
            simulated=True,
            serial_writes=0,
            predicted_steps=recipe["steps"],
            note="Simulation only; no real serial, camera, detector or hardware state",
        )

    @app.route("/api/demos/play", methods=["POST"])
    @guarded
    def demos_play():
        body = request.get_json(silent=True) or {}
        demo_id = body.get("id")
        if not isinstance(demo_id, str):
            return jsonify(error="Demo id is required"), 400
        fixed = demo_store.get(demo_id)
        try:
            result = demo_player.start(fixed, fixed_snapshot=fixed)
        except DemoError as exc:
            return jsonify(error=str(exc)), exc.status
        return jsonify(status="STARTED", state=result["state"]), 202

    @app.route("/api/demos/status")
    def demos_status():
        demo_player.poll()
        return jsonify(demo_player.snapshot())

    @app.route("/api/demos/abort", methods=["POST"])
    @guarded
    def demos_abort():
        demo_player.abort("Demo aborted")
        return jsonify(status="ABORTED", state=demo_player.snapshot()["state"]), 202

    scenario_player = ThreePlantScenarioPlayer(
        link, camera, detect_svc, travel, clock=time.time,
        preflight=_preflight, simulation=True,
    )

    @app.route("/api/demo-scenario")
    def demo_scenario_get():
        return jsonify(recipe=scenario_store.load(),
                       validation=validate_three_plant_scenario(scenario_store.load()))

    @app.route("/api/demo-scenario/save", methods=["POST"])
    @guarded
    def demo_scenario_save():
        recipe = (request.get_json(silent=True) or {}).get("recipe")
        if not isinstance(recipe, dict):
            return jsonify(error="recipe must be an object"), 400
        saved, validation = scenario_store.save(recipe)
        return jsonify(recipe=saved, validation=validation)

    @app.route("/api/demo-scenario/validate", methods=["POST"])
    @guarded
    def demo_scenario_validate():
        recipe = (request.get_json(silent=True) or {}).get("recipe")
        if not isinstance(recipe, dict):
            return jsonify(error="recipe must be an object"), 400
        return jsonify(validation=validate_three_plant_scenario(recipe))

    @app.route("/api/demo-scenario/simulate", methods=["POST"])
    @guarded
    def demo_scenario_simulate():
        recipe = (request.get_json(silent=True) or {}).get("recipe")
        if not isinstance(recipe, dict):
            return jsonify(error="recipe must be an object"), 400
        try:
            result = scenario_player.start(recipe, mode="SIMULATION")
        except DemoError as exc:
            return jsonify(error=str(exc)), exc.status
        return jsonify(status="STARTED", state=result["state"], serial_writes=0,
                       run_id=result["run_id"]), 202

    @app.route("/api/demo-scenario/status")
    def demo_scenario_status():
        scenario_player.poll()
        return jsonify(scenario_player.snapshot())

    @app.route("/api/demo-scenario/abort", methods=["POST"])
    @guarded
    def demo_scenario_abort():
        scenario_player.abort("Abort requested")
        return jsonify(status="ABORTED", state=scenario_player.snapshot()["state"]), 202

    @app.route("/api/demo-scenario/continue", methods=["POST"])
    @guarded
    def demo_scenario_continue():
        if not scenario_player.continue_checkpoint():
            return jsonify(error="No presentation checkpoint is available"), 409
        return jsonify(status="CONTINUED"), 202
    test_scan = TestScanController(
        link, store, camera, detect_svc, travel,
        clock=time.time,
        env=os.environ,
        preflight=_preflight,
    )

    @app.route("/api/testscan/status")
    def testscan_status():
        test_scan.poll()
        return jsonify(test_scan.snapshot())

    @app.route("/api/testscan/start", methods=["POST"])
    @guarded
    def testscan_start():
        if (request.get_json(silent=True) or {}).get("confirm") is not True:
            return jsonify(error="confirm=true required"), 400
        if test_scan.active():
            return jsonify(error="A Test Scan is already active"), 409
        snap = link.snapshot()
        cs = commissioning_status(
            snap,
            arm_bench=arm_bench,
            travel_active=bool(travel.active()),
        )
        ok, msg = test_scan.start(ARM_JOINT_LIMITS, arm_bench, cs)
        if not ok:
            return jsonify(error=msg), 409
        return jsonify(status="STARTED", stage=test_scan.snapshot()["stage"],
                       poses={"scan": list(SCAN_POSE), "second": list(SECOND_POSE)},
                       note="commands will be reported; physical arrival is not verified"), 202

    @app.route("/api/testscan/stop", methods=["POST"])
    @guarded
    def testscan_stop():
        ok, msg = test_scan.stop()
        if not ok:
            return jsonify(error=msg), 409
        return jsonify(status="STOP_REQUESTED", stage=test_scan.snapshot()["stage"]), 202

    def observation_readiness():
        snap = link.snapshot()
        preflight = _preflight(snap)
        blockers = failing_blockers(preflight)
        if snap.get("moving") is not False:
            blockers.append("chassis_not_stopped")
        if not snap.get("arm_fresh"):
            blockers.append("arm_telemetry_stale")
        if not arm_in_travel_pose(snap.get("arm")):
            blockers.append("arm_not_in_travel_pose")
        return {"blockers": list(dict.fromkeys(blockers))}

    observation_svc = TravelObservationService(
        camera,
        detect_svc,
        observation_readiness,
    )
    app.extensions["agriguard_travel_observation"] = observation_svc

    @app.route("/api/travel/dryrun/status")
    def dryrun_status():
        return jsonify(observation_svc.snapshot())

    @app.route("/api/travel/dryrun/start", methods=["POST"])
    @guarded
    def dryrun_start():
        body = request.get_json(silent=True)
        if not isinstance(body, dict) or set(body) != set(("photo_id", "candidate_id")):
            return jsonify(error="photo_id and candidate_id are required"), 400
        photo_id = body.get("photo_id")
        candidate_id = body.get("candidate_id")
        if not isinstance(photo_id, str) or not photo_id:
            return jsonify(error="photo_id must be a non-empty string"), 400
        if not isinstance(candidate_id, str) or not candidate_id:
            return jsonify(error="candidate_id must be a non-empty string"), 400
        mode = (travel.snapshot().get("mode") if hasattr(travel, "snapshot") else None)
        if travel.active() and mode != "manual":
            busy = refuse_if_travelling("Dry-run observation")
            if busy:
                return busy
        if not detect_svc.status()["available"]:
            return jsonify(error="Detection is unavailable; configure the existing detector first"), 503
        store.photo_path(photo_id)
        candidate = detect_svc.find_candidate(photo_id, candidate_id)
        if candidate is None:
            return jsonify(
                error="Unknown detection candidate for this photo: run detection again and click a box"
            ), 400
        result = observation_svc.start(photo_id, candidate_id, candidate)
        return jsonify(result), 202

    @app.route("/api/travel/dryrun/abort", methods=["POST"])
    @guarded
    def dryrun_abort():
        return jsonify(observation_svc.abort())

    # pick/step is the only pick route that can send MOVE/GRIP, so it takes the gate.
    register_pick(app, link, guarded, store.root, detect_svc=detect_svc,
                  travel_check=refuse_if_travelling,
                  motion_gate=_preflight)

    @app.route("/static/pick_panel.js")
    def pick_panel_js():
        return send_from_directory(os.path.join(HERE, "static"), "pick_panel.js")

    return app


if __name__ == "__main__":
    data_root = os.getenv("AGRIGUARD_DATA", os.path.join(HERE, "data"))
    link = ArduinoLink()
    store = SetupStore(data_root)
    store.resume_latest()
    store.orphan_traveling()
    camera = make_camera()
    # AGRIGUARD_TRAVEL=real fails here with a clear "not implemented" message.
    travel_env = os.environ.copy()
    travel_env.setdefault("AGRIGUARD_TRAVEL", "sim")
    travel = make_travel_controller(
        store, camera, tof_fn=link.tof_snapshot, env=travel_env
    )
    link.start()
    app = create_app(link, store, camera, vision_detector=make_detector(), travel=travel)
    try:
        app.run(host="0.0.0.0", port=5000, debug=False, threaded=True)
    finally:
        app.extensions["agriguard_travel_observation"].close()
        camera.close()
        link.stop()
