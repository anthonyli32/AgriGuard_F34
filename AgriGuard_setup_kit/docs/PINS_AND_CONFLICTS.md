# Pins used by agriguard_setup.ino

Wheel order LF, RF, LR, RR (A, B, C, D on the Moebius board).

| Wheel | PWM | DIR1 | DIR2 | Enc A (interrupt) | Enc B |
|---|---|---|---|---|---|
| LF | 12 | 34 | 35 | 18 | 31 |
| RF | 8 | 37 | 36 | 19 | 38 |
| LR | 9 | 43 | 42 | 3 | 49 |
| RR | 5 | A4 | A5 | 2 | A1 |

D28 is water detector 2 output and must not be configured as a relay.
D29 is right ultrasonic TRIG and must not be configured as a treatment relay.
D30 is right ultrasonic ECHO.
D32/D33 are left ultrasonic TRIG/ECHO.
D40/D41 are back ultrasonic TRIG/ECHO.
D50/D51 are candidate physical relay assignments but relay hardware support
is disabled pending SPI and trigger-polarity verification.

Raw ADC sampling is configured for KY-026 A3, MQ-2 A6 and soil A7.
Water detector D25/D28 sampling is disabled by default; if enabled,
it uses INPUT_PULLUP provisionally for the open-collector interface,
not an arbitrary external pull-up. Wet/dry polarity remains unknown.

## Conflicts to resolve physically
1. **A1** is RR encoder B. The old sensor sketch also reads the flame sensor on A1.
   The setup firmware does not read sensors. Before reconnecting sensors, move the flame
   signal to a free analog pin and update the sensor code.
2. **A4/A5 = RR motor DIR** on this board; if an I2C OLED is used it is on D20/D21 (SDA/SCL), not A4/A5 (Mega).
3. **D18/D19** are Serial1 pins and are used here as encoder inputs: do not use Serial1.
4. Old sensor sketch used `while(true)` on OLED failure; do not merge it unchanged.
5. DHT22 on D24, MQ-2 on A0 are untouched by this build (not read).

## Not verified on hardware
Rotation and strafe directions, mecanum position tracking, the CSI capture pipeline,
and every Flask route (see README, "What was and was not tested").
