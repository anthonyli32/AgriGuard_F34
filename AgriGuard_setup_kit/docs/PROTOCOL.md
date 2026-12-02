# Serial protocol (115200, newline-terminated)

| Host sends | Firmware replies | Notes |
|---|---|---|
| `PING` | `ACK,PING` | Heartbeat; app sends every 0.4 s. Must be <1.5 s old to ARM/MOVE. |
| `INFO` | `INFO,AGRIGUARD_SETUP,1` | App refuses motion until this matches. |
| `ARM` | `ACK,ARM` or `ERR,ARM_DENIED,LATCHED|STALE` | |
| `MOVE,F` / `MOVE,B` [`,ms`] | `ACK,MOVE,F` ... `DONE,MOVE` | Fixed PWM 130; 50-250 ms (default 250). One pulse at a time. Errors: `ERR,MOVE_DENIED,BAD_ARGS|BAD_MS|LATCHED|NOT_ARMED|BUSY|STALE` |
| `STOP` | `STOPPED,USER` | Wheels off, disarm, **latch**. |
| `RESET` | `ACK,RESET` | Clears latch; does not arm or move. |
| `WATER,...` | `ERR,SETUP_MODE` | Water pump disabled in this build. |
| `TREAT,...` | `ERR,TREAT_DENIED,NOT_CONFIGURED` | Treatment relay unconfigured; D29 is right ultrasonic TRIG. |
| `GRIP,...` | `ERR,GRIPPER_DISABLED` | See GRIPPER_PLAN.md. |
| anything else | `ERR,UNSUPPORTED` | Empty lines included. |
| line over 47 chars | `ERR,LINE_TOO_LONG` | The whole line is discarded, not truncated. |

Unsolicited: `READY,AGRIGUARD_SETUP,1` at boot, `ENC,<LF>,<RF>,<LR>,<RR>` every 200 ms
| `WAT1,<raw>,<valid>,UNKNOWN` | Raw water-detector-1 input | `raw=0|1`, valid=sample received; presence is never inferred |
| `WAT2,<raw>,<valid>,UNKNOWN` | Raw water-detector-2 input | `raw=0|1`, valid=sample received; presence is never inferred |
| `ENV,<ky026>,<mq2>,<soil>,<valid>` | Raw ADC values | 0–1023; values are uncalibrated and valid is a sampling flag |
(raw counts), `STOPPED,HEARTBEAT_TIMEOUT` if the heartbeat stops while armed/moving.

`ACK,MOVE` means the command was accepted, not that wheels turned. Encoder counts keep
changing briefly after `DONE,MOVE` while the wheels coast.
