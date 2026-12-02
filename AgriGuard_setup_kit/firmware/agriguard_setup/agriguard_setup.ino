// AgriGuard setup/pick firmware (Arduino Mega 2560).
// Wheels + encoders + heartbeat-gated short pulses + optional ToF/strafe/arm.
// Pumps are DISABLED. Protocol: docs/PROTOCOL.md. Serial 115200, newline lines.
#include <util/atomic.h>
#include <string.h>
#include <stdlib.h>
#include "config.h"
#include "tof.h"
#include "gripper.h"
#include "arm.h"
#include "water_sensors.h"
#include "environment_sensors.h"

// Wheel order: LF, RF, LR, RR
static const uint8_t PWM_PIN[4]   = {12, 8, 9, 5};
static const uint8_t DIR1_PIN[4]  = {34, 37, 43, A4};
static const uint8_t DIR2_PIN[4]  = {35, 36, 42, A5};
static const uint8_t ENC_A_PIN[4] = {18, 19, 3, 2};
static const uint8_t ENC_B_PIN[4] = {31, 38, 49, A1};

volatile long ticks[4] = {0, 0, 0, 0};
void isr0() { ticks[0] += digitalRead(ENC_B_PIN[0]) ? 1 : -1; }
void isr1() { ticks[1] += digitalRead(ENC_B_PIN[1]) ? 1 : -1; }
void isr2() { ticks[2] += digitalRead(ENC_B_PIN[2]) ? 1 : -1; }
void isr3() { ticks[3] += digitalRead(ENC_B_PIN[3]) ? 1 : -1; }

static bool armed = false, latched = false, seenPing = false, moving = false, holdMoving = false;
static unsigned long pingAt = 0, moveAt = 0, movePulseMs = 0, lastEnc = 0;
static bool pumpWaterRunning = false, pumpTreatRunning = false;
static unsigned long pumpWaterStopAt = 0, pumpTreatStopAt = 0;
static char buf[48];
static byte used = 0;
static bool overflow = false;

static void setWheel(uint8_t i, int speed) {
  speed = constrain(speed, -255, 255);
  if (MOTORINVERT) speed = -speed;
  analogWrite(PWM_PIN[i], 0);
  if (speed > 0)      { digitalWrite(DIR1_PIN[i], LOW);  digitalWrite(DIR2_PIN[i], HIGH); }
  else if (speed < 0) { digitalWrite(DIR1_PIN[i], HIGH); digitalWrite(DIR2_PIN[i], LOW); }
  else                { digitalWrite(DIR1_PIN[i], LOW);  digitalWrite(DIR2_PIN[i], LOW); }
  analogWrite(PWM_PIN[i], abs(speed));
}
// Forward pattern verified on the robot: +f, -f, +f, -f (before MOTORINVERT).
static void applyForward(int f) {
  setWheel(0, f); setWheel(1, -f); setWheel(2, f); setWheel(3, -f);
}
// Strafe right for p > 0. Standard mecanum geometry; NOT verified on this chassis.
// Intended physical effect: LF and RR turn forward, RF and LR turn backward.
static void applyStrafe(int p) {
  setWheel(0, p); setWheel(1, p); setWheel(2, -p); setWheel(3, -p);
}
// All four wheels use the same signed motor pattern for in-place rotation.
// RIGHT and LEFT differ by sign; direction is hardware-polarity dependent.
static void applySpin(int p) {
  setWheel(0, p); setWheel(1, p); setWheel(2, p); setWheel(3, p);
}
static void applyHoldDrive(char d) {
  if (d == 'F') applyForward(HOLD_PWM);
  else if (d == 'B') applyForward(-HOLD_PWM);
  else if (d == 'R') applyStrafe(HOLD_PWM);
  else if (d == 'L') applyStrafe(-HOLD_PWM);
}
static void wheelsOff() { applyForward(0); moving = false; holdMoving = false; }
static void stopPumps() {
  digitalWrite(WATER_PUMP_PIN, LOW);
  digitalWrite(TREAT_PUMP_PIN, LOW);
  pumpWaterRunning = false;
  pumpTreatRunning = false;
}

