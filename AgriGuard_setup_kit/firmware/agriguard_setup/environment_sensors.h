#pragma once
#include "config.h"

static uint16_t envRaw[3] = {0, 0, 0};
static unsigned long envLast[3] = {0, 0, 0};
static bool envValid[3] = {false, false, false};

inline void environmentSensorsInit() {
#if ENABLE_RAW_ADC_SENSORS
  pinMode(KY026_ADC_PIN, INPUT);
  pinMode(MQ2_ADC_PIN, INPUT);
  pinMode(SOIL_ADC_PIN, INPUT);
#endif
}

inline void environmentSensorsUpdate(unsigned long now) {
#if ENABLE_RAW_ADC_SENSORS
  static unsigned long nextRead = 0;
  if ((long)(now - nextRead) < 0) return;
  nextRead = now + ENV_ADC_PERIOD_MS;
  envRaw[0] = analogRead(KY026_ADC_PIN);
  envRaw[1] = analogRead(MQ2_ADC_PIN);
  envRaw[2] = analogRead(SOIL_ADC_PIN);
  envValid[0] = envValid[1] = envValid[2] = true;
  envLast[0] = envLast[1] = envLast[2] = now;
#else
  (void)now;
#endif
}

inline void environmentSensorsReport() {
#if ENABLE_RAW_ADC_SENSORS
  static unsigned long reportNext = 0;
  unsigned long now = millis();
  if ((long)(now - reportNext) < 0) return;
  reportNext = now + ENV_ADC_PERIOD_MS;
  Serial.print("ENV,");
  Serial.print(envRaw[0]); Serial.print(',');
  Serial.print(envRaw[1]); Serial.print(',');
  Serial.print(envRaw[2]); Serial.print(',');
  Serial.print(envValid[0] && envValid[1] && envValid[2] ? 1 : 0);
  Serial.println();
#endif
}
