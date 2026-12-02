"""Persistent setup/plant storage with validation and atomic writes."""
import copy
import json
import math
import os
import re
import threading
import time
import uuid

SETUP_RE = re.compile(r"^setup_[0-9]{8}_[0-9]{6}(_[0-9]+)?$")
PHOTO_RE = re.compile(r"^photo_[0-9a-f]{12}$")
PLANT_RE = re.compile(r"^plant_[0-9]{3,}$")
CAND_RE = re.compile(r"^cand_[0-9a-f]{12}$")
MAX_PHOTO_BYTES = 15 * 1024 * 1024


class StoreError(Exception):
    def __init__(self, message, status=400):
        Exception.__init__(self, message)
        self.status = status


def jpeg_size(data):
    if data[:3] != b"\xff\xd8\xff":
        raise StoreError("Not a JPEG image")
    i, n = 2, len(data)
    while i + 4 <= n:
        if data[i] != 0xFF:
            i += 1
            continue
        m = data[i + 1]
        if m == 0xFF:
            i += 1
            continue
        if m in (0xD8, 0x01) or 0xD0 <= m <= 0xD7:
            i += 2
            continue
        if m == 0xD9:
            break
        seg = data[i + 2] * 256 + data[i + 3]
        if 0xC0 <= m <= 0xCF and m not in (0xC4, 0xC8, 0xCC):
            if i + 9 > n:
                break
            return data[i + 7] * 256 + data[i + 8], data[i + 5] * 256 + data[i + 6]
        i += 2 + seg
    raise StoreError("Could not read JPEG dimensions")


def validate_name(name):
    if not isinstance(name, str):
        raise StoreError("Name must be text")
    name = name.strip()
    if not 1 <= len(name) <= 40 or any(ord(c) < 32 for c in name):
        raise StoreError("Name must be 1-40 printable characters")
    return name


def validate_box(box):
    if not isinstance(box, dict):
        raise StoreError("Box must be an object with x,y,w,h")
    vals = {}
    for k in ("x", "y", "w", "h"):
        v = box.get(k)
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            raise StoreError("Box value %s invalid" % k)
        vals[k] = float(v)
    if vals["x"] < 0 or vals["y"] < 0 or vals["w"] < 0.01 or vals["h"] < 0.01 \
            or vals["x"] + vals["w"] > 1.0 + 1e-9 or vals["y"] + vals["h"] > 1.0 + 1e-9:
        raise StoreError("Box must lie inside the image (normalized 0-1, min size 0.01)")
    return vals


def validate_pose(pose):
    """relative_pose measured from HOME. No pose -> encoder_odometry/invalid."""
    if not isinstance(pose, dict):
        raise StoreError("Pose must be an object")
    out = {}
    for k in ("x_mm", "y_mm", "heading_deg"):
        v = pose.get(k)
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            raise StoreError("Pose value %s invalid" % k)
        out[k] = round(float(v), 2)
    source = pose.get("source")
    if not isinstance(source, str) or not source.strip() or len(source) > 40:
        raise StoreError("Pose source must be 1-40 characters")
    valid = pose.get("valid")
    if not isinstance(valid, bool):
        raise StoreError("Pose valid must be true or false")
    out["source"] = source.strip()
    out["valid"] = valid
    return out


def validate_approach(approach):
    """Optional approach metrics: box and tof_mm when the controller has them."""
    if not isinstance(approach, dict):
        raise StoreError("Approach must be an object")
    out = {"box": None, "tof_mm": None}
    if approach.get("box") is not None:
        out["box"] = validate_box(approach["box"])
    tof = approach.get("tof_mm")
    if tof is not None:
        if isinstance(tof, bool) or not isinstance(tof, int) or not 0 <= tof <= 255:
            raise StoreError("Approach tof_mm must be an integer 0-255")
        out["tof_mm"] = int(tof)
    return out


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


