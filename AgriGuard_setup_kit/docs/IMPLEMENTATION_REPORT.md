# AgriGuard implementation report

**Scope and method**
- The current implementation is `C:\Users\antho\OneDrive\Desktop\AgriGuard\AgriGuard_setup_kit` (*the kit*).
  Evidence: `docs/WORKFLOW_AUDIT.md` "Assumptions to confirm" #1 names this exact path; it is the newest tree
  (`backend/` 2026-11-23 22:29, `docs/` 22:21) and contains the integrated vision/pick modules.
- `...\Desktop\AgriGuard` also holds legacy artefacts (`arduino/*.ino`, `jetson/app.py`, `README.md`, `TODO.md`,
  `PINMAP.md`, `.clinerules`). These are in **Appendix A**, clearly separated from the setup kit.
- Read-only audit: no COM port opened, no firmware uploaded, no camera/model loaded, no server started on hardware.
- Only this file was created. No other project file was created, modified, moved or deleted.
- **NOT FOUND** = searched for and absent. **INFERRED** = reasoned from code, reason stated.
- No secrets/tokens/passwords/keys were found (grep for `password|token|secret|api_key|auth` returned nothing), so nothing is redacted.

---

## 1. Repository overview

### 1.1 Folder tree (2 levels)

```
AgriGuard_setup_kit/
  README.md
  backend/
    app.py                 Flask app factory + routes
    requirements.txt
    smoke_http_test.py     HTTP smoke test (no hardware)
    agriguard/
      __init__.py  camera.py  link.py  protocol.py  store.py  travel.py
      pick/    calibration.py routes.py sequence.py service.py
      vision/  adapter.py detect_worker.py jetson_backend.py postprocess.py
               routes.py service.py tracker.py
    static/    index.html  pick_panel.js
    tests/     test_all.py test_link_pick.py test_pick.py test_vision.py test_workflow.py
    data/      photos/  setups/   (both empty)
    .venv/     local CPython 3.11.9 virtualenv
  firmware/agriguard_setup/
    agriguard_setup.ino  config.h  gripper.h  tof.h
  tools/
    serial_smoke_test.py   read-only PING/INFO serial check
  docs/                    DETECTION.md GRIPPER_PLAN.md PATCHES.md PATCHES_VISION.md
                           PICK_SEQUENCE.md PINS_AND_CONFLICTS.md PROTOCOL.md
                           PROTOCOL_ADDITIONS.md STRAFE_TEST.md TOF050C.md
                           WORKFLOW_AUDIT.md CLINE_PROMPT.md
```

### 1.2 Languages and entry points

| Item | Value | Evidence |
|---|---|---|
| Languages | Python 3, Arduino C++, HTML/CSS/vanilla JS, Markdown | file inventory |
| Backend entry point | `backend/app.py` `if __name__ == "__main__"` | `app.py` 254–268 |
| App factory | `create_app(link, store, camera, detector=None, vision_detector=None, travel=None, dev_upload=None)` | `app.py` 20–26 |
| Firmware entry point | `setup()` / `loop()` | `agriguard_setup.ino` 124–165 |
| Dashboard | `GET /` serves `static/index.html`; `pick_panel.js` last | `app.py` 61–63; `index.html` 299 |
| Read-only serial check | sends only `PING`/`INFO` | `tools/serial_smoke_test.py` 1–22 |
| HTTP smoke test | phases A/B/C, no hardware | `smoke_http_test.py` 1–6 |

### 1.3 How to run the backend

Documented in `README.md` 14–28:

```
cd backend
pip3 install -r requirements.txt
python3 app.py
```

- Binding is fixed: `app.run(host="0.0.0.0", port=5000, debug=False, threaded=True)` (`app.py` 266). No host/port env var.
- Startup order: `resume_latest()` → `orphan_traveling()` → `make_camera()` → `make_travel_controller()` → `link.start()` (`app.py` 255–264).
- `AGRIGUARD_TRAVEL=real` raises at startup by design (`travel.py` 285–287). Environment variables: §3.9.

### 1.4 How to run the tests

```
cd backend
python -m unittest discover -s tests -p "test_*.py" -v
python smoke_http_test.py
```

The smoke test needs port 5000 free and starts `app.py` with `AGRIGUARD_PORT=NOPORT`, `AGRIGUARD_CAMERA=none`,
a temp `AGRIGUARD_DATA`, `AGRIGUARD_TRAVEL=off` (`smoke_http_test.py` 50–68).

### 1.5 Dependencies and Python version

| Dependency | Pin in `backend/requirements.txt` | Installed in `backend/.venv` |
|---|---|---|
| Flask | `>=2.0,<2.1` | **3.1.3 (violates the pin)** |
| pyserial | `>=3.5,<4` | 3.5 |
| Jinja2 | `<3.1` | not checked |
| Werkzeug | `<2.1` | not checked |

- Pin rationale: Jetson Nano default Python 3.6; Flask 2.0.3 breaks with Jinja2 3.1+ and Werkzeug 2.1+ (`requirements.txt` 3–6).
- `app.py` 1 says "Python 3.6 compatible"; `.venv` is CPython **3.11.9** (`backend/.venv/pyvenv.cfg` 1–5).
- **The test results below ran on Python 3.11.9 / Flask 3.1.3 on this PC. They do NOT prove the Jetson's Python 3.6 / Flask 2.0.x
  environment works.** The local venv itself does not satisfy `requirements.txt`.

### 1.6 Git state

- `Test-Path .git` in the chat workspace: `False`.
- Recursive search under `...\Desktop\AgriGuard` and `Downloads\AgriGuard_*` (depth 4): no `.git` directory.
- **Branch = NOT FOUND, last commits = NOT FOUND, working-tree status = NOT FOUND (not a git repository).**
- Only file mtimes are available; newest backend files are 2026-11-23 22:29 (`backend/`), `docs/WORKFLOW_AUDIT.md` 22:20,
  `smoke_http_test.py` 22:20.

---

## 2. Firmware (`firmware/agriguard_setup/`)

Files: `agriguard_setup.ino` (165 lines), `config.h` (39), `gripper.h` (65), `tof.h` (47). No other `.ino`/`.h` files exist in the kit.

### 2.1 Board, baud, protocol

| Item | Value | Evidence |
|---|---|---|
| Board | Arduino Mega 2560 (ATmega2560) | `.ino` 1; `README.md` 17; `PINMAP.md` 1–3 |
| Baud | 115200, newline ASCII; `\r` ignored | `.ino` 135, 157 |
| Max line | 47 characters; longer lines discarded whole | `.ino` 26, 159–163; `docs/PROTOCOL.md` 14 |
| Firmware ID / proto | `AGRIGUARD_SETUP` / `1` | `config.h` 3–4; `.ino` 142 |
| RX budget | 64 chars per `loop()` pass | `.ino` 154–155 |

### 2.2 Complete command list (host → Mega)

| Command | Accepted form | Preconditions / behaviour | Replies | Evidence |
|---|---|---|---|---|
| `PING` | exact | always; records heartbeat | `ACK,PING` | `.ino` 95 |
| `INFO` | exact | always | `INFO,AGRIGUARD_SETUP,1` | `.ino` 96 |
| `CAPS` | exact | always | `CAPS,STRAFE=<0/1>,TOF=<0/1>,GRIP=<0/1>` | `.ino` 97–102 |
| `STOP` | exact | always; wheels off, relays LOW, gripper target frozen, `armed=false`, `latched=true` | `STOPPED,USER` | `.ino` 52–60, 103 |
| `RESET` | exact | wheels off, relays LOW, gripper stop, `armed=false`, `latched=false`; does not arm | `ACK,RESET` | `.ino` 104 |
| `ARM` | exact | denied if latched (`ERR,ARM_DENIED,LATCHED`) or heartbeat >1500 ms / never seen (`ERR,ARM_DENIED,STALE`) | `ACK,ARM` | `.ino` 105–109 |
| `MOVE,F` / `MOVE,B` | `MOVE,<F\|B>[,ms]`, ms 50–250, default 250 | denied if latched, not armed, busy, stale, bad direction, bad ms | `ACK,MOVE,<dir>` then `DONE,MOVE`; or `ERR,MOVE_DENIED,<BAD_ARGS\|BAD_MS\|LATCHED\|NOT_ARMED\|BUSY\|STALE>` | `.ino` 67–92 |
| `MOVE,L` / `MOVE,R` | same shape | same, plus `ENABLE_STRAFE` must be 1, else `ERR,MOVE_DENIED,NOT_ENABLED` | `ACK,MOVE,L\|R`, `DONE,MOVE` | `.ino` 81, 88–90 |
| `GRIP,STOP` | exact | every `GRIP*` returns `ERR,GRIPPER_DISABLED` in the default build | `ACK,GRIP,STOP` only when enabled | `gripper.h` 12 vs 53 |
| `GRIP,HOME` | exact | enabled build; needs armed, not latched, not moving, fresh heartbeat | `ACK,GRIP,HOME` / `ERR,GRIP_DENIED,NOT_ALLOWED` | `gripper.h` 52–58 |
| `GRIP,JOINT,<0-4>,<deg>` | `sscanf` | enabled build; joint 0–4 and `G_MIN[j] <= deg <= G_MAX[j]`; same arm gate | `ACK,GRIP,JOINT` / `ERR,GRIP_DENIED,BAD_ARGS` | `gripper.h` 59–64 |
| `WATER,...` | prefix | never actuates | `ERR,SETUP_MODE` | `.ino` 121 |
| `TREAT,...` | prefix | never actuates | `ERR,TREAT_DENIED,NOT_CONFIGURED` | `.ino` 121 |
| anything else | — | — | `ERR,UNSUPPORTED` | `.ino` 113 |

The arm gate passed to `gripperHandle` is `armed && !latched && !moving && heartbeatFresh()` (`.ino` 111). There is no
"parked chassis", servo-power or current-limit interlock.

### 2.3 Complete telemetry / response list (Mega → host)

| Line | Format / units | When | Evidence |
|---|---|---|---|
| `READY` | `READY,AGRIGUARD_SETUP,1` | once at boot | `.ino` 142 |
| `INFO` | `INFO,<id>,<proto>` | reply to `INFO` | `.ino` 96 |
| `ACK,PING` | literal | reply to `PING` | `.ino` 95 |
| `ACK,ARM` | literal | arm accepted | `.ino` 108 |
| `ACK,RESET` | literal | latch cleared | `.ino` 104 |
| `ACK,MOVE,<F\|B\|L\|R>` | direction echo | move accepted | `.ino` 91 |
| `DONE,MOVE` | literal | pulse ended; wheels commanded to 0 | `.ino` 147 |
| `STOPPED,<reason>` | `USER` or `HEARTBEAT_TIMEOUT` | STOP or watchdog | `.ino` 52–60, 148 |
| `ERR,<CMD>_DENIED,<detail>` | see §2.2 | refusal | `.ino` 62–64 |
| `ERR,UNSUPPORTED` | literal | unknown command | `.ino` 113 |
| `ERR,SETUP_MODE` | literal | WATER | `.ino` 122 |
| `ERR,TREAT_DENIED,NOT_CONFIGURED` | literal | TREAT | `.ino` 121 |
| `ERR,LINE_TOO_LONG` | literal | line >47 chars | `.ino` 159 |
| `ERR,GRIPPER_DISABLED` | literal | any `GRIP*` when disabled | `gripper.h` 12 |
| `ERR,GRIP_DENIED,<detail>` | `NOT_ALLOWED` / `BAD_ARGS` | enabled-build refusals | `gripper.h` 54, 64 |
| `ACK,GRIP,STOP\|HOME\|JOINT` | literal | enabled-build accepts | `gripper.h` 53, 57, 62 |
| `CAPS` | `CAPS,STRAFE=0/1,TOF=0/1,GRIP=0/1` | reply to `CAPS` | `.ino` 97–102 |
| `ENC` | `ENC,<LF>,<RF>,<LR>,<RR>` raw signed counts | every 200 ms, atomic snapshot | `.ino` 116–122, 152; `config.h` 15 |
| `TOF` | `TOF,<mm 0-255>,<status>`; 0 valid, 255 timeout, else ST error | every 100 ms when ready | `tof.h` 3–4, 28–43; `config.h` 16 |
| `ARMPOS` | `ARMPOS,<a0>..<a4>` **commanded** angles | every 250 ms only when gripper enabled | `gripper.h` 6, 44–51; `config.h` 17 |

