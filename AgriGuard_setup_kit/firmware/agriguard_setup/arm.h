#pragma once
#include "config.h"
// Arm INIT-to-travel-pose module. OFF by default (ENABLE_ARM 0): no Servo object,
// no attach, no motion, nothing from this file is sent. With ENABLE_ARM=1 only the
// bench commands ARMPOSE,TEACH / ARMPOSE,INIT / ARMPOSE,DETACH exist; the calibrated joint
// commands (GRIP,JOINT) stay behind ENABLE_GRIPPER and its G_MIN/G_MAX guard.
// Joint order: 0 base, 1 elbow, 2 wristPitch, 3 wristRoll, 4 gripper.
#include <Arduino.h>
#include <math.h>
#include <stdlib.h>
#include <string.h>
#if !ENABLE_ARM
inline void armInit() {}
inline void armUpdate() {}
inline void armReport() {}
inline void armStop() {}
// Must match the enabled build's signature: the .ino dispatches on the bool.
inline bool armHandle(const char* line, bool robotStopped) {
  (void)robotStopped;
  if (strncmp(line, "ARMPOSE,", 8) != 0) return false;
  Serial.println("ERR,ARM_DISABLED");
  return true;
}
#else
#include <Servo.h>
namespace arm {
const uint8_t N = 5;
const uint8_t SCAN_POSE[N] = {43, 91, 68, 90, 86};
const uint8_t SECOND_POSE[N] = {36, 72, 90, 0, 90};
const uint8_t PINS[N]  = {10, 13, 46, 45, 44};
const uint8_t START[N] = {ARM_POSE_BASE, ARM_POSE_ELBOW, ARM_POSE_WRIST_PITCH,
                          ARM_POSE_WRIST_ROLL, ARM_POSE_GRIPPER};   // travel pose, set in config.h
const uint8_t MIN_ANGLES[N] = {ARM_MIN_BASE, ARM_MIN_ELBOW, ARM_MIN_WRIST_PITCH,
                               ARM_MIN_WRIST_ROLL, ARM_MIN_GRIPPER};
const uint8_t MAX_ANGLES[N] = {ARM_MAX_BASE, ARM_MAX_ELBOW, ARM_MAX_WRIST_PITCH,
                               ARM_MAX_WRIST_ROLL, ARM_MAX_GRIPPER};
const uint8_t ORDER[N] = {0, 1, 2, 3, 4};            // Base first, gripper last

static Servo servo[N];
static bool attached[N] = {false, false, false, false, false};
static uint8_t cur[N];                               // last commanded angles, not feedback
static float position[N], velocity = 0.0f;
static unsigned long lastCommandAt[N];
static bool positionTrusted = false, trajectoryActive = false, initialized = false;
static bool settling = false;
static uint8_t initIdx = 0;
static unsigned long lastStep = 0, nextJointAt = 0, tTel = 0;
static uint8_t target[N];
static bool benchTestMode = false;

inline bool powered() {                              // any servo channel attached?
  for (uint8_t i = 0; i < N; i++) if (attached[i]) return true;
  return false;
}
inline void initAtStartup() {
  unsigned long now = millis();
  for (uint8_t i = 0; i < N; i++) {
    servo[i].write(START[i]);
    servo[i].attach(PINS[i]);
    attached[i] = servo[i].attached();
    cur[i] = START[i];
    target[i] = START[i];
    position[i] = START[i];
    lastCommandAt[i] = now;
  }
  positionTrusted = true;
  trajectoryActive = false;
  initialized = powered();
  settling = false;
  benchTestMode = false;
  velocity = 0.0f;
  Serial.print("ARMSTATE,");
  Serial.println(initialized ? "INITIALIZED" : "DETACHED");
  Serial.print("ARMPOS");
  for (uint8_t i = 0; i < N; i++) {
    Serial.print(','); Serial.print(cur[i]);
  }
  Serial.println();
}
// INITIALIZED means the complete target command sequence ended, not measured arrival.
inline const char* state() {
  if (trajectoryActive) return "MOVING";
  if (initialized) return "INITIALIZED";
  if (powered()) return "PARTIAL";
  return "DETACHED";
}
inline void reportAngles() {
  Serial.print("ARMPOS");
  for (uint8_t i = 0; i < N; i++) { Serial.print(','); Serial.print(cur[i]); }
  Serial.println();
}
inline bool parsePose(const char* p, uint8_t* angles) {
  for (uint8_t i = 0; i < N; i++) {
    char* end;
    long value = strtol(p, &end, 10);
    if (end == p || value < MIN_ANGLES[i] || value > MAX_ANGLES[i]) return false;
    angles[i] = (uint8_t)value;
    if (i + 1 < N) {
      if (*end != ',') return false;
      p = end + 1;
    } else if (*end != '\0') {
      return false;
    }
  }
  return true;
}
inline bool beginInit() {
  if (!positionTrusted || !powered() || trajectoryActive || initialized) return false;
  for (uint8_t i = 0; i < N; i++) {
    if (START[i] < MIN_ANGLES[i] || START[i] > MAX_ANGLES[i]) return false;
  }
  for (uint8_t i = 0; i < N; i++) target[i] = START[i];
  initIdx = 0;
  velocity = 0.0f;
  settling = false;
  trajectoryActive = true;
  lastStep = millis();
  return true;
}
inline bool beginTarget(const uint8_t* pose) {
  if (!powered() || trajectoryActive) return false;
  for (uint8_t i = 0; i < N; i++) {
    if (pose[i] < MIN_ANGLES[i] || pose[i] > MAX_ANGLES[i]) return false;
  }
  for (uint8_t i = 0; i < N; i++) target[i] = pose[i];
  initIdx = 0;
  velocity = 0.0f;
  settling = false;
  trajectoryActive = true;
  lastStep = millis();
  return true;
}
inline bool beginBenchTarget(const uint8_t* pose) {
  if (trajectoryActive) return false;
  for (uint8_t i = 0; i < N; i++) {
    if (pose[i] < MIN_ANGLES[i] || pose[i] > MAX_ANGLES[i]) return false;
  }
  if (!powered()) {
    unsigned long now = millis();
    for (uint8_t i = 0; i < N; i++) {
      servo[i].write(START[i]);
      servo[i].attach(PINS[i]);
      attached[i] = servo[i].attached();
      cur[i] = START[i];
      position[i] = START[i];
      lastCommandAt[i] = now;
    }
    if (!powered()) return false;
  }
  benchTestMode = true;
  for (uint8_t i = 0; i < N; i++) target[i] = pose[i];
  trajectoryActive = true;
  initialized = false;
  lastStep = millis();
  return true;
}
// STOP cancels the plan and holds the last commanded pulse. Never detach a loaded arm.
inline void stop() {
  if (!trajectoryActive) return;
  trajectoryActive = false;
  benchTestMode = false;
  initialized = false;
  settling = false;
  velocity = 0.0f;
  for (uint8_t i = 0; i < N; i++) position[i] = cur[i];
}
inline void finishInit() {
  trajectoryActive = false;
  initialized = true;
  settling = false;
  velocity = 0.0f;
  Serial.println("ARMSTATE,INITIALIZED");
}
inline void update() {
  unsigned long now = millis();
  if (!trajectoryActive) return;
  if (benchTestMode) {
    if (now - lastStep < ARM_UPDATE_PERIOD_MS) return;
    lastStep = now;
    bool moving = false;
    for (uint8_t i = 0; i < N; i++) {
      if (cur[i] == target[i]) continue;
      if (cur[i] < target[i]) cur[i]++;
      else cur[i]--;
      servo[i].write(cur[i]);
      moving = true;
    }
    if (moving) reportAngles();
    else {
      benchTestMode = false;
      finishInit();
      reportAngles();
    }
    return;
  }
  if (settling) {
    if ((long)(now - nextJointAt) < 0) return;
    settling = false;
    initIdx++;
    velocity = 0.0f;
    lastStep = now;
  }

  while (initIdx < N && position[ORDER[initIdx]] == target[ORDER[initIdx]]) initIdx++;
  if (initIdx >= N) { finishInit(); return; }

  unsigned long elapsed = now - lastStep;
  if (elapsed < ARM_UPDATE_PERIOD_MS) return;
  lastStep = now;
  float dt = (float)elapsed / 1000.0f;
  const float maxDt = (float)ARM_UPDATE_PERIOD_MS / 1000.0f;
  if (dt > maxDt) dt = maxDt;

  uint8_t j = ORDER[initIdx];
  float destination = target[j];
  float remaining = destination - position[j];
  float direction = remaining > 0.0f ? 1.0f : -1.0f;
  float accelerationStep = ARM_MAX_ACCEL_DPS2 * dt;
  float speedAlong = velocity * direction;
  float brakingTerm = accelerationStep * accelerationStep -
                      4.0f * accelerationStep * speedAlong +
                      8.0f * ARM_MAX_ACCEL_DPS2 * fabsf(remaining);
  if (brakingTerm < 0.0f) brakingTerm = 0.0f;
  // Fit this step and the remaining braking distance before the target.
  float maxSafeSpeed = 0.5f * (-accelerationStep + sqrtf(brakingTerm));
  maxSafeSpeed -= 0.01f;                           // float-rounding margin
  if (maxSafeSpeed < 0.0f) maxSafeSpeed = 0.0f;
  float desiredSpeed = direction * (maxSafeSpeed < ARM_MAX_SPEED_DPS
                                        ? maxSafeSpeed : ARM_MAX_SPEED_DPS);
  float maxVelocityChange = accelerationStep;
  float velocityChange = desiredSpeed - velocity;
  if (velocityChange > maxVelocityChange) velocityChange = maxVelocityChange;
  if (velocityChange < -maxVelocityChange) velocityChange = -maxVelocityChange;
  float nextVelocity = velocity + velocityChange;
  float nextPosition = position[j] + (velocity + nextVelocity) * 0.5f * dt;
  bool reached = direction * (destination - nextPosition) <= 0.0f;
  float commandedPosition = reached ? destination : nextPosition;
  float commandedVelocity = reached ? 0.0f : nextVelocity;
  uint8_t command = (uint8_t)(commandedPosition + 0.5f);
  if (command != cur[j]) {
    unsigned long degrees = command > cur[j] ? command - cur[j] : cur[j] - command;
    unsigned long minInterval = (unsigned long)ceilf(
        1000.0f * degrees / ARM_MAX_SPEED_DPS);
    if (now - lastCommandAt[j] < minInterval) return;
    servo[j].write(command);
    cur[j] = command;
    lastCommandAt[j] = now;
    reportAngles();
  }
  position[j] = commandedPosition;
  velocity = commandedVelocity;
  if (reached) {
    if (initIdx + 1 >= N) {
      finishInit();
    } else {
      settling = true;
      nextJointAt = now + ARM_JOINT_SETTLE_MS;
    }
  }
}
inline void report() {                           // cheap; called after gripperReport()
  unsigned long now = millis();
  if ((long)(now - tTel) < 0) return;
  tTel = now + 1000UL;
  Serial.print("ARMSTATE,"); Serial.println(state());
  if (powered()) reportAngles();
}
// Returns true if consumed. Reply style matches the rest of the firmware.
inline bool handle(const char* line, bool robotStopped) {
  if (line[0] == 'J') {
    if (robotStopped == false) {
      Serial.println("ERR,ARM_DENIED,ROBOT_MOVING");
      return true;
    }
    if (trajectoryActive && !benchTestMode) {
      Serial.println("ERR,ARM_DENIED,BUSY");
      return true;
    }
    int joint = line[1] - '1';
    int angle = -1;
    if (joint < 0 || joint >= (int)N || line[2] != ' ') {
      Serial.println("ERR,ARM_DENIED,BAD_ARGS");
      return true;
    }
    angle = atoi(line + 3);
    if (angle < MIN_ANGLES[joint] || angle > MAX_ANGLES[joint]) {
      Serial.println("ERR,ARM_DENIED,BAD_ARGS");
      return true;
    }
    if (!powered()) {
      unsigned long now = millis();
      for (uint8_t i = 0; i < N; i++) {
        servo[i].write(START[i]);
        servo[i].attach(PINS[i]);
        attached[i] = servo[i].attached();
        cur[i] = START[i];
        position[i] = START[i];
        lastCommandAt[i] = now;
      }
    }
    if (!benchTestMode) {
      for (uint8_t i = 0; i < N; i++) target[i] = cur[i];
    }
    benchTestMode = true;
    target[joint] = (uint8_t)angle;
    trajectoryActive = true;
    initialized = false;
    lastStep = millis();
    Serial.print("J"); Serial.print(joint + 1);
    Serial.print(" -> "); Serial.println(target[joint]);
    return true;
  }
  if (strncmp(line, "ARMPOSE,", 8) != 0) return false;
  const char* a = line + 8;
  if (!strncmp(a, "TARGET,", 7)) {
    if (!ENABLE_ARM_COMMISSIONING) {
      Serial.println("ERR,ARM_DENIED,COMMISSIONING_DISABLED");
      return true;
    }
    if (!robotStopped) {
      Serial.println("ERR,ARM_DENIED,ROBOT_MOVING");
      return true;
    }
    if (trajectoryActive) {
      Serial.println("ERR,ARM_DENIED,BUSY");
      return true;
    }
    uint8_t targetPose[N];
    if (!parsePose(a + 7, targetPose)) {
      Serial.println("ERR,ARM_DENIED,BAD_ARGS");
      return true;
    }
    if (!beginBenchTarget(targetPose)) {
      Serial.println("ERR,ARM_DENIED,NOT_READY");
      return true;
    }
    Serial.println("ACK,ARMPOSE,TARGET");
    Serial.println("ARMSTATE,MOVING");
    return true;
  }
  if (!strncmp(a, "TEACH", 5)) {
    if (!ENABLE_ARM_COMMISSIONING) {
      Serial.println("ERR,ARM_DENIED,COMMISSIONING_DISABLED");
      return true;
    }
    if (!robotStopped) {
      Serial.println("ERR,ARM_DENIED,ROBOT_MOVING");
      return true;
    }
    if (a[5] != ',') {
      Serial.println("ERR,ARM_DENIED,BAD_ARGS");
      return true;
    }
    uint8_t taught[N];
    if (!parsePose(a + 6, taught)) {
      Serial.println("ERR,ARM_DENIED,BAD_ARGS");
      return true;
    }
    if (positionTrusted || powered() || trajectoryActive) {
      Serial.println("ERR,ARM_DENIED,NOT_READY");
      return true;
    }
    // User positions the unpowered arm at these angles; this is not sensor feedback.
    for (uint8_t i = 0; i < N; i++) {
      servo[i].write(taught[i]);                 // user-taught command before attach
      servo[i].attach(PINS[i]);
      attached[i] = true;
      cur[i] = taught[i];
      position[i] = taught[i];
      lastCommandAt[i] = millis();
    }
    positionTrusted = true;
    initialized = false;
    Serial.println("ACK,ARMPOSE,TEACH");
    Serial.println("ARMSTATE,PARTIAL");
    reportAngles();
    return true;
  }
  if (!strcmp(a, "SCAN") || !strcmp(a, "SECOND")) {
    if (!ENABLE_ARM_COMMISSIONING) {
      Serial.println("ERR,ARM_DENIED,COMMISSIONING_DISABLED");
      return true;
    }
    if (!robotStopped) {
      Serial.println("ERR,ARM_DENIED,ROBOT_MOVING");
      return true;
    }
    if (trajectoryActive) {
      Serial.println("ERR,ARM_DENIED,BUSY");
      return true;
    }
    const uint8_t* pose = !strcmp(a, "SCAN") ? SCAN_POSE : SECOND_POSE;
    if (!beginTarget(pose)) {
      Serial.println("ERR,ARM_DENIED,NOT_READY");
      return true;
    }
    Serial.print("ACK,ARMPOSE,");
    Serial.println(a);
    Serial.println("ARMSTATE,MOVING");
    return true;
  }
  if (!strcmp(a, "INIT")) {
    if (!ENABLE_ARM_COMMISSIONING) {
      Serial.println("ERR,ARM_DENIED,COMMISSIONING_DISABLED");
      return true;
    }

    if (!robotStopped) {
      Serial.println("ERR,ARM_DENIED,ROBOT_MOVING");
      return true;
    }

    if (trajectoryActive) {
      Serial.println("ERR,ARM_DENIED,BUSY");
      return true;
    }

    // Validate every target before writing or attaching any channel.
    for (uint8_t i = 0; i < N; i++) {
      if (START[i] < MIN_ANGLES[i] ||
          START[i] > MAX_ANGLES[i]
#if defined(ARM_TEST_BAD_START) && ARM_TEST_BAD_START
          || i == 1
#endif
         ) {
        Serial.println("ERR,ARM_DENIED,TARGET_OUT_OF_BOUNDS");
        return true;
      }
    }

    if (!powered()) {
      // Detached startup: seed each channel with its final target.
      // No 90-degree intermediate pose and no assumed starting angle.
      // Initial attachment movement is NOT limited by the planner.
      for (uint8_t i = 0; i < N; i++) {
        servo[i].write(START[i]);
      }

      for (uint8_t i = 0; i < N; i++) {
        servo[i].attach(PINS[i]);
        attached[i] = servo[i].attached();
      }

      bool allAttached = true;
      for (uint8_t i = 0; i < N; i++) {
        if (!attached[i]) allAttached = false;
      }

      if (!allAttached) {
        // Do not detach channels that may now be supporting a load.
        positionTrusted = false;
        initialized = false;
        Serial.println("ERR,ARM_DENIED,ATTACH_FAILED");
        return true;
      }

      unsigned long now = millis();
      for (uint8_t i = 0; i < N; i++) {
        cur[i] = START[i];
        position[i] = START[i];
        lastCommandAt[i] = now;
      }

      // This is commanded state, not a measured physical reference.
      // Keep the existing trust flag false for unknown-position startup.
      positionTrusted = false;
      trajectoryActive = false;
      initialized = true;
      settling = false;
      velocity = 0.0f;
      initIdx = N;

      Serial.println("ACK,ARMPOSE,INIT");
      Serial.println("ARMSTATE,INITIALIZED");
      reportAngles();
      return true;
    }

    // Repeated INIT is a no-op after the target sequence completed.
    if (initialized) {
      Serial.println("ACK,ARMPOSE,INIT");
      Serial.println("ARMSTATE,INITIALIZED");
      reportAngles();
      return true;
    }

    // Already attached: retain the existing ramped return-to-start path.
    // Reject partial attachment or unknown commanded state.
    for (uint8_t i = 0; i < N; i++) {
      if (!attached[i]) {
        Serial.println("ERR,ARM_DENIED,PARTIAL_ATTACHMENT");
        return true;
      }
    }

    if (!beginInit()) {
      Serial.println("ERR,ARM_DENIED,NOT_READY");
      return true;
    }

    Serial.println("ACK,ARMPOSE,INIT");
    Serial.println("ARMSTATE,MOVING");
    return true;
  }
  if (!strcmp(a, "DETACH")) {                    // bench/test only, no backend route
    if (!robotStopped) { Serial.println("ERR,ARM_DENIED,ROBOT_MOVING"); return true; }
    for (uint8_t i = 0; i < N; i++) { servo[i].detach(); attached[i] = false; }
    positionTrusted = false;
    initialized = false;
    trajectoryActive = false;
    settling = false;
    velocity = 0.0f;
    Serial.println("ACK,ARMPOSE,DETACH"); return true;
  }
  Serial.println("ERR,ARM_DENIED,BAD_ARGS");
  return true;
}
}  // namespace arm
inline void armInit() { arm::initAtStartup(); }
inline void armUpdate() { arm::update(); }
inline void armReport() { arm::report(); }
inline void armStop() { arm::stop(); }
inline bool armHandle(const char* line, bool robotStopped) { return arm::handle(line, robotStopped); }
#endif
