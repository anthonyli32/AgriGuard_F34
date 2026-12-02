"""Flask routes for detection. Register from app.create_app."""
import os

from flask import jsonify, request

from .jetson_backend import DetectorError
from .postprocess import ConfigError
from .service import DetectConfigStore, DetectionService


def register_vision(app, store, guarded, data_root, detector, travel_check=None):
    cfgs = DetectConfigStore(os.path.join(data_root, "detect_config.json"))
    svc = DetectionService(store, detector, cfgs)

    def handle(fn):
        def wrapper(*a, **kw):
            try:
                return fn(*a, **kw)
            except (DetectorError, ConfigError) as e:
                return jsonify(error=str(e)), getattr(e, "status", 400)
        wrapper.__name__ = fn.__name__
        return wrapper

    @app.route("/api/detect/status")
    def detect_status():
        return jsonify(svc.status())

    @app.route("/api/detect/config")
    @handle
    def detect_cfg_get():
        return jsonify(cfgs.load())

    @app.route("/api/detect/config", methods=["POST"])
    @guarded
    @handle
    def detect_cfg_set():
        return jsonify(cfgs.save(request.get_json(silent=True) or {}))

    @app.route("/api/detect", methods=["POST"])
    @guarded
    @handle
    def detect_run():
        if travel_check is not None:
            busy = travel_check("Detection")
            if busy:
                return busy
        b = request.get_json(silent=True) or {}
        try:
            res = svc.observe(b.get("photo_id")) if b.get("track") else svc.detect(b.get("photo_id"))
        except ValueError as e:
            # Malformed detector output (e.g. missing/invalid width or height).
            return jsonify(error="Detector returned malformed output: %s" % e), 502
        out = svc.public(res)
        return jsonify(out)

    @app.route("/api/detect/reset", methods=["POST"])
    @guarded
    @handle
    def detect_reset():
        svc.reset()
        return jsonify(status="RESET")

    return svc
