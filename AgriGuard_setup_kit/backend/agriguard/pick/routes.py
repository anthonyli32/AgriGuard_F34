"""Flask routes for the pick module (v2: accepts photo_id and uses the detector).

Replaces the earlier pick/routes.py. If a request has "photo_id" and no "box":
  /api/pick/evaluate  -> best clean candidate in that photo (stateless, dry run)
  /api/pick/step      -> tracked target (stateful: feeds the tracker once per frame)
"""
import os

from flask import jsonify, request

from agriguard.preflight import failing_blockers
from agriguard.vision.jetson_backend import DetectorError
from agriguard.vision.postprocess import best_candidate
from .calibration import CalError, CalibrationStore, ready_for_exec
from .service import PickService, ServiceError


def register_pick(app, link, guarded, data_root, exec_enabled=None, detect_svc=None,
                  travel_check=None, motion_gate=None):
    if exec_enabled is None:
        exec_enabled = os.getenv("AGRIGUARD_PICK_EXEC", "0") == "1"
    cals = CalibrationStore(os.path.join(data_root, "pick_calibration.json"))
    svc = PickService(link, cals, exec_enabled)

    def handle(fn):
        def wrapper(*a, **kw):
            try:
                return fn(*a, **kw)
            except (ServiceError, CalError, DetectorError) as e:
                return jsonify(error=str(e)), getattr(e, "status", 400)
        wrapper.__name__ = fn.__name__
        return wrapper

    def body():
        return request.get_json(silent=True) or {}

    def resolve_box(b, tracked):
        """Returns (box_or_None, detection_summary_or_None)."""
        if "box" in b or not b.get("photo_id"):
            return b.get("box"), None
        if detect_svc is None:
            raise ServiceError("Detection is not configured on this server", 503)
        try:
            res = detect_svc.observe(b["photo_id"]) if tracked else detect_svc.detect(b["photo_id"])
        except ValueError as e:
            raise ServiceError("Detector returned malformed output: %s" % e, 502)
        t = res["tracker"]["target"] if tracked else best_candidate(res["kept"])
        box = None if t is None else dict((k, t[k]) for k in ("x", "y", "w", "h"))
        return box, detect_svc.public(res)

    @app.route("/api/pick/calibration")
    @handle
    def pick_cal_get():
        cal = cals.load()
        ok, miss = ready_for_exec(cal)
        return jsonify(calibration=cal, ready_for_exec=ok, missing=miss)

    @app.route("/api/pick/calibration", methods=["POST"])
    @guarded
    @handle
    def pick_cal_set():
        cal = cals.save(body())
        ok, miss = ready_for_exec(cal)
        return jsonify(calibration=cal, ready_for_exec=ok, missing=miss)

    @app.route("/api/pick/teach", methods=["POST"])
    @guarded
    @handle
    def pick_teach():
        b = body()
        box, _ = resolve_box(b, False)
        return jsonify(calibration=svc.teach(b.get("what"), box))

    @app.route("/api/pick/evaluate", methods=["POST"])
    @guarded
    @handle
    def pick_eval():
        b = body()
        box, det = resolve_box(b, False)
        out = svc.evaluate(b.get("stage"), box, b.get("tof"), b.get("ctx"))
        out["box_used"] = box
        out["detection"] = det
        return jsonify(out)

    @app.route("/api/pick/state")
    @handle
    def pick_state():
        return jsonify(svc.state())

    @app.route("/api/pick/start", methods=["POST"])
    @guarded
    @handle
    def pick_start():
        if travel_check is not None:
            busy = travel_check("Pick start")
            if busy:
                return busy
        if detect_svc is not None:
            detect_svc.reset()
        return jsonify(svc.start())

    @app.route("/api/pick/step", methods=["POST"])
    @guarded
    @handle
    def pick_step():
        if travel_check is not None:
            busy = travel_check("Pick step")
            if busy:
                return busy
        b = body()
        if not svc.exec_enabled or svc.seq is None:
            raise ServiceError("No active sequence", 409)
        if motion_gate is not None:
            pf = motion_gate()
            if not pf["blocking_ok"]:
                return jsonify(error="Preflight failed", failing=failing_blockers(pf)), 409
        box, det = resolve_box(b, True)
        out = svc.step(box)
        out["box_used"] = box
        out["detection"] = det
        return jsonify(out)

    @app.route("/api/pick/abort", methods=["POST"])
    @guarded
    @handle
    def pick_abort():
        return jsonify(svc.abort())

    return svc
