#pragma once
#include "config.h"

#if ENABLE_WATER_DETECTORS
static uint8_t waterRaw[2] = {0, 0};
static bool waterValid[2] = {false, false};
static unsigned long waterLast[2] = {0, 0};

inline void waterSensorsInit() {
  // Provisionally use the Mega internal pull-up for the documented
  // open-collector NPN interface. Cable/noise and external pull-up adequacy
  // remain unverified; the feature stays disabled by default.
  pinMode(WATER_DETECTOR_1_PIN, INPUT_PULLUP);
  pinMode(WATER_DETECTOR_2_PIN, INPUT_PULLUP);
}

inline void waterSensorsUpdate(unsigned long now) {
  static unsigned long nextRead = 0;
  if ((long)(now - nextRead) < 0) return;
  nextRead = now + WATER_DETECTOR_PERIOD_MS;

  waterRaw[0] = digitalRead(WATER_DETECTOR_1_PIN) ? 1 : 0;
  waterRaw[1] = digitalRead(WATER_DETECTOR_2_PIN) ? 1 : 0;
  waterValid[0] = true;
  waterValid[1] = true;
  waterLast[0] = now;
  waterLast[1] = now;
}

inline void waterSensorsReport() {
  static unsigned long reportNext = 0;
  unsigned long now = millis();
  if ((long)(now - reportNext) < 0) return;
  reportNext = now + WATER_DETECTOR_PERIOD_MS;
  Serial.print("WAT1");
  Serial.print(',');
  Serial.print(waterRaw[0]);
  Serial.print(',');
  Serial.print(waterValid[0] ? 1 : 0);
  Serial.println(",UNKNOWN");
  Serial.print("WAT2");
  Serial.print(',');
  Serial.print(waterRaw[1]);
  Serial.print(',');
  Serial.print(waterValid[1] ? 1 : 0);
  Serial.println(",UNKNOWN");
}
#else
inline void waterSensorsInit() {}
inline void waterSensorsUpdate(unsigned long) {}
inline void waterSensorsReport() {}
#endif
