# Gripper / arm: planned, not enabled

Current state: `ENABLE_GRIPPER 0`. No Servo is attached; `GRIP,*` returns `ERR,GRIPPER_DISABLED`.
`config.h` refuses to build with `ENABLE_GRIPPER 1` until `GRIPPER_CALIBRATED 1`.

Requested INIT travel-camera destination (not physically validated; live values are `ARM_POSE_*` in `config.h` and
`G_MIN`/`G_MAX`/`G_START` in `gripper.h`): servo pins 10, 13, 46, 45, 44
(base, elbow, wrist pitch, wrist roll, gripper) and travel pose 41, 100, 65, 90, 85.
Gripper (new servo): CLOSED 85, OPEN 148. Wrist-pitch limit 69.
Note: Mega SCK is D52, not D13.

## To enable later
1. Power servos from their own regulated supply with common ground; add a physical servo-power switch.
2. Measure safe min/max per joint, one at a time, with the arm unloaded; fill `G_MIN/G_MAX` in `gripper.h`.
3. Decide boot behaviour (current code moves to the home pose at power-up when enabled).
4. Set `GRIPPER_CALIBRATED 1`, upload, test `GRIP,STOP` first, then `GRIP,HOME`, then single joints.
5. The current route set is the pick module, not `/api/gripper/*`: `GET/POST /api/pick/calibration`,
   `POST /api/pick/teach`, `POST /api/pick/evaluate`, `GET /api/pick/state`, `POST /api/pick/start`,
   `POST /api/pick/step` and `POST /api/pick/abort`. They issue `GRIP,JOINT`/`GRIP,STOP` only when
   `AGRIGUARD_PICK_EXEC=1`, the calibration is complete and the firmware reports `GRIP=1`. Keep requiring
   operator confirmation step by step; there is no autonomous gripper loop.
6. Add a gripper-specific current/limit strategy and a pick-up routine only after
   precision-grabbing feasibility is tested separately.
