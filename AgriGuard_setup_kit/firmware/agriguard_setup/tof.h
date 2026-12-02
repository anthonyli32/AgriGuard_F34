#pragma once
#include "config.h"
// TOF050C = VL6180X module (I2C 0x29). Reliable range is about 20-200 mm.
// Telemetry (gripper sensor): TOF,<mm>,<status>  status 0 = valid, 255 = timeout, else ST error.
// Telemetry (front sensor):   TOFF,<mm>          mm 255 = invalid/timeout/missing (same convention).
// Two sensors share SDA/SCL and are split by address after a SHUT-pin sequence:
//   gripper  SHUT D48 -> 0x30   (keeps ALL existing TOF behaviour)
//   front    SHUT D47 -> 0x31   (report-only; never used for motor stop/steer)
// The SHUT pins are 3.3 V inputs: drive LOW to hold in reset, release with INPUT (high-Z).
// This file NEVER drives them HIGH (see shutHold/shutRelease).
#define TOF_GRIP_SHUT   48
#define TOF_FRONT_SHUT  47
#define TOF_GRIP_ADDR   0x30
#define TOF_FRONT_ADDR  0x31
// During bring-up, require the library when ToF is enabled.
// Missing libraries should produce an explicit compilation error.
#if ENABLE_TOF
#define TOF_AVAILABLE 1
#else
#define TOF_AVAILABLE 0
#endif

// Keep this opening condition: it pairs with the #else near the file's end.
#if TOF_AVAILABLE
#include <Wire.h>
#include <Adafruit_VL6180X.h>
// AVR Wire 1.8.x has setWireTimeout() but does NOT define WIRE_HAS_TIMEOUT, so test the
// core version instead. Without it a missing sensor can block in TWI until the bus clears.
#if defined(ARDUINO_API_VERSION) || defined(WIRE_HAS_TIMEOUT) || (defined(ARDUINO) && ARDUINO >= 10808)
#define TOF_WIRE_TIMEOUT 1
#else
#define TOF_WIRE_TIMEOUT 0
#endif
static Adafruit_VL6180X g_vl;            // gripper sensor (keeps the old contract)
static Adafruit_VL6180X g_vlFront;       // front sensor
static bool g_tofOk = false, g_tofBusy = false;
static bool g_frontOk = false, g_frontBusy = false;
static unsigned long g_tofStart = 0, g_tofLast = 0;
static unsigned long g_frontStart = 0, g_frontLast = 0;

// Hold a VL6180X in reset (LOW). Never outputs HIGH.
static inline void shutHold(uint8_t p)    { digitalWrite(p, LOW); pinMode(p, OUTPUT); }
// Release: high-impedance. The module's own pull-up brings SHUT high (3.3 V safe).
static inline void shutRelease(uint8_t p) { pinMode(p, INPUT); }

inline bool tofReady() { return g_tofOk; }
inline bool tofFrontReady() { return g_frontOk; }