class SetupStore(object):
    def __init__(self, root):
        self.root = os.path.abspath(root)
        self.setup_dir = os.path.join(self.root, "setups")
        self.photo_dir = os.path.join(self.root, "photos")
        for d in (self.setup_dir, self.photo_dir):
            os.makedirs(d, exist_ok=True)
        self.lock = threading.RLock()
        self._current = None

    # ---- file helpers --------------------------------------------------
    def _setup_path(self, sid):
        if not SETUP_RE.match(sid or ""):
            raise StoreError("Bad setup id")
        return os.path.join(self.setup_dir, sid + ".json")

    def _write(self, path, obj):
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(obj, f, indent=2, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)

    def _read(self, sid):
        try:
            with open(self._setup_path(sid)) as f:
                return self._migrate(json.load(f))
        except FileNotFoundError:
            raise StoreError("Setup not found", 404)
        except ValueError:
            raise StoreError("Setup file is corrupt", 500)

    @staticmethod
    def _migrate(doc):
        """Bring pre-audit setup files up to the current plant schema (in memory)."""
        plants = doc.get("plants") or []
        if "next_plant" not in doc:
            nums = [int(p["id"].split("_")[1]) for p in plants
                    if PLANT_RE.match(p.get("id", ""))]
            doc["next_plant"] = (max(nums) + 1) if nums else 1
        for p in plants:
            if "selected_photo_id" not in p and "photo_id" in p:
                p["selected_photo_id"] = p.pop("photo_id")
        if "capture" not in doc:
            # Older files predate the frozen setup frame.
            doc["capture"] = None
        return doc

    # ---- setups --------------------------------------------------------
    def create_setup(self, name=None):
        with self.lock:
            base = time.strftime("setup_%Y%m%d_%H%M%S")
            sid, k = base, 1
            while os.path.exists(self._setup_path(sid)):
                k += 1
                sid = "%s_%d" % (base, k)
            label = validate_name(name) if name else sid
            doc = {"schema": 1, "id": sid, "name": label, "created_at": _now(),
                   "updated_at": _now(), "status": "in_progress", "home": None,
                   "capture": None, "next_plant": 1, "plants": []}
            self._write(self._setup_path(sid), doc)
            self._current = doc
            return doc

    def load_setup(self, sid):
        with self.lock:
            self._current = self._read(sid)
            return self._current

    def list_setups(self):
        out = []
        for fn in sorted(os.listdir(self.setup_dir)):
            if fn.endswith(".json") and SETUP_RE.match(fn[:-5]):
                try:
                    d = self._read(fn[:-5])
                    out.append({"id": d["id"], "name": d["name"], "status": d["status"],
                                "plants": len(d["plants"])})
                except StoreError:
                    pass
        return out

    def resume_latest(self):
        for s in reversed(self.list_setups()):
            if s["status"] == "in_progress":
                return self.load_setup(s["id"])
        return None

    def current(self):
        """Snapshot for readers. Never hand out the live document: callers and
        JSON serialisation run on other threads while mutations are in flight."""
        with self.lock:
            return copy.deepcopy(self._current)

    def _need_open(self):
        if self._current is None:
            raise StoreError("No active setup", 409)
        if self._current["status"] != "in_progress":
            raise StoreError("Setup is finished (read-only)", 409)
        return self._current

    def _save_current(self):
        self._current["updated_at"] = _now()
        self._write(self._setup_path(self._current["id"]), self._current)

    def set_home(self, encoder_snapshot):
        with self.lock:
            d = self._need_open()
            d["home"] = {"recorded_at": _now(), "encoder_snapshot": encoder_snapshot, "pose": None}
            self._save_current()
            return d["home"]

    def set_capture(self, photo_id):
        """Freeze the setup frame: one photo that every mapped plant refers to.

        Replacing the frame is only allowed while no plant is mapped, because a
        plant box is normalised against the frame it was detected in.
        """
        with self.lock:
            d = self._need_open()
            self.photo_path(photo_id)
            if d["plants"] and (d.get("capture") or {}).get("photo_id") != photo_id:
                raise StoreError(
                    "The setup frame is frozen with %d mapped plant(s); delete them "
                    "before capturing a new frame" % len(d["plants"]), 409)
            w, h = jpeg_size(open(self.photo_path(photo_id), "rb").read())
            d["capture"] = {"photo_id": photo_id, "width": w, "height": h,
                            "captured_at": _now()}
            self._save_current()
            return d["capture"]

    def finish(self, traveling_plant_ids=None):
        """Finish a setup. ``traveling_plant_ids`` lets the caller add in-memory
        job ids, so a job whose stored plant status is out of sync still blocks."""
        with self.lock:
            d = self._need_open()
            if not d["plants"]:
                raise StoreError("Save at least one plant first", 409)
            blocked = set(p["id"] for p in d["plants"] if p.get("status") == "TRAVELING")
            blocked.update(traveling_plant_ids or ())
            if blocked:
                raise StoreError("A travel job is still running", 409)
            d["status"] = "finished"
            self._save_current()
            return d

    def orphan_traveling(self, reason="Server restarted during travel"):
        """A travel job lives in memory; after a restart its plant cannot arrive."""
        with self.lock:
            d = self._current
            if d is None:
                return 0
            n = 0
            for p in d["plants"]:
                if p.get("status") == "TRAVELING":
                    p["status"] = "FAILED"
                    p["error"] = reason
                    p["updated_at"] = _now()
                    n += 1
            if n:
                self._save_current()
            return n

    # ---- photos --------------------------------------------------------
    def save_photo(self, data, source):
        if not data or len(data) > MAX_PHOTO_BYTES:
            raise StoreError("Image empty or too large", 413)
        w, h = jpeg_size(data)
        if not (64 <= w <= 10000 and 64 <= h <= 10000):
            raise StoreError("Image dimensions out of range")
        pid = "photo_" + uuid.uuid4().hex[:12]
        path = os.path.join(self.photo_dir, pid + ".jpg")
        tmp = path + ".tmp"
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        return {"photo_id": pid, "width": w, "height": h, "source": source}

    def photo_path(self, pid):
        if not PHOTO_RE.match(pid or ""):
            raise StoreError("Bad photo id")
        p = os.path.join(self.photo_dir, pid + ".jpg")
        if not os.path.isfile(p):
            raise StoreError("Photo not found", 404)
        return p

    # ---- plants --------------------------------------------------------
    def create_plant(self, photo_id, candidate, name=None):
        """Create a plant from a server-issued detection candidate (S3/S4).

        Setup mapping does not travel: the plant is saved as ``MAPPED`` on the
        frozen setup frame. Navigation to a mapped plant is an operator action
        (``mark_mapped`` + the travel controller).
        """
        with self.lock:
            d = self._need_open()
            self.photo_path(photo_id)
            capture = d.get("capture") or {}
            if capture.get("photo_id") and capture["photo_id"] != photo_id:
                raise StoreError(
                    "Plant boxes belong to the frozen setup frame; map from %s"
                    % capture["photo_id"], 409)
            if not isinstance(candidate, dict):
                raise StoreError("A detection candidate is required")
            if not CAND_RE.match(candidate.get("candidate_id") or ""):
                raise StoreError("candidate_id is not a server-issued candidate id")
            try:
                box = validate_box({k: candidate.get(k) for k in ("x", "y", "w", "h")})
            except StoreError:
                raise StoreError("Candidate box is invalid")
            cls = candidate.get("cls")
            if not isinstance(cls, str) or not cls.strip() or len(cls) > 60:
                raise StoreError("Candidate class is invalid")
            conf = candidate.get("conf")
            if isinstance(conf, bool) or not isinstance(conf, (int, float)) \
                    or not math.isfinite(conf) or not 0 <= conf <= 1:
                raise StoreError("Candidate confidence is invalid")
            label = validate_name(name) if name else self._default_plant_name(d)
            if any(p["name"].lower() == label.lower() for p in d["plants"]):
                raise StoreError("Plant name already used", 409)
            plant = {"id": self._next_plant_id(d), "name": label,
                     "selected_photo_id": photo_id, "arrival_photo_id": None,
                     "box": box, "class": cls.strip(), "confidence": float(conf),
                     "status": "MAPPED", "relative_pose": None, "approach": None,
                     "created_at": _now(), "updated_at": _now(), "error": None}
            d["plants"].append(plant)
            self._save_current()
            return plant

    def mark_mapped(self, plant_id):
        """Put a plant into the TRAVELING state the travel controller requires.

        Mapping itself creates plants as ``MAPPED``; only an operator navigation
        (or a test) moves a plant into travel.
        """
        with self.lock:
            d = self._need_open()
            p = self._find_plant(d, plant_id)
            p["status"] = "TRAVELING"
            p["error"] = None
            p["updated_at"] = _now()
            self._save_current()
            return p

    @staticmethod
    def _next_plant_id(d):
        n = int(d.get("next_plant", 1))
        d["next_plant"] = n + 1          # monotonic: ids are never reused
        return "plant_%03d" % n

    @staticmethod
    def _default_plant_name(d):
        used = set(p["name"].lower() for p in d["plants"])
        base = "Plant %d" % int(d.get("next_plant", 1))
        label, k = base, 2
        while label.lower() in used:
            label = "%s (%d)" % (base, k)
            k += 1
        return label

    def _find_plant(self, d, plant_id):
        if not PLANT_RE.match(plant_id or ""):
            raise StoreError("Bad plant id")
        for p in d["plants"]:
            if p["id"] == plant_id:
                return p
        raise StoreError("Plant not found", 404)

    def plant(self, plant_id):
        with self.lock:
            d = self._need_open()
            return self._find_plant(d, plant_id)

    def _commit(self):
        try:
            self._save_current()
        except Exception:
            self._current = self._read(self._current["id"])
            raise

    def complete_travel(self, plant_id, arrival_photo_id, relative_pose, approach=None):
        with self.lock:
            d = self._need_open()
            p = self._find_plant(d, plant_id)
            if p.get("status") != "TRAVELING":
                raise StoreError("Plant is not travelling", 409)
            self.photo_path(arrival_photo_id)
            p["arrival_photo_id"] = arrival_photo_id
            p["relative_pose"] = validate_pose(relative_pose)
            p["approach"] = validate_approach(approach) if approach is not None else None
            p["status"] = "ARRIVED"
            p["error"] = None
            p["updated_at"] = _now()
            self._commit()
            return p

    def abort_travel(self, plant_id):
        with self.lock:
            d = self._need_open()
            p = self._find_plant(d, plant_id)
            if p.get("status") != "TRAVELING":
                raise StoreError("Plant is not travelling", 409)
            p["status"] = "ABORTED"
            p["updated_at"] = _now()
            self._commit()
            return p

    def fail_travel(self, plant_id, message):
        with self.lock:
            d = self._need_open()
            p = self._find_plant(d, plant_id)
            p["status"] = "FAILED"
            p["error"] = str(message)
            p["updated_at"] = _now()
            self._commit()
            return p

    def rename_plant(self, plant_id, name):
        # Deliberately no travel check: renaming must work while a job runs.
        with self.lock:
            d = self._need_open()
            p = self._find_plant(d, plant_id)
            name = validate_name(name)
            if any(q is not p and q["name"].lower() == name.lower() for q in d["plants"]):
                raise StoreError("Plant name already used", 409)
            p["name"] = name
            p["updated_at"] = _now()
            self._commit()
            return p

    def delete_plant(self, plant_id):
        with self.lock:
            d = self._need_open()
            p = self._find_plant(d, plant_id)
            d["plants"].remove(p)
            self._commit()
            return p