`TOF,NA` is parsed by the backend (`protocol.py` 51–53) but is never sent by this firmware — dead parser branch.

### 2.4 COMPLETE pin table

Expansion positions are from `PINMAP.md` (row cited); Mega constants from `.ino` 12–16, `config.h` 6–7, `gripper.h` 16.

| Function | Constant | Mega pin | Exp. pos | Dir | Purpose | Conflicts / notes |
|---|---|---|---|---|---|---|
| Motor PWM LF | `PWM_PIN[0]` | 12 | 25 (`PINMAP.md` 33) | OUT PWM | LF speed | Timer1 OC1B |
| Motor PWM RF | `PWM_PIN[1]` | 8 | 17 (`PINMAP.md` 25) | OUT PWM | RF speed | Timer4 OC4C |
| Motor PWM LR | `PWM_PIN[2]` | 9 | 18 (`PINMAP.md` 26) | OUT PWM | LR speed | Timer2 OC2B |
| Motor PWM RR | `PWM_PIN[3]` | 5 | 5 (`PINMAP.md` 13) | OUT PWM | RR speed | Timer3 OC3A |
| Motor DIR1 LF | `DIR1_PIN[0]` | 34 | 56 (`PINMAP.md` 64) | OUT | LF dir bit 1 | — |
| Motor DIR1 RF | `DIR1_PIN[1]` | 37 | 53 (`PINMAP.md` 61) | OUT | RF dir bit 1 | — |
| Motor DIR1 LR | `DIR1_PIN[2]` | 43 | 41 (`PINMAP.md` 49) | OUT | LR dir bit 1 | — |
| Motor DIR1 RR | `DIR1_PIN[3]` | A4 | 93 (`PINMAP.md` 101) | OUT | RR dir bit 1 | ADC4, not I²C on Mega |
| Motor DIR2 LF | `DIR2_PIN[0]` | 35 | 55 (`PINMAP.md` 63) | OUT | LF dir bit 2 | — |
| Motor DIR2 RF | `DIR2_PIN[1]` | 36 | 54 (`PINMAP.md` 62) | OUT | RF dir bit 2 | — |
| Motor DIR2 LR | `DIR2_PIN[2]` | 42 | 42 (`PINMAP.md` 50) | OUT | LR dir bit 2 | — |
| Motor DIR2 RR | `DIR2_PIN[3]` | A5 | 92 (`PINMAP.md` 102) | OUT | RR dir bit 2 | ADC5, not I²C on Mega |
| Encoder A LF | `ENC_A_PIN[0]` | 18 | 46 (`PINMAP.md` 54) | IN_PULLUP / ISR | LF tick | **Serial1 RX1** |
| Encoder A RF | `ENC_A_PIN[1]` | 19 | 45 (`PINMAP.md` 53) | IN_PULLUP / ISR | RF tick | **Serial1 TX1** |
| Encoder A LR | `ENC_A_PIN[2]` | 3 | 7 (`PINMAP.md` 15) | IN_PULLUP / ISR | LR tick | INT5; also OC3C pin |
| Encoder A RR | `ENC_A_PIN[3]` | 2 | 6 (`PINMAP.md` 14) | IN_PULLUP / ISR | RR tick | INT4 |
| Encoder B LF | `ENC_B_PIN[0]` | 31 | 59 (`PINMAP.md` 67) | IN_PULLUP | LF direction | — |
| Encoder B RF | `ENC_B_PIN[1]` | 38 | 50 (`PINMAP.md` 58) | IN_PULLUP | RF direction | — |
| Encoder B LR | `ENC_B_PIN[2]` | 49 | 35 (`PINMAP.md` 43) | IN_PULLUP | LR direction | — |
| Encoder B RR | `ENC_B_PIN[3]` | **A1** | 96 (`PINMAP.md` 104) | IN_PULLUP | RR direction | **Used twice**: legacy flame sensor also on A1 (`PINMAP.md` 122; `docs/PINS_AND_CONFLICTS.md` 15) |
| Water detector 2 | physical input | 28 | 72 (`PINMAP.md` 80) | IN, not yet configured | exact detector interface/polarity unknown | MUST NOT be written or pulled up until verified |
| Right ultrasonic TRIG | not implemented | 29 | 71 (`PINMAP.md` 79) | OUT candidate | treatment relay removed locally | no ultrasonic driver |
| Right ultrasonic ECHO | not implemented | 30 | 60 (`PINMAP.md` 68) | IN candidate | echo voltage unknown | no ultrasonic driver |
| Left ultrasonic TRIG | not implemented | 32 | 58 (`PINMAP.md` 66) | OUT candidate | echo/cross-talk not reviewed | no ultrasonic driver |
| Left ultrasonic ECHO | not implemented | 33 | 57 (`PINMAP.md` 67) | IN candidate | echo voltage unknown | no ultrasonic driver |
| Back ultrasonic TRIG | not implemented | 40 | 52 (`PINMAP.md` 60) | OUT candidate | PG1/board access unknown | no ultrasonic driver |
| Back ultrasonic ECHO | not implemented | 41 | 51 (`PINMAP.md` 59) | IN candidate | echo voltage unknown | no ultrasonic driver |
| Water relay | D50 candidate | 50 | 22 (`PINMAP.md` 29) | disabled | PB3/MISO, actual SPI and polarity unknown | no relay support |
| Treatment relay | D51 candidate | 51 | 21 (`PINMAP.md` 28) | disabled | PB2/MOSI, actual SPI and polarity unknown | no relay support |
| ToF SDA | `Wire` | 20 | 44 (`PINMAP.md` 52) | I²C | VL6180X data | **Shared bus**: legacy OLED also 20/21 (`PINMAP.md` 119) |
| ToF SCL | `Wire` | 21 | 43 (`PINMAP.md` 51) | I²C | VL6180X clock | **Shared bus**: legacy OLED also 20/21 |
| Servo base | `G_PINS[0]` | 10 | 23 (`PINMAP.md` 123) | OUT Servo | arm joint 0 | enabled build only |
| Servo elbow | `G_PINS[1]` | 13 | 26 (`PINMAP.md` 124) | OUT Servo | arm joint 1 | **Used twice**: onboard LED. Root `PINMAP.md` wrongly says SPI SCK (Mega SCK = D52; `docs/GRIPPER_PLAN.md` 8) |
| Servo wrist pitch | `G_PINS[2]` | 46 | 38 (`PINMAP.md` 125) | OUT Servo | arm joint 2 | **Timer5** |
| Servo wrist roll | `G_PINS[3]` | 45 | 39 (`PINMAP.md` 126) | OUT Servo | arm joint 3 | **Timer5** |
| Servo gripper | `G_PINS[4]` | 44 | 40 (`PINMAP.md` 127) | OUT Servo | arm joint 4 | **Timer5** |
| USB serial RX | — | 0 | 2 (`PINMAP.md` 10) | — | USB bridge | Reserved, unused by firmware |
| USB serial TX | — | 1 | 3 (`PINMAP.md` 11) | — | USB bridge | Reserved, unused by firmware |
| MQ-2 (legacy only) | — | A0 | 97 (`PINMAP.md` 121) | IN | gas sensor | not read by setup firmware |
| Flame (legacy only) | — | A1 | 96 (`PINMAP.md` 122) | IN | flame sensor | conflicts with RR encoder B |
| DHT22 (legacy only) | — | 24 | 76 (`PINMAP.md` 118) | IO | temp/humidity | not read by setup firmware |
| Legacy pump test | `PUMP_PIN` | 22 | 78 (`PINMAP.md` 117) | OUT | single-pump test | not used by setup firmware |

Pin flags:
- **Used twice:** A1 (RR encoder B + flame), D20/D21 (ToF I²C + OLED), D13 (servo + LED).
- **Reserved bus repurposed:** D18/D19 are Serial1; Serial1 must not be used.
- **D0/D1:** reserved USB serial, not used.
- **I²C:** D20/D21 only. A4/A5 are ADC4/ADC5 on a Mega, so using them for RR DIR is legal.
- **Timer5:** D44/D45/D46 (servo). Motor PWM uses Timers 1–4, so no direct overlap; future Timer5 PWM would conflict.
- In the **default** build no pin is shared by two enabled functions (gripper/pumps/legacy sensors are off/absent). The A1 conflict becomes real only if the legacy flame sensor is reconnected.

### 2.5 Motor control

| Property | Value | Evidence |
|---|---|---|
| PWM range | `analogWrite` 0–255; speed constrained to −255..255 | `.ino` 32–40 |
| Fixed move PWM | `MOVE_PWM 130` (51 % duty) | `config.h` 10; `.ino` 87–90 |
| Minimum effective PWM | **NOT FOUND** — no constant, comment or measurement | — |
| Ramping / slew | **NOT FOUND** — PWM steps instantly 0→130 and 130→0 | `.ino` 35–39, 147 |
| Direction encoding | `DIR1,DIR2` = LOW/HIGH forward, HIGH/LOW reverse, both LOW stop | `.ino` 36–38 |
| Global inversion | `MOTORINVERT 1` negates speed before direction/PWM | `config.h` 9; `.ino` 34 |
| Forward signs | LF +f, RF −f, LR +f, RR −f (after inversion) | `.ino` 42–44; comment line 41 claims "verified on the robot" |
| Strafe | `MOVE,R`: LF +p, RF +p, LR −p, RR −p; `MOVE,L` negated | `.ino` 47–49, 88–90 |
| Strafe default | disabled (`ENABLE_STRAFE 0`) → `NOT_ENABLED`; geometry "NOT verified" | `config.h` 19–23; `.ino` 45–46, 81 |
| Rotation | **NOT FOUND** — no rotate/spin command or wheel pattern | grep for `rotate` returned no matches |
| Pulse length | 50–250 ms, default 250 ms | `config.h` 11–13; `.ino` 71–80 |
| Busy handling | one pulse at a time; second `MOVE` → `BUSY` | `.ino` 84 |
| `STOP` | wheels off, relays LOW, gripper target frozen, disarm, latch | `.ino` 52–60 |
| `RESET` | wheels off, relays LOW, gripper stop, clear latch, no arm | `.ino` 104 |
| Watchdog / heartbeat | `HEARTBEAT_MS 1500`; if `(armed || moving)` and no `PING` for >1500 ms → `stopAll("HEARTBEAT_TIMEOUT")` and latch | `config.h` 14; `.ino` 65, 148 |
| Heartbeat source | backend sends `PING` every 0.4 s | `link.py` 242–244 |
| ARM freshness | `PING` no older than 1500 ms | `.ino` 65, 107 |

No closed-loop speed control, no current limit, no encoder-terminated pulse, no acceleration profile.

### 2.6 Encoders

