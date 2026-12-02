"""Environmental sensor diagnostics tests. No hardware or firmware writes."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from agriguard.sensors import sensor_status
from agriguard.protocol import parse_line
from agriguard.link import ArduinoLink


class EnvironmentalSensorStatusTests(unittest.TestCase):
    def test_all_proposed_sensors_start_disabled_or_unverified(self):
        status = sensor_status()
        by_id = dict((sensor["id"], sensor) for sensor in status["sensors"])
        self.assertEqual(set(by_id), set((
            "ky026_flame", "dht22", "mq2", "water_1", "water_2", "soil",
            "ultrasonic_right", "ultrasonic_left", "ultrasonic_back",
            "tof_gripper", "tof_front",
        )))
        for sensor in status["sensors"]:
            self.assertIsNone(sensor["raw"])
            self.assertIsNone(sensor["value"])
            self.assertIsNone(sensor["sample_age_s"])
            self.assertIn(sensor["state"], ("disabled_pin_conflict",
                                            "configuration_unverified",
                                            "not_implemented"))
        self.assertFalse(status["operational"]["operational_ready"])
        self.assertFalse(status["arming"]["safety_critical_readiness"])
        ids = set(sensor["id"] for sensor in status["sensors"])
        self.assertEqual(ids, set((
            "ky026_flame", "dht22", "mq2", "water_1", "water_2", "soil",
            "ultrasonic_right", "ultrasonic_left", "ultrasonic_back",
            "tof_gripper", "tof_front",
        )))

    def test_known_pin_conflicts_are_explicit(self):
        status = sensor_status()
        by_id = dict((sensor["id"], sensor) for sensor in status["sensors"])
        self.assertEqual(by_id["ky026_flame"]["pin"], "A3")
        self.assertEqual(by_id["dht22"]["pin"], "D24")
        self.assertEqual(by_id["mq2"]["pin"], "A6")
        self.assertEqual(by_id["soil"]["pin"], "A7")
        self.assertEqual(by_id["water_1"]["pin"], "D25")
        self.assertEqual(by_id["water_2"]["pin"], "D28")
        self.assertIn("D28", by_id["water_2"]["pin"])

    def test_unknown_polarity_and_calibration_remain_unknown(self):
        status = sensor_status()
        by_id = dict((sensor["id"], sensor) for sensor in status["sensors"])
        self.assertIn("polarity", by_id["water_1"]["reason"])
        self.assertIn("dry/wet calibration", by_id["soil"]["reason"])
        self.assertIn("warm-up", by_id["mq2"]["reason"])
        self.assertEqual(by_id["soil"]["calibration"], "unknown")

    def test_physical_ultrasonic_and_relay_reservations_are_reported(self):
        status = sensor_status()
        ultrasonics = dict((item["id"], item) for item in status["ultrasonics"])
        relays = dict((item["id"], item) for item in status["relays"])
        self.assertEqual(ultrasonics["right"]["trig_pin"], "D29")
        self.assertEqual(ultrasonics["right"]["echo_pin"], "D30")
        self.assertEqual(ultrasonics["left"]["trig_pin"], "D32")
        self.assertEqual(ultrasonics["left"]["echo_pin"], "D33")
        self.assertEqual(ultrasonics["back"]["trig_pin"], "D40")
        self.assertEqual(ultrasonics["back"]["echo_pin"], "D41")
        self.assertEqual(relays["water"]["pin"], "D50")
        self.assertEqual(relays["treatment"]["pin"], "D51")
        self.assertIn("SPI", relays["water"]["interface"])

    def test_water_telemetry_is_raw_and_never_infers_presence(self):
        valid = parse_line("WAT1,1,1,UNKNOWN")
        self.assertEqual(valid, {
            "type": "water",
            "channel": "wat1",
            "raw": 1,
            "valid": True,
            "water_present": None,
        })
        for line in ("WAT1", "WAT1,2,1,UNKNOWN",
                     "WAT2,x,1,UNKNOWN", "WAT2,0,2,UNKNOWN",
                     "WAT2,0,1,WET"):
            self.assertEqual(parse_line(line)["type"], "invalid")

    def test_d25_d28_use_no_internal_pullup_and_remain_disabled(self):
        root = os.path.join(os.path.dirname(__file__), "..", "..")
        with open(os.path.join(root, "firmware", "agriguard_setup", "config.h"), "r") as source:
            config = source.read()
        with open(os.path.join(root, "firmware", "agriguard_setup", "water_sensors.h"), "r") as source:
            water = source.read()
        with open(os.path.join(root, "firmware", "agriguard_setup", "agriguard_setup.ino"), "r") as source:
            ino = source.read()
        self.assertIn("#define ENABLE_WATER_DETECTORS 0", config)
        self.assertIn("#define WATER_DETECTOR_1_PIN 25", config)
        self.assertIn("#define WATER_DETECTOR_2_PIN 28", config)
        self.assertIn("pinMode(WATER_DETECTOR_1_PIN, INPUT_PULLUP)", water)
        self.assertIn("pinMode(WATER_DETECTOR_2_PIN, INPUT_PULLUP)", water)
        self.assertIn("waterSensorsInit()", ino)
        self.assertIn("waterSensorsUpdate(now)", ino)

    def test_dht_presents_separate_unknown_temperature_and_humidity(self):
        status = sensor_status()
        dht = dict((sensor["id"], sensor) for sensor in status["sensors"])["dht22"]
        self.assertIn("temperature_c", dht)
        self.assertIn("humidity_percent", dht)
        self.assertIsNone(dht["temperature_c"])
        self.assertIsNone(dht["humidity_percent"])

    def test_reset_and_disconnect_invalidate_sensor_samples(self):
        link = ArduinoLink("NOPORT")
        link.handle_line("WAT1,1,1,UNKNOWN")
        link.handle_line("ENV,0,512,1023,1")
        self.assertIsNotNone(link.snapshot()["water"]["wat1"])
        self.assertIsNotNone(link.snapshot()["env_adc"])
        link._reset_session()
        self.assertIsNone(link.snapshot()["water"]["wat1"])
        self.assertIsNone(link.snapshot()["env_adc"])

    def test_unavailable_tof_and_water_never_become_zero_or_clear(self):
        snapshot = {
            "connected": True,
            "stale": False,
            "tof": {"mm": 255, "status": 255, "age_s": 0.2, "fresh": True},
            "tof_front": {"mm": 255, "age_s": 0.2, "fresh": True},
            "water": {
                "wat1": {"raw": 0, "valid": True, "water_present": None,
                          "age_s": 0.5, "fresh": True},
            },
        }
        status = sensor_status(snapshot)
        by_id = dict((sensor["id"], sensor) for sensor in status["sensors"])
        self.assertIsNone(by_id["tof_gripper"]["value"])
        self.assertIsNone(by_id["tof_front"]["value"])
        self.assertIsNone(by_id["water_1"]["water_present"])
        self.assertEqual(by_id["water_1"]["raw"], 0)

    def test_dashboard_card_has_bounded_sensor_refresh_and_no_motion_actions(self):
        html_path = os.path.join(os.path.dirname(__file__), "..", "static", "index.html")
        with open(html_path, "r", encoding="utf-8") as source:
            html = source.read()
        self.assertIn("Environmental Sensor Diagnostics", html)
        self.assertIn("/api/sensors/status", html)
        self.assertIn("sensorRefreshPending", html)
        self.assertIn("setInterval(refreshSensorDiagnostics,3000)", html)
        self.assertNotIn("sensorRefreshPending=true\" method=\"POST", html)

    def test_physical_map_contains_all_eleven_sensor_entries(self):
        status = sensor_status()
        by_id = dict((sensor["id"], sensor) for sensor in status["sensors"])
        self.assertEqual(len(status["sensors"]), 11)
        expected_pins = {
            "ky026_flame": "A3",
            "dht22": "D24",
            "mq2": "A6",
            "water_1": "D25",
            "water_2": "D28",
            "soil": "A7",
        }
        for sensor_id, pin in expected_pins.items():
            self.assertEqual(by_id[sensor_id]["pin"], pin)
        self.assertIn("D29", by_id["ultrasonic_right"]["pin"])
        self.assertIn("D30", by_id["ultrasonic_right"]["pin"])
        self.assertIn("D32", by_id["ultrasonic_left"]["pin"])
        self.assertIn("D33", by_id["ultrasonic_left"]["pin"])
        self.assertIn("D40", by_id["ultrasonic_back"]["pin"])
        self.assertIn("D41", by_id["ultrasonic_back"]["pin"])

    def test_env_adc_parser_accepts_zero_and_rejects_malformed_values(self):
        valid = parse_line("ENV,0,512,1023,1")
        self.assertEqual(valid["ky026"], 0)
        self.assertEqual(valid["mq2"], 512)
        self.assertEqual(valid["soil"], 1023)
        self.assertTrue(valid["valid"])
        for line in ("ENV,0,1", "ENV,-1,0,0,1",
                     "ENV,0,1024,0,1", "ENV,0,1,2,2"):
            self.assertEqual(parse_line(line)["type"], "invalid")

    def test_raw_adc_status_never_invents_calibrated_values(self):
        snapshot = {
            "connected": True,
            "stale": False,
            "env_adc": {
                "ky026": 0,
                "mq2": 512,
                "soil": 1023,
                "valid": True,
                "age_s": 0.2,
                "fresh": True,
            },
        }
        status = sensor_status(snapshot)
        by_id = dict((sensor["id"], sensor) for sensor in status["sensors"])
        self.assertEqual(by_id["ky026_flame"]["raw"], 0)
        self.assertIsNone(by_id["ky026_flame"]["value"])
        self.assertEqual(by_id["mq2"]["raw"], 512)
        self.assertIsNone(by_id["mq2"]["value"])
        self.assertEqual(by_id["soil"]["raw"], 1023)
        self.assertIsNone(by_id["soil"]["value"])


if __name__ == "__main__":
    unittest.main()
