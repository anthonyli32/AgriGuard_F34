#include <Servo.h>

// Arm servo map (matches calibration UI channels A1..A5):
//   A1 Base        -> pin 10
//   A2 Elbow       -> pin 13
//   A3 Wrist Pitch -> pin 46
//   A4 Wrist Roll  -> pin 45
//   A5 Gripper     -> pin 44
// NOTE: pins 44/45/46 share Timer5; pin 10 uses Timer1. Pin 13 is also the
// onboard LED / SPI SCK. Servos use a separate regulated supply, shared ground.
const byte PINS[5] = {10, 13, 46, 45, 44};

// Measured STARTING (home) positions from calibration.
// The arm moves to this pose on power-up / reset.
const byte START[5] = {41, 103, 65, 90, 60};

Servo servo[5];
byte cur[5] = {0, 0, 0, 0, 0};
byte target[5] = {0, 0, 0, 0, 0};
unsigned long lastOutputAt[5] = {0, 0, 0, 0, 0};

const float MAX_DEGREES_PER_SECOND = 10.0f;
const unsigned long OUTPUT_INTERVAL_MS = (unsigned long)(1000.0f / MAX_DEGREES_PER_SECOND);

void goHome() {
  for (byte i = 0; i < 5; i++) {
    target[i] = START[i];
  }
  Serial.print("HOME base=");    Serial.print(START[0]);
  Serial.print(" elbow=");       Serial.print(START[1]);
  Serial.print(" wristPitch=");  Serial.print(START[2]);
  Serial.print(" wristRoll=");   Serial.print(START[3]);
  Serial.print(" gripper=");     Serial.println(START[4]);
}

void setup() {
  Serial.begin(115200);
  for (byte i = 0; i < 5; i++) {
    servo[i].attach(PINS[i]);
    servo[i].write(90);
    cur[i] = 90;
    target[i] = 90;
    delay(400);
  }
  goHome();
  Serial.println("Arms at start pose. No sweep. Send 'H' to re-home.");
}

void loop() {
  unsigned long now = millis();
  for (byte i = 0; i < 5; i++) {
    if (cur[i] == target[i]) continue;
    if ((unsigned long)(now - lastOutputAt[i]) < OUTPUT_INTERVAL_MS) continue;
    lastOutputAt[i] = now;
    cur[i] += (target[i] > cur[i]) ? 1 : -1;
    servo[i].write(cur[i]);
  }

  // Non-blocking: only re-home on request. No automatic sweeping.
  if (Serial.available()) {
    char c = Serial.read();
    if (c == 'H' || c == 'h') {
      goHome();
    }
  }
}