| Property | Value | Evidence |
|---|---|---|
| Decoding | interrupt on A **rising only** (×1); direction from B level | `.ino` 19–22, 136–139 |
| ISR vs polling | ISR for A; B read inside the ISR | `.ino` 19–22 |
| Pins | A: 18, 19, 3, 2; B: 31, 38, 49, A1 | `.ino` 15–16 |
| Signs | forward-positive assumed `(1, -1, 1, -1)` for LF, RF, LR, RR | `protocol.py` 8 |
| Counts/rev | `331.0, 328.4, 332.4, 330.4` — "measured, 5 manual revolutions" | `protocol.py` 9 |
| Wheel diameter | `80.0` mm — "nominal" | `protocol.py` 10 |
| mm per rev | `π × 80 = 251.327` mm | `protocol.py` 11 |
| Overflow | 32-bit `volatile long`; no wrap handling; backend rejects abs > 2³¹ | `.ino` 18; `protocol.py` 48–49 |
| Atomic read | snapshot inside `ATOMIC_BLOCK` | `.ino` 117–118 |
| Report rate | 200 ms (5 Hz) | `config.h` 15; `.ino` 152 |
| Filtering / debounce | **NOT FOUND** | — |

No ×4 quadrature, index pulse, velocity estimate or calibration routine.

### 2.7 Arm / gripper

| Property | Value | Evidence |
|---|---|---|
| Default | disabled — `ENABLE_GRIPPER 0`, `GRIPPER_CALIBRATED 0` | `config.h` 32–37 |
| Compile guard | `ENABLE_GRIPPER && !GRIPPER_CALIBRATED` → `#error` | `config.h` 38–40 |
| Pins | base 10, elbow 13, wrist pitch 46, wrist roll 45, gripper 44 | `gripper.h` 16 |
| Startup angles | 41, 103, 65, 90, 60 deg written at `gripperInit()` | `gripper.h` 17, 26–32 |
| Limits | `G_MIN == G_MAX == G_START` placeholders → no joint can move | `gripper.h` 18–21 |
| Speed limiting | 1 deg per 20 ms = 50 deg/s all joints | `gripper.h` 33–42 |
| Gripper range | 0–180 deg (subject to limits); backend defaults open 60 / close 130 / step 10 | `gripper.h` 60–61; `pick/calibration.py` 24 |
| Telemetry | `ARMPOS` = commanded `g_now`, not measured | `gripper.h` 6, 44–51 |
| Limit switches / feedback | **NOT FOUND** | — |
| `arm_settle_ms` | calibration value (default 800) never enforced | `pick/calibration.py` 22; `pick/sequence.py` 96–98; `pick/service.py` 128–146 |

### 2.8 ToF

| Property | Value | Evidence |
|---|---|---|
| Module / chip | TOF050C = VL6180X, I²C 0x29 | `tof.h` 3; `docs/TOF050C.md` 3, 7 |
| Library | Adafruit_VL6180X, included only if `__has_include` finds it | `tof.h` 5–16 |
| Library missing | compiles to no-op; `tofReady()` false; `CAPS` `TOF=0` | `tof.h` 44–47; `.ino` 99 |
| Reliable range | ~20–200 mm per docs; firmware returns raw 0–255 mm | `tof.h` 3; `docs/TOF050C.md` 3–6 |
| Measurement | non-blocking start/complete poll, period 100 ms | `tof.h` 28–38; `config.h` 16 |
| Timeout | 200 ms → `TOF,0,255` | `tof.h` 39–42 |
| Errors | status byte passed through (0 valid, 255 timeout, else ST error); no retry/scale/curve fit | `tof.h` 4, 34–38; `docs/TOF050C.md` 3–5 |
| I²C protection | `Wire.setWireTimeout(3000, true)` only if `WIRE_HAS_TIMEOUT` | `tof.h` 23–25 |
| Address change / XSHUT | none; one sensor only | `docs/TOF050C.md` 12 |

### 2.9 Safety behaviour

| Situation | Behaviour | Evidence |
|---|---|---|
| Boot relay state | written LOW **before** `pinMode(OUTPUT)`, then LOW again | `.ino` 125–126 |
| Boot motors | PWM/DIR LOW before `pinMode(OUTPUT)`; `wheelsOff()` after | `.ino` 127–134 |
| Boot arm | disabled: no Servo attached, no motion; enabled: attaches and writes home angles immediately | `gripper.h` 7–12, 26–32 |
| Boot flags | `armed=false`, `latched=false` | `.ino` 24 |
| Serial loss while moving/armed | stop after 1500 ms and latch | `.ino` 148 |
| Serial loss while idle/disarmed | no action (outputs already off) | `.ino` 148 |
| `STOP` | outputs off + latch; requires `RESET` to arm again | `.ino` 52–60, 103–104 |
| Invalid/overlong input | rejected, no actuation | `.ino` 62–64, 159–163 |
| Pumps / relays | D28/D50/D51/D29 have no relay output ownership; `WATER` is rejected by setup mode and `TREAT` is rejected as NOT_CONFIGURED | `.ino`; relay code removed |
| Physical E-stop | **NOT FOUND** in firmware/backend | `README.md` 61; `index.html` 94 |

`setWheel` writes PWM 0 before changing DIR, then the new PWM (`.ino` 35–39): no direction-change glitch in software, but no
hardware dead-time/brake control.

### 2.10 Firmware-only vs. called by the backend

| Capability | Firmware | Backend caller |
|---|---|---|
| `PING`, `INFO`, `CAPS` | yes | yes (`link.py` 242–254) |
| `ARM` | yes | yes (`/api/command`, Arm button) |
| `RESET` | yes | yes (`/api/command`, Reset latch) |
| `STOP` | yes | yes (`/api/command`, `/api/travel/abort`, pick abort) |
| `MOVE,F/B` | yes | yes (`/api/setup/step`, pick APPROACH/CREEP) |
| `MOVE,L/R` | yes if `ENABLE_STRAFE` | pick service only; blocked by default caps |
| `GRIP,STOP` | enabled build | pick send-failure path (`pick/service.py` 121–123) |
| `GRIP,JOINT` | enabled build | pick `ARM_JOINTS` (`pick/service.py` 134) |
| `GRIP,HOME` | enabled build | **no backend caller** (no route emits it) |
| `WATER` / `TREAT` | rejected | never sent |
| `ENC`, `TOF`, `ARMPOS` | yes | consumed (`link.py` 59–73); UI shows ENC/TOF, not ARMPOS |
| `TOF,NA` | never emitted | parsed but unreachable (`protocol.py` 51–53) |

### 2.11 Does the firmware compile?

**NOT COMPILED.** I did not install/run `arduino-cli`, `arduino-builder` or the IDE, and I uploaded nothing.

- No compile harness, mock `Arduino.h`, build script or CI file exists in the kit (recursive search for
  `arduino-cli|arduino-builder|mock|syntax check|compile` found only prose in `README.md` 43 and `config.h` 25).
- `README.md` 43–45 claims a syntax check "against a mock Arduino header (default build and gripper-enabled-calibrated build;
  uncalibrated gripper build correctly fails)". **Not reproducible from the repository** (INFERRED historical claim: no harness/log).
- Static risk: default `ENABLE_TOF 1`, but `tof.h` silently degrades to a no-op if `Adafruit_VL6180X.h` is absent (`tof.h` 5–12),
  so a successful compile would not imply ToF support.

---

## 3. Backend (Flask)

`create_app` builds all state in closures and registers three route groups: core (`app.py`), vision (`agriguard/vision/routes.py`),
pick (`agriguard/pick/routes.py`). The same `SetupStore`, `ArduinoLink` and `DetectionService` instances are shared.
`static_folder=None` (`app.py` 23), so only `/` and `/static/pick_panel.js` serve files.

### 3.1 Route table — core

`guarded` = `Origin` header required and its netloc must equal `request.host`, else **403** (`app.py` 30–43). There is no
authentication, token, session or CORS on any route.

| Method | Path | Guard | Request fields | Response / status | Errors | Function · file |
|---|---|---|---|---|---|---|
| GET | `/` | none | — | `index.html` 200 | — | `index` · `app.py` 61–63 |
| GET | `/api/status` | none | — | link snapshot + `setup` summary + `camera`, `detector_available`, `travel` (200) | — | `status` · `app.py` 65–72 |
| POST | `/api/command` | Origin | `{"command": "<str>"}` | `{"status":"SENT","command":...,"note":...}` **202** | 403 Origin; **409** if `link.send` refuses (unsupported, no port, unverified, stale, latched, not armed, busy); 500 for non-string `command` (INFERRED: regex `.match` on non-str) | `command` · `app.py` 74–87 |
| POST | `/api/encoders/zero` | Origin | `{}` | `{"status":"ZEROED"}` 200 | 403; **409** no fresh ENC | `zero` · `app.py` 89–94 |
| GET | `/api/setups` | none | — | `[{id,name,status,plants}]` 200 | — | `setups` · `app.py` 96–98 |
| POST | `/api/setup` | Origin | optional `{"name": 1–40 chars}` | setup summary **201** | 403; 400 bad name | `setup_create` · `app.py` 100–105 |
| POST | `/api/setup/load` | Origin | `{"id": "setup_..."}` | setup summary 200 | 403; 400 bad id; 404 missing; 500 corrupt | `setup_load` · `app.py` 107–111 |
| POST | `/api/setup/home` | Origin | `{}` | `{"recorded_at","encoder_snapshot","pose":null}` 200 | 403; **409** travelling; **409** no fresh ENC | `setup_home` · `app.py` 113–124 |
| POST | `/api/setup/step` | Origin | `{"direction":"F"\|"B"}` | `{"status":"SENT","command":"MOVE,F,250","step_ms":250,...}` **202** | 403; **400** bad direction; **409** travelling / no setup / finished / no HOME / link refuses | `setup_step` · `app.py` 126–147 |
| POST | `/api/setup/finish` | Origin | `{}` | setup summary 200 | 403; **409** travelling / no plants | `setup_finish` · `app.py` 149–156 |
| POST | `/api/photo/capture` | Origin | `{}` | `{"photo_id","width","height","source"}` **201** | 403; **409** travelling; **503** camera error; 400 non-JPEG; 413 too large | `photo_capture` · `app.py` 158–168 |
| POST | `/api/photo/upload` | Origin + dev | raw JPEG, `Content-Type: image/jpeg` | photo record **201** | **404** unless `AGRIGUARD_DEV_UPLOAD=1`; 403; 409 travelling; **415** wrong type; 400 fake JPEG; 413 | `photo_upload` · `app.py` 170–181 |
| GET | `/api/photo/<photo_id>` | none | path id | JPEG bytes 200 | 400 bad id; 404 missing | `photo_get` · `app.py` 183–188 |
| POST | `/api/plants/select` | Origin | `{"photo_id","candidate_id"}` | `{"plant":{...},"travel":{...}}` **201** | 403; **400** missing ids / unknown candidate; **409** travelling / no setup / travel disabled / TravelError | `plant_select` · `app.py` 190–214 |
| PATCH | `/api/plants/<plant_id>` | Origin | `{"name"}` | `{"plant":{...}}` 200 | 403; 400 bad id/name; 404; 409 duplicate name; 409 finished | `plant_rename` · `app.py` 216–221 |
| DELETE | `/api/plants/<plant_id>` | Origin | — | `{"status":"DELETED","id":...}` 200 | 403; 400 bad id; 404; 409 finished | `plant_delete` · `app.py` 223–228 |
| GET | `/api/travel/status` | none | — | `{"enabled":bool,"job":...}` 200 | — | `travel_status` · `app.py` 230–232 |
| POST | `/api/travel/abort` | Origin | `{}` | `{"status":"ABORTED","plant_id",...}` 200 | 403; **409** no active job | `travel_abort` · `app.py` 234–238 |
| POST | `/api/pump` | **none** | — | — | **403** always | `pump_disabled` · `app.py` 240–242 |
| GET | `/static/pick_panel.js` | none | — | JS 200 | — | `pick_panel_js` · `app.py` 247–249 |

