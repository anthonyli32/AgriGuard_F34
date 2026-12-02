(function (root) {
  "use strict";

  var JOINTS = [
    {index: 0, name: "base", pin: 10, target: 48, legacyMin: 48, legacyMax: 48},
    {index: 1, name: "elbow", pin: 13, target: 98, legacyMin: 98, legacyMax: 98},
    {index: 2, name: "wristPitch", pin: 46, target: 65, legacyMin: 65, legacyMax: 65},
    {index: 3, name: "wristRoll", pin: 45, target: 90, legacyMin: 90, legacyMax: 90},
    {index: 4, name: "gripper", pin: 44, target: 85, legacyMin: 85, legacyMax: 148}
  ];
  var REQUESTED_DESTINATION = [48, 98, 65, 90, 85];

  function parseDraftAngle(value) {
    var text = String(value).trim();
    if (!/^\d+$/.test(text)) return null;
    var angle = Number(text);
    if (!isFinite(angle) || Math.floor(angle) !== angle || angle < 0 || angle > 180) return null;
    return angle;
  }

  function validateLimits(minValue, maxValue) {
    var minEmpty = String(minValue).trim() === "";
    var maxEmpty = String(maxValue).trim() === "";
    if (minEmpty && maxEmpty) {
      return {valid: false, approved: false, status: "missing", message: "Missing; not approved"};
    }
    if (minEmpty || maxEmpty) {
      return {valid: false, approved: false, status: "incomplete", message: "Both MIN and MAX notes are required"};
    }
    var min = parseDraftAngle(minValue);
    var max = parseDraftAngle(maxValue);
    if (min === null || max === null) {
      return {valid: false, approved: false, status: "invalid", message: "Use integer degree notes from 0 to 180"};
    }
    if (min >= max) {
      return {valid: false, approved: false, status: "invalid", message: "Invalid range: MIN must be less than MAX; values were not reordered"};
    }
    return {
      valid: true,
      approved: false,
      status: "format_valid_unapproved",
      message: "Format valid; still unvalidated and unapproved",
      min: min,
      max: max
    };
  }

  function createDraftState() {
    return {
      joints: JOINTS.map(function (joint) {
        return {
          angle: joint.target,
          angleRaw: String(joint.target),
          angleValid: true,
          proposedMinRaw: "",
          proposedMaxRaw: ""
        };
      }),
      status: null,
          commissioning: null,
      pick: null,
      observation: null,
      statusErrors: []
    };
  }

  function setDraftAngle(state, index, value) {
    var row = state.joints[index];
    if (!row) return {valid: false, message: "Unknown joint"};
    row.angleRaw = String(value);
    var angle = parseDraftAngle(value);
    row.angleValid = angle !== null;
    if (row.angleValid) row.angle = angle;
    return {
      valid: row.angleValid,
      angle: row.angleValid ? row.angle : null,
      message: row.angleValid ? "" : "Draft angle must be an integer from 0 to 180 (format only)"
    };
  }

  function setProposedLimit(state, index, side, value) {
    var row = state.joints[index];
    if (!row || (side !== "min" && side !== "max")) {
      return {valid: false, approved: false, status: "invalid", message: "Unknown limit note"};
    }
    if (side === "min") row.proposedMinRaw = String(value);
    else row.proposedMaxRaw = String(value);
    return validateLimits(row.proposedMinRaw, row.proposedMaxRaw);
  }

  function getBlockers(status, pick, observation) {
    var blockers = [
      "Dedicated backend calibration flag/API and firmware calibration capability are not implemented.",
      "No approved general per-joint limits exist; legacy GRIP bands are disabled and are not an approved envelope.",
      "Requested elbow 100 conflicts with legacy 103-103; wristPitch legacy 69-65 is invalid.",
      "Firmware does not report explicit position trust; ARMPOS values are commanded angles, not feedback.",
      "No bounded calibration lease/command ownership, correlated jog acknowledgement, or stale-command invalidation exists.",
      "No explicit mutual exclusion coordinates calibration with travel, pick, and observation sessions."
    ];
    var arm = status && status.arm;
    var caps = status && status.caps;
    var travelJob = status && status.travel && status.travel.job;
    var pickStage = pick && pick.stage;
    var observationState = observation && observation.state;

    if (!status) blockers.push("Backend status is unavailable.");
    else {
      if (!status.connected) blockers.push("Backend serial link is disconnected.");
      if (status.stale) blockers.push("Backend serial telemetry is stale.");
      if (!caps || caps.ARM !== 1) blockers.push("Firmware CAPS does not confirm ARM=1.");
      if (!arm) blockers.push("Arm state/commanded-angle telemetry is unavailable.");
      else if (arm.state === "DETACHED") blockers.push("DETACHED position is unknown; attachment and jogging are prohibited.");
      if (!status.arm_fresh) blockers.push("Arm telemetry is missing or stale.");
      if (status.latched) blockers.push("STOP latch is set.");
      if (status.moving || (arm && arm.state === "MOVING")) blockers.push("Chassis pulse or INIT trajectory is active.");
      if (!status.travel || typeof status.travel !== "object") {
        blockers.push("Auto-travel status is unavailable.");
      } else if (travelJob && ["ARRIVED", "ABORTED", "FAILED"].indexOf(travelJob.state) < 0) {
        blockers.push("Auto-travel session is active or its state is unknown.");
      }
    }
    if (!pick) blockers.push("Pick-session status is unavailable.");
    else if (typeof pickStage !== "string") blockers.push("Pick-session state is unknown.");
    else if (["IDLE", "DONE", "ABORTED"].indexOf(pickStage) < 0) {
      blockers.push("Pick session is active: " + pickStage + ".");
    }
    if (!observation) blockers.push("Observation-session status is unavailable.");
    else if (typeof observationState !== "string" ||
        ["IDLE", "STOPPED"].indexOf(observationState) < 0 ||
        observation.worker_state !== "STOPPED") {
      blockers.push("Auto-travel observation session is active or its state is unknown.");
    }
    return blockers.filter(function (item, index) {
      return blockers.indexOf(item) === index;
    });
  }

  function buildExport(state) {
    var telemetry = state.status;
    var arm = telemetry && telemetry.arm;
    var reported = arm && Array.isArray(arm.angles) ? arm.angles : null;
    var records = JOINTS.map(function (joint, index) {
      var draft = state.joints[index];
      var limits = validateLimits(draft.proposedMinRaw, draft.proposedMaxRaw);
      var commanded = reported && Number.isInteger(reported[index]) ? reported[index] : null;
      return {
        joint_index: joint.index,
        joint_id: joint.name,
        joint: joint.name,
        mega_pin: joint.pin,
        calibration_status: "unknown",
        evidence: "none",
        calibration_revision: null,
        approved_limits_deg: null,
        commanded_angle_deg: commanded,
        commanded_angle_status: commanded === null ? "unknown" :
          (telemetry.arm_fresh ? "reported_command_not_measured" : "last_reported_stale_not_measured"),
        draft_angle_deg: draft.angleValid ? draft.angle : null,
        draft_angle_status: draft.angleValid ? "offline_unvalidated" : "invalid_draft",
        legacy_grip_limits_deg: {
          min: joint.legacyMin,
          max: joint.legacyMax,
          status: "disabled_legacy_not_approved_as_general_limits"
        },
        proposed_limits_deg: {
          min: limits.valid ? limits.min : null,
          max: limits.valid ? limits.max : null,
          validation_status: limits.status,
          approved: false
        }
      };
    });
    var candidate = records.map(function (record) { return record.draft_angle_deg; });
    var candidateValid = candidate.every(function (angle) { return angle !== null; });
    return {
      schema_version: 1,
      units: "degrees",
      joint_order: JOINTS.map(function (joint) { return joint.name; }),
      requested_travel_camera_destination: {
        angles: REQUESTED_DESTINATION.slice(),
        validation_status: "unvalidated_configuration_not_physical_validation"
      },
      candidate_travel_pose: {
        angles: candidate,
        validation_status: candidateValid ? "offline_draft_unvalidated" : "invalid_draft_angle"
      },
      position_trust: "not_reported_by_firmware",
      calibration_motion_enabled: false,
      joints: records
    };
  }

  function rowMarkup(joint) {
    var i = joint.index;
    var legacyState = joint.legacyMin > joint.legacyMax ? "INVALID legacy band (MIN > MAX)" :
      (joint.target < joint.legacyMin || joint.target > joint.legacyMax ?
        "CONFLICT with requested destination" :
        (joint.legacyMin === joint.legacyMax ? "point value, not a range" : "legacy band; not approved"));
    return '<article class="arm-cal-joint">' +
      '<h3><span>' + joint.name + ' <span class="muted small">#' + i + ' · pin ' + joint.pin + '</span></span></h3>' +
      '<div class="arm-cal-joint-grid">' +
      '<div class="arm-cal-field"><label>Commanded angle — not measured position</label>' +
      '<b id="arm-cal-commanded-' + i + '">unknown</b></div>' +
      '<div class="arm-cal-field"><label for="arm-cal-angle-number-' + i + '">Draft angle (degrees)</label>' +
      '<div class="row"><button class="btn sm" type="button" data-cal-nudge="-1" data-joint-index="' + i + '" aria-label="Decrease ' + joint.name + ' draft by one degree">-1</button>' +
      '<button class="btn sm" type="button" data-cal-nudge="1" data-joint-index="' + i + '" aria-label="Increase ' + joint.name + ' draft by one degree">+1</button>' +
      '<input id="arm-cal-angle-number-' + i + '" type="number" step="1" value="' + joint.target + '" data-cal-role="draft-angle" data-joint-index="' + i + '" aria-label="' + joint.name + ' draft angle">' +
      '</div><input id="arm-cal-angle-slider-' + i + '" type="range" min="0" max="180" step="1" value="' + joint.target + '" data-cal-role="draft-angle" data-joint-index="' + i + '" aria-label="' + joint.name + ' offline draft only; input bounds are not safety limits">' +
      '<div class="arm-cal-small" id="arm-cal-angle-validation-' + i + '">Offline draft; not approved for motion.</div></div>' +
      '<div class="arm-cal-field"><label>Configured legacy GRIP band (degrees)</label>' +
      '<b>' + joint.legacyMin + '–' + joint.legacyMax + ' · ' + legacyState + '</b>' +
      '<div class="arm-cal-limit-state">Disabled and not an approved general movement envelope.</div></div>' +
      '<div class="arm-cal-field"><label>Proposed MIN / MAX calibration notes</label>' +
      '<div class="arm-cal-joint-grid">' +
      '<input id="arm-cal-min-' + i + '" type="number" step="1" data-cal-role="limit-min" data-joint-index="' + i + '" aria-label="' + joint.name + ' proposed MIN note" placeholder="MIN note">' +
      '<input id="arm-cal-max-' + i + '" type="number" step="1" data-cal-role="limit-max" data-joint-index="' + i + '" aria-label="' + joint.name + ' proposed MAX note" placeholder="MAX note"></div>' +
      '<div class="arm-cal-limit-state" id="arm-cal-limit-validation-' + i + '">Missing; not approved.</div></div>' +
      '</div></article>';
  }

  function init(doc, apiFn, scheduleFn) {
    var panel = doc.getElementById("arm-calibration-panel");
    if (!panel) return null;
    var state = createDraftState();
    var rows = doc.getElementById("arm-cal-joints");
    rows.innerHTML = JOINTS.map(rowMarkup).join("");
    var applyButton = doc.getElementById("arm-cal-apply");
    applyButton.disabled = true;

    function byId(id) { return doc.getElementById(id); }
    function renderRow(index) {
      var row = state.joints[index];
      var number = byId("arm-cal-angle-number-" + index);
      var slider = byId("arm-cal-angle-slider-" + index);
      if (number) number.value = row.angleRaw;
      if (slider) slider.value = String(row.angle);
      var angleState = byId("arm-cal-angle-validation-" + index);
      if (angleState) {
        angleState.textContent = row.angleValid ? "Offline draft; not approved for motion." :
          "Invalid draft angle; use an integer 0–180 as data format only.";
        angleState.className = row.angleValid ? "arm-cal-small" : "arm-cal-small arm-cal-errors";
      }
      var limitState = byId("arm-cal-limit-validation-" + index);
      if (limitState) {
        var limits = validateLimits(row.proposedMinRaw, row.proposedMaxRaw);
        limitState.textContent = limits.message + (limits.valid ? "; never approved by this panel." : ".");
        limitState.className = limits.valid ? "arm-cal-limit-state" : "arm-cal-limit-state arm-cal-errors";
      }
    }

    function renderStatus() {
      var status = state.status;
      var arm = status && status.arm;
      var caps = status && status.caps;
      byId("arm-cal-backend").textContent = !status ? "Status unavailable" :
        (status.connected ? "Serial link connected" : "Serial link disconnected");
      byId("arm-cal-capability").textContent = !caps || typeof caps.ARM === "undefined" ?
        "ARM capability unknown" : "CAPS ARM=" + caps.ARM;
      byId("arm-cal-state").textContent = arm && arm.state ? arm.state : "unknown";
      var age = status && typeof status.arm_age_s === "number" ?
        status.arm_age_s.toFixed(2) + " s" : "unknown";
      var freshness = status && status.arm_fresh ? "fresh" : "stale / missing";
      byId("arm-cal-freshness").textContent = age + " · " + freshness;
      byId("arm-cal-trust").textContent = "Not reported by firmware; unknown";
      byId("arm-cal-motion").textContent = "Disabled — no calibration motion feature";
      var commissioning = state.commissioning;
      if (commissioning && commissioning.flags) {
        var gates = commissioning.flags;
        byId("arm-cal-gates").textContent =
          "bench=" + (gates.arm_bench ? "on" : "off") +
          " · firstAttach=" + (gates.first_attachment ? "on" : "off") +
          " · calibration=" + (gates.calibration_motion ? "on" : "off");
      } else {
        byId("arm-cal-gates").textContent = "Unknown";
      }
      JOINTS.forEach(function (joint) {
        var angles = arm && Array.isArray(arm.angles) ? arm.angles : null;
        var angle = angles && Number.isInteger(angles[joint.index]) ? angles[joint.index] : null;
        var freshnessNote = status && status.arm_fresh ? " · fresh report" : " · stale/unknown age";
        byId("arm-cal-commanded-" + joint.index).textContent =
          angle === null ? "unknown" : angle + "°" + freshnessNote;
      });
      var blockers = getBlockers(status, state.pick, state.observation);
      if (commissioning && Array.isArray(commissioning.blockers)) {
        commissioning.blockers.forEach(function (message) {
          if (blockers.indexOf(message) < 0) blockers.push(message);
        });
      }
      if (state.statusErrors.length) blockers = blockers.concat(state.statusErrors);
      var list = byId("arm-cal-blockers");
      list.textContent = "";
      blockers.forEach(function (message) {
        var item = doc.createElement("li");
        item.textContent = message;
        list.appendChild(item);
      });
      applyButton.disabled = true;
    }

    function safeGet(url, label) {
      return Promise.resolve().then(function () { return apiFn(url); }).then(function (result) {
        return {ok: !!(result && result.ok), data: result && result.data, label: label};
      }, function (error) {
        return {ok: false, data: null, label: label, error: String(error)};
      });
    }

    function refresh() {
      return Promise.all([
        safeGet("/api/status", "backend/firmware status"),
        safeGet("/api/arm/commissioning/status", "arm commissioning status"),
        safeGet("/api/pick/state", "pick status"),
        safeGet("/api/travel/dryrun/status", "observation status")
      ]).then(function (results) {
        state.statusErrors = [];
        results.forEach(function (result) {
          if (!result.ok) state.statusErrors.push("Could not read " + result.label +
            (result.error ? ": " + result.error : "."));
        });
        state.status = results[0].ok ? results[0].data : null;
        state.commissioning = results[1].ok ? results[1].data : null;
        state.pick = results[2].ok ? results[2].data : null;
        state.observation = results[3].ok ? results[3].data : null;
        renderStatus();
        return results;
      });
    }

    panel.addEventListener("input", function (event) {
      var target = event.target;
      if (!target || !target.dataset) return;
      var index = Number(target.dataset.jointIndex);
      if (target.dataset.calRole === "draft-angle") {
        setDraftAngle(state, index, target.value);
        renderRow(index);
      } else if (target.dataset.calRole === "limit-min") {
        setProposedLimit(state, index, "min", target.value);
        renderRow(index);
      } else if (target.dataset.calRole === "limit-max") {
        setProposedLimit(state, index, "max", target.value);
        renderRow(index);
      }
    });

    panel.addEventListener("click", function (event) {
      var target = event.target;
      if (!target || !target.dataset || !target.dataset.calNudge) return;
      var index = Number(target.dataset.jointIndex);
      var row = state.joints[index];
      if (!row || !row.angleValid) return;
      var next = row.angle + Number(target.dataset.calNudge);
      setDraftAngle(state, index, String(next));
      renderRow(index);
    });

    byId("arm-cal-reset").addEventListener("click", function () {
      state = createDraftState();
      JOINTS.forEach(function (joint) { renderRow(joint.index); });
      renderStatus();
    });
    byId("arm-cal-preset-travel").addEventListener("click", function () {
      REQUESTED_DESTINATION.forEach(function (angle, index) {
        setDraftAngle(state, index, String(angle));
        renderRow(index);
      });
    });
    byId("arm-cal-export").addEventListener("click", function () {
      var record = buildExport(state);
      var blob = new Blob([JSON.stringify(record, null, 2)], {type: "application/json"});
      var url = URL.createObjectURL(blob);
      var anchor = doc.createElement("a");
      anchor.href = url;
      anchor.download = "agriguard-arm-calibration-draft.json";
      anchor.click();
      URL.revokeObjectURL(url);
    });

    renderStatus();
    refresh();
    if (scheduleFn) scheduleFn(refresh, 2000);
    return {
      state: function () { return state; },
      refresh: refresh,
      exportRecord: function () { return buildExport(state); }
    };
  }

  root.AgriGuardArmCalibration = {
    requestedDestination: REQUESTED_DESTINATION.slice(),
    joints: JOINTS.map(function (joint) { return Object.assign({}, joint); }),
    createDraftState: createDraftState,
    setDraftAngle: setDraftAngle,
    setProposedLimit: setProposedLimit,
    validateLimits: validateLimits,
    getBlockers: getBlockers,
    buildExport: buildExport,
    init: init
  };
})(window);

(function () {
  if (typeof document !== "undefined" && typeof api === "function" &&
      document.getElementById("arm-calibration-panel")) {
    window.AgriGuardArmCalibration.init(document, api, setInterval);
  }
})();