static void stopAll(const char* reason) {
  wheelsOff();
  stopPumps();
  gripperStop();
  armStop();
  armed = false;
  latched = true;
  Serial.print("STOPPED,");
  Serial.println(reason);
}

static void deny(const char* cmd, const char* why) {
  Serial.print("ERR,"); Serial.print(cmd); Serial.print("_DENIED,"); Serial.println(why);
}
static bool heartbeatFresh() { return seenPing && (millis() - pingAt) <= HEARTBEAT_MS; }

// MOVE,<F|B|L|R>[,ms]
static void handleMove(char* s) {
  char d = s[5];
  if (d != 'F' && d != 'B' && d != 'L' && d != 'R') { deny("MOVE", "BAD_ARGS"); return; }
  unsigned long ms = MOVE_MS_DEFAULT;
  char* p = s + 6;
  if (*p == ',') {
    p++;
    if (*p < '0' || *p > '9') { deny("MOVE", "BAD_ARGS"); return; }
    char* end;
    ms = strtoul(p, &end, 10);
    if (*end != 0) { deny("MOVE", "BAD_ARGS"); return; }
  } else if (*p != 0) { deny("MOVE", "BAD_ARGS"); return; }
  if (ms < MOVE_MS_MIN || ms > MOVE_MS_MAX) { deny("MOVE", "BAD_MS"); return; }
  if ((d == 'L' || d == 'R') && !ENABLE_STRAFE) { deny("MOVE", "NOT_ENABLED"); return; }
  if (latched) { deny("MOVE", "LATCHED"); return; }
  if (!armed) { deny("MOVE", "NOT_ARMED"); return; }
  if (moving) { deny("MOVE", "BUSY"); return; }
  if (!heartbeatFresh()) { deny("MOVE", "STALE"); return; }
  moving = true; moveAt = millis(); movePulseMs = ms;
  if (d == 'F') applyForward(MOVE_PWM);
  else if (d == 'B') applyForward(-MOVE_PWM);
  else if (d == 'R') applyStrafe(MOVE_PWM);
  else applyStrafe(-MOVE_PWM);
  Serial.print("ACK,MOVE,"); Serial.println(d);
}

// SPIN,L or SPIN,R, optionally with a 50-250 ms pulse.
static void handleSpin(char* s) {
  char d = s[5];
  if (d != 'L' && d != 'R') { deny("SPIN", "BAD_ARGS"); return; }
  unsigned long ms = MOVE_MS_DEFAULT;
  char* p = s + 6;
  if (*p == ',') {
    p++;
    if (*p < '0' || *p > '9') { deny("SPIN", "BAD_ARGS"); return; }
    char* end;
    ms = strtoul(p, &end, 10);
    if (*end != 0) { deny("SPIN", "BAD_ARGS"); return; }
  } else if (*p != 0) {
    deny("SPIN", "BAD_ARGS");
    return;
  }
  if (!ENABLE_SPIN) { deny("SPIN", "NOT_ENABLED"); return; }
  if (ms < MOVE_MS_MIN || ms > MOVE_MS_MAX) { deny("SPIN", "BAD_MS"); return; }
  if (latched) { deny("SPIN", "LATCHED"); return; }
  if (!armed) { deny("SPIN", "NOT_ARMED"); return; }
  if (moving) { deny("SPIN", "BUSY"); return; }
  if (!heartbeatFresh()) { deny("SPIN", "STALE"); return; }
  moving = true;
  moveAt = millis();
  movePulseMs = ms;
  applySpin(d == 'R' ? MOVE_PWM : -MOVE_PWM);
  Serial.print("ACK,SPIN,"); Serial.println(d);
}