### 3.2 Route table — vision and pick

| Method | Path | Guard | Request fields | Response / status | Errors | Function · file |
|---|---|---|---|---|---|---|
| GET | `/api/detect/status` | none | — | `{"available":bool,"name":...}` 200 | — | `detect_status` · `vision/routes.py` 24–26 |
| GET | `/api/detect/config` | none | — | detection config 200 | 400 corrupt config | `detect_cfg_get` · `vision/routes.py` 28–31 |
| POST | `/api/detect/config` | Origin | patch object | merged+validated config 200 | 403; 400 unknown/invalid key | `detect_cfg_set` · `vision/routes.py` 33–37 |
| POST | `/api/detect` | Origin | `{"photo_id", "track": bool?}` | `photo_id, detector, raw_count, kept[], removed[], malformed` 200 | 403; 400 bad photo id; **503** no detector / model load failure; 400 config; 500 for malformed detector size (uncaught `ValueError`, INFERRED) | `detect_run` · `vision/routes.py` 39–46 |
| POST | `/api/detect/reset` | Origin | `{}` | `{"status":"RESET"}` 200 | 403 | `detect_reset` · `vision/routes.py` 48–53 |
| GET | `/api/pick/calibration` | none | — | `calibration`, `ready_for_exec`, `missing` 200 | 400 corrupt calibration | `pick_cal_get` · `pick/routes.py` 46–51 |
| POST | `/api/pick/calibration` | Origin | patch object | same 200 | 403; 400 invalid/unknown key | `pick_cal_set` · `pick/routes.py` 53–59 |
| POST | `/api/pick/teach` | Origin | `{"what":"lift_y"\|"approach_h"\|"grasp_tof","box"?}` | `{"calibration":...}` 200 | 403; 400 bad box/what; 409 no fresh valid ToF for `grasp_tof` | `pick_teach` · `pick/routes.py` 61–67 |
| POST | `/api/pick/evaluate` | Origin | `{"stage","box"?, "photo_id"?, "tof"?, "ctx"?}` | `stage, decision, missing, tof, note, box_used, detection` 200 | 403; 400 bad stage/box/tof; 503 detection unavailable | `pick_eval` · `pick/routes.py` 69–78 |
| GET | `/api/pick/state` | none | — | `exec_enabled, ready_for_exec, missing, stage, abort_reason, counters` 200 | — | `pick_state` · `pick/routes.py` 80–83 |
| POST | `/api/pick/start` | Origin | `{}` | state 200 | 403 exec disabled; **409** calibration incomplete / robot not verified+armed+not latched / CAPS lacks STRAFE, TOF or GRIP | `pick_start` · `pick/routes.py` 85–91 |
| POST | `/api/pick/step` | Origin | `{"box"?,"photo_id"?}` (photoid uses tracker) | `{"decision",...}` + `box_used`, `detection` 200 | 403; **409** exec off / no sequence / sequence finished / pulse still moving; 400 bad box; 503 detection | `pick_step` · `pick/routes.py` 93–104 |
| POST | `/api/pick/abort` | Origin | `{}` | state 200 | 403 | `pick_abort` · `pick/routes.py` 106–110 |

Route count: **33** (20 core including `/` and the JS file, 5 vision, 8 pick; the Flask static route is disabled).

### 3.3 Serial worker (`agriguard/link.py`)

| Property | Behaviour | Evidence |
|---|---|---|
| Thread | one daemon thread `ArduinoLink._run` | `link.py` 201–208, 226–272 |
| Open | `serial.Serial(port, 115200, timeout=0.2, write_timeout=0.5, exclusive=True)`; falls back to no `exclusive` on `TypeError/ValueError` | `link.py` 210–220 |
| Settle | after open, reads for 2.0 s to drain the Mega reset banner | `link.py` 236–238 |
| Heartbeat | `PING` every 0.4 s, always (even unverified) | `link.py` 242–244 |
| Identification | `INFO` every 1.0 s until `INFO`/`READY` matches `AGRIGUARD_SETUP` proto 1; `CAPS` every 1.0 s until received | `link.py` 245–254, 75–85 |
| Read loop | one `readline()` per pass, ASCII decode with replacement | `link.py` 274–277 |
| Telemetry parsing | `protocol.parse_line`; ENC ignored until verified; TOF/ARMPOS stored with timestamps | `link.py` 49–73 |
| Reconnect | any exception → clear port, `last_rx=0`, reset session, log event, wait 2 s, retry | `link.py` 256–272 |
| Command queue | **NOT FOUND** — Flask threads write directly under `write_lock` | `link.py` 115–139, 222–224 |
| State mirror | `armed/latched/moving/caps/enc/tof/arm` updated from replies; `ARM_DENIED,LATCHED` and `MOVE_DENIED,BUSY` also sync local state | `link.py` 86–112 |
| Locks | `lock` (RLock) for session/send checks, `write_lock` for serial writes | `link.py` 20–21, 119–136 |
| Freshness | ENC ≤1.0 s, RX ≤3.0 s, TOF ≤0.5 s | `link.py` 11–13 |
| On disconnect | `connected=false`, `last_open_error` set; all commands except STOP refused; firmware watchdog stops motion after 1.5 s | `link.py` 117–127, 178–198; `.ino` 148 |
| Send semantics | "ok" means **written**, never executed; STOP is exempt from verified/stale/arm checks but still needs an open port | `link.py` 115–139 |
| Start/stop | `start()` spawns daemon; `stop()` joins 5 s; `finally: link.stop()` in `app.py` | `link.py` 201–208; `app.py` 265–268 |

No command acknowledgement matching, no retry, no sequence numbering, no duplicate suppression.

### 3.4 Setup state machine and persistence

Setup states (only two): `in_progress` → `finished`. There is no explicit transition table; the status is written by
`create_setup()` and `finish()` (`store.py` 160–173, 220–229). `_need_open()` blocks every mutation once `finished`
(`store.py` 202–207). `resume_latest()` re-opens the newest `in_progress` setup at startup; `orphan_traveling()` marks any
`TRAVELING` plant `FAILED` ("Server restarted during travel") because the job only lives in memory (`store.py` 192–196, 231–246;
`app.py` 258–259).

Actions by state:

| Action | no setup | `in_progress` | `finished` |
|---|---|---|---|
| create setup | allowed | allowed (creates another) | allowed |
| load setup | allowed | allowed | allowed (read-only after) |
| set HOME | 409 | allowed if fresh ENC | 409 (read-only) |
| step F/B | 409 | allowed if HOME + armed + link OK | 409 |
| capture | allowed | allowed (unless travelling) | allowed (but cannot create a plant) |
| select | 409 | allowed if travel enabled + candidate | 409 (no active setup) |
| rename/delete | 404 | allowed (delete aborts its job) | 409 |
| finish | 409 | allowed if ≥1 plant and none TRAVELING | 409 |
| pump | 403 | 403 | 403 |

Disk layout (`SetupStore`, `store.py` 113–121):

```
<AGRIGUARD_DATA or backend/data>/
  setups/setup_YYYYMMDD_HHMMSS[_k].json
  photos/photo_<12 hex>.jpg
  detect_config.json          (only after POST /api/detect/config)
  pick_calibration.json       (only after POST /api/pick/calibration or teach)
```

- Setup id: `setup_%Y%m%d_%H%M%S`, suffixed `_2`, `_3`… if the second-resolution name already exists (`store.py` 160–166);
  validated by `SETUP_RE` (`store.py` 10).
- JSON format: `{"schema":1,"id","name","created_at","updated_at","status","home","next_plant","plants":[]}` (`store.py` 168–170).
- Atomic writes: write `<path>.tmp`, `flush()`, `os.fsync()`, `os.replace()` (`store.py` 129–135). Photos use the same pattern
  (`store.py` 258–262); detection config and pick calibration also (`vision/service.py` 32–38; `pick/calibration.py` 138–144).
- Migration: `_migrate()` adds a missing `next_plant` (max existing + 1) and maps legacy `photo_id` → `selected_photo_id`
  (`store.py` 146–157).
- A failed commit re-reads the file (`store.py` 335–340).
- **Concurrency risk:** `current()` returns the live dict without the lock (`store.py` 198–200); `setup_summary()` and
  `jsonify` then read it from Flask request threads (`app.py` 54–59, 65–72, `threaded=True` at 266). Mutations happen under the
  store `RLock`, but readers do not take it, so a response can observe a half-updated structure. INFERRED race, not tested.

### 3.5 Plants

Record schema written by `create_plant()` (`store.py` 274–304):

```json
{"id":"plant_001","name":"Plant 1","selected_photo_id":"photo_...","arrival_photo_id":null,
 "box":{"x":0.1,"y":0.1,"w":0.3,"h":0.4},"class":"strawberry","confidence":0.9,
 "status":"TRAVELING","relative_pose":null,"approach":null,
 "created_at":"...","updated_at":"...","error":null}
```

| Property | Behaviour | Evidence |
|---|---|---|
| ID generation | `next_plant` counter persisted in the setup; `plant_%03d`; **never reused**, including after deleting the highest | `store.py` 306–310; tests `test_ids_not_reused_after_deleting_highest`, `test_delete_persists_and_ids_not_reused` |
| Default name | `Plant N` from `next_plant`, with ` (2)`, ` (3)` suffix if taken | `store.py` 312–320 |
| Name rules | 1–40 printable chars, trimmed, case-insensitive uniqueness | `store.py` 49–55, 295–296, 385–386 |
| Box rules | normalised 0–1, min size 0.01, must lie inside image | `store.py` 58–70 |
| Source of box | only a server-issued `cand_<12 hex>` from the in-memory detection cache for that photo | `store.py` 281–293; `vision/service.py` 63–89 |
| Rename | allowed while travelling; blocked when finished | `store.py` 379–390; `app.py` 216–221 |
| Delete | aborts a travelling job first; photo file is kept | `app.py` 223–228; `store.py` 392–398 |
| Photos | `selected_photo_id` at capture/select; `arrival_photo_id` added at arrival | `store.py` 298–300, 342–356 |
| Statuses | `TRAVELING → ARRIVED / ABORTED / FAILED`; no `PENDING`/`INCOMPLETE` written | `store.py` 300, 352, 364, 373 |
| Stored pose | `relative_pose` = `{x_mm,y_mm,heading_deg,source,valid}` measured from HOME, validated | `store.py` 73–91, 342–356 |
| Approach | `{box, tof_mm}` optional | `store.py` 94–106 |
| Legacy plants | `photo_id` migrated; missing `status` displayed as "incomplete" in UI | `store.py` 154–156; `index.html` 205 |

### 3.6 Camera

