"""Offline arm calibration draft UI tests; Node is used for the dashboard logic."""
import os
import shutil
import subprocess
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SOURCE = os.path.join(HERE, "..", "static", "arm_calibration.js")
NODE_TEST = r"""
const assert = require("assert");
const fs = require("fs");
const vm = require("vm");
const source = fs.readFileSync(process.argv[1], "utf8");
const context = {window: {}};
vm.runInNewContext(source, context);
const ui = context.window.AgriGuardArmCalibration;
const requested = Array.from(ui.requestedDestination);
assert.deepStrictEqual(requested, [48, 98, 65, 90, 85]);

const draft = ui.createDraftState();
assert.deepStrictEqual(Array.from(draft.joints, function (j) { return j.angle; }), requested);
assert.strictEqual(ui.setDraftAngle(draft, 0, "42").valid, true);
assert.strictEqual(draft.joints[0].angle, 42);
assert.strictEqual(ui.setDraftAngle(draft, 0, "181").valid, false);
assert.strictEqual(draft.joints[0].angleValid, false);
assert.strictEqual(ui.validateLimits("", "").status, "missing");
assert.strictEqual(ui.validateLimits("10", "").status, "incomplete");
assert.strictEqual(ui.validateLimits("100", "99").status, "invalid");
assert.strictEqual(ui.validateLimits("10.5", "20").status, "invalid");
assert.strictEqual(ui.validateLimits("20", "20").status, "invalid");
const validNotes = ui.validateLimits("20", "40");
assert.strictEqual(validNotes.status, "format_valid_unapproved");
assert.strictEqual(validNotes.approved, false);
ui.setProposedLimit(draft, 2, "min", "60");
const wristNotes = ui.setProposedLimit(draft, 2, "max", "70");
assert.strictEqual(wristNotes.valid, true);
assert.strictEqual(wristNotes.approved, false);

function element(id) {
  return {
    id: id,
    value: "",
    textContent: "",
    innerHTML: "",
    disabled: false,
    className: "",
    listeners: {},
    children: [],
    addEventListener: function (name, fn) { this.listeners[name] = fn; },
    appendChild: function (child) { this.children.push(child); },
    click: function () {}
  };
}
const elements = {};
const doc = {
  getElementById: function (id) {
    if (!elements[id]) elements[id] = element(id);
    return elements[id];
  },
  createElement: function (tag) { return element(tag); }
};
const requests = [];
const replies = {
  "/api/status": {
    connected: true, firmware_verified: true, stale: false, caps: {ARM: 1},
    arm: {state: "DETACHED", angles: null}, arm_age_s: 0, arm_fresh: true,
    latched: false, moving: false, travel: {job: null}
  },
  "/api/arm/commissioning/status": {
    schema_version: 1,
    flags: {arm_bench: true, first_attachment: false, calibration_motion: false},
    blockers: ["approved_per_joint_bounds_missing"]
  },
  "/api/pick/state": {stage: "IDLE"},
  "/api/travel/dryrun/status": {state: "IDLE", worker_state: "STOPPED"}
};
function api(url, options) {
  const method = options && options.method ? options.method : "GET";
  requests.push({url: url, method: method});
  assert.strictEqual(method, "GET", "draft UI must not send motion/API writes");
  return Promise.resolve({ok: true, data: replies[url]});
}

(async function () {
  const controller = ui.init(doc, api, function () {});
  await controller.refresh();
  const state = controller.state();
  assert.strictEqual(elements["arm-cal-apply"].disabled, true);
  assert.strictEqual(elements["arm-cal-commanded-0"].textContent, "unknown");
  assert.strictEqual(elements["arm-cal-trust"].textContent,
    "Not reported by firmware; unknown");
  assert.strictEqual(elements["arm-cal-gates"].textContent,
    "bench=on · firstAttach=off · calibration=off");
  assert(elements["arm-cal-blockers"].children.some(function (item) {
    return item.textContent.indexOf("DETACHED position is unknown") >= 0;
  }));
  const callsBeforeEdit = requests.length;
  elements["arm-calibration-panel"].listeners.input({
    target: {dataset: {calRole: "draft-angle", jointIndex: "0"}, value: "42"}
  });
  assert.strictEqual(state.joints[0].angle, 42);
  elements["arm-calibration-panel"].listeners.click({
    target: {dataset: {calNudge: "1", jointIndex: "0"}}
  });
  assert.strictEqual(state.joints[0].angle, 43);
  assert.strictEqual(requests.length, callsBeforeEdit);
  assert(requests.every(function (call) { return call.method === "GET"; }));

  const record = controller.exportRecord();
  assert.deepStrictEqual(Array.from(record.requested_travel_camera_destination.angles), requested);
  assert.strictEqual(record.candidate_travel_pose.angles[0], 43);
  assert.strictEqual(record.requested_travel_camera_destination.validation_status,
    "unvalidated_configuration_not_physical_validation");
  assert.strictEqual(record.joints[0].commanded_angle_deg, null);
  assert.strictEqual(record.joints[0].joint_id, "base");
  assert.strictEqual(record.joints[0].calibration_status, "unknown");
  assert.strictEqual(record.joints[0].approved_limits_deg, null);
  assert.strictEqual(record.joints[0].proposed_limits_deg.approved, false);
  assert.strictEqual(record.joints[0].proposed_limits_deg.min, null);
  assert.strictEqual(record.joints[0].proposed_limits_deg.max, null);
  assert.strictEqual(record.joints[2].legacy_grip_limits_deg.min, 65);
  assert.strictEqual(record.joints[2].legacy_grip_limits_deg.max, 65);
  elements["arm-calibration-panel"].listeners.input({
    target: {dataset: {calRole: "limit-min", jointIndex: "0"}, value: "30"}
  });
  elements["arm-calibration-panel"].listeners.input({
    target: {dataset: {calRole: "limit-max", jointIndex: "0"}, value: "50"}
  });
  const notedRecord = controller.exportRecord();
  assert.strictEqual(notedRecord.joints[0].proposed_limits_deg.validation_status,
    "format_valid_unapproved");
  assert.strictEqual(notedRecord.joints[0].proposed_limits_deg.approved, false);
  elements["arm-cal-reset"].listeners.click();
  assert.strictEqual(controller.state().joints[0].angle, 48);
  assert.strictEqual(controller.state().joints[0].proposedMinRaw, "");
  assert.strictEqual(requests.length, callsBeforeEdit);

  const busyStatus = Object.assign({}, replies["/api/status"], {
    moving: true, latched: true, travel: {job: {state: "RUNNING"}}
  });
  const busyBlockers = ui.getBlockers(busyStatus, {stage: "APPROACH"},
    {state: "RUNNING", worker_state: "RUNNING"});
  assert(busyBlockers.some(function (item) { return item.indexOf("STOP latch") >= 0; }));
  assert(busyBlockers.some(function (item) { return item.indexOf("Auto-travel session") >= 0; }));
  assert(busyBlockers.some(function (item) { return item.indexOf("Pick session") >= 0; }));
  assert(busyBlockers.some(function (item) { return item.indexOf("observation session") >= 0; }));
  const unknownBlockers = ui.getBlockers(
    Object.assign({}, replies["/api/status"], {travel: {job: {state: "UNKNOWN"}}}),
    {}, {state: "UNKNOWN", worker_state: "UNKNOWN"});
  assert(unknownBlockers.some(function (item) { return item.indexOf("state is unknown") >= 0; }));
  process.stdout.write("offline arm calibration UI tests passed\n");
})().catch(function (error) {
  console.error(error.stack || error);
  process.exitCode = 1;
});
"""


class ArmCalibrationUiTests(unittest.TestCase):
    def test_offline_draft_workflow_is_non_moving_and_fails_closed(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js is not available")
        result = subprocess.run(
            [node, "-e", NODE_TEST, SOURCE],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            universal_newlines=True,
        )
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("offline arm calibration UI tests passed", result.stdout)


if __name__ == "__main__":
    unittest.main()
