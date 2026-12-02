# TOF050C (VL6180X) notes

- Chip: VL6180X. Listings call it "50 cm" but ST specifies about 20-200 mm at 1 mm resolution.
  Anything beyond ~20 cm needs scaling and curve fitting, which this kit does NOT do.
  Consequence: the ToF only helps in the final approach (inside ~20 cm). Stages before that use the camera.
- Readings below ~20 mm are unreliable; the sequence treats them as TOO_CLOSE and aborts.
- I2C address 0x29. Mega pins: SDA = D20, SCL = D21 (not A4/A5).
- Power: use the Mega 3.3 V pin. Some listings say the module must NOT see 5 V. Check your module:
  if it has an onboard level shifter and regulator it tolerates 5 V, otherwise 3.3 V only.
  The AVR Wire library enables internal pull-ups to 5 V on SDA/SCL, which can stress a 3.3 V sensor
  on a board without level shifting. When in doubt, use an I2C level shifter.
- XSHUT: tie to the supply (or leave if the module pulls it up). GPIO1 is unused.
- Library: Adafruit VL6180X (install via Library Manager). Without it the firmware still builds and reports TOF=0.

## Mounting check (do this before trusting any ToF number)
Your ToF sits slightly ABOVE the camera, which is above the gripper centre. Close up, its beam can pass
over the top of a small strawberry and read the background. Test:
1. Put the dummy at the exact grasp position. Read the ToF in the dashboard panel.
2. Move the dummy away/closer by 2 cm steps. The reading must follow it. If it stays constant,
   the beam is missing the fruit: tilt the sensor down or lower it.
3. Only then use "Teach grasp ToF".