| Item | Behaviour | Evidence |
|---|---|---|
| Selection | `AGRIGUARD_CAMERA` (default `gstreamer`); **any value other than `none`** returns the GStreamer CSI adapter | `camera.py` 55–57 |
| `none` | `NoCamera.capture()` raises; `/api/photo/capture` → 503; UI shows "Camera off" | `camera.py` 14–18; `app.py` 164–167; `index.html` 178 |
| CSI pipeline | `gst-launch-1.0 -e nvarguscamerasrc num-buffers=30 sensor-id=0 ! video/x-raw(memory:NVMM),width=1920,height=1080,framerate=30/1 ! nvjpegenc ! multifilesink location=<tmp>/f%04d.jpg` | `camera.py` 36–39 |
| Capture | 25 s timeout; returns the **last** JPEG (exposure settled); deletes temp dir | `camera.py` 40–52 |
| Concurrency | non-blocking lock; second capture → "Capture already in progress" | `camera.py` 27, 32–33 |
| Fallbacks | **NOT FOUND** — no USB/V4L2, file camera or snapshot fallback; missing `gst-launch-1.0` or busy camera fails | `camera.py` 30–31, 45–47 |
| Upload | dev-only endpoint, default 404; `image/jpeg` only; 16 MB Flask cap, 15 MB store cap | `app.py` 170–181, 24; `store.py` 14, 249–251 |
| Mocked vs real | tests inject `StubCamera` (`test_all.py` 261–268; `test_workflow.py` 49–55) or `NoCamera`; no real capture performed | tests; `README.md` 46–48 |
| Hardware verified | **No** | `README.md` 47–48; `docs/PINS_AND_CONFLICTS.md` 24–25 |

### 3.7 Detection / vision module

Integrated. `create_app` calls `register_vision(...)` and passes the returned `DetectionService` to the pick module
(`app.py` 244–245). Detector selection:

| `AGRIGUARD_DETECTOR` | Behaviour |
|---|---|
| `none` (default) | `NullDetector`, `available=False`, `/api/detect` → 503 |
| `jetson` | in-process `JetsonDetector` (lazy `jetson_inference` import) |
| `subprocess` | `SubprocessDetector`, separate interpreter (`AGRIGUARD_DETECT_PYTHON`, default `/usr/bin/python3`) |

Pipeline: raw pixels → `to_normalized()` clamp/sort/validate → `postprocess()` filter/de-duplicate → per-box `cand_<12 hex>` cached
in memory → `store.create_plant()` accepts only that candidate (`vision/service.py` 63–89).
`observe()` also feeds `TargetTracker` when `/api/detect` has `track: true` or `/api/pick/step` uses a `photo_id`
(`vision/service.py` 91–96; `pick/routes.py` 41–42).

| Setting (default) | Value | Evidence |
|---|---|---|
| `classes` | `None` = all | `postprocess.py` 5 |
| `conf_min` | 0.5 | `postprocess.py` 6 |
| `iou_max` | 0.45 | `postprocess.py` 7 |
| `contain_max` | 0.85 | `postprocess.py` 8 |
| `area_min` / `area_max` | 0.0005 / 0.6 of image | `postprocess.py` 9 |
| `aspect_min` / `aspect_max` | 0.3 / 3.0 (w/h) | `postprocess.py` 10 |
| `max_candidates` | 10 | `postprocess.py` 11 |
| Cache | 50 candidates/photo, 20 photos | `vision/service.py` 51–52, 76–79 |
| Tracker | centre distance 0.25, alpha 0.6, confirm 2 hits, max 4 misses, switch 1.5 | `tracker.py` 10 |
| Model threshold | `AGRIGUARD_DET_THRESHOLD` default 0.3 | `adapter.py` 128 |
| Blobs | `input_0` / `scores` / `boxes` | `adapter.py` 125–127 |
| Worker | engine build ≤300 s, per-call 30 s, auto-restart after crash/timeout | `adapter.py` 27, 72–75, 96–105 |
| Worker stdout | native C logs to stderr, protocol on duplicated fd 1 | `detect_worker.py` 9–10, 40–55 |

Not verified: jetson-inference calls, a real model, labels, accuracy (`docs/DETECTION.md` 38–40; `README.md` 47–48). No model was loaded.

### 3.8 Pick module

Integrated (routes registered at `app.py` 245); execution **off** unless `AGRIGUARD_PICK_EXEC=1` (`pick/routes.py` 18–19).
Stages: `IDLE → CENTER_X → LIFT → APPROACH → TOF_VERIFY → CREEP → GRASP → TRANSPORT → RELEASE → RETURN → DONE` (or `ABORTED`)
(`pick/sequence.py` 7–8). It is **manual step mode**: the dashboard "Next step" issues one HTTP request that computes one decision
and sends at most one intent's commands. There is no background loop (`pick/service.py` 108–126).

| Item | Behaviour | Evidence |
|---|---|---|
| Calibration file | `<data>/pick_calibration.json`, atomic write | `pick/routes.py` 20; `pick/calibration.py` 118–145 |
| Required for exec | `target_y`, `approach_box_h`, `tof_stop_mm`, `lift_table`, `basket_poses`, `home_pose` **and** `confirmed: true` | `pick/calibration.py` 28–31, 111–115 |
| Start gates | exec flag; calibration ready; verified + armed + not latched; CAPS `STRAFE=1`, `TOF=1`, `GRIP=1` | `pick/service.py` 83–99 |
| Step gates | sequence exists; not IDLE/DONE/ABORTED; link `moving` false | `pick/service.py` 108–119 |
| Intent kinds | `PULSE` (one MOVE), `ARM_JOINTS` (one `GRIP,JOINT` per joint), `NONE`, `DONE`, `ABORT` | `pick/service.py` 128–146 |
| Budgets | counted on issue: strafe 12, forward 10, creep 15, lost 5, ToF invalid 4 | `pick/calibration.py` 17–19 |
| Abort | sequence `ABORTED` + `STOP`; on send failure also `GRIP,STOP` | `pick/service.py` 101–106, 121–125 |
| Simulated | only the unit-test physical world and the dry-run `/api/pick/evaluate`; real step sends commands | `test_pick.py` 20–57; `pick/service.py` 38–52 |
| Box source | `photo_id` without `box` runs detection; a supplied `box` is used directly (pick routes **do** accept arbitrary boxes) | `pick/routes.py` 35–44 |

The panel UI is injected by `static/pick_panel.js` and uses `S.box` from the plant-capture canvas.

### 3.9 Pumps, sensors and safety logic in the backend

- Pumps: `POST /api/pump` → unconditional 403 (`app.py` 240–242). `WATER`/`TREAT` are absent from `COMMANDS` and rejected by
  `command_allowed` (`protocol.py` 12, 18–32), so they never reach serial from `/api/command`.
- Sensors: only ToF is surfaced (`link.tof_snapshot` → `/api/status.tof`, `/api/pick/teach`). No MQ-2, flame, DHT22, soil,
  water-level, battery or current monitoring exists in the backend. MQ-2/flame/DHT22 exist only in the legacy sketch.
- Safety: Origin check, command whitelist, firmware verified/armed/latched/stale gates, STOP latch, travel abort on STOP,
  encoder freshness for HOME, atomic persistence. No hardware E-stop, no pump interlock (no pumps), no arm limit feedback,
  no travel obstacle stop.

### 3.10 Configuration and environment variables

| Variable | Default | Used by | Effect | Evidence |
|---|---|---|---|---|
| `AGRIGUARD_PORT` | `/dev/ttyUSB0` | link | serial device | `link.py` 16 |
| `AGRIGUARD_DATA` | `<backend>/data` | app | setup/photo/calibration root | `app.py` 255 |
| `AGRIGUARD_CAMERA` | `gstreamer` | camera | `none` disables; anything else = GStreamer CSI | `camera.py` 55–57 |
| `AGRIGUARD_DEV_UPLOAD` | `0` | app | `1` enables dev JPEG upload, else 404 | `app.py` 27–28, 174 |
| `AGRIGUARD_TRAVEL` | `off` | travel | `off` / `sim` / `real` (real raises "not implemented") | `travel.py` 270–288 |
| `AGRIGUARD_TRAVEL_SECONDS` | `3` | travel | sim duration, 0–600 s | `travel.py` 276–281 |
| `AGRIGUARD_DETECTOR` | `none` | vision | `none` / `jetson` / `subprocess` | `adapter.py` 117–136 |
| `AGRIGUARD_DET_NETWORK` | unset | vision | built-in network name | `adapter.py` 122 |
| `AGRIGUARD_DET_MODEL` | unset | vision | `.onnx` path (with labels) | `adapter.py` 123 |
| `AGRIGUARD_DET_LABELS` | unset | vision | labels file | `adapter.py` 124 |
| `AGRIGUARD_DET_INPUT_BLOB` | `input_0` | vision | input blob name | `adapter.py` 125 |
| `AGRIGUARD_DET_OUTPUT_CVG` | `scores` | vision | coverage output | `adapter.py` 126 |
| `AGRIGUARD_DET_OUTPUT_BBOX` | `boxes` | vision | bbox output | `adapter.py` 127 |
| `AGRIGUARD_DET_THRESHOLD` | `0.3` | vision | model threshold | `adapter.py` 128 |
| `AGRIGUARD_DETECT_PYTHON` | `/usr/bin/python3` | subprocess detector | worker interpreter | `adapter.py` 135 |
| `AGRIGUARD_PICK_EXEC` | `0` | pick | `1` enables step execution | `pick/routes.py` 19 |

Fixed values: Flask `MAX_CONTENT_LENGTH` 16 MB (`app.py` 24), host `0.0.0.0`, port 5000, `threaded=True` (`app.py` 266).

### 3.11 Security

| Aspect | Finding | Evidence |
|---|---|---|
| Origin check | `Origin` must be present and `urlsplit(origin).netloc == request.host`, else 403 on mutating routes | `app.py` 30–43 |
| Authentication | **NOT FOUND** — no login, token, API key or session | grep; all routes |
| Authorization by mode | only firmware/link gating; `/api/command` is a general command channel (see §4.4) | `app.py` 74–87 |
| CORS | **NOT FOUND** — no CORS headers | grep |
| Host binding | `0.0.0.0`, any LAN client can reach it | `app.py` 266 |
| TLS | **NOT FOUND** | — |
| File path validation | strict regexes for setup/photo/plant/candidate ids; `photo_path` regex + `isfile`; no user-supplied path joins | `store.py` 10–13, 124–127, 265–271 |
| Upload validation | MIME + JPEG magic + dimension parse + size cap | `app.py` 179–181; `store.py` 23–46, 249–254 |
| Origin as security | a non-browser client can set `Origin` to match `Host`; the check is CSRF-hardening, not authentication | INFERRED from `same_origin` |

---

## 4. Frontend (dashboard)

Files: `static/index.html` (299 lines: markup + CSS + all core JS) and `static/pick_panel.js` (89 lines, self-injecting card).
No framework, no build step. `/api/status` is polled every 1000 ms (`index.html` 297).

### 4.1 Views / cards

1. Header chips (link, firmware, arm/latch, camera) + STOP (`index.html` 83–93).
2. Setup session: name/status, plant count, HOME flag, new/load, Set HOME, Finish (`98–106`).
3. Manual step: Arm, Reset latch, Step forward/back (`108–112`).
4. Wheel travel: four wheel cards (mm + raw), Zero (`114–121`).
5. Plant capture: capture, Select, three-step indicator, canvas (`125–137`).
6. Auto travel: plant, progress, arrival pose, Abort (`139–145`).
7. Saved plants: thumbnails + box overlay, Rename/Delete (`147–149`).
8. Event log (`151`).
9. Pick sequence card injected before "Saved plants" (`pick_panel.js` 5–26).

### 4.2 Every control → API

