# Strafe verification (do this before any centring on the floor)

Strafe uses standard mecanum geometry in firmware and is OFF by default.
1. Wheels raised, motor power switch in reach, pumps/arm power disconnected.
2. In config.h set `#define ENABLE_STRAFE 1`, upload, start the app. The dashboard Pick panel
   shows "strafe on". If it says off, CAPS was not received.
3. Arm. Press the panel's Right button (MOVE,R,150).
   Expected wheel travel signs in the Wheel travel card:  LF +, RF -, LR -, RR +
   (LF and RR turn forward, RF and LR turn backward). Press Left: all four signs reverse.
4. If the pattern is different (for example all four the same sign, or only two wheels move), STOP.
   The rollers or wheel order differ from the assumption; do not continue and tell me the signs.
5. Only if step 3 matches: put the robot on the floor with clear space and press Right once.
   It should slide toward ITS right. If it goes left, negate the strafe in firmware (applyStrafe),
   do not use calibration strafe_sign for this (that one is for image direction).
6. Repeat each direction 5 times and note the distance per 150 ms pulse and any rotation. Mecanum
   strafing slips; the camera loop only works if pulses are small and repeatable.
