# Protocol additions (host -> Arduino)
`CAPS` -> `CAPS,STRAFE=<0|1>,TOF=<0|1>,GRIP=<0|1>`
`MOVE,<F|B|L|R>[,<50-250>]`  L/R only when STRAFE=1 -> `ACK,MOVE,<dir>` ... `DONE,MOVE`; denial reason `NOT_ENABLED` for L/R when disabled
`GRIP,STOP | GRIP,HOME | GRIP,JOINT,<0-4>,<deg>`  only when GRIP=1 and armed/not latched/not moving
Arduino -> host
`TOF,<mm>,<status>`  status 0 valid, 255 timeout, other = ST error code (10 Hz)
`ARMPOS,<j0>,<j1>,<j2>,<j3>,<j4>`  commanded joint angles (4 Hz, only when GRIP=1)