| Control (id) | Action | API | Evidence |
|---|---|---|---|
| STOP (`b-stop`, Esc) | software stop | `POST /api/command {"command":"STOP"}` | `index.html` 242, 245 |
| Arm (`b-arm`) | arm | `POST /api/command {"command":"ARM"}` | 242 |
| Reset latch (`b-reset`) | clear latch | `POST /api/command {"command":"RESET"}` | 242 |
| Step forward (`b-fwd`) | one 250 ms forward pulse | `POST /api/setup/step {"direction":"F"}` | 243–244 |
| Step back (`b-back`) | one 250 ms backward pulse | `POST /api/setup/step {"direction":"B"}` | 243–244 |
| Zero (`b-zero`) | zero encoder baseline | `POST /api/encoders/zero {}` | 246 |
| New (`b-new`) | create setup | `POST /api/setup {"name"?}` | 250–251 |
| Load (`b-load`) | load selected setup | `POST /api/setup/load {"id"}` | 252 |
| Setup list (`sel-setups`) | refresh list | `GET /api/setups` | 248–249 |
| Set HOME (`b-home`) | store encoder snapshot | `POST /api/setup/home {}` | 253 |
| Finish (`b-finish`) | read-only (confirm) | `POST /api/setup/finish {}` | 254 |
| Capture (`b-cap`) | capture + auto-detect | `POST /api/photo/capture {}` then `POST /api/detect {"photo_id"}` | 265–267, 273–278 |
| Canvas click | select a detected box locally | none | 279–281 |
| Select (`b-select`) | create plant + start travel | `POST /api/plants/select {"photo_id","candidate_id"}` | 268–271 |
| Abort travel (`b-abort`) | end job | `POST /api/travel/abort {}` | 272 |
| Rename | prompt → rename | `PATCH /api/plants/<id> {"name"}` | 287–290 |
| Delete | confirm → delete | `DELETE /api/plants/<id>` | 291–295 |
| Pick: Evaluate | dry run | `POST /api/pick/evaluate {"stage","box"}` | `pick_panel.js` 45–48 |
| Pick: Teach ×3 | write calibration | `POST /api/pick/teach {"what","box"}` | 49–54 |
| Pick: strafe L/R | raw move | `POST /api/command {"command":"MOVE,L|R,150"}` | 55–59 |
| Pick: Start | start sequence | `POST /api/pick/start {}` | 67 |
| Pick: Next step | one step | `POST /api/pick/step {"box"}` | 68 |
| Pick: Abort | abort pick | `POST /api/pick/abort {}` | 69 |
| Pick: state poll | status | `GET /api/pick/state` every 2.5 s | 70–77, 88 |

### 4.3 First-time setup workflow as actually implemented

1. Page load runs `list()` then `poll()` every 1 s (`index.html` 297). With no serial link the chips are red/off and the drive
   buttons are disabled (`render`, 173–188). Arm/Reset also require `firmware_verified && !stale` (`183`).
2. **Create setup**: optional name → `POST /api/setup`; setup is `in_progress`, `plants: []` (`app.py` 100–105), or load one.
3. **Set HOME**: enabled only if `open && encoder fresh && !travelBusy` (`index.html` 200); `POST /api/setup/home` returns 409
   without a fresh `ENC` (`app.py` 119–124). Stores raw counts + per-wheel mm, `baseline: null`.
4. **Arm**: `ARM` requires verified firmware, fresh serial, and firmware heartbeat fresh (`link.py` 123–131; `.ino` 105–109).
   Arming moves nothing.
5. **Manual movement**: one press = one fixed 250 ms pulse. **Single-step only** — no press-and-hold, key-repeat, velocity
   command or auto-drive (`index.html` 243–244; `app.py` 142–147). The firmware refuses overlapping pulses (`BUSY`) and the UI
   disables both buttons while `moving` (`index.html` 168, 186).
6. **Photo**: Capture → `POST /api/photo/capture` (real capture or 503) → immediately `POST /api/detect` (`index.html` 265–278).
   **No upload control and no drawing control.** Smoke/unit tests assert the absence of "Upload JPEG" and `onpointerdown`
   (`smoke_http_test.py` 84–85; `test_workflow.py` 192–201).
7. **Selection**: detection boxes are drawn (dashed amber; selected green). A canvas click picks the **smallest candidate
   containing the click**; no freehand outline, drag or typed coordinates (`index.html` 262–264, 279–281).
8. **Save / travel**: Select requires `AGRIGUARD_TRAVEL` to be `sim` (or a custom controller). With the default `off` it returns
   409 "Auto travel not enabled" and creates nothing (`app.py` 200–201). With `sim`, the plant is created `TRAVELING`, a job
   starts, and the photo is cleared (`index.html` 268–271).
9. **Rename / delete**: on plant cards while `in_progress`; rename works during travel; delete aborts its job first
   (`index.html` 282–296; `app.py` 216–228).
10. **Finish**: needs ≥1 plant and no `TRAVELING` plant, then read-only (`app.py` 149–156; `store.py` 220–229).

**Auto-travel:** no real driving exists. `real` aborts startup; `sim` waits `AGRIGUARD_TRAVEL_SECONDS` (3 s), captures an
arrival photo and writes a **simulated** pose (`travel.py` 140–267, 285–287). The only motion the backend can emit is the manual
250 ms step and (with pick exec) pick pulses.

### 4.4 Known UI problems visible in the code

1. **Select is offered when travel is off.** `steps()` never checks `travel.enabled`; with the default config the button becomes
   enabled after a box click, then always fails 409. Because `POST /api/plants` was removed, the default workflow can never
   create a plant or finish a setup (`index.html` 223–238; `app.py` 190–214).
2. **Generic command channel bypasses the workflow.** `/api/command` accepts `MOVE,*` and `GRIP,*`, so any client can move
   without a setup, HOME or the step guard (`app.py` 74–87; `protocol.py` 18–32).
3. **Camera chip reflects config, not health**: any non-`none` adapter shows green even when `gst-launch-1.0` is missing or the
   camera is busy (`index.html` 178; `camera.py` 30–31).
4. **No fetch timeout**: a slow/hung request leaves "Detecting…" or a toast pending indefinitely (`index.html` 161–166, 231).
5. **No browser-side motion confirmation**: toasts say "not confirmed executed"; encoders at 5 Hz are the only feedback
   (`index.html` 243; `.ino` 152).
6. **ARMPOS is not displayed** even though `/api/status.arm` exposes it (`app.py` 196; `index.html` 173–221).
7. **Stale capture survives setup changes**: `S.img/S.cands/S.box` are not cleared by New/Load, so the pick panel can evaluate a
   box from a previous setup (`index.html` 248–254, 259).
8. **Esc uses a snapshot up to 1 s old** (`S.st.connected`) (`index.html` 245).

---

## 5. Tests

### 5.1 Files and test counts

| File | `def test_` count | Tests run | Time | Covers |
|---|---|---|---|---|
| `tests/test_all.py` | 43 | **43 OK** | 0.298 s | protocol parse/normalize, link gating/stale/latch/busy/exclusive fallback, store validation/atomic persistence/plant ids/travel lifecycle, core app routes |
| `tests/test_link_pick.py` | 6 | **6 OK** | 0.002 s | TOF staleness/garbage, CAPS strafe gate, GRIP gating, ARMPOS + reboot reset |
| `tests/test_vision.py` | 27 | **27 OK** | 1.935 s | post-processing, tracker, subprocess detector (fake worker, crash/timeout/restart), worker loop, detector factory, detection service + config store |
| `tests/test_pick.py` | 26 | **26 OK** | 0.098 s | protocol additions, calibration validation/persistence, 9-stage sequence in a simulated world with budgets/aborts, pick service gating + send failure |
| `tests/test_workflow.py` | 28 | **28 OK** | 0.515 s | workflow S1–S7, travel locks, arrival/abort/failure, travel factory/job lifecycle |
| **Total** | **130** | **130 OK** | **3.210 s (discover)** | |

The earlier 26/27 discrepancy was mine: the authoritative counts are **`test_vision.py` 27, `test_pick.py` 26** (43+6+27+26+28 = 130).
I also compared against the still-present Downloads zips in read-only mode:

| Zip entry | Bytes | `def test_` | Local file |
|---|---|---|---|
| `AgriGuard_vision_module.zip/.../test_vision.py` | 12961 | 27 | 12961 bytes, 27 → identical size, not swapped |
| `AgriGuard_pick_module.zip/.../test_pick.py` | 12637 | 26 | 12637 bytes, 26 → identical |
| `AgriGuard_pick_module.zip/.../test_link_pick.py` | 2549 | 6 | 2549 bytes, 6 → identical |
| `AgriGuard_setup_kit.zip/.../test_all.py` | 8751 | 27 | local 18618 bytes, 43 → **local test_all.py has since grown** |

Conclusion: `test_vision.py`/`test_pick.py` are unchanged from the module zips; only `test_all.py` was extended after the initial kit zip.

### 5.2 How they were run and the result

```
cd .../AgriGuard_setup_kit/backend
.\.venv\Scripts\python.exe -m unittest tests.test_all        -> Ran 43 tests ... OK
.\.venv\Scripts\python.exe -m unittest tests.test_link_pick  -> Ran  6 tests ... OK
.\.venv\Scripts\python.exe -m unittest tests.test_vision     -> Ran 27 tests ... OK
.\.venv\Scripts\python.exe -m unittest tests.test_pick       -> Ran 26 tests ... OK
.\.venv\Scripts\python.exe -m unittest tests.test_workflow   -> Ran 28 tests ... OK
.\.venv\Scripts\python.exe -m unittest discover -s tests     -> Ran 130 tests in 3.210s ... OK
```

- **130/130 pass, 0 failures, 0 errors, 0 skips.**
- Environment: **CPython 3.11.9 (MSC v.1938 64-bit), Flask 3.1.3, pyserial 3.5** — not the pinned Flask 2.0.x and not Jetson Python 3.6.
  **These PC results do not prove the Jetson Python 3.6 / Flask 2.0.x deployment works.**
- The shell wrapper initially reported `exit code 1` for the piped verbose run; a direct per-module run printed `LASTEXITCODE=0`
  for all five modules. The exit code 1 came from PowerShell mixing unittest's stderr banner into the pipeline, not from a test failure.

### 5.3 HTTP smoke test

```
.\.venv\Scripts\python.exe smoke_http_test.py
42/42 checks passed. App log: %TEMP%\agri_app.log
LASTEXITCODE=0
```

- The source has **43 `check()` call sites** but **42 execute**: the Phase C check
  `"AGRIGUARD_TRAVEL=real fails at startup with 'not implemented'"` is written twice — once in the `try` (`smoke_http_test.py` 188–189)
  and once in the `except subprocess.TimeoutExpired` fallback (`190–191`). Only one branch runs, so the README's "42 HTTP smoke checks"
  is correct and no distinct check is missing from the README. There is no 43rd *distinct* check.
- The smoke test starts real `app.py` processes on 127.0.0.1:5000 with `AGRIGUARD_PORT=NOPORT`, `AGRIGUARD_CAMERA=none`, a temp data
  directory, and `sim` travel in Phase B. No serial, camera or model hardware is used.

### 5.4 What is mocked

- Serial: `FakePort` (write capture only) and a fake `serial` module for the `exclusive` fallback (`test_all.py` 11–25, 104–138).
- Camera: `StubCamera` returning a 640×480 JPEG header (`test_all.py` 261–268; `test_workflow.py` 49–55) and `NoCamera` for the 503 case.
- Detector: `StubDetector`/`FakeDet` returning canned pixel boxes (`test_workflow.py` 67–75; `test_vision.py` 194–200);
  `SubprocessDetector` is tested against a generated fake worker script (`test_vision.py` 105–163).
- Travel: `SimulatedTravelController` with a manual clock; no motors.
- Pick: `FakeLink` recording commands, plus a small physical simulator `World` (`test_pick.py` 20–57, 168–178).
- Flask: `app.test_client()`; `Origin: http://localhost` headers.

