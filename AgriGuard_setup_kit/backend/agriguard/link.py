"""Serial link to the Arduino with protocol identification and gating."""
import os
import threading
import time
from collections import deque

from . import protocol as P


class ArduinoLink(object):
    ENC_FRESH_S = 1.0
    RX_STALE_S = 3.0
    TOF_FRESH_S = 0.5
    ARM_FRESH_S = 2.5
    RECONNECT_DELAY_S = 0.5
    RECONNECT_MAX_DELAY_S = 5.0
    RECEIVE_WATCHDOG_S = 5.0
    READY_SETTLE_S = 2.0
    PING_INTERVAL_S = 0.2

    def __init__(self, port_name=None, serial_factory=None, baud=115200, clock=time.time):
        self.port_name = port_name or os.getenv("AGRIGUARD_PORT", "/dev/ttyUSB0")
        self.baud = baud
        self.clock = clock
        self._factory = serial_factory
        self.lock = threading.RLock()
        self.write_lock = threading.Lock()
        self.stop_event = threading.Event()
        self.thread = None
        self.port = None
        self.last_open_error = ""
        self.events = deque(maxlen=200)
        self.ready_count = 0
        self.reconnect_count = 0
        self.reconnect_failures = 0
        self.reconnecting = False
        self.auto_arm = os.getenv("AGRIGUARD_AUTO_ARM", "1") == "1"
        self.last_auto_arm = 0.0
        self._reset_session()
        self.last_rx = 0.0

    # ---- session state -------------------------------------------------
    def _reset_session(self):
        self.verified = False
        self.firmware_note = "Firmware not identified"
        self.armed = False
        self.latched = False
        self.moving = False
        self._chassis_stopped_ts = None
        self.enc_raw = None
        self.enc_ts = None
        self.baseline = None
        self.caps = None
        self.tof = None
        self.tof_ts = None
        self.tof_front = None    # {"mm": 0-255} from TOFF,<mm>; cleared on READY/disconnect
        self.water = {"wat1": None, "wat2": None}
        self.env_adc = None
        self.arm_angles = None   # legacy comma line, kept for old firmware
        self._arm = None         # {"state": ..., "angles": [...]} from ARMSTATE/ARMPOS-only
        self._arm_ts = None

    def _event(self, text):
        self.events.append({"time": self.clock(), "message": text})

    # ---- incoming ------------------------------------------------------
    def handle_line(self, line):
        arm = P.parse_arm_line(line)
        if arm is not None:
            with self.lock:
                now = self.clock()
                self.last_rx = now
                self._arm_ts = now
                merged = dict(self._arm or {})
                merged.update(arm)
                self._arm = merged
            return
        msg = P.parse_line(line)
        if not msg:
            return
        now = self.clock()
        with self.lock:
            self.last_rx = now
            t = msg["type"]
            if t == "ack_ping":
                return
            if t == "enc":
                if self.verified:
                    self.enc_raw = msg["raw"]
                    self.enc_ts = now
                return
            if t == "tof":
                self.tof = {"mm": msg["mm"], "status": msg["status"]}
                self.tof_ts = now
                return
            if t == "tof_na":
                self.tof = None
                return
            if t == "tof_front":
                self.tof_front = {"mm": msg["mm"], "ts": now}
                return
            if t == "water":
                self.water[msg["channel"]] = {
                    "raw": msg["raw"],
                    "valid": msg["valid"],
                    "water_present": None,
                    "ts": now,
                }
                return
            if t == "env_adc":
                self.env_adc = {
                    "ky026": msg["ky026"],
                    "mq2": msg["mq2"],
                    "soil": msg["soil"],
                    "valid": msg["valid"],
                    "ts": now,
                }
                return
            if t == "armpos":
                self.arm_angles = msg["angles"]
                return
            self._event(line.strip())
            if t in ("info", "ready"):
                if t == "ready":
                    self._reset_session()
                    self.ready_count += 1
                if msg["id"] == P.FIRMWARE_ID and msg["proto"] == P.FIRMWARE_PROTO:
                    self.verified = True
                    self.firmware_note = "%s protocol %d" % (msg["id"], msg["proto"])
                else:
                    self.verified = False
                    self.firmware_note = "Unexpected firmware: %s" % (msg["id"] or "unknown")
            elif t == "caps":
                self.caps = msg["caps"]
                if (not self.verified and
                        "ARM" in self.caps and "STRAFE" in self.caps and
                        "TOF" in self.caps and "GRIP" in self.caps):
                    self.verified = True
                    self.firmware_note = (
                        "%s protocol %d (CAPS verified)"
                        % (P.FIRMWARE_ID, P.FIRMWARE_PROTO)
                    )
            elif t == "ack":
                if msg["name"] == "ARM":
                    self.armed = True
                elif msg["name"] == "RESET":
                    self.armed = False
                    self.latched = False
                    self.moving = False
                elif msg["name"] == "MOVE":
                    self.moving = True
            elif t == "done" and msg["name"] == "MOVE":
                self.moving = False
                self._chassis_stopped_ts = now
            elif t == "stopped":
                self.armed = False
                self.latched = True
                self.moving = False
                self._chassis_stopped_ts = now
            elif t == "err" and msg["code"] in ("ARM_DENIED", "MOVE_DENIED"):
                if msg["code"] == "ARM_DENIED":
                    self.armed = False
                # Keep local state in step with the firmware. Without this the
                # dashboard keeps offering buttons the board will refuse (for
                # example after a heartbeat-timeout latch whose STOPPED line
                # was lost, or when the board is still inside a pulse).
                detail = msg.get("detail", "")
                if detail == "LATCHED":
                    self.latched = True
                elif detail == "BUSY":
                    self.moving = True

    # ---- outgoing ------------------------------------------------------
    def send(self, cmd):
        """Returns (ok, message). 'ok' means written, never 'executed'."""
        if not P.command_allowed(cmd, self.caps):
            if cmd.startswith("DRIVE,"):
                caps = dict(self.caps) if self.caps else {}
                if cmd.startswith("DRIVE,START,L") or cmd.startswith("DRIVE,START,R"):
                    return False, "Unsupported command: STRAFE=%s" % caps.get("STRAFE", "missing")
                if cmd.startswith("DRIVE,START,SPIN"):
                    return False, "Unsupported command: SPIN=%s" % caps.get("SPIN", "missing")
            return False, "Unsupported command"
        with self.lock:
            p = self.port
            if p is None:
                return False, "Serial port not open"
            if cmd != "STOP":
                if not self.last_rx or self.clock() - self.last_rx > self.RX_STALE_S:
                    return False, "Serial stale: no recent Arduino reply"
                if cmd == "ARM" and self.latched:
                    return False, "Latched: send RESET first"
                if (cmd.startswith("MOVE") or cmd.startswith("SPIN") or cmd.startswith("DRIVE,START")) and (not self.armed or self.latched or self.moving):
                    return False, "Move not allowed: arm first / latched / busy"
                if cmd.startswith("GRIP") and cmd != "GRIP,STOP" and (not self.armed or self.latched or self.moving):
                    return False, "Arm movement not allowed: arm first / latched / busy"
        try:
            with self.write_lock:
                p.write((cmd + "\n").encode("ascii"))
        except Exception as e:  # serial errors vary by platform
            return False, "Write failed: %s" % e
        return True, "SENT"

    # ---- encoders ------------------------------------------------------
    def zero_encoders(self):
        with self.lock:
            if self.enc_raw is None or not self._enc_fresh():
                return False
            self.baseline = list(self.enc_raw)
            return True

    def _enc_fresh(self):
        return self.enc_ts is not None and (self.clock() - self.enc_ts) <= self.ENC_FRESH_S

    def encoder_snapshot(self):
        """Wheel-count snapshot. Not a robot pose."""
        with self.lock:
            if self.enc_raw is None:
                return None
            mm = P.normalize(self.enc_raw, self.baseline)
            return {
                "raw": list(self.enc_raw),
                "baseline": list(self.baseline) if self.baseline else None,
                "wheel_mm": [round(v, 2) for v in mm],
                "mean_wheel_mm": round(P.mean_mm(mm), 2),
                "age_s": round(self.clock() - self.enc_ts, 3),
                "fresh": self._enc_fresh(),
                "wheel_order": list(P.WHEEL_NAMES),
                "counts_per_rev": list(P.COUNTS_PER_REV),
                "wheel_diameter_mm": P.WHEEL_DIAMETER_MM,
                "note": "wheel travel estimate only; not a verified robot position",
            }

    def tof_snapshot(self):
        if self.tof is None or self.tof_ts is None:
            return None
        age = self.clock() - self.tof_ts
        return {"mm": self.tof["mm"], "status": self.tof["status"],
                "age_s": round(age, 3), "fresh": age <= self.TOF_FRESH_S}

    def tof_front_snapshot(self):
        with self.lock:
            if self.tof_front is None:
                return None
            age = self.clock() - self.tof_front["ts"]
            return {"mm": self.tof_front["mm"], "age_s": round(age, 3),
                    "fresh": age <= self.TOF_FRESH_S}

    def water_snapshot(self):
        with self.lock:
            now = self.clock()
            out = {}
            for channel in ("wat1", "wat2"):
                sample = self.water.get(channel)
                if sample is None:
                    out[channel] = None
                    continue
                age = now - sample["ts"]
                out[channel] = {
                    "raw": sample["raw"],
                    "valid": sample["valid"],
                    "water_present": None,
                    "age_s": round(age, 3),
                    "fresh": age <= self.TOF_FRESH_S,
                }
            return out

    def env_adc_snapshot(self):
        with self.lock:
            if self.env_adc is None:
                return None
            age = self.clock() - self.env_adc["ts"]
            return {
                "ky026": self.env_adc["ky026"],
                "mq2": self.env_adc["mq2"],
                "soil": self.env_adc["soil"],
                "valid": self.env_adc["valid"],
                "age_s": round(age, 3),
                "fresh": age <= self.TOF_FRESH_S,
            }

    def snapshot(self):
        with self.lock:
            now = self.clock()
            age = (now - self.last_rx) if self.last_rx else None
            arm_age = (now - self._arm_ts) if self._arm_ts is not None else None
            return {
                "connected": self.port is not None,
                "port_path": self.port_name,
                "last_open_error": self.last_open_error,
                "reconnecting": self.reconnecting,
                "reconnect_count": self.reconnect_count,
                "last_rx_age": age,
                "stale": age is None or age > self.RX_STALE_S,
                "firmware_verified": self.verified,
                "ready_count": self.ready_count,
                "firmware": self.firmware_note,
                "armed": self.armed,
                "latched": self.latched,
                "moving": self.moving,
                "chassis_stopped": (
                    self._chassis_stopped_ts is not None
                    and not self.moving
                    and (now - self._chassis_stopped_ts) <= 1.0
                ),
                "encoders": self.encoder_snapshot(),
                "caps": dict(self.caps) if self.caps else None,
                "tof": self.tof_snapshot(),
                "tof_front": self.tof_front_snapshot(),
                "water": self.water_snapshot(),
                "env_adc": self.env_adc_snapshot(),
                "arm": dict(self._arm) if self._arm else None,
                "arm_age_s": arm_age,
                "arm_fresh": arm_age is not None and arm_age <= self.ARM_FRESH_S,
                "events": list(self.events)[-30:],
            }

    # ---- worker --------------------------------------------------------
    def start(self):
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=5)

    def reconnect(self):
        with self.lock:
            con = self.port
            self.reconnecting = True
            self._event("manual serial reconnect requested")
        if con is not None:
            try:
                con.close()
            except Exception:
                pass
        return True

    def _open(self):
        if self._factory:
            return self._factory()
        import serial
        try:
            return serial.Serial(self.port_name, self.baud, timeout=0.2,
                                 write_timeout=0.5, exclusive=True)
        except (TypeError, ValueError):
            # Some pyserial versions / platforms reject the exclusive keyword
            # instead of ignoring it; fall back to a plain open.
            return serial.Serial(self.port_name, self.baud, timeout=0.2, write_timeout=0.5)

    def _write_raw(self, con, data):
        with self.write_lock:
            con.write(data)

    def _receive_watchdog_expired(self):
        with self.lock:
            return bool(
                self.last_rx
                and self.clock() - self.last_rx > self.RECEIVE_WATCHDOG_S
            )

    def _run(self):
        while not self.stop_event.is_set():
            con = None
            try:
                con = self._open()
                with self.lock:
                    self.port = con
                    self.last_rx = self.clock()
                    self.last_open_error = ""
                    if self.reconnecting:
                        self.reconnect_count += 1
                        self._event("serial reconnected")
                    self.reconnecting = False
                    self._reset_session()
                self._write_raw(con, b"INFO\n")
                self._write_raw(con, b"CAPS\n")
                settle = time.monotonic() + self.READY_SETTLE_S
                while time.monotonic() < settle and not self.stop_event.is_set():
                    self._rx(con)
                last_ping = last_info = last_caps = 0.0
                while not self.stop_event.is_set():
                    loop_now = time.monotonic()
                    if self.verified and self.reconnect_failures:
                        self.reconnect_failures = 0
                    if self._receive_watchdog_expired():
                        with self.lock:
                            receive_age = self.clock() - self.last_rx
                        raise IOError(
                            "serial receive watchdog timeout after %.1fs"
                            % receive_age
                        )
                    if loop_now - last_ping > self.PING_INTERVAL_S:
                        self._write_raw(con, b"PING\n")
                        last_ping = loop_now
                    with self.lock:
                        need_info = not self.verified
                    if need_info and loop_now - last_info > 1.0:
                        self._write_raw(con, b"INFO\n")
                        last_info = loop_now
                    with self.lock:
                        need_caps = self.verified and self.caps is None
                    if need_caps and loop_now - last_caps > 1.0:
                        self._write_raw(con, b"CAPS\n")
                        last_caps = loop_now
                    with self.lock:
                        should_auto_arm = (
                            self.auto_arm
                            and (self.verified or self.caps is not None)
                            and not self.armed
                            and not self.latched
                            and loop_now - self.last_auto_arm >= 1.0
                        )
                    if should_auto_arm:
                        self._write_raw(con, b"ARM\n")
                        self.last_auto_arm = loop_now
                    self._rx(con)
            except Exception as e:
                with self.lock:
                    self.reconnect_failures += 1
                    self.port = None
                    self.last_rx = 0.0
                    self.last_open_error = str(e)
                    self.reconnecting = True
                    self._reset_session()
                    self._event("link error: %s" % e)
                delay = min(
                    self.RECONNECT_MAX_DELAY_S,
                    self.RECONNECT_DELAY_S * (2 ** (self.reconnect_failures - 1)),
                )
                self._event("serial retry in %.1fs" % delay)
                self.stop_event.wait(delay)
            finally:
                with self.lock:
                    if self.port is con:
                        self.port = None
                if con is not None:
                    try:
                        con.close()
                    except Exception:
                        pass

    def _rx(self, con):
        raw = con.readline()
        if raw:
            self.handle_line(raw.decode("ascii", errors="replace"))
