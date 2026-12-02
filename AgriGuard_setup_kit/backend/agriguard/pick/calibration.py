"""Pick-sequence calibration: defaults, validation, atomic persistence."""
import copy
import json
import os

JOINTS = {"base": 0, "elbow": 1, "wrist_pitch": 2, "wrist_roll": 3, "gripper": 4}

DEFAULTS = {
    "schema": 1,
    "confirmed": False,          # must be set true by the operator before execution
    "strafe_sign": 1,            # flip to -1 if strafe direction proves reversed
    "target_x": 0.5, "tol_x": 0.04, "recenter_tol_x": 0.10,
    "target_y": None, "tol_y": 0.05,
    "approach_box_h": None, "tol_h": 0.03,
    "tof_min_valid_mm": 20, "tof_verify_max_mm": 150,
    "tof_stop_mm": None, "tof_tol_mm": 3,
    "stable_frames": 3, "max_lost_frames": 5,
    "max_strafe_pulses": 12, "max_forward_pulses": 10, "max_creep_pulses": 15,
    "max_tof_invalid": 4, "trend_window": 4, "trend_min_mm": 2,
    "strafe_gain_ms": 600, "forward_gain_ms": 800,
    "pulse_ms_min": 50, "pulse_ms_max": 250, "creep_ms": 60,
    "arm_settle_ms": 800,
    "lift_table": None,          # [{"elbow": 103, "wrist_pitch": 90}, ...] low -> high
    "grip_open_deg": 148, "grip_close_deg": 85, "grip_step_deg": 10,
    "basket_poses": None,        # [{"base": 90, "elbow": 80}, ...]
    "home_pose": None,
}
REQUIRED_FOR_EXEC = ["target_y", "approach_box_h", "tof_stop_mm", "lift_table",
                     "basket_poses", "home_pose"]
STAGE_NEEDS = {"CENTER_X": [], "LIFT": ["target_y", "lift_table"],
               "APPROACH": ["approach_box_h"], "TOF_VERIFY": [], "CREEP": ["tof_stop_mm"]}


class CalError(Exception):
    status = 400


def _num(c, k, lo, hi, allow_none=False):
    v = c[k]
    if v is None and allow_none:
        return
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or not lo <= v <= hi:
        raise CalError("%s must be a number in [%s, %s]" % (k, lo, hi))


def _pose(p, k):
    if not isinstance(p, dict) or not p:
        raise CalError("%s must be a non-empty object of joint: degrees" % k)
    for j, d in p.items():
        if j not in JOINTS:
            raise CalError("%s: unknown joint %r" % (k, j))
        if isinstance(d, bool) or not isinstance(d, int) or not 0 <= d <= 180:
            raise CalError("%s.%s must be an integer 0-180" % (k, j))


def validate(c):
    unknown = set(c) - set(DEFAULTS)
    if unknown:
        raise CalError("Unknown calibration keys: %s" % ", ".join(sorted(unknown)))
    if c["strafe_sign"] not in (1, -1):
        raise CalError("strafe_sign must be 1 or -1")
    if not isinstance(c["confirmed"], bool):
        raise CalError("confirmed must be true/false")
    for k in ("target_x", "tol_x", "recenter_tol_x", "tol_y", "tol_h"):
        _num(c, k, 0.0, 1.0)
    for k in ("target_y", "approach_box_h"):
        _num(c, k, 0.0, 1.0, True)
    for k in ("tof_min_valid_mm", "tof_verify_max_mm", "tof_tol_mm", "trend_min_mm"):
        _num(c, k, 0, 2000)
    _num(c, "tof_stop_mm", 0, 2000, True)
    for k in ("stable_frames", "max_lost_frames", "max_strafe_pulses", "max_forward_pulses",
              "max_creep_pulses", "max_tof_invalid", "trend_window"):
        _num(c, k, 1, 100)
    for k in ("strafe_gain_ms", "forward_gain_ms"):
        _num(c, k, 1, 5000)
    for k in ("pulse_ms_min", "pulse_ms_max", "creep_ms"):
        _num(c, k, 50, 250)
    if c["pulse_ms_min"] > c["pulse_ms_max"]:
        raise CalError("pulse_ms_min must be <= pulse_ms_max")
    _num(c, "arm_settle_ms", 0, 10000)
    for k in ("grip_open_deg", "grip_close_deg"):
        _num(c, k, 0, 180)
    if not c["grip_close_deg"] < c["grip_open_deg"]:
        raise CalError("grip_close_deg must be below grip_open_deg")
    _num(c, "grip_step_deg", 1, 30)
    if c["tof_stop_mm"] is not None and c["tof_stop_mm"] < c["tof_min_valid_mm"]:
        raise CalError("tof_stop_mm must be >= tof_min_valid_mm (sensor cannot read closer)")
    if c["tof_verify_max_mm"] <= c["tof_min_valid_mm"]:
        raise CalError("tof_verify_max_mm must exceed tof_min_valid_mm")
    t = c["lift_table"]
    if t is not None:
        if not isinstance(t, list) or not 1 <= len(t) <= 40:
            raise CalError("lift_table must be a list of 1-40 entries")
        for e in t:
            if not isinstance(e, dict) or set(e) != {"elbow", "wrist_pitch"}:
                raise CalError("lift_table entries need exactly elbow and wrist_pitch")
            _pose(e, "lift_table")
    b = c["basket_poses"]
    if b is not None:
        if not isinstance(b, list) or not 1 <= len(b) <= 20:
            raise CalError("basket_poses must be a list of 1-20 poses")
        for p in b:
            _pose(p, "basket_poses")
    if c["home_pose"] is not None:
        _pose(c["home_pose"], "home_pose")
    return c


def missing(c, keys=None):
    return [k for k in (keys if keys is not None else REQUIRED_FOR_EXEC) if c.get(k) is None]


def ready_for_exec(c):
    m = missing(c)
    if not c.get("confirmed"):
        m = m + ["confirmed"]
    return (not m), m


class CalibrationStore(object):
    def __init__(self, path):
        self.path = path

    def load(self):
        cal = copy.deepcopy(DEFAULTS)
        if os.path.isfile(self.path):
            try:
                with open(self.path) as f:
                    cal.update(json.load(f))
            except ValueError:
                raise CalError("Calibration file is corrupt: " + self.path)
        return validate(cal)

    def save(self, patch):
        if not isinstance(patch, dict):
            raise CalError("Patch must be an object")
        cal = self.load()
        cal.update(patch)
        validate(cal)
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(cal, f, indent=2, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)
        return cal
