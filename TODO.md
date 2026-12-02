# Detailed completion plan

## DONE (verified on hardware)
- [x] Pump subsystem: two high-trigger relays - WATER pin 28 (PA6), TREATMENT pin 29 (PA7). WATER/TREAT commands, ACK/DONE, 1000 ms pulse cap, mutual exclusion.
- [x] Serial controller: PING/ARM/RESET/STOP, heartbeat timeout 1500 ms, latched STOP, ARM gate.
- [x] Jetson dashboard v1: connects to /dev/ttyUSB0, PING every 400 ms, status + event log, Arm/Reset Latch/Stop/Emergency Stop/Water Test/Treat Test.
- [x] Both pumps fired from the dashboard (WATER and TREAT).
- [x] Relay polarity confirmed high-trigger; HARDWARE_ENABLED=true for bench pump testing (user-approved).
- [x] Pin 22 freed (was the old single pump); pump pins are now 28/29.

## Pump - remaining safety/calibration (NOT yet done)
- [ ] STOP mid-pulse: confirm relay drops immediately and latches.
- [ ] USB removal / app kill mid-pulse: heartbeat timeout must stop the pump.
- [ ] Physical actuator-power disconnect and spill tray in place.
- [ ] Measure pump startup/running current; select fuse, suppression, supply.
- [ ] Calibrate dose: collect ten nozzle pulses; replace provisional 200 ms / 1000 ms cap.

## 23 November: safe bench integration (remaining)
- [ ] Inventory parts; import existing motor code; check connector orientation and pin ownership. Decide servo roles and direct-Servo vs PCA9685.
- [ ] Merge sensor display into AgriGuard.ino without duplicate setup/loop: emit SENSORS,<mq2>,<flame>,<temp>,<humidity>; calibrate MQ2/flame polarity/thresholds + warmup; add tank-low, temperature, stale/invalid and pump-runtime interlocks once the hardware exists.

## 24 November: route integration
- [ ] Import non-blocking travel code; assign real motor/encoder pins; audit Servo timers; add timeouts, abort and ToF stop/wait.
- [ ] Measure footprint, arm reach and pot geometry; localisation from encoders/markers (gyro = heading only).
- [ ] Define NAVIGATE ids, ACK, confirmed ARRIVED/ERROR; measure stopping/heading error.

## 25 November: perception and decisions
- [ ] Labelled images under demo lighting; classifier with UNKNOWN branch; disclose colour proxy.
- [ ] Dry/damp soil inserts; probe calibration; sample repeatedly; reject invalid/contact failures; retract before travel.
- [ ] Independent water/mock-treatment decisions; interlocked execution; event records.
- [ ] Command ids, duplicate suppression, mission ids; every wait has timeout and cancel path.

## 26 November: arm/dashboard
- [ ] Unloaded arm safe-range measurement; travel/inspect/probe/water/spray/pick poses; no blind full sweep.
- [ ] Parked-chassis requirement before arm/pump; stowed probe before travel; fixed-pose pick with observer verification.
- [ ] Dashboard: real photos, live sensor readings, connection age, action reasons, mission progress + report; missing readings show UNKNOWN.
- [ ] Browser START schedules a background mission once (not in the HTTP thread); STOP cancels + priority stop; explicit browser-loss policy; never auto-resume.

## 27 November: rehearsal
- [ ] Full HOME -> 3 plants -> HOME run; log actual success counts.
- [ ] Fault tests: STOP during drive/probe/pump/pick, USB loss, low water, missing sensor, blocked route (labelled TEST; no real smoke/flame).
- [ ] Spare fruit/inserts/trays/towels, charged supplies, local router, backup video.

## 30 Nov - early Dec: submission
- [ ] Freeze code/wiring/calibration; record setup and dependencies.
- [ ] Report detection accuracy, route error, spray hit rate, collected pulse volume, pick success with trial counts.
- [ ] Disclose simulation/manual assistance and limits; submit before the deadline.
