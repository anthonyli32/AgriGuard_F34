"""Line protocol parsing and encoder conversion (pure functions)."""
import math
import re

FIRMWARE_ID = "AGRIGUARD_SETUP"
FIRMWARE_PROTO = 1
WHEEL_NAMES = ("LF", "RF", "LR", "RR")
ENCODER_SIGN = (1, -1, 1, -1)                      # forward => positive
COUNTS_PER_REV = (331.0, 328.4, 332.4, 330.4)      # measured, 5 manual revolutions
WHEEL_DIAMETER_MM = 80.0                           # nominal
MM_PER_REV = math.pi * WHEEL_DIAMETER_MM
COMMANDS = frozenset(["ARM", "STOP", "RESET", "MOVE,F", "MOVE,B",
                      "PUMP_WATER", "PUMP_TREAT", "PUMP_BOTH", "INFO", "CAPS"])

_MOVE_RE = re.compile(r"^MOVE,([FBLR])(,[0-9]{2,3})?$")
_SPIN_RE = re.compile(r"^SPIN,[LR](,[0-9]{2,3})?$")
_DRIVE_RE = re.compile(r"^DRIVE,(START,(F|B|L|R|SPIN_L|SPIN_R)|STOP)$")
_GRIP_RE = re.compile(r"^GRIP,(STOP|HOME|JOINT,[0-4],[0-9]{1,3})$")
_ARM_JOINT_RE = re.compile(r"^J([1-5]) ([0-9]{1,3})$")
# Arm bench commands are sent by guarded routes when AGRIGUARD_ARM_BENCH=1.
ARMPOSE_COMMANDS = frozenset(["ARMPOSE,INIT", "ARMPOSE,SCAN", "ARMPOSE,SECOND", "ARMPOSE,DETACH"])
_ARM_TEACH_RE = re.compile(
    r"^ARMPOSE,TEACH,([0-9]{1,3}),([0-9]{1,3}),([0-9]{1,3}),([0-9]{1,3}),([0-9]{1,3})$")
_ARM_TARGET_RE = re.compile(
    r"^ARMPOSE,TARGET,([0-9]{1,3}),([0-9]{1,3}),([0-9]{1,3}),([0-9]{1,3}),([0-9]{1,3})$")
ARM_STATES = ("DETACHED", "PARTIAL", "INITIALIZED", "MOVING")
# User-verified per-joint bench limits: base, elbow, wristPitch, wristRoll, gripper.
ARM_JOINT_LIMITS = ((0, 180), (30, 150), (65, 180), (0, 180), (85, 148))


def command_allowed(cmd, caps=None):
    """Static validation of a host->Arduino command. 'caps' comes from CAPS."""
    joint = _ARM_JOINT_RE.match(cmd or "")
    if joint:
        index = int(joint.group(1)) - 1
        value = int(joint.group(2))
        low, high = ARM_JOINT_LIMITS[index]
        return low <= value <= high
    if cmd in COMMANDS or cmd in ARMPOSE_COMMANDS:
        return True
    teach = _ARM_TEACH_RE.match(cmd or "")
    if teach:
        return all(
            low <= int(value) <= high
            for value, (low, high) in zip(teach.groups(), ARM_JOINT_LIMITS)
        )
    target = _ARM_TARGET_RE.match(cmd or "")
    if target:
        return all(
            low <= int(value) <= high
            for value, (low, high) in zip(target.groups(), ARM_JOINT_LIMITS)
        )
    caps = caps or {}
    m = _MOVE_RE.match(cmd or "")
    if m:
        if m.group(1) in ("L", "R") and not caps.get("STRAFE"):
            return False
        if m.group(2) and not 50 <= int(m.group(2)[1:]) <= 250:
            return False
        return True
    spin = _SPIN_RE.match(cmd or "")
    if spin:
        if not caps.get("SPIN"):
            return False
        if spin.group(1) and not 50 <= int(spin.group(1)[1:]) <= 250:
            return False
        return True
    drive = _DRIVE_RE.match(cmd or "")
    if drive:
        if cmd == "DRIVE,STOP":
            return True
        mode = drive.group(2)
        if mode in ("L", "R"):
            return bool(caps.get("STRAFE"))
        if mode in ("SPIN_L", "SPIN_R"):
            return bool(caps.get("SPIN"))
        return True
    if _GRIP_RE.match(cmd or ""):
        return bool(caps.get("GRIP"))
    return False


