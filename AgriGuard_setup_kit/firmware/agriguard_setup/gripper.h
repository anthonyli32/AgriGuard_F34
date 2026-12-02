#pragma once
#include "config.h"
// Gripper/arm module. Disabled by default: no Servo attach, no motion.
// Travel pose constants ARM_POSE_* are defined once in config.h (see arm.h).
// Commands (rejected while disabled):  GRIP,STOP | GRIP,HOME | GRIP,JOINT,<0-4>,<deg>
// Joint index: 0 base, 1 elbow, 2 wrist pitch, 3 wrist roll, 4 gripper.
// Telemetry when enabled: ARMPOS,<a0>,<a1>,<a2>,<a3>,<a4>  (COMMANDED angles, not measured)
#if !ENABLE_GRIPPER
inline void gripperInit() {}
inline void gripperUpdate() {}
inline void gripperStop() {}
inline void gripperReport(unsigned long) {}
inline void gripperHandle(const char*, bool) { Serial.println("ERR,GRIPPER_DISABLED"); }
#else
#include <Servo.h>
static const uint8_t G_PINS[5]  = {10, 13, 46, 45, 44};
// Travel pose, taken from config.h (ARM_POSE_*), EXCEPT the gripper: GRIP joint commands
// are limited to G_MIN..G_MAX; 85 is the OPEN end of that band, matching ARM_POSE_GRIPPER.
// See docs/PICK_SEQUENCE.md.
static const uint8_t G_START[5] = {ARM_POSE_BASE, ARM_POSE_ELBOW, ARM_POSE_WRIST_PITCH,
                                   ARM_POSE_WRIST_ROLL, 85};
// Joint limits from the measured bench configuration.
// Order: base, elbow, wristPitch, wristRoll, gripper.
static const uint8_t G_MIN[5]   = {0, 30, 65, 0, 85};
static const uint8_t G_MAX[5]   = {180, 150, 180, 180, 148};
static Servo g_servo[5];
static uint8_t g_now[5], g_target[5];
static unsigned long g_lastStep = 0;

inline void gripperInit() {
  for (uint8_t i = 0; i < 5; i++) {
    g_now[i] = g_target[i] = G_START[i];
    g_servo[i].attach(G_PINS[i]);
    g_servo[i].write(G_START[i]);
  }
}
inline void gripperUpdate() {
  if (millis() - g_lastStep < 20UL) return;   // 1 degree per 20 ms slew
  g_lastStep = millis();
  for (uint8_t i = 0; i < 5; i++) {
    if (g_now[i] < g_target[i]) g_now[i]++;
    else if (g_now[i] > g_target[i]) g_now[i]--;
    else continue;
    g_servo[i].write(g_now[i]);
  }
}
inline void gripperStop() { for (uint8_t i = 0; i < 5; i++) g_target[i] = g_now[i]; }
inline void gripperReport(unsigned long now) {
  static unsigned long last = 0;
  if (now - last < ARM_REPORT_MS) return;
  last = now;
  Serial.print("ARMPOS");
  for (uint8_t i = 0; i < 5; i++) { Serial.print(','); Serial.print(g_now[i]); }
  Serial.println();
}
inline void gripperHandle(const char* s, bool allowed) {
  if (!strcmp(s, "GRIP,STOP")) { gripperStop(); Serial.println("ACK,GRIP,STOP"); return; }
  if (!allowed) { Serial.println("ERR,GRIP_DENIED,NOT_ALLOWED"); return; }
  if (!strcmp(s, "GRIP,HOME")) {
    for (uint8_t i = 0; i < 5; i++) g_target[i] = G_START[i];
    Serial.println("ACK,GRIP,HOME"); return;
  }
  int j = -1, d = -1;
  if (sscanf(s, "GRIP,JOINT,%d,%d", &j, &d) == 2 && j >= 0 && j < 5 &&
      d >= G_MIN[j] && d <= G_MAX[j]) {
    g_target[j] = (uint8_t)d; Serial.println("ACK,GRIP,JOINT"); return;
  }
  Serial.println("ERR,GRIP_DENIED,BAD_ARGS");
}
#endif