static void handleDrive(char* s) {
  if (!strncmp(s, "DRIVE,STOP", 11)) {
    wheelsOff();
    Serial.println("ACK,DRIVE,STOP");
    return;
  }
  if (!strncmp(s, "DRIVE,START,", 12)) {
    const char* mode = s + 12;
    Serial.print("DBG,DRIVE_MODE=");
    Serial.println(mode);
    if (latched) { deny("DRIVE", "LATCHED"); return; }
    if (!armed) { deny("DRIVE", "NOT_ARMED"); return; }
    if (!heartbeatFresh()) { deny("DRIVE", "STALE"); return; }
    if (moving) { deny("DRIVE", "BUSY"); return; }
    if (!strcmp(mode, "F")) applyForward(HOLD_PWM);
    else if (!strcmp(mode, "B")) applyForward(-HOLD_PWM);
    else if (!strcmp(mode, "L")) applyStrafe(-HOLD_PWM);
    else if (!strcmp(mode, "R")) applyStrafe(HOLD_PWM);
    else if (!strcmp(mode, "SPIN_L")) applySpin(-HOLD_PWM);
    else if (!strcmp(mode, "SPIN_R")) applySpin(HOLD_PWM);
    else { deny("DRIVE", "BAD_ARGS"); return; }
    moving = true;
    holdMoving = true;
    Serial.print("ACK,DRIVE,");
    Serial.println(mode);
    return;
  }
  deny("DRIVE", "BAD_ARGS");
}

static void dispatch(char* s) {
  if (!strcmp(s, "PING")) { pingAt = millis(); seenPing = true; Serial.println("ACK,PING"); return; }
  if (!strcmp(s, "INFO")) { Serial.print("INFO,"); Serial.print(FW_ID); Serial.print(","); Serial.println(FW_PROTO); return; }
  if (!strcmp(s, "CAPS")) {
    Serial.print("CAPS,STRAFE="); Serial.print(ENABLE_STRAFE ? 1 : 0);
    Serial.print(",SPIN="); Serial.print(ENABLE_SPIN ? 1 : 0);
    Serial.print(",TOF="); Serial.print(tofReady() ? 1 : 0);
    Serial.print(",GRIP="); Serial.print(ENABLE_GRIPPER ? 1 : 0);
    Serial.print(",ARM="); Serial.print(ENABLE_ARM ? 1 : 0);
    Serial.print(",FTOF="); Serial.println(tofFrontReady() ? 1 : 0);
    return;
  }
  if (!strcmp(s, "STOP")) { stopAll("USER"); return; }
  if (!strcmp(s, "RESET")) { wheelsOff(); gripperStop(); armStop(); armed = false; latched = false; Serial.println("ACK,RESET"); return; }
  if (!strcmp(s, "ARM")) {
    if (latched) { deny("ARM", "LATCHED"); return; }
    if (!heartbeatFresh()) { deny("ARM", "STALE"); return; }
    armed = true; Serial.println("ACK,ARM"); return;
  }
  if (!strncmp(s, "MOVE,", 5)) { handleMove(s); return; }
  if (!strcmp(s, "PUMP_WATER")) {
    pumpWaterRunning = true;
    pumpWaterStopAt = millis() + PUMP_MS;
    digitalWrite(WATER_PUMP_PIN, HIGH);
    Serial.println("PUMP_WATER_START");
    return;
  }
  if (!strcmp(s, "PUMP_TREAT")) {
    pumpTreatRunning = true;
    pumpTreatStopAt = millis() + PUMP_MS;
    digitalWrite(TREAT_PUMP_PIN, HIGH);
    Serial.println("PUMP_TREAT_START");
    return;
  }
  if (!strcmp(s, "PUMP_BOTH")) {
    pumpWaterRunning = true;
    pumpTreatRunning = true;
    pumpWaterStopAt = pumpTreatStopAt = millis() + PUMP_MS;
    digitalWrite(WATER_PUMP_PIN, HIGH);
    digitalWrite(TREAT_PUMP_PIN, HIGH);
    Serial.println("PUMP_BOTH_START");
    return;
  }
  if (!strncmp(s, "DRIVE,", 6)) { handleDrive(s); return; }
  if (!strncmp(s, "SPIN,", 5)) { handleSpin(s); return; }
  if (!strncmp(s, "GRIP", 4)) { gripperHandle(s, armed && !latched && !moving && heartbeatFresh()); return; }
  if ((!strcmp(s, "ARMPOSE,INIT") || !strncmp(s, "ARMPOSE,TEACH,", 14)) && latched) {
    Serial.println("ERR,ARM_DENIED,LATCHED");
    return;
  }
  if (armHandle(s, !moving)) return;     // ARMPOSE,INIT|DETACH (disabled build: ERR,ARM_DISABLED)
  if (!strncmp(s, "TREAT", 5)) { Serial.println("ERR,TREAT_DENIED,NOT_CONFIGURED"); return; }
  if (!strncmp(s, "WATER", 5)) { Serial.println("ERR,SETUP_MODE"); return; }
  Serial.println("ERR,UNSUPPORTED");
}

