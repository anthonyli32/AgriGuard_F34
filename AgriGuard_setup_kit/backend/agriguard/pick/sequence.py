"""Pick sequence state machine.

Pure logic: step(observation) -> decision. It never talks to hardware.
Every PULSE/ARM intent counts against a budget when ISSUED, so a failed or
ignored command can never cause unbounded retries.
"""
STAGES = ("IDLE", "CENTER_X", "LIFT", "APPROACH", "TOF_VERIFY", "CREEP",
          "GRASP", "TRANSPORT", "RELEASE", "RETURN", "DONE", "ABORTED")
NONE = {"kind": "NONE"}


def _clamp(v, lo, hi):
    return max(lo, min(hi, v))


class PickSequence(object):
    def __init__(self, cal):
        self.cal = cal
        self.reset()

    # ---- lifecycle -----------------------------------------------------
    def reset(self):
        self.stage = "IDLE"
        self.abort_reason = None
        self.lost = self.stable = 0
        self.strafe_pulses = self.forward_pulses = self.creep_pulses = 0
        self.tof_invalid = 0
        self.lift_index = 0
        self.grip_deg = None
        self.pose_index = 0
        self.mm_history = []
        self.steps = 0

    def start(self):
        self.reset()
        self.stage = "CENTER_X"

    def force_stage(self, stage, ctx=None):
        """Dry-run helper: evaluate one stage in isolation."""
        if stage not in STAGES:
            raise ValueError("unknown stage")
        self.reset()
        self.stage = stage
        for k, v in (ctx or {}).items():
            if k in ("lift_index", "strafe_pulses", "forward_pulses", "creep_pulses") and isinstance(v, int):
                setattr(self, k, v)

    def abort(self, reason):
        self.stage = "ABORTED"
        self.abort_reason = reason
        return self._d({"kind": "ABORT", "reason": reason}, reason)

    def counters(self):
        return {"strafe_pulses": self.strafe_pulses, "forward_pulses": self.forward_pulses,
                "creep_pulses": self.creep_pulses, "lift_index": self.lift_index,
                "stable": self.stable, "lost": self.lost, "tof_invalid": self.tof_invalid,
                "steps": self.steps}

    def _d(self, intent, note):
        return {"stage": self.stage, "intent": intent, "note": note, "counters": self.counters()}

    def _goto(self, stage):
        self.stage = stage
        self.stable = self.lost = self.tof_invalid = 0

    # ---- main entry ----------------------------------------------------
    def step(self, obs):
        self.steps += 1
        fn = getattr(self, "_st_" + self.stage.lower())
        return fn(obs or {})

    # ---- helpers -------------------------------------------------------
    def _box(self, obs):
        box = obs.get("box")
        if box is None:
            self.lost += 1
            if self.lost > self.cal["max_lost_frames"]:
                return None, self.abort("TARGET_LOST")
            return None, self._d(NONE, "Target not visible (%d/%d)" % (self.lost, self.cal["max_lost_frames"]))
        self.lost = 0
        return box, None

    def _ms(self, gain, err):
        c = self.cal
        return int(_clamp(gain * abs(err), c["pulse_ms_min"], c["pulse_ms_max"]))

    def _strafe(self, ex, why):
        c = self.cal
        if self.strafe_pulses >= c["max_strafe_pulses"]:
            return self.abort("STRAFE_BUDGET")
        self.strafe_pulses += 1
        right = (ex > 0) == (c["strafe_sign"] > 0)   # target right of centre -> move right
        cmd = "MOVE,%s,%d" % ("R" if right else "L", self._ms(c["strafe_gain_ms"], ex))
        return self._d({"kind": "PULSE", "cmd": cmd}, "Strafe (%s), error %+.3f" % (why, ex))

    def _arm(self, targets, note):
        return self._d({"kind": "ARM_JOINTS", "targets": dict(targets),
                        "settle_ms": self.cal["arm_settle_ms"]}, note)

    def _tof(self, obs):
        t = obs.get("tof")
        c = self.cal
        if not t or not t.get("fresh", True) or t.get("status") != 0:
            return "invalid", None
        mm = t.get("mm")
        if not isinstance(mm, (int, float)):
            return "invalid", None
        if mm < c["tof_min_valid_mm"]:
            return "close", mm
        if mm > c["tof_verify_max_mm"]:
            return "far", mm
        return "valid", mm

    # ---- stages --------------------------------------------------------
    def _st_idle(self, obs):
        return self._d(NONE, "Idle")

    def _st_done(self, obs):
        return self._d({"kind": "DONE"}, "Sequence complete")

    def _st_aborted(self, obs):
        return self._d({"kind": "ABORT", "reason": self.abort_reason}, "Aborted: %s" % self.abort_reason)

    def _st_center_x(self, obs):
        c = self.cal
        box, early = self._box(obs)
        if early:
            return early
        ex = box["x"] + box["w"] / 2.0 - c["target_x"]
        if abs(ex) <= c["tol_x"]:
            self.stable += 1
            if self.stable >= c["stable_frames"]:
                self._goto("LIFT")
                return self._d(NONE, "X centred; next: LIFT")
            return self._d(NONE, "X centred (%d/%d stable)" % (self.stable, c["stable_frames"]))
        self.stable = 0
        return self._strafe(ex, "centring")

    def _st_lift(self, obs):
        c = self.cal
        table = c["lift_table"]
        if not table or c["target_y"] is None:
            return self.abort("CALIBRATION_MISSING")
        box, early = self._box(obs)
        if early:
            return early
        ey = box["y"] + box["h"] / 2.0 - c["target_y"]
        if abs(ey) <= c["tol_y"]:
            self.stable += 1
            if self.stable >= c["stable_frames"]:
                self._goto("APPROACH")
                return self._d(NONE, "Height aligned; next: APPROACH")
            return self._d(NONE, "Height aligned (%d/%d stable)" % (self.stable, c["stable_frames"]))
        self.stable = 0
        if ey < 0:   # target above the aim point -> raise the arm
            if self.lift_index + 1 >= len(table):
                self._goto("APPROACH")
                return self._d(NONE, "Maximum lift reached; next: APPROACH")
            self.lift_index += 1
        else:
            if self.lift_index == 0:
                return self.abort("TARGET_BELOW_LOWEST_ARM_POSE")
            self.lift_index -= 1
        return self._arm(table[self.lift_index], "Lift step %d/%d, error %+.3f" % (self.lift_index, len(table) - 1, ey))

    def _st_approach(self, obs):
        c = self.cal
        if c["approach_box_h"] is None:
            return self.abort("CALIBRATION_MISSING")
        box, early = self._box(obs)
        if early:
            return early
        ex = box["x"] + box["w"] / 2.0 - c["target_x"]
        if abs(ex) > c["recenter_tol_x"]:
            return self._strafe(ex, "re-centring during approach")
        gap = c["approach_box_h"] - c["tol_h"] - box["h"]
        if gap <= 0:
            self.stable += 1
            if self.stable >= c["stable_frames"]:
                self._goto("TOF_VERIFY")
                return self._d(NONE, "Target size reached; next: TOF_VERIFY")
            return self._d(NONE, "Target size reached (%d/%d stable)" % (self.stable, c["stable_frames"]))
        self.stable = 0
        if self.forward_pulses >= c["max_forward_pulses"]:
            self._goto("TOF_VERIFY")
            return self._d(NONE, "Forward budget used; next: TOF_VERIFY")
        self.forward_pulses += 1
        return self._d({"kind": "PULSE", "cmd": "MOVE,F,%d" % self._ms(c["forward_gain_ms"], gap)},
                       "Forward, box height %.3f / %.3f" % (box["h"], c["approach_box_h"]))

    def _st_tof_verify(self, obs):
        c = self.cal
        kind, mm = self._tof(obs)
        if kind == "close":
            return self.abort("TOO_CLOSE")
        if kind != "valid":
            self.tof_invalid += 1
            if self.tof_invalid > c["max_tof_invalid"]:
                return self.abort("TOF_NO_TARGET")
            return self._d(NONE, "ToF not valid (%s) %d/%d" % (kind, self.tof_invalid, c["max_tof_invalid"]))
        self.mm_history = []
        self._goto("CREEP")
        return self._d(NONE, "ToF sees an object at %d mm; next: CREEP" % mm)

    def _st_creep(self, obs):
        c = self.cal
        if c["tof_stop_mm"] is None:
            return self.abort("CALIBRATION_MISSING")
        kind, mm = self._tof(obs)
        if kind == "close":
            return self.abort("TOO_CLOSE")
        if kind != "valid":
            self.tof_invalid += 1
            if self.tof_invalid > c["max_tof_invalid"]:
                return self.abort("TOF_LOST")
            return self._d(NONE, "ToF not valid (%s) %d/%d" % (kind, self.tof_invalid, c["max_tof_invalid"]))
        self.tof_invalid = 0
        if mm <= c["tof_stop_mm"] + c["tof_tol_mm"]:
            self._goto("GRASP")
            return self._d(NONE, "Grasp distance reached (%d mm); next: GRASP" % mm)
        if self.creep_pulses >= c["max_creep_pulses"]:
            return self.abort("CREEP_BUDGET")
        self.mm_history.append(mm)
        w = c["trend_window"]
        if len(self.mm_history) > w and self.mm_history[-1 - w] - self.mm_history[-1] < c["trend_min_mm"]:
            return self.abort("TOF_NOT_TRACKING")
        self.creep_pulses += 1
        return self._d({"kind": "PULSE", "cmd": "MOVE,F,%d" % c["creep_ms"]}, "Creep, ToF %d mm -> %d mm" % (mm, c["tof_stop_mm"]))

    def _st_grasp(self, obs):
        c = self.cal
        o, cl, st = c["grip_open_deg"], c["grip_close_deg"], c["grip_step_deg"]
        if self.grip_deg is None:
            self.grip_deg = o
            return self._arm({"gripper": o}, "Gripper to open position")
        if self.grip_deg == cl:
            self._goto("TRANSPORT")
            return self._d(NONE, "Gripper closed; next: TRANSPORT")
        step = st if cl > self.grip_deg else -st
        self.grip_deg = min(cl, self.grip_deg + step) if cl > o else max(cl, self.grip_deg + step)
        return self._arm({"gripper": self.grip_deg}, "Closing gripper to %d" % self.grip_deg)

    def _st_transport(self, obs):
        poses = self.cal["basket_poses"]
        if not poses:
            return self.abort("CALIBRATION_MISSING")
        if self.pose_index >= len(poses):
            self._goto("RELEASE")
            return self._d(NONE, "At basket; next: RELEASE")
        p = poses[self.pose_index]
        self.pose_index += 1
        return self._arm(p, "Basket waypoint %d/%d" % (self.pose_index, len(poses)))

    def _st_release(self, obs):
        self._goto("RETURN")
        return self._arm({"gripper": self.cal["grip_open_deg"]}, "Release")

    def _st_return(self, obs):
        if not self.cal["home_pose"]:
            return self.abort("CALIBRATION_MISSING")
        self._goto("DONE")
        return self._arm(self.cal["home_pose"], "Return to home pose")