inline void tofInit() {
  Serial.println("DBG,TOF_INIT");
  Serial.flush();

  shutHold(TOF_FRONT_SHUT);
  shutHold(TOF_GRIP_SHUT);

  Serial.println("DBG,BEFORE_WIRE");
  Serial.flush();

  Wire.begin();

#if TOF_WIRE_TIMEOUT
  Wire.setWireTimeout(3000, true);
#endif

  Serial.println("DBG,AFTER_WIRE");
  Serial.flush();
  delay(10);

  // Gripper: wake at 0x29, then assign 0x30.
  // Gripper: wake at 0x29, then assign 0x30.
  shutRelease(TOF_GRIP_SHUT);
  delay(10);

  Serial.println("DBG,GRIP_SCAN_START");
  Serial.flush();

  uint8_t found = 0;

  for (uint8_t addr = 1; addr < 127; ++addr) {
    Wire.beginTransmission(addr);
    uint8_t result = Wire.endTransmission();

    if (result == 0) {
      Serial.print("DBG,I2C_FOUND,0x");
      if (addr < 16) Serial.print('0');
      Serial.println(addr, HEX);
      ++found;
    } else if (result != 2) {
      Serial.print("DBG,I2C_ERROR,");
      Serial.print(addr, HEX);
      Serial.print(',');
      Serial.println(result);
    }
  }

  Serial.print("DBG,GRIP_SCAN_COUNT,");
  Serial.println(found);
  Serial.flush();

  Wire.beginTransmission(0x29);
  uint8_t gripAck = Wire.endTransmission();
  Serial.print("DBG,GRIP_I2C_CODE,");
  Serial.println(gripAck);
  Serial.flush();

  g_tofOk = g_vl.begin(&Wire);
  Serial.print("DBG,GRIP_BEGIN,");
  Serial.println(g_tofOk ? 1 : 0);
  Serial.flush();

  if (g_tofOk) {
    g_tofOk = g_vl.setAddress(TOF_GRIP_ADDR);
    Serial.print("DBG,GRIP_ADDR,");
    Serial.println(g_tofOk ? 1 : 0);
    Serial.flush();
  }

  // Isolate a failed sensor before waking the other one.
  if (!g_tofOk) shutHold(TOF_GRIP_SHUT);

  // Front: wake at 0x29, then assign 0x31.
  shutRelease(TOF_FRONT_SHUT);
  delay(10);

  Serial.println("DBG,FRONT_BEGIN_START");
  Serial.flush();

  Wire.beginTransmission(0x29);
  uint8_t frontAck = Wire.endTransmission();
  Serial.print("DBG,FRONT_I2C_CODE,");
  Serial.println(frontAck);
  Serial.flush();

  g_frontOk = g_vlFront.begin(&Wire);
  Serial.print("DBG,FRONT_BEGIN,");
  Serial.println(g_frontOk ? 1 : 0);
  Serial.flush();

  if (g_frontOk) {
    g_frontOk = g_vlFront.setAddress(TOF_FRONT_ADDR);
    Serial.print("DBG,FRONT_ADDR,");
    Serial.println(g_frontOk ? 1 : 0);
    Serial.flush();
  }

  if (!g_frontOk) shutHold(TOF_FRONT_SHUT);

  Serial.println("DBG,TOF_INIT_DONE");
  Serial.flush();
}

inline void tofUpdate(unsigned long now) {
  if (g_tofOk) {
    if (!g_tofBusy) {
      if (now - g_tofLast >= TOF_PERIOD_MS) { g_vl.startRange(); g_tofBusy = true; g_tofStart = now; }
    } else if (g_vl.isRangeComplete()) {
      uint8_t mm = g_vl.readRangeResult();
      uint8_t st = g_vl.readRangeStatus();
      Serial.print("TOF,"); Serial.print(mm); Serial.print(","); Serial.println(st);
      g_tofBusy = false; g_tofLast = now;
    } else if (now - g_tofStart > 200UL) {
      Serial.println("TOF,0,255");
      g_tofBusy = false; g_tofLast = now;
    }
  }
  // Front sensor: same period; report-only.
  if (!g_frontOk) return;
  if (!g_frontBusy) {
    if (now - g_frontLast >= TOF_PERIOD_MS) { g_vlFront.startRange(); g_frontBusy = true; g_frontStart = now; }
    return;
  }
  if (g_vlFront.isRangeComplete()) {
    uint8_t mm = g_vlFront.readRangeResult();
    uint8_t st = g_vlFront.readRangeStatus();
    if (st != 0) mm = 255;                     // same invalid convention as the gripper line
    Serial.print("TOFF,"); Serial.println(mm);
    g_frontBusy = false; g_frontLast = now;
  } else if (now - g_frontStart > 200UL) {
    Serial.println("TOFF,255");
    g_frontBusy = false; g_frontLast = now;
  }
}
#else
inline bool tofReady() { return false; }
inline bool tofFrontReady() { return false; }
inline void tofInit() {}
inline void tofUpdate(unsigned long) {}
#endif

