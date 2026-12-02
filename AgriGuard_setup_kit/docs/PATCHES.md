# Edits to existing files (apply by text match; they are small)

## 1. backend/agriguard/link.py
a) In `_reset_session`, add:
    self.caps = None
    self.tof = None
    self.tof_ts = None
    self.arm_angles = None

b) In `handle_line`, immediately after the `if t == "enc": ... return` block and BEFORE
   the `self._event(line.strip())` line, add:
    if t == "tof":
        self.tof = {"mm": msg["mm"], "status": msg["status"]}
        self.tof_ts = now
        return
    if t == "tof_na":
        self.tof = None
        return
    if t == "armpos":
        self.arm_angles = msg["angles"]
        return
   and add one more branch to the existing `if t in ("info","ready") ... elif t == "ack" ...` chain:
    elif t == "caps":
        self.caps = msg["caps"]

c) In `send`, replace
    if cmd not in P.COMMANDS:
   with
    if not P.command_allowed(cmd, self.caps):
   and directly after the existing `if cmd.startswith("MOVE") and (...)` check add:
    if cmd.startswith("GRIP") and cmd != "GRIP,STOP" and (not self.armed or self.latched or self.moving):
        return False, "Arm movement not allowed: arm first / latched / busy"

d) Add a class constant and method:
    TOF_FRESH_S = 0.5
    def tof_snapshot(self):
        if self.tof is None or self.tof_ts is None:
            return None
        age = self.clock() - self.tof_ts
        return {"mm": self.tof["mm"], "status": self.tof["status"],
                "age_s": round(age, 3), "fresh": age <= self.TOF_FRESH_S}
   and in `snapshot()` add these keys to the returned dict:
        "caps": dict(self.caps) if self.caps else None,
        "tof": self.tof_snapshot(),
        "arm": list(self.arm_angles) if self.arm_angles else None,

e) In the worker loop: initialise `last_caps = 0.0` next to `last_ping`/`last_info`, and after the
   block that sends `INFO`, add:
    with self.lock:
        need_caps = self.verified and self.caps is None
    if need_caps and now - last_caps > 1.0:
        self._write_raw(con, b"CAPS\n")
        last_caps = now

## 2. backend/app.py
- Near the other imports:   from agriguard.pick.routes import register_pick
- Inside create_app, right before `return app`:
    register_pick(app, link, guarded, store.root)
    @app.route("/static/pick_panel.js")
    def pick_panel_js():
        return send_from_directory(os.path.join(HERE, "static"), "pick_panel.js")
  (`guarded`, `store`, `HERE`, `send_from_directory` already exist in app.py.)

## 3. backend/static/index.html
Add before `</body>`:   <script src="/static/pick_panel.js"></script>

## 4. backend/agriguard/protocol.py
Replaced by the file in this kit. It is backward compatible (adds TOF/CAPS/ARMPOS parsing and
command_allowed). Diff against the current file first and report any difference other than additions.

## 5. firmware/agriguard_setup/
Replace agriguard_setup.ino, config.h, gripper.h and add tof.h. Diff against the current files first
and report any difference that is not an addition (the current .ino has a relaysOff() hardening that
the new one keeps).