static void reportEncoders() {
  long snap[4];
  ATOMIC_BLOCK(ATOMIC_RESTORESTATE) { for (uint8_t i = 0; i < 4; i++) snap[i] = ticks[i]; }
  Serial.print("ENC");
  for (uint8_t i = 0; i < 4; i++) { Serial.print(','); Serial.print(snap[i]); }
  Serial.println();
}

void setup() {
  for (uint8_t i = 0; i < 4; i++) {
    digitalWrite(PWM_PIN[i], LOW);  pinMode(PWM_PIN[i], OUTPUT);
    digitalWrite(DIR1_PIN[i], LOW); pinMode(DIR1_PIN[i], OUTPUT);
    digitalWrite(DIR2_PIN[i], LOW); pinMode(DIR2_PIN[i], OUTPUT);
    pinMode(ENC_A_PIN[i], INPUT_PULLUP);
    pinMode(ENC_B_PIN[i], INPUT_PULLUP);
  }
  wheelsOff();
  digitalWrite(WATER_PUMP_PIN, LOW);
  digitalWrite(TREAT_PUMP_PIN, LOW);
  pinMode(WATER_PUMP_PIN, OUTPUT);
  pinMode(TREAT_PUMP_PIN, OUTPUT);
  Serial.begin(115200);
  attachInterrupt(digitalPinToInterrupt(ENC_A_PIN[0]), isr0, RISING);
  attachInterrupt(digitalPinToInterrupt(ENC_A_PIN[1]), isr1, RISING);
  attachInterrupt(digitalPinToInterrupt(ENC_A_PIN[2]), isr2, RISING);
  attachInterrupt(digitalPinToInterrupt(ENC_A_PIN[3]), isr3, RISING);
  Serial.println("DBG,BEFORE_TOF");
  Serial.flush();

  tofInit();
  waterSensorsInit();
  environmentSensorsInit();

  Serial.println("DBG,AFTER_TOF");
  Serial.flush();

  gripperInit();
  armInit();

  Serial.println("DBG,AFTER_GRIPPER");
  Serial.flush();
  Serial.print("READY,"); Serial.print(FW_ID); Serial.print(","); Serial.println(FW_PROTO);
}

void loop() {
  unsigned long now = millis();
  if (!holdMoving && moving && (now - moveAt) >= movePulseMs) { wheelsOff(); Serial.println("DONE,MOVE"); }
  if (pumpWaterRunning && (long)(now - pumpWaterStopAt) >= 0) {
    digitalWrite(WATER_PUMP_PIN, LOW);
    pumpWaterRunning = false;
    Serial.println("DONE,PUMP_WATER");
  }
  if (pumpTreatRunning && (long)(now - pumpTreatStopAt) >= 0) {
    digitalWrite(TREAT_PUMP_PIN, LOW);
    pumpTreatRunning = false;
    Serial.println("DONE,PUMP_TREAT");
  }
  if ((armed || moving) && (now - pingAt) > HEARTBEAT_MS) stopAll("HEARTBEAT_TIMEOUT");
  gripperUpdate();
  armUpdate();
  tofUpdate(now);
  waterSensorsUpdate(now);
  waterSensorsReport();
  environmentSensorsUpdate(now);
  environmentSensorsReport();
  gripperReport(now);
  armReport();
  if ((now - lastEnc) >= ENC_REPORT_MS) { lastEnc = now; reportEncoders(); }

  byte budget = 64;
  while (Serial.available() && budget--) {
    char c = Serial.read();
    if (c == '\r') continue;
    if (c == '\n') {
      if (!overflow) { buf[used] = 0; dispatch(buf); } else Serial.println("ERR,LINE_TOO_LONG");
      used = 0; overflow = false;
    } else if (!overflow) {
      if (used < sizeof(buf) - 1) buf[used++] = c; else overflow = true;
    }
  }
}
