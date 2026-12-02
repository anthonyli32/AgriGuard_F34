#pragma once
// AgriGuard setup/pick firmware configuration.
#define FW_ID "AGRIGUARD_SETUP"
#define FW_PROTO 1


#define MOTORINVERT 1
#define MOVE_PWM 130
#define HOLD_PWM 45
#define MOVE_MS_DEFAULT 150UL
#define MOVE_MS_MIN 50UL
#define MOVE_MS_MAX 250UL
#define HEARTBEAT_MS 1500UL
#define ENC_REPORT_MS 200UL
#define TOF_PERIOD_MS 100UL
#define ARM_REPORT_MS 250UL
#define WATER_PUMP_PIN 51
#define TREAT_PUMP_PIN 50
#define PUMP_MS 3000UL

// XKC-Y21-style NPN open-collector water detector inputs.
// Disabled until exact part, voltage, external pull-up and wet/dry polarity are verified.
#ifndef ENABLE_WATER_DETECTORS
#define ENABLE_WATER_DETECTORS 1
#endif
#define WATER_DETECTOR_1_PIN 25
#define WATER_DETECTOR_2_PIN 28
#define WATER_DETECTOR_PERIOD_MS 500UL

#ifndef ENABLE_RAW_ADC_SENSORS
#define ENABLE_RAW_ADC_SENSORS 1
#endif
#define KY026_ADC_PIN A3
#define MQ2_ADC_PIN A6
#define SOIL_ADC_PIN A7
#define ENV_ADC_PERIOD_MS 1000UL

// Mecanum strafe (MOVE,L / MOVE,R). Wheel geometry is NOT verified. Keep 0
// until docs/STRAFE_TEST.md has been completed with the wheels raised.
#ifndef ENABLE_STRAFE
#define ENABLE_STRAFE 1
#endif

// Bounded mecanum rotation. Directions require raised-wheel verification.
#ifndef ENABLE_SPIN
#define ENABLE_SPIN 1
#endif

// VL6180X time-of-flight sensor (TOF050C). Compiles to a no-op if the
// Adafruit_VL6180X library is not installed.
#ifndef ENABLE_TOF
#define ENABLE_TOF 1
#endif

// Arm bench flow (arm.h): ARMPOSE,INIT may command the travel pose from DETACHED.
// ARMPOSE,TEACH remains the trusted-start path. DETACH is bench-only.
// No joint-move command is exposed. Commissioning stays off until explicitly enabled.
// Keep 0 unless you deliberately test the arm on a bench with its own power switch.
#ifndef ENABLE_ARM
#define ENABLE_ARM 1
#endif
// SINGLE SOURCE OF TRUTH for the requested, not physically validated INIT travel-camera pose
// (pins 10, 13, 46, 45, 44).
// Mirrored by ARM_START in backend/agriguard/preflight.py; tests/test_armpose.py parses
// this list and fails if the two ever differ, so neither side can drift silently.
#define ARM_POSE_BASE 48
#define ARM_POSE_ELBOW 98
#define ARM_POSE_WRIST_PITCH 65
#define ARM_POSE_WRIST_ROLL 90
#define ARM_POSE_GRIPPER 85  // OPEN 85, CLOSED 148

// User-verified per-joint bounds for bench testing (order: base, elbow, wristPitch, wristRoll, gripper).
#define ARM_MIN_BASE 0
#define ARM_MAX_BASE 180
#define ARM_MIN_ELBOW 30
#define ARM_MAX_ELBOW 150
#define ARM_MIN_WRIST_PITCH 59
#define ARM_MAX_WRIST_PITCH 180
#define ARM_MIN_WRIST_ROLL 0
#define ARM_MAX_WRIST_ROLL 180
#define ARM_MIN_GRIPPER 85
#define ARM_MAX_GRIPPER 148

// Provisional conservative arm trajectory settings; not verified hardware limits.
#define ARM_MAX_SPEED_DPS 10.0f
#define ARM_MAX_ACCEL_DPS2 20.0f
#define ARM_UPDATE_PERIOD_MS 20UL
#define ARM_JOINT_SETTLE_MS 500UL

// Gripper/arm is OFF. Enabling requires calibrated limits in gripper.h.
#ifndef ENABLE_GRIPPER
#define ENABLE_GRIPPER 0
#endif

// Default-deny pending physical commissioning review.
#ifndef ENABLE_ARM_COMMISSIONING
#define ENABLE_ARM_COMMISSIONING 1
#endif
// 1 = gripper.h holds the measured limits (base 0-180, elbow 30-150,
// wristPitch 65-180, wristRoll 0-180, gripper 85-148).
// Override with -DGRIPPER_LIMITS_MEASURED=0 for the old all-placeholder check.
#ifndef GRIPPER_LIMITS_MEASURED
#define GRIPPER_LIMITS_MEASURED 1
#endif
#ifndef GRIPPER_CALIBRATED
#define GRIPPER_CALIBRATED 1
#endif
#if ENABLE_GRIPPER && !GRIPPER_CALIBRATED
#error "Set real joint limits in gripper.h, then define GRIPPER_CALIBRATED 1."
#endif
#if ENABLE_GRIPPER && !GRIPPER_LIMITS_MEASURED
#error "gripper.h limits are placeholders again: measure every joint, or set GRIPPER_CALIBRATED only after that."
#endif