def parse_line(line):
    line = line.strip()
    if not line:
        return None
    parts = line.split(",")
    head = parts[0]
    if head == "ENC":
        if len(parts) != 5:
            return {"type": "invalid", "line": line}
        try:
            vals = [int(x) for x in parts[1:]]
        except ValueError:
            return {"type": "invalid", "line": line}
        if any(abs(v) > 2 ** 31 for v in vals):
            return {"type": "invalid", "line": line}
        return {"type": "enc", "raw": vals}
    if head == "TOF":
        if line == "TOF,NA":
            return {"type": "tof_na"}
        if len(parts) != 3:
            return {"type": "invalid", "line": line}
        try:
            mm, st = int(parts[1]), int(parts[2])
        except ValueError:
            return {"type": "invalid", "line": line}
        if not (0 <= mm <= 255 and 0 <= st <= 255):
            return {"type": "invalid", "line": line}
        return {"type": "tof", "mm": mm, "status": st}
    if head == "TOFF":
        # Front ToF (report-only): TOFF,<mm>; mm 255 = invalid/timeout (firmware convention).
        if len(parts) != 2:
            return {"type": "invalid", "line": line}
        try:
            mm = int(parts[1])
        except ValueError:
            return {"type": "invalid", "line": line}
        if not 0 <= mm <= 255:
            return {"type": "invalid", "line": line}
        return {"type": "tof_front", "mm": mm}
    if head in ("WAT1", "WAT2"):
        if len(parts) != 4:
            return {"type": "invalid", "line": line}
        try:
            raw = int(parts[1])
            valid = int(parts[2])
        except ValueError:
            return {"type": "invalid", "line": line}
        if raw not in (0, 1) or valid not in (0, 1) or parts[3] != "UNKNOWN":
            return {"type": "invalid", "line": line}
        return {"type": "water", "channel": head.lower(), "raw": raw,
                "valid": bool(valid), "water_present": None}
    if head == "ENV":
        if len(parts) != 5:
            return {"type": "invalid", "line": line}
        try:
            values = [int(v) for v in parts[1:]]
        except ValueError:
            return {"type": "invalid", "line": line}
        if any(v < 0 or v > 1023 for v in values[:3]):
            return {"type": "invalid", "line": line}
        if values[3] not in (0, 1):
            return {"type": "invalid", "line": line}
        return {"type": "env_adc", "ky026": values[0], "mq2": values[1],
                "soil": values[2], "valid": bool(values[3])}
    if head == "ARMPOS":
        try:
            vals = [int(x) for x in parts[1:]]
        except ValueError:
            return {"type": "invalid", "line": line}
        if len(vals) != 5 or any(not 0 <= v <= 180 for v in vals):
            return {"type": "invalid", "line": line}
        return {"type": "armpos", "angles": vals}
    if head == "CAPS":
        caps = {}
        for item in parts[1:]:
            k, _, v = item.partition("=")
            if k not in ("STRAFE", "SPIN", "TOF", "GRIP", "ARM", "FTOF") or v not in ("0", "1"):
                return {"type": "invalid", "line": line}
            caps[k] = int(v)
        return {"type": "caps", "caps": caps}
    if line == "ACK,PING":
        return {"type": "ack_ping"}
    if head in ("INFO", "READY"):
        ident = parts[1] if len(parts) > 1 else ""
        proto = None
        if len(parts) > 2:
            try:
                proto = int(parts[2])
            except ValueError:
                proto = None
        return {"type": head.lower(), "id": ident, "proto": proto}
    if head == "ACK" and len(parts) >= 2:
        return {"type": "ack", "name": parts[1], "args": parts[2:]}
    if head == "DONE":
        return {"type": "done", "name": parts[1] if len(parts) > 1 else ""}
    if head == "STOPPED":
        return {"type": "stopped", "reason": parts[1] if len(parts) > 1 else ""}
    if head == "ERR":
        return {"type": "err", "code": parts[1] if len(parts) > 1 else "",
                "detail": parts[2] if len(parts) > 2 else ""}
    return {"type": "other", "line": line}


def parse_arm_line(line):
    """ARMSTATE,<state> or ARMPOS,<a0>,<a1>,<a2>,<a3>,<a4> -> dict, else None."""
    parts = (line or "").strip().split(",")
    if len(parts) == 2 and parts[0] == "ARMSTATE" and parts[1] in ARM_STATES:
        return {"state": parts[1]}
    if len(parts) == 6 and parts[0] == "ARMPOS":
        try:
            angles = [int(x) for x in parts[1:6]]
        except ValueError:
            return None
        if any(not 0 <= a <= 180 for a in angles):
            return None
        return {"angles": angles}
    return None


def normalize(raw, baseline=None):
    """Per-wheel forward-positive travel in mm since baseline."""
    base = baseline or (0, 0, 0, 0)
    return [((raw[i] - base[i]) * ENCODER_SIGN[i]) / COUNTS_PER_REV[i] * MM_PER_REV
            for i in range(4)]


def mean_mm(mm):
    return sum(mm) / float(len(mm))
