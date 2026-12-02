"""Detection service: raw detector output -> clean candidates -> tracked target."""
import copy
import json
import os
import tempfile
import threading
import uuid

from . import postprocess as pp
from .jetson_backend import DetectorError
from .tracker import TargetTracker


class DetectConfigStore(object):
    def __init__(self, path):
        self.path = path

    def load(self):
        cfg = copy.deepcopy(pp.DEFAULT_CFG)
        if os.path.isfile(self.path):
            try:
                with open(self.path) as f:
                    cfg.update(json.load(f))
            except ValueError:
                raise pp.ConfigError("Detection settings file is corrupt")
        return pp.validate_cfg(cfg)

    def save(self, patch):
        if not isinstance(patch, dict):
            raise pp.ConfigError("Patch must be an object")
        cfg = self.load()
        cfg.update(patch)
        pp.validate_cfg(cfg)
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(cfg, f, indent=2, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)
        return cfg


def _public(d):
    out = {"cls": d["cls"], "conf": round(d["conf"], 3), "x": round(d["x"], 4), "y": round(d["y"], 4),
            "w": round(d["w"], 4), "h": round(d["h"], 4)}
    if d.get("candidate_id"):
        out["candidate_id"] = d["candidate_id"]
    return out


class DetectionService(object):
    MAX_PER_PHOTO = 50
    MAX_PHOTOS = 20

    def __init__(self, store, detector, cfg_store, tracker=None):
        self.store, self.detector, self.cfgs = store, detector, cfg_store
        self.tracker = tracker or TargetTracker()
        self.lock = threading.RLock()
        self._inference_lock = threading.Lock()
        self._candidates = {}          # photo_id -> {candidate_id: normalized det}

    def status(self):
        return {"available": bool(self.detector.available), "name": self.detector.name}

    def detect(self, photo_id):
        """Stateless detection; every kept box gets a server-issued candidate id."""
        path = self.store.photo_path(photo_id)          # validates the id
        cfg = self.cfgs.load()
        with self._inference_lock:
            raw = self.detector.detect_file(path)
        dets, malformed = pp.to_normalized(raw)
        res = pp.postprocess(dets, cfg)
        with self.lock:
            bucket = self._candidates.setdefault(photo_id, {})
            for d in res["kept"]:
                cid = "cand_" + uuid.uuid4().hex[:12]
                d["candidate_id"] = cid
                bucket[cid] = dict(d)
            while len(bucket) > self.MAX_PER_PHOTO:
                bucket.pop(next(iter(bucket)))
            while len(self._candidates) > self.MAX_PHOTOS:
                self._candidates.pop(next(iter(self._candidates)))
        return {"photo_id": photo_id, "detector": self.detector.name, "raw_count": len(raw.get("detections") or []),
                "kept": res["kept"], "removed": res["removed"], "malformed": len(malformed)}

    def detect_frame(self, jpeg_bytes):
        """Detect a transient camera frame without saving it or issuing candidate IDs."""
        if not isinstance(jpeg_bytes, bytes) or not jpeg_bytes:
            raise ValueError("A non-empty JPEG byte string is required")
        if not jpeg_bytes.startswith(b"\xff\xd8") or not jpeg_bytes.endswith(b"\xff\xd9"):
            raise ValueError("Camera frame is not a complete JPEG")

        cfg = self.cfgs.load()
        try:
            fd, path = tempfile.mkstemp(
                prefix="agriguard-observation-",
                suffix=".jpg",
            )
        except OSError as exc:
            raise DetectorError("Could not stage camera frame for detection: %s" % exc)
        try:
            with os.fdopen(fd, "wb") as stream:
                fd = None
                stream.write(jpeg_bytes)
            with self._inference_lock:
                raw = self.detector.detect_file(path)
            dets, malformed = pp.to_normalized(raw)
            result = pp.postprocess(dets, cfg)
            return {
                "detector": self.detector.name,
                "width": raw["width"],
                "height": raw["height"],
                "raw_count": len(raw.get("detections") or []),
                "kept": result["kept"],
                "removed": result["removed"],
                "malformed": len(malformed),
            }
        except OSError as exc:
            raise DetectorError("Could not read staged camera frame: %s" % exc)
        finally:
            if fd is not None:
                os.close(fd)
            if os.path.exists(path):
                os.unlink(path)

    def find_candidate(self, photo_id, candidate_id):
        """Only boxes issued by detect() for this photo can become a plant."""
        if not isinstance(photo_id, str) or not isinstance(candidate_id, str):
            return None
        with self.lock:
            det = self._candidates.get(photo_id, {}).get(candidate_id)
            return dict(det) if det is not None else None

    def observe(self, photo_id):
        """Stateful: feed the tracker (use once per new frame in a pick run)."""
        with self.lock:
            res = self.detect(photo_id)
            res["tracker"] = self.tracker.update(res["kept"])
            return res

    def reset(self):
        with self.lock:
            self.tracker.reset()

    @staticmethod
    def public(res):
        out = dict(res)
        out["kept"] = [_public(d) for d in res["kept"]]
        out["removed"] = [{"reason": r["reason"], "det": _public(r["det"])} for r in res["removed"]]
        return out
