# AgriGuard - ELEC3848 Group F34

## Status
Bench integration in progress, not a completed autonomous robot. The two-pump subsystem (water + treatment) is implemented, wired and bench-tested from the Jetson dashboard. Navigation, perception/classification, soil probing, tomato picking, sensors-on-dashboard, camera and the full mission are NOT yet implemented. No missing feature is reported as successful.

## Architecture
Browser on trusted local Wi-Fi -> Flask on Jetson -> USB serial at 115200 -> Arduino Mega. Jetson owns mission decisions; Mega executes bounded actions and watchdogs. Open http://JETSON_IP:5000 from the same LAN. No internet required. Serial is opened exclusive; opening it resets the Mega.

## Verified working (bench)
- Arduino AgriGuard.ino runs on Mega2560 with HARDWARE_ENABLED=true (bench pump testing, user-approved).
- Two pumps: WATER on pin 28 (PA6), TREATMENT on pin 29 (PA7); high-trigger relays (HIGH=on, LOW=off).
- Serial protocol: PING, ARM, RESET, STOP, WATER,<ms>, TREAT,<ms>. Heartbeat timeout 1500 ms. STOP latches and disarms. ARM is required before pumping. Each pulse capped at 1000 ms. Pumps are mutually exclusive (only one runs at a time).
- Jetson Flask dashboard connects to /dev/ttyUSB0 (or AGRIGUARD_PORT), sends PING every 400 ms, shows status + event log, and drives both pumps via Arm -> Water/Treat.
- Confirmed on hardware: both WATER and TREAT pulses fire from the dashboard buttons.

## Files and installation
Each Arduino sketch lives in its own folder: upload ONE, never concatenate setup/loop.
- AgriGuard/AgriGuard.ino - actuator controller: serial, two bounded pumps, latched STOP, heartbeat timeout. Upload this to the Mega.
- PumpRelayTest/PumpRelayTest.ino - standalone single-pump relay test (single-char p/s), NOT the dashboard protocol.
- ArmCalibration/ArmCalibration.ino - locked servo scaffold (no movement).
- SensorDisplay/SensorDisplay.ino - separate OLED/sensor bench program; prints SENSORS,<mq2>,<flame>,<temp>,<humidity> but handles no commands. NOT yet merged into AgriGuard.ino.
Arduino libraries: for SensorDisplay/arm work install Servo, Adafruit GFX, Adafruit SSD1306, DHT sensor library + Adafruit Unified Sensor. AgriGuard.ino needs no external libraries. Select Arduino Mega 2560.
Python (Jetson): pip install -r jetson/requirements.txt. Default port /dev/ttyUSB0; override with AGRIGUARD_PORT. Run python3 app.py. Close any Arduino Serial Monitor first - only one process may hold the port. The worker opens the port exclusive, waits ~2 s and drains READY before sending commands.

## Dashboard (Jetson, implemented)
Local Flask dashboard: connection banner, robot status, event log, and controls: Arm, Reset Latch, Stop, Emergency Stop, Water Test (200ms), Treat Test (200ms). Water/Treat stay disabled until the Arduino acknowledges ARM. Emergency Stop is a network/software STOP, not a hardware emergency stop.
Placeholders NOT implemented (show UNKNOWN): camera image (shows no image), three plant cards, mission summary, soil moisture / water level / battery / ToF.
Sensor panel shows MQ-2/flame/temperature/humidity ONLY when the Mega sends SENSORS lines. AgriGuard.ino does not send them yet, so these display UNKNOWN.

## Hardware safeguards
Relays confirmed high-trigger; IN LOW = pump off. Pump supply + -> COM; NO -> pump +; pump - -> supply -. NC unused. Never power a relay coil from a GPIO. Pumps stay submerged; connections dry. Choose fuse, suppression and supply from measured running/start current. Provide a physical actuator-power disconnect. Network/software STOP cannot protect against welded contacts or wiring faults.
Servos (when added) require a separate regulated supply (not Mega 5V/12V); share signal ground.

## Protocol
Newline ASCII, 115200.
Jetson -> Mega: PING, ARM, RESET, STOP, WATER,<ms>, TREAT,<ms>.
Mega -> Jetson: ACK,PING; ACK,ARM / ERR,ARM_DENIED; ACK,RESET; STOPPED,<reason>; ACK,WATER / DONE,WATER; ACK,TREAT / DONE,TREAT; ERR,WATER_DENIED / ERR,TREAT_DENIED; ERR,UNSUPPORTED; READY,LOCKED_DEFAULT.
ACK = accepted. DONE,WATER / DONE,TREAT = timed output ended, not measured flow. STOP latches and disarms. RESET clears latch without arming. ARM requires HARDWARE_ENABLED, not latched, and a fresh heartbeat. PING every 400 ms, timeout 1500 ms. Pulse limit 1000 ms is provisional, not a calibrated dose. Firmware has no tank or smoke/flame interlock yet: supervised bench use only.

## Demo mission to implement (NOT done)
START -> preflight -> navigate Plant1 -> inspect -> soil probe -> decide -> bounded action -> log -> repeat Plant2/3 -> return HOME -> stop -> report. Colour classes are a fake-plant demo, not real pest diagnosis. UNKNOWN readings skip the affected automatic action.

## Limits
The Mega executes bounded serial commands only; there is no navigation, dashboard sensing, or autonomy yet. Motor pinmap, encoders, servo limits, tank sensors and travel code are unknown/unintegrated. Gyro gives heading only; ToF alone does not identify plants. Complete the sensor merge and fault tests before any autonomous claim.
