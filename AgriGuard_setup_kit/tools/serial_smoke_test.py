#!/usr/bin/env python3
"""READ-ONLY serial check. Sends only PING and INFO. Never sends ARM/MOVE."""
import sys, time
import serial

port = sys.argv[1] if len(sys.argv) > 1 else "/dev/ttyUSB0"
try:
    con = serial.Serial(port, 115200, timeout=0.3)
except Exception as e:
    sys.exit("Cannot open %s: %s\nClose the Arduino Serial Monitor and stop app.py first "
             "(only one process may hold the port)." % (port, e))
time.sleep(2.5)  # Mega resets when the port opens
end = time.time() + 8
last = 0
while time.time() < end:
    if time.time() - last > 0.5:
        con.write(b"PING\nINFO\n"); last = time.time()
    line = con.readline().decode("ascii", "replace").strip()
    if line:
        print(line)
con.close()
print("Expect: READY/INFO,AGRIGUARD_SETUP,1 and ENC,... lines. No wheel movement.")
