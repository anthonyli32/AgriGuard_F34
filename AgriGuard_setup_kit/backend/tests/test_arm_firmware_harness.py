"""Compile and run arm.h with synthetic Arduino/Servo stubs when a host C++ compiler exists."""
import os
import shutil
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SOURCE = os.path.join(HERE, "arm_firmware_harness.cpp")
STUBS = os.path.join(HERE, "firmware_stubs")


class ArmFirmwareHarnessTests(unittest.TestCase):
    def test_synthetic_firmware_motion(self):
        compiler = shutil.which("cl") or shutil.which("g++") or shutil.which("clang++")
        if not compiler:
            self.skipTest("host C++ compiler is not available")
        with tempfile.TemporaryDirectory() as output:
            variants = (
                ("default-deny", (), "default-deny arm harness passed"),
                ("planner-fixture", ("ARM_COMMISSIONING_PLANNER_FIXTURE=1",),
                 "firmware arm harness passed"),
                ("bad-start", ("ARM_TEST_BAD_START=1",),
                 "bad-start arm harness passed"),
            )
            for name, fixture_defines, expected in variants:
                exe = os.path.join(output, name + ".exe")
                if os.path.basename(compiler).lower() in ("cl", "cl.exe"):
                    command = [compiler, "/nologo", "/std:c++14", "/EHsc",
                               "/I" + STUBS]
                    command.extend(["/D" + define for define in fixture_defines])
                    command.extend([SOURCE, "/Fe:" + exe])
                else:
                    command = [compiler, "-std=c++14", "-I", STUBS]
                    command.extend(["-D" + define for define in fixture_defines])
                    command.extend([SOURCE, "-o", exe])
                built = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                       universal_newlines=True)
                self.assertEqual(built.returncode, 0, built.stdout)
                result = subprocess.run([exe], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                        universal_newlines=True)
                self.assertEqual(result.returncode, 0, result.stdout)
                self.assertIn(expected, result.stdout)


if __name__ == "__main__":
    unittest.main()
