"""Synthetic tests for the pure AgriGuard travel dry-run controller."""
import os
import sys
import threading
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from agriguard.travel_dryrun import (
    DryRunController,
    DryRunError,
    DryRunService,
    finite_number,
    valid_box,
)


TARGET_ID = "track-plant-1"


def observation(seq, captured, x=0.45, target_id=TARGET_ID, **patch):
    target = {
        "id": target_id,
        "confirmed": True,
        "ambiguous": False,
        "box": {"x": x, "y": 0.2, "w": 0.1, "h": 0.3},
    }
    out = {
        "frame_seq": seq,
        "captured_at": captured,
        "blockers": [],
        "path_clear": True,
        "stopped": True,
        "target": target,
    }
    out.update(patch)
    return out


def make_controller(arrival_policy=None):
    return DryRunController(TARGET_ID, 0.0, arrival_policy=arrival_policy)


class DryRunControllerTests(unittest.TestCase):
    def test_numeric_and_box_validation_fails_closed(self):
        self.assertTrue(finite_number(0))
        self.assertTrue(finite_number(0.5))
        self.assertFalse(finite_number(True))
        self.assertFalse(finite_number(float("nan")))
        self.assertFalse(finite_number(float("inf")))
        self.assertFalse(finite_number(-float("inf")))
        self.assertFalse(finite_number(10 ** 10000))

        self.assertTrue(valid_box({"x": 0.1, "y": 0.2, "w": 0.3, "h": 0.4}))
        for box in (
            None,
            [],
            {"x": -0.1, "y": 0, "w": 0.2, "h": 0.2},
            {"x": 0.9, "y": 0, "w": 0.2, "h": 0.2},
            {"x": 0, "y": 0, "w": 0, "h": 0.2},
            {"x": float("nan"), "y": 0, "w": 0.2, "h": 0.2},
            {"x": 0, "y": float("inf"), "w": 0.2, "h": 0.2},
        ):
            self.assertFalse(valid_box(box), box)

    def test_constructor_requires_stable_tracker_id_and_monotonic_start(self):
        for target_id in ("", "  ", None, 1):
            with self.assertRaises(ValueError):
                DryRunController(target_id, 0.0)
        for started_at in (True, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                DryRunController(TARGET_ID, started_at)

    def test_left_and_right_alignment_intentions(self):
        right = make_controller().evaluate(observation(1, 0.1, x=0.7), 0.1)
        left = make_controller().evaluate(observation(1, 0.1, x=0.1), 0.1)
        self.assertEqual(right["intent"], "ALIGN_RIGHT")
        self.assertEqual(left["intent"], "ALIGN_LEFT")
        self.assertFalse(right["pending"]["executable"])
        self.assertFalse(right["hardware_execution"])

    def test_centered_target_requires_three_fresh_frames(self):
        controller = make_controller()
        for seq in (1, 2):
            result = controller.evaluate(observation(seq, seq * 0.1), seq * 0.1)
            self.assertEqual(result["intent"], "WAIT")
        result = controller.evaluate(observation(3, 0.3), 0.3)
        self.assertEqual(result["intent"], "APPROACH")
        self.assertEqual(result["stable_frames"], 3)
        self.assertEqual(result["pending"]["intent"], "APPROACH")
        self.assertFalse(result["pending"]["executable"])

    def test_end_to_end_proposals_wait_settle_loss_and_abort(self):
        controller = make_controller()
        first = controller.evaluate(
            observation(1, 0.1, x=0.7), 0.1
        )
        self.assertEqual(first["intent"], "ALIGN_RIGHT")
        self.assertEqual(first["pending"]["id"], 1)

        waiting = controller.evaluate(observation(2, 0.2), 0.2)
        self.assertEqual(waiting["intent"], "WAIT")
        self.assertEqual(waiting["pending"]["id"], 1)
        controller.acknowledge_simulated_action(1, 0.3)

        settling = controller.evaluate(observation(3, 0.6), 0.6)
        self.assertEqual(settling["reason"], "NEED_POST_SETTLE_FRAME")
        for seq, captured in ((4, 0.8), (5, 0.9)):
            self.assertEqual(
                controller.evaluate(
                    observation(seq, captured), captured
                )["intent"],
                "WAIT",
            )
        approach = controller.evaluate(observation(6, 1.0), 1.0)
        self.assertEqual(approach["intent"], "APPROACH")
        self.assertEqual(approach["pending"]["id"], 2)

        lost = controller.evaluate(
            observation(7, 1.1, target_id="track-lost"), 1.1
        )
        self.assertEqual(lost["intent"], "STOP")
        self.assertIsNone(lost["pending"])
        ended = controller.evaluate(
            observation(8, 3.2, target_id="track-lost"), 3.2
        )
        self.assertEqual(ended["state"], "ABORTED")
        self.assertEqual(ended["reason"], "TARGET_LOST_TIMEOUT")
        self.assertNotEqual(ended["state"], "ARRIVED")

    def test_duplicate_out_of_order_and_stale_frames_reset_stability(self):
        controller = make_controller()
        controller.evaluate(observation(2, 0.2), 0.2)
        duplicate = controller.evaluate(observation(2, 0.2), 0.3)
        self.assertEqual(duplicate["stable_frames"], 0)
        self.assertEqual(duplicate["reason"], "DUPLICATE_OR_OUT_OF_ORDER")
        out_of_order = controller.evaluate(observation(1, 0.1), 0.4)
        self.assertEqual(out_of_order["stable_frames"], 0)
        self.assertEqual(out_of_order["intent"], "WAIT")

        controller = make_controller()
        controller.max_frame_age_s = 0.1
        controller.evaluate(observation(1, 0.1), 0.1)
        stale = controller.evaluate(observation(2, 0.2), 1.0)
        self.assertEqual(stale["stable_frames"], 0)
        self.assertEqual(stale["reason"], "STALE_FRAME")
        fresh = controller.evaluate(observation(3, 1.1), 1.1)
        self.assertEqual(fresh["stable_frames"], 1)

    def test_future_or_invalid_frame_metadata_fails(self):
        for seq, captured, now in (
            (1, 0.2, 0.1),
            (True, 0.1, 0.1),
            (-1, 0.1, 0.1),
            (1, float("nan"), 0.1),
            (1, float("inf"), 0.1),
        ):
            result = make_controller().evaluate(
                observation(seq, captured), now
            )
            self.assertEqual(result["state"], "FAILED")
            self.assertEqual(result["reason"], "INVALID_FRAME_METADATA")

    def test_target_mismatch_ambiguity_and_loss_timeout_cancel_pending(self):
        controller = make_controller()
        proposal = controller.evaluate(observation(1, 0.1, x=0.7), 0.1)
        self.assertIsNotNone(proposal["pending"])

        missing = controller.evaluate(
            observation(2, 0.2, target_id="track-other"), 0.2
        )
        self.assertEqual(missing["state"], "ACQUIRE_TARGET")
        self.assertEqual(missing["intent"], "STOP")
        self.assertIsNone(missing["pending"])

        ambiguous = observation(3, 0.5)
        ambiguous["target"]["ambiguous"] = True
        result = controller.evaluate(ambiguous, 0.5)
        self.assertEqual(result["reason"], "TARGET_MISSING_OR_AMBIGUOUS")
        expired = controller.evaluate(
            observation(4, 2.3, target_id="track-other"), 2.3
        )
        self.assertEqual(expired["state"], "ABORTED")
        self.assertEqual(expired["reason"], "TARGET_LOST_TIMEOUT")

    def test_invalid_target_boxes_are_not_associated(self):
        for box in (
            {"x": float("nan"), "y": 0.1, "w": 0.2, "h": 0.2},
            {"x": 0.1, "y": 0.1, "w": float("inf"), "h": 0.2},
            {"x": 0.9, "y": 0.1, "w": 0.2, "h": 0.2},
        ):
            controller = make_controller()
            item = observation(1, 0.1)
            item["target"]["box"] = box
            result = controller.evaluate(item, 0.1)
            self.assertEqual(result["state"], "ACQUIRE_TARGET")
            self.assertEqual(result["intent"], "STOP")

    def test_readiness_and_path_loss_abort_pending_proposal(self):
        cases = (
            ({"blockers": ["firmware"]}, "READINESS_BLOCKED"),
            ({"path_clear": None}, "PATH_NOT_CONFIRMED"),
            ({"stopped": False}, "CHASSIS_NOT_STOPPED"),
        )
        for patch, reason in cases:
            controller = make_controller()
            first = controller.evaluate(
                observation(1, 0.1, x=0.7), 0.1
            )
            self.assertIsNotNone(first["pending"])
            next_observation = observation(2, 0.2)
            next_observation.update(patch)
            result = controller.evaluate(next_observation, 0.2)
            self.assertEqual(result["state"], "ABORTED")
            self.assertEqual(result["reason"], reason)
            self.assertIsNone(result["pending"])

    def test_missing_readiness_is_not_treated_as_clear(self):
        item = observation(1, 0.1)
        del item["blockers"]
        result = make_controller().evaluate(item, 0.1)
        self.assertEqual(result["state"], "ABORTED")
        self.assertEqual(result["reason"], "READINESS_UNKNOWN")
        self.assertEqual(result["blockers"], ["READINESS_UNKNOWN"])

    def test_proposal_requires_correct_single_ack_and_post_settle_frames(self):
        controller = make_controller()
        result = controller.evaluate(observation(1, 0.1, x=0.7), 0.1)
        proposal_id = result["pending"]["id"]
        with self.assertRaises(ValueError):
            controller.acknowledge_simulated_action(proposal_id + 1, 0.2)

        acknowledged = controller.acknowledge_simulated_action(proposal_id, 0.2)
        self.assertEqual(acknowledged["state"], "SETTLING")
        with self.assertRaises(ValueError):
            controller.acknowledge_simulated_action(proposal_id, 0.3)

        before_settle = controller.evaluate(
            observation(2, 0.59), 0.6
        )
        self.assertEqual(before_settle["reason"], "NEED_POST_SETTLE_FRAME")
        self.assertEqual(before_settle["stable_frames"], 0)
        after_settle = controller.evaluate(observation(3, 0.7), 0.7)
        self.assertEqual(after_settle["stable_frames"], 1)

    def test_wrong_and_duplicate_service_acknowledgements_are_rejected(self):
        service = DryRunService()
        service.start(TARGET_ID, 0.0)
        proposal = service.evaluate(
            observation(1, 0.1, x=0.7), 0.1
        )["pending"]
        with self.assertRaises(DryRunError) as wrong:
            service.acknowledge_simulated_action(proposal["id"] + 1, 0.2)
        self.assertEqual(wrong.exception.status, 409)
        service.acknowledge_simulated_action(proposal["id"], 0.2)
        with self.assertRaises(DryRunError) as duplicate:
            service.acknowledge_simulated_action(proposal["id"], 0.3)
        self.assertEqual(duplicate.exception.status, 409)

    def test_proposal_budget_and_overall_timeout_are_enforced(self):
        controller = make_controller()
        controller.max_proposals = 1
        controller.evaluate(observation(1, 0.1, x=0.7), 0.1)
        controller.acknowledge_simulated_action(1, 0.2)
        budget = controller.evaluate(
            observation(2, 0.7, x=0.7), 0.7
        )
        self.assertEqual(budget["state"], "FAILED")
        self.assertEqual(budget["reason"], "PROPOSAL_BUDGET")

        controller = make_controller()
        controller.job_timeout_s = 1.0
        timeout = controller.evaluate(observation(1, 1.0), 1.0)
        self.assertEqual(timeout["state"], "FAILED")
        self.assertEqual(timeout["reason"], "JOB_TIMEOUT")

    def test_arrival_requires_injected_policy_and_never_marks_arrived(self):
        controller = make_controller()
        result = None
        for seq in (1, 2, 3):
            result = controller.evaluate(
                observation(seq, seq * 0.1, arrival_verified=True),
                seq * 0.1,
            )
        self.assertEqual(result["state"], "APPROACH")
        self.assertNotEqual(result["state"], "ARRIVED")
        self.assertFalse(hasattr(controller, "store"))
        self.assertFalse(hasattr(controller, "link"))

        arrival = make_controller(
            arrival_policy=lambda item: item.get("policy_arrived") is True
        )
        for seq in (1, 2, 3):
            result = arrival.evaluate(
                observation(seq, seq * 0.1, policy_arrived=True),
                seq * 0.1,
            )
        self.assertEqual(result["state"], "WOULD_ARRIVE")
        self.assertTrue(result["dry_run"])
        self.assertFalse(result["hardware_execution"])
        self.assertNotEqual(result["state"], "ARRIVED")

    def test_abort_remains_terminal(self):
        controller = make_controller()
        aborted = controller.abort()
        self.assertEqual(aborted["state"], "ABORTED")
        after = controller.evaluate(observation(1, 0.1), 0.1)
        self.assertEqual(after["state"], "ABORTED")
        self.assertEqual(after["intent"], "STOP")
        self.assertEqual(controller.abort()["state"], "ABORTED")


class DryRunServiceTests(unittest.TestCase):
    def test_only_one_active_session_can_start(self):
        service = DryRunService()
        service.start(TARGET_ID, 0.0)
        with self.assertRaises(DryRunError) as conflict:
            service.start("track-plant-2", 0.1)
        self.assertEqual(conflict.exception.status, 409)
        service.abort()
        restarted = service.start("track-plant-2", 0.2)
        self.assertEqual(restarted["target_id"], "track-plant-2")

    def test_service_serializes_concurrent_start_and_evaluate(self):
        service = DryRunService()
        start_gate = threading.Barrier(8)
        start_results = []
        start_errors = []

        def start_session():
            start_gate.wait()
            try:
                service.start(TARGET_ID, 0.0)
                start_results.append("started")
            except DryRunError as exc:
                start_errors.append(exc)

        starters = [
            threading.Thread(target=start_session) for _ in range(8)
        ]
        for thread in starters:
            thread.start()
        for thread in starters:
            thread.join(timeout=2.0)
        self.assertTrue(all(not thread.is_alive() for thread in starters))
        self.assertEqual(start_results, ["started"])
        self.assertEqual(len(start_errors), 7)
        self.assertTrue(all(error.status == 409 for error in start_errors))

        eval_gate = threading.Barrier(16)
        eval_errors = []

        def evaluate(seq):
            eval_gate.wait()
            try:
                service.evaluate(
                    observation(seq, seq / 1000.0), 0.1
                )
            except Exception as exc:
                eval_errors.append(exc)

        evaluators = [
            threading.Thread(target=evaluate, args=(seq,))
            for seq in range(1, 17)
        ]
        for thread in evaluators:
            thread.start()
        for thread in evaluators:
            thread.join(timeout=2.0)
        self.assertTrue(all(not thread.is_alive() for thread in evaluators))
        self.assertEqual(eval_errors, [])
        self.assertEqual(service.snapshot()["frame_seq"], 16)
        self.assertFalse(service.snapshot()["hardware_execution"])

    def test_service_has_no_hardware_or_persistence_dependency(self):
        service = DryRunService()
        result = service.start(TARGET_ID, 0.0)
        self.assertEqual(result["intent"], "STOP")
        self.assertFalse(result["hardware_execution"])
        self.assertFalse(hasattr(service, "link"))
        self.assertFalse(hasattr(service, "store"))


if __name__ == "__main__":
    unittest.main()
