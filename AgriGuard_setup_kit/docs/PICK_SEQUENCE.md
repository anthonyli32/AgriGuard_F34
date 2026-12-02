# Pick sequence

Camera is on the gripper. Requested INIT travel-camera destination (not physically validated; single source of truth `ARM_POSE_*` in
`firmware/agriguard_setup/config.h`): base 41, elbow 100, wrist pitch 65, wrist roll 90, gripper 85
(the new gripper servo is CLOSED at 85 and OPEN at 148; the old 60 is invalid).

| Stage | Action | Exit | Abort reasons |
|---|---|---|---|
| CENTER_X | strafe pulses until box centre x is within tol_x for stable_frames | centred | TARGET_LOST, STRAFE_BUDGET |
| LIFT | step through lift_table (elbow + wrist pitch together) until box centre y reaches target_y | aligned or table end | TARGET_LOST, TARGET_BELOW_LOWEST_ARM_POSE |
| APPROACH | forward pulses until box height reaches approach_box_h; re-centre if x drifts | size reached or forward budget | TARGET_LOST, STRAFE_BUDGET |
| TOF_VERIFY | require a valid reading of 20-150 mm | valid reading | TOF_NO_TARGET, TOO_CLOSE |
| CREEP | short forward pulses until ToF <= tof_stop_mm + tol; reading must fall | stop distance | TOF_LOST, TOO_CLOSE, CREEP_BUDGET, TOF_NOT_TRACKING |
| GRASP | gripper open -> close in grip_step_deg steps | close angle reached | - |
| TRANSPORT | basket_poses in order | last pose | CALIBRATION_MISSING |
| RELEASE / RETURN | open gripper, then home_pose | DONE | - |

Design rules: every pulse/arm move counts against a budget when ISSUED; no stage retries on its own;
any abort stops the sequence (the service also sends STOP / GRIP,STOP). Execution is off unless the server
is started with AGRIGUARD_PICK_EXEC=1, and then still runs one step at a time ("Next step").

## Teach by example (replaces guessing)
1. Lift height: hold the dummy where the arm should stop raising; capture a photo, click the detected
   box; press "Teach lift height".
2. Approach size: place the dummy where forward driving should hand over to the ToF (inside ~15 cm);
   capture a photo, click the detected box; press "Teach approach size".
3. Grasp ToF: place the dummy at the perfect grasp position; press "Teach grasp ToF".
Parallax matters: the camera sits above the gripper, so the dummy's image position changes with distance.
That is why each target is taught at its own stage.

## Still to measure (calibration JSON, POST /api/pick/calibration)
lift_table, basket_poses, home_pose, joint limits in gripper.h (G_MIN/G_MAX), the real gripper close angle
for your dummy (130 may stall earlier), then set "confirmed": true. Until then nothing can execute.

## Known gaps
- The detector is integrated: capture a photo, detection runs automatically, and the operator clicks
  a server-issued box. The UI has no freehand drawing, drag or typed-coordinate path.
- Grasp success is not sensed. The gripper holds the close angle only.
- Arm telemetry (ARMPOS) is the commanded angle, not measured.