### 5.5 Not covered

- Firmware: no compile, no unit tests, no hardware-in-the-loop.
- Real serial timing, reconnection on a real `ttyUSB0`, actual Mega reset/boot banner.
- Real GStreamer CSI capture, camera busy/exposure behaviour, `gst-launch-1.0` absence path.
- A real detector model, jetson-inference import, TensorRT engine build, labels/accuracy.
- Any real arm/servo/ToF behaviour; the arm is disabled.
- Dashboard in a real browser (JS not executed by tests; the smoke test only searches HTML strings).
- Concurrency: the `store.current()` read race is not tested.
- Security: Origin bypass, LAN access, non-string `/api/command` 500 path.

---

## 6. Hardware knowledge recorded in the code

| Fact | Value | Where encoded | Verified on real hardware? |
|---|---|---|---|
| Wheel diameter | 80.0 mm, explicitly "nominal" | `protocol.py` 10 | No evidence |
| Counts per revolution | 331.0 / 328.4 / 332.4 / 330.4 ("measured, 5 manual revolutions") | `protocol.py` 9 | Claim only; no log/photo |
| mm per revolution | π × 80 = 251.33 mm (derived) | `protocol.py` 11 | No |
| Encoder sign convention | forward-positive `(1, -1, 1, -1)` | `protocol.py` 8 | No |
| Fixed move PWM | 130/255 | `config.h` 10 | No |
| Pulse bounds | 50–250 ms, default 250 | `config.h` 11–13 | No |
| Heartbeat timeout | 1500 ms | `config.h` 14 | No |
| Encoder report | 200 ms | `config.h` 15 | No |
| ToF period / timeout | 100 ms / 200 ms | `config.h` 16; `tof.h` 39–42 | No |
| Arm report | 250 ms | `config.h` 17 | No |
| Forward wheel sign pattern | LF +, RF −, LR +, RR − | `.ino` 41–44 | **Conflicting evidence:** code comment says "verified on the robot"; kit `README.md` 46–48 says the real Arduino was not tested; `WORKFLOW_AUDIT.md` 66 still lists physical verification as to-do |
| Strafe geometry | LF/RR forward, RF/LR backward; "NOT verified" | `.ino` 45–49; `config.h` 19–23; `docs/STRAFE_TEST.md` | Explicitly unverified |
| Arm servo pins | 10, 13, 46, 45, 44 | `gripper.h` 16; `PINMAP.md` 123–127; `ArmCalibration.ino` 11 | "from the earlier arm sketch; NOT verified" (`gripper.h` 15; `GRIPPER_PLAN.md` 6) |
| Arm home angles | 41, 103, 65, 90, 60 deg | `gripper.h` 17; `PINMAP.md` 136–142 | "configured, NOT yet hardware-verified" (`PINMAP.md` 133) |
| Arm limits | placeholders equal to home | `gripper.h` 18–21 | Not measured |
| Gripper open/close | 60 / 130 deg backend defaults | `pick/calibration.py` 24 | "130 may stall earlier" (`PICK_SEQUENCE.md` 30–31) |
| ToF chip / address | VL6180X, 0x29, ~20–200 mm reliable | `tof.h` 3; `docs/TOF050C.md` 3–7 | "mounting check (do this...)" (`TOF050C.md` 15); unverified |
| Pump relays | 28 / 29, high-trigger (HIGH = on) | root `README.md` 11–12; `TODO.md` 4; `.clinerules` 18 | **Yes — legacy bench test only** (root `README.md` 14: "Confirmed on hardware: both WATER and TREAT pulses fire"), not part of the setup firmware |
| Wheel base / track width / gear ratio | **NOT FOUND** | — | — |
| Motor current / stall current | **NOT FOUND** | — | — |
| Effective minimum PWM | **NOT FOUND** | — | — |

No test log, measurement sheet, photo, oscilloscope trace or commit record exists in the kit to substantiate any "measured" hardware
claim. The only hardware-verified facts in the whole `AgriGuard` tree are the legacy two-pump bench results (root `README.md` 9–14,
`TODO.md` 3–8, `.clinerules` 17–21).

---

## 7. Gaps and risks

Ordered roughly by impact. "INFERRED" marks conclusions reasoned from code rather than observed.

1. **The default configuration cannot complete the setup workflow.** `AGRIGUARD_TRAVEL` defaults to `off` (`travel.py` 272–274), but
   `/api/plants/select` refuses with 409 unless `travel.enabled` (`app.py` 200–201). `POST /api/plants` (arbitrary box) was removed
   (`smoke_http_test.py` 111–113), so with the default config **no plant can ever be created**, and `finish` requires one
   (`store.py` 220–224). Only `sim` allows saving, and `sim` does not drive.
2. **Pick execution is unreachable with the default firmware.** `PickService.start` requires `CAPS` `STRAFE=1, TOF=1, GRIP=1`
   (`pick/service.py` 91–96), while `config.h` has `ENABLE_STRAFE 0` (22), `ENABLE_GRIPPER 0` (33), `GRIPPER_CALIBRATED 0` (36).
   Even after enabling both, `G_MIN == G_MAX == G_START` makes every `GRIP,JOINT` fail `BAD_ARGS` (`gripper.h` 18–21, 59–64).
   `AGRIGUARD_PICK_EXEC` defaults to 0 (`pick/routes.py` 19).
   **Exact flag changes that would be needed (NOT made):** `ENABLE_STRAFE 1`; `ENABLE_GRIPPER 1` **and** `GRIPPER_CALIBRATED 1`
   (config.h refuses the former alone, 38–40); replace `G_MIN`/`G_MAX` with measured limits; install `Adafruit_VL6180X` so
   `TOF_AVAILABLE=1` (`tof.h` 5–12); start with `AGRIGUARD_PICK_EXEC=1`; write `confirmed: true` and all `REQUIRED_FOR_EXEC` fields
   (`pick/calibration.py` 28–31).
3. **No real auto-travel or odometry.** `AGRIGUARD_TRAVEL=real` raises at startup (`travel.py` 285–287); `sim` reports
   `source: "simulated"` and a fabricated `x_mm = (box_centre_x − 0.5) × 600`, `y_mm = 250` (`travel.py` 251–256). No wheel base,
   track width or heading model exists.
4. **Firmware never compiled/hardware-tested here, and the README compile claim has no artefact.** No mock header/build script/CI
   exists. Default `ENABLE_TOF 1` silently degrades to no ToF if the library is missing.
5. **`/api/command` bypasses workflow guards.** `command_allowed` accepts `ARM`, `STOP`, `RESET`, `MOVE,F`, `MOVE,B` (no-ms forms),
   `MOVE,[FBLR][,50-250]`, and `GRIP,(STOP|HOME|JOINT,0-4,<1-3 digits>)` when `CAPS.GRIP=1` (`protocol.py` 12–32; the firmware
   then enforces 0–180 and the measured `G_MIN/G_MAX`). Effects:
   - `MOVE,F|B|L|R` → **wheel motors** (L/R only with `CAPS.STRAFE=1`);
   - `GRIP,HOME` / `GRIP,JOINT` → **servos** (only with `CAPS.GRIP=1`);
   - `ARM` arms the gate, **no motion**; `RESET` clears latch, **no motion**; `STOP` stops wheels/relays/gripper, **no new motion**;
     `GRIP,STOP` freezes servo targets, **no new motion**;
   - `WATER`/`TREAT` are **not accepted** and never reach serial.
   The route applies no setup/HOME/travel check (`app.py` 74–87), so a client can move right after ARM and even on a finished setup.
6. **Store read race (INFERRED).** `current()` returns the live dict without the `RLock` (`store.py` 198–200); `/api/status` serialises
   it from request threads while another mutates it (`app.py` 54–59; `threaded=True` at 266). Torn responses possible; untested.
7. **Pin conflicts, all unverified on this hardware.** A1 = RR encoder B **and** legacy flame (`PINS_AND_CONFLICTS.md` 15);
   D20/D21 = ToF I²C **and** OLED; D13 = servo **and** LED; D18/D19 = Serial1; D44/45/46 = Timer5. Root `PINMAP.md` 124 wrongly
   calls D13 "SPI SCK" (Mega SCK is D52).
8. **No minimum effective PWM, ramping, current limit or stall detection.** Motors jump straight to 130/255 (`config.h` 10;
   `.ino` 35–39); a stalled wheel is indistinguishable from a moving one except by encoders, which are not used for control.
9. **Motion is open-loop and time-based.** `MOVE` ends after 50–250 ms, not on encoder distance (`config.h` 11–13; `.ino` 147).
   Voltage, friction and slip are uncompensated.
10. **ToF can be silently absent.** Without the Adafruit library the sketch still builds, `CAPS` says `TOF=0`, and every pick start
    fails the CAPS gate (`tof.h` 5–12; `docs/TOF050C.md` 13).
11. **Origin is not authentication.** Any LAN client reaches `0.0.0.0:5000`, and a non-browser client can forge `Origin` to match
    `Host`; no token/session/TLS (`app.py` 30–32, 266). Trusted-LAN assumption only (`README.md` 7).

12. **The camera has one untested capture path.** Any value except `none` selects GStreamer CSI; no USB/V4L2 fallback, and the UI
    chip shows green from configuration, not from a successful capture (`camera.py` 55–57; `index.html` 178).
13. **Dev upload is a backdoor when enabled.** `AGRIGUARD_DEV_UPLOAD=1` accepts any valid JPEG from any client with a matching
    Origin, bypassing the camera-only rule (`app.py` 170–181). Default 404 is safe.
14. **Pick inconsistencies.** `GRIP,HOME` is unreachable; `arm_settle_ms` is stored but never used (`pick/calibration.py` 22;
    `pick/sequence.py` 96–98); `/api/pick/*` accepts arbitrary client boxes (`pick/routes.py` 35–44); ARMPOS is never displayed.
15. **Per-request 500 paths (INFERRED).** `POST /api/command` with a non-string `command` reaches `re.match(int)` → uncaught
    `TypeError` (`app.py` 77; `protocol.py` 23–31). A detector reporting missing/invalid width/height raises `ValueError` from
    `to_normalized`, not caught by the route handler (`postprocess.py` 47–50; `vision/routes.py` 15–21) → `/api/detect` 500.
16. **Travel guards missing on detection/pick routes.** `/api/detect` and `/api/pick/*` never call `refuse_if_travelling`
    (`vision/routes.py` 39–53; `pick/routes.py` 61–110), so they can run during automatic travel.
17. **Detection candidates are memory-only.** A restart invalidates every `cand_` id; Select then returns 400
    (`WORKFLOW_AUDIT.md` 41–43). Cache limits are 50/photo and 20 photos, with FIFO eviction (`vision/service.py` 76–79).
18. **Documentation contradictions.** `PICK_SEQUENCE.md` 34 says "No detector is wired: the box comes from the operator drawing it",
    but vision is integrated and drawing was removed (`DETECTION.md` 31–36; `test_workflow.py` 192–201). `GRIPPER_PLAN.md` 15 says
    "no `/api/gripper/*` routes exist" while `/api/pick/*` exists. `README.md` 43–45's compile claim has no harness.
19. **Dead code.** `agriguard.camera.NullDetector` is imported for an unused `detector` argument (`app.py` 7, 25); `TOF,NA` is
    never emitted; `COMMANDS` duplicates regex validation; `arm_settle_ms` unused; `PATCHES*.md` describe edits already applied.
20. **Bench surprise: idle latch after ARM.** `armed` stays true after `DONE,MOVE` (`.ino` 147); if `PING` stops while armed but
    idle, the watchdog still latches (`(armed || moving)`, `.ino` 148), requiring `RESET`.
