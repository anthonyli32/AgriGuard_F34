"""Environmental sensor diagnostic manifest. Read-only; no approval or firmware writes."""

SCHEMA_VERSION = 1


def sensor_status(snapshot=None):
    snapshot = snapshot or {}
    result = {
        "schema_version": SCHEMA_VERSION,
        "monitoring_policy": "optional_unless_a_future_review_adds_an_operation-specific_gate",
        "safety_policy": "hobby_sensors_are_not_certified_fire_or_gas_safety_systems",
        "sensors": [
            {
                "id": "ky026_flame",
                "label": "KY-026 flame",
                "location": "Environmental sensor",
                "pin": "A3",
                "state": "configuration_unverified",
                "reason": "AO terminal, module wiring, calibration, and startup timing are unverified",
                "raw": None,
                "value": None,
                "units": None,
                "sample_age_s": None,
                "last_attempt": "disabled_pin_conflict",
                "calibration": "unknown",
                "temperature_c": None,
                "humidity_percent": None,
            },
            {
                "id": "dht22",
                "label": "DHT22",
                "location": "Environmental sensor",
                "pin": "D24",
                "state": "configuration_unverified",
                "reason": "DATA terminal, module voltage, pull-up, library and sampling timing are unverified",
                "raw": None,
                "value": None,
                "units": None,
                "sample_age_s": None,
                "last_attempt": "disabled_pin_conflict",
                "calibration": "unknown",
                "temperature_c": None,
                "humidity_percent": None,
            },
            {
                "id": "mq2",
                "label": "MQ-2",
                "location": "Environmental sensor",
                "pin": "A6",
                "state": "configuration_unverified",
                "reason": "Module AO/DO topology, supply, warm-up evidence and calibration are unverified",
                "raw": None,
                "value": None,
                "units": "ADC counts",
                "sample_age_s": None,
                "last_attempt": "disabled_configuration_unverified",
                "calibration": "unknown",
            },
            {
                "id": "water_1",
                "label": "Water detector 1",
                "location": "Water zone 1",
                "pin": "D25",
                "state": "configuration_unverified",
                "reason": "Exact XKC-Y21 variant, supply, output topology, polarity, and pull-up are unverified",
                "raw": None,
                "value": None,
                "units": None,
                "sample_age_s": None,
                "last_attempt": "disabled_configuration_unverified",
                "calibration": "unknown",
                "pull_up": "external_pull_up_required_not_verified",
                "water_present": None,
            },
            {
                "id": "water_2",
                "label": "Water detector 2",
                "location": "Water zone 2",
                "pin": "D28",
                "state": "configuration_unverified",
                "reason": "Exact detector model, supply, NPN/output topology, pull-up and polarity are unverified",
                "raw": None,
                "value": None,
                "units": None,
                "sample_age_s": None,
                "last_attempt": "disabled_configuration_unverified",
                "calibration": "unknown",
                "pull_up": "external_pull_up_required_not_verified",
                "water_present": None,
            },
            {
                "id": "soil",
                "label": "Soil moisture",
                "location": "Soil",
                "pin": "A7",
                "state": "configuration_unverified",
                "reason": "Module identity, AO/DO topology, and dry/wet calibration are unverified",
                "raw": None,
                "value": None,
                "units": "ADC counts",
                "sample_age_s": None,
                "last_attempt": "disabled_configuration_unverified",
                "calibration": "unknown",
            },
            {
                "id": "ultrasonic_right",
                "label": "Right ultrasonic",
                "location": "Robot right",
                "pin": "TRIG D29 / ECHO D30",
                "state": "not_implemented",
                "reason": "No bounded nonblocking echo driver; 5 V echo level and module timing unverified",
                "raw": None,
                "value": None,
                "units": "mm",
                "temperature_c": None,
                "humidity_percent": None,
                "sample_age_s": None,
                "last_attempt": "not_implemented",
                "calibration": "unknown",
                "water_present": None,
            },
            {
                "id": "ultrasonic_left",
                "label": "Left ultrasonic",
                "location": "Robot left",
                "pin": "TRIG D32 / ECHO D33",
                "state": "not_implemented",
                "reason": "No bounded nonblocking echo driver; 5 V echo level and module timing unverified",
                "raw": None,
                "value": None,
                "units": "mm",
                "temperature_c": None,
                "humidity_percent": None,
                "sample_age_s": None,
                "last_attempt": "not_implemented",
                "calibration": "unknown",
                "water_present": None,
            },
            {
                "id": "ultrasonic_back",
                "label": "Back ultrasonic",
                "location": "Robot rear",
                "pin": "TRIG D40 / ECHO D41",
                "state": "not_implemented",
                "reason": "No bounded nonblocking echo driver; PG1/PG0 board access and echo voltage unverified",
                "raw": None,
                "value": None,
                "units": "mm",
                "temperature_c": None,
                "humidity_percent": None,
                "sample_age_s": None,
                "last_attempt": "not_implemented",
                "calibration": "unknown",
                "water_present": None,
            },
            {
                "id": "tof_gripper",
                "label": "Gripper ToF",
                "location": "Gripper",
                "pin": "I2C D20/D21; SHUT D48",
                "state": "configuration_unverified",
                "reason": "Integrated driver exists; live sensor presence and current 255-validity behaviour require firmware verification",
                "raw": None,
                "value": None,
                "units": "mm",
                "temperature_c": None,
                "humidity_percent": None,
                "sample_age_s": None,
                "last_attempt": "unknown",
                "calibration": "not_applicable",
                "water_present": None,
            },
            {
                "id": "tof_front",
                "label": "Front ToF",
                "location": "Front",
                "pin": "I2C D20/D21; SHUT D47",
                "state": "configuration_unverified",
                "reason": "Integrated report-only driver exists; live sensor presence and 255 handling require firmware verification",
                "raw": None,
                "value": None,
                "units": "mm",
                "temperature_c": None,
                "humidity_percent": None,
                "sample_age_s": None,
                "last_attempt": "unknown",
                "calibration": "not_applicable",
                "water_present": None,
            },
        ],
        "operational": {
            "driver_configured": False,
            "sample_received": False,
            "sample_valid": False,
            "calibration_available": False,
            "operational_ready": False,
        },
        "arming": {
            "environmental_monitoring_available": False,
            "safety_critical_readiness": False,
        },
        "ultrasonics": [
            {"id": "right", "trig_pin": "D29", "echo_pin": "D30", "state": "not_implemented",
             "reason": "No bounded nonblocking echo driver; 5 V echo level and module timing unverified"},
            {"id": "left", "trig_pin": "D32", "echo_pin": "D33", "state": "not_implemented",
             "reason": "No bounded nonblocking echo driver; 5 V echo level and module timing unverified"},
            {"id": "back", "trig_pin": "D40", "echo_pin": "D41", "state": "not_implemented",
             "reason": "No bounded nonblocking echo driver; PG1/PG0 board and echo voltage unverified"},
        ],
        "relays": [
            {"id": "water", "pin": "D50", "avr": "PB3", "interface": "MISO/SPI",
             "label": "Water relay",
             "polarity_status": "unverified",
             "state": "disabled_spi_and_polarity_unverified",
             "reason": "Actual SPI use, module schematic and trigger polarity are unverified"},
            {"id": "treatment", "pin": "D51", "avr": "PB2", "interface": "MOSI/SPI",
             "label": "Treatment relay",
             "polarity_status": "unverified",
             "state": "disabled_spi_and_polarity_unverified",
             "reason": "Actual SPI use, module schematic and trigger polarity are unverified"},
        ],
    }

    by_id = dict((sensor["id"], sensor) for sensor in result["sensors"])
    env_adc = snapshot.get("env_adc")
    if env_adc:
        for sensor_id, key in (("ky026_flame", "ky026"), ("mq2", "mq2"), ("soil", "soil")):
            sensor = by_id[sensor_id]
            sensor["state"] = "stale" if not env_adc["fresh"] else "sampling"
            sensor["raw"] = env_adc[key]
            sensor["value"] = None
            sensor["valid"] = env_adc["valid"]
            sensor["sample_age_s"] = env_adc["age_s"]
            sensor["last_known"] = not env_adc["fresh"]
            sensor["last_attempt"] = "raw_adc_sampled" if env_adc["valid"] else "invalid"

    water = snapshot.get("water") or {}
    for channel, sensor_id in (("wat1", "water_1"), ("wat2", "water_2")):
        sample = water.get(channel)
        if sample:
            sensor = by_id[sensor_id]
            sensor["state"] = "sampling" if sample["fresh"] else "stale"
            sensor["raw"] = sample["raw"]
            sensor["valid"] = True
            sensor["value"] = None
            sensor["water_present"] = None
            sensor["sample_age_s"] = sample["age_s"]
            sensor["last_known"] = not sample["fresh"]
            sensor["last_attempt"] = "level_sampled"

    gripper_tof = snapshot.get("tof")
    if gripper_tof:
        sensor = by_id["tof_gripper"]
        sensor["state"] = "stale" if not gripper_tof["fresh"] else "sampling"
        sensor["raw"] = gripper_tof["mm"]
        sensor["value"] = None if gripper_tof["status"] == 255 or gripper_tof["mm"] == 255 else gripper_tof["mm"]
        sensor["sample_age_s"] = gripper_tof["age_s"]
        sensor["last_known"] = not gripper_tof["fresh"]
        sensor["last_attempt"] = "invalid" if gripper_tof["status"] == 255 or gripper_tof["mm"] == 255 else "valid"

    front_tof = snapshot.get("tof_front")
    if front_tof:
        sensor = by_id["tof_front"]
        sensor["state"] = "stale" if not front_tof["fresh"] else "sampling"
        sensor["raw"] = front_tof["mm"]
        sensor["value"] = None if front_tof["mm"] == 255 else front_tof["mm"]
        sensor["sample_age_s"] = front_tof["age_s"]
        sensor["last_known"] = not front_tof["fresh"]
        sensor["last_attempt"] = "invalid" if front_tof["mm"] == 255 else "valid"

    if snapshot.get("stale") or not snapshot.get("connected"):
        for sensor in result["sensors"]:
            if sensor["state"] not in ("not_implemented", "configuration_unverified"):
                sensor["state"] = "offline"

    return result