21. **Environment drift.** `requirements.txt` pins Flask <2.1 for Python 3.6, but the local venv runs Flask 3.1.3 on Python 3.11.9.
    Passing tests here says nothing about the Jetson runtime.
22. **No safety hardware.** No physical E-stop input, relay feedback/stuck-contact detection, motor-power interlock, arm limit
    switches or pump circuit in this build. Dashboard STOP is software-only (`index.html` 94; root `README.md` 31).
23. **`/api/setup/step` reports write success, not motion.** It returns 202 and explicitly says "not confirmed executed"
    (`app.py` 146–147); encoders are displayed but never used to verify that the step happened.
24. **`finish()` does not stop or invalidate a travel job that is no longer `TRAVELING`.** It only rejects plants whose stored status
    is `TRAVELING` (`store.py` 225–226); an in-memory job in `ARRIVING` whose plant was already marked otherwise is not checked.
    (INFERRED; the normal paths keep them in sync.)

---

## 8. Verification matrix

"Hardware" is yes only where a repo/doc records a hardware test; comments that claim verification but are contradicted by the kit
README are marked "No (conflicting claim)".

| Feature | Implemented? | Tested by unit/smoke? | Tested on hardware? | Evidence |
|---|---|---|---|---|
| Serial link (115200, identify, heartbeat) | Yes | Yes — fake port/module, gating, open fallback | **No** for setup firmware; legacy pump dashboard link was bench-tested (root `README.md` 13–14) | `link.py` 49–139, 226–277; `test_all.py` 48–138; `README.md` 46–48 |
| Wheels forward/back | Yes | Partial — command gate only, no motion | **No** (conflicting comment claims forward pattern "verified on the robot") | `.ino` 42–44, 67–92; `test_workflow.py` S1; `README.md` 47–48 |
| Rotation | **No** (NOT FOUND) | No | No | grep `rotate` = no matches |
| Strafe | Partial — code exists, disabled | Yes — CAPS gate | **No** (explicitly unverified) | `config.h` 19–23; `.ino` 45–49; `test_link_pick.py` 33–42; `STRAFE_TEST.md` |
| Encoders | Yes (×1 ISR, 5 Hz) | Yes — parse/normalize/staleness/zero | **No** | `.ino` 15–22, 116–122, 152; `protocol.py` 8–11; `test_all.py` 36–46, 79–84 |
| Odometry (robot pose) | **No** — per-wheel mm only, no kinematics | Yes for per-wheel maths | No | `link.py` 152–169; `protocol.py` 102–110; `test_all.py` 329–336 |
| STOP / watchdog / latch | Yes | Yes — latch/reset/stale/busy/heartbeat via fakes | **No** for setup firmware | `.ino` 52–65, 103–104, 148; `link.py` 97–112; `test_all.py` 67–71 |
| HOME / setup state | Yes | Yes — HOME needs fresh ENC; transitions; smoke | **No** | `app.py` 113–156; `store.py` 160–229; `test_workflow.py` S1/S5/S7 |
| Camera capture | Yes (GStreamer CSI only) | Yes with `StubCamera`/`NoCamera`; no real pipeline | **No** | `camera.py` 21–57; `test_all.py` 291–304; `README.md` 47 |
| Detection | Yes (integrator + post-processing) | Yes — postprocess/service/factory/worker | **No** real model/labels | `vision/*`; `test_vision.py`; `README.md` 47 |
| Tracking | Yes (single target, lock-on) | Yes — 7 tracker tests | **No** | `tracker.py`; `test_vision.py` 60–102 |
| Pick sequence | Partial — logic complete, execution unreachable by default | Yes — simulated 9-stage run, budgets, aborts, gates | **No** | `pick/sequence.py`; `pick/service.py`; `test_pick.py` 108–234 |
| ToF | Yes (library-gated) | Yes — parse/staleness/garbage | **No** | `tof.h`; `protocol.py` 51–62; `test_pick.py` 61–67; `test_link_pick.py` 24–32 |
| Arm / gripper | Partial — disabled, limits placeholders | Yes — gating only | **No** | `config.h` 32–40; `gripper.h`; `test_link_pick.py` 43–55 |
| Pumps | **No** in setup firmware (relays LOW, 403) | Yes — WATER refused, `/api/pump` 403 | **Legacy only** — both pumps bench-verified (root `README.md` 9–14; `TODO.md` 3–8) | `.ino` 30, 112; `app.py` 240–242; smoke 122–125 |
| Sensors (MQ-2/flame/DHT/soil/water/battery) | **No** in setup kit | No | No | legacy `SensorDisplay.ino` only; legacy `README.md` 27–28 |
| Plant records (schema/ids/boxes) | Yes | Yes — schema, ids never reused, validation, reload | **No** | `store.py` 274–398; `test_all.py` 157–253 |
| Rename / delete | Yes | Yes — during travel, duplicates, finished read-only | **No** | `app.py` 216–228; `store.py` 379–398; `test_all.py` 203–220; `test_workflow.py` S5 |
| Dashboard | Yes (basic) | Partial — HTTP string checks; JS not executed | **No** | `index.html`; `pick_panel.js`; `smoke_http_test.py`; `README.md` 47 |
| Auto-travel (off/sim) | Partial — `real` not implemented | Yes — lifecycle, locks, sim arrival/failure | **No** | `travel.py`; `test_workflow.py` 289–454; smoke 182–191 |

---

## 9. Open questions

1. **Which copy is authoritative for the deliverable?** This report audits `...\Desktop\AgriGuard\AgriGuard_setup_kit` because
   `WORKFLOW_AUDIT.md` names it. The `Downloads\AgriGuard_*` zips are older snapshots (the setup-kit zip's `test_all.py` has 27
   tests vs 43 here). If the zips are the submission, counts/features differ.
2. **Was the forward wheel-sign pattern actually tested?** `.ino` 41 says "verified on the robot", but the kit README says the real
   Arduino was not tested. I need the test record (date, wheels raised/floor, observed signs).
3. **Are the counts-per-rev (331.0/328.4/332.4/330.4) and 80 mm wheel diameter measured on this chassis?** Only a code comment says
   so; no measurement data is present.
4. **Is the ToF library installed in the actual Arduino build, and is the sensor mounted where the beam hits the fruit?**
   `docs/TOF050C.md` 15–20 gives a check but no result.
5. **What are the real servo limits and safe poses?** `G_MIN/G_MAX` equal the home pose; `pick_calibration.json` has no measured
   `lift_table`, `basket_poses` or `home_pose`.
6. **Has the real gripper close angle been tested?** Backend default is 130 deg; `PICK_SEQUENCE.md` warns it "may stall earlier".
7. **Is the intended deployment `AGRIGUARD_TRAVEL=sim`?** With `off` (default) no plant can be saved. If `sim` is intended for the
   demo, the simulated arrival pose must be disclosed as simulated.
8. **Is real travel/odometry being designed elsewhere?** `travel.py` says so but no design document is in the kit.
9. **What model/labels/blobs will be used?** No model, labels or accuracy data exist; `AGRIGUARD_DET_*` are unset by default.
10. **Which Python/Flask actually runs on the Jetson?** The venv here is 3.11.9 / Flask 3.1.3, while the pins assume 3.6 / 2.0.x.
    I did not test the Jetson environment.
11. **Should `/api/command` remain a general command channel?** If not, the MOVE/GRIP paths need removal or mode restriction; that
    is a code change I did not make.
12. **Is the legacy `arduino/` + `jetson/app.py` code still deployed on the robot?** The setup firmware replaces the pump firmware,
    so the pumps are inert until that decision is made.

---

## Appendix A — legacy artefacts (NOT the current kit)

These files live in the parent repo (`...\Desktop\AgriGuard`) and are excluded from sections 1–9 except where cited as the only
hardware verification.

### A.1 `arduino/AgriGuard/AgriGuard.ino` (pump + serial controller, 34 lines)

- Board Mega 2560, 115200, same newline ASCII frame, 64-char line buffer (`AgriGuard.ino` 26, 32–34).
- `HARDWARE_ENABLED=true` (line 3).
- Commands: `PING`, `STOP`, `RESET`, `ARM`, `WATER,<1-1000>`, `TREAT,<1-1000>` (lines 10–24).
- Replies: `ACK,PING`, `STOPPED,<reason>`, `ACK,RESET`, `ACK,ARM` / `ERR,ARM_DENIED`, `ACK,WATER|TREAT`, `DONE,WATER|TREAT`,
  `ERR,WATER_DENIED|TREAT_DENIED`, `ERR,UNSUPPORTED` (lines 11–24).
- Pump pins 28/29, high-trigger, mutually exclusive, 1000 ms cap, heartbeat 1500 ms, latched STOP (lines 1–2, 9, 17–22, 31).
- Boot: relays LOW before `pinMode`, prints `READY,LOCKED_DEFAULT` (line 26).
- This is the only firmware with recorded bench verification (root `README.md` 9–14).

### A.2 `arduino/ArmCalibration/ArmCalibration.ino` (47 lines)

- Attaches 5 servos on pins 10, 13, 46, 45, 44 at home 41/103/65/90/60 on boot (lines 11–15, 30–36).
- `H`/`h` re-homes; no sweep (lines 39–46).
- **This contradicts** `README.md` 20 and `PINMAP.md` 124 ("not attached"): the sketch does attach them. `docs/GRIPPER_PLAN.md` 6
  is the more accurate statement ("from your earlier arm sketch, unverified").
- Requires a separate regulated servo supply (line 10).

### A.3 `arduino/SensorDisplay/SensorDisplay.ino` (11 lines)

- OLED SSD1306 128×64 on I²C (D20/D21), address 0x3C; DHT22 on D24; MQ-2 on A0; flame on A1 (lines 5–6, 9).
- Prints `SENSORS,<mq2>,<flame>,<temp>,<humidity>` every 2 s (lines 9–10).
- `while(true)` on OLED failure at boot (line 8) — a hang risk; `PINS_AND_CONFLICTS.md` 20 flags it.
- **A1 conflicts with the setup firmware's RR encoder B.**

### A.4 `arduino/PumpRelayTest/PumpRelayTest.ino` (4 lines)

- Single pump on pin 22, disabled by `ENABLE_TEST=false`; single-character `p` (200 ms) / `s` (stop); prints `DONE,PUMP`
  (lines 1–4). Not the dashboard protocol.

### A.5 `jetson/app.py` (legacy dashboard, 28 KB)

- Older Flask dashboard for the pump firmware. Its only environment variable is `AGRIGUARD_PORT` (default `/dev/ttyUSB0`;
  lines 66, 368, 421); there is no upload/camera/travel configuration.
- Serial loop reconnects every 2 s, sends heartbeat, tracks pump state; commands limited to
  `{ARM, STOP, RESET, WATER,200, TREAT,200}` (line 417); `/api/status`, `/api/command`.
- UI exposes Arm/Reset/Stop/Emergency Stop/Water Test/Treat Test; camera, plant cards, soil, water level, battery and ToF are
  placeholders showing UNKNOWN (lines 246–333).
- This file is **not** used by the setup kit and was not run.

### A.6 Root docs

- `README.md` 9–14: pump bench verification (the only hardware-proven claim in the tree).
- `TODO.md` 3–8: same pump results; 11–16 lists STOP-mid-pulse, USB-removal, fuse/current, dose calibration as **not done**.
- `PINMAP.md` 111–142: board pin map, pump/arm assignments, arm home angles marked "NOT yet hardware-verified".
- `.clinerules` 3–21: safety rules and the verified pump state; forbids unapproved hardware control.
















