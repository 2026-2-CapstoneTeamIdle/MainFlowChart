from __future__ import annotations

import json
import unittest

from game_pipeline import build_game_logic_design, normalize_game_spec
from game_pipeline.design_repairer import repair_design
from game_pipeline.game_failure_classifier import classify_failure
from game_pipeline.game_quality import evaluate_game_quality, parse_playtest_metrics
from game_pipeline.unity_project_validator import UnityValidationOutcome


class GameQualityTest(unittest.TestCase):
    def test_parses_runtime_metrics_and_scores_complete_platformer(self) -> None:
        design = build_game_logic_design(
            normalize_game_spec("플랫포머", {"mechanics": ["movement", "jump"]})
        )
        payload = {
            "completed": True,
            "elapsed_seconds": 4.2,
            "deaths": 1,
            "stuck_seconds": 0,
            "last_reached_zone": "mastery",
            "failed_transition": "",
            "unused_requested_features": [],
            "passed_scenarios": ["feature_binding", "checkpoint_recovery", "start_to_goal"],
            "passed_transitions": [
                "platformer.collectible_to_progress",
                "platformer.hazard_to_health",
                "platformer.fall_to_checkpoint",
                "platformer.requirements_to_clear",
            ],
            "validation_failures": [],
        }
        log = "UNITY_PLAYTEST_METRICS:" + json.dumps(payload)
        report = evaluate_game_quality(design, log)

        self.assertTrue(report["passed"])
        self.assertEqual(report["score"], 100)
        self.assertEqual(parse_playtest_metrics(log)["last_reached_zone"], "mastery")

    def test_compact_platformer_scores_its_requested_core_loop(self) -> None:
        condition = "하나의 짧은 스테이지, 고정 발판 6개, 낙사 복귀, 출구 클리어"
        design = build_game_logic_design(normalize_game_spec("플랫포머"), design_intent=condition)
        payload = {
            "completed": True,
            "passed_scenarios": [
                "feature_binding",
                "checkpoint_recovery",
                "start_to_goal",
            ],
            "passed_transitions": [
                "platformer.fall_to_checkpoint",
                "platformer.requirements_to_clear",
            ],
            "unused_requested_features": [],
            "validation_failures": [],
        }
        report = evaluate_game_quality(design, "UNITY_PLAYTEST_METRICS:" + json.dumps(payload))

        self.assertTrue(report["passed"])
        self.assertEqual(report["score"], 100)

    def test_validation_probe_failure_cannot_be_scored_as_passed(self) -> None:
        design = build_game_logic_design(
            normalize_game_spec("플랫포머", {"mechanics": ["movement", "jump"]})
        )
        log = (
            "UNITY_RUNTIME_SMOKE_OK: legacy smoke result\n"
            "UNITY_VALIDATION_SCENARIO_OK:start_to_goal\n"
            "UNITY_VALIDATION_SCENARIO_OK:checkpoint_recovery\n"
            "UNITY_VALIDATION_SCENARIO_OK:feature_binding\n"
            "VALIDATION_FAIL:feature-06:health HUD was not bound"
        )

        report = evaluate_game_quality(design, log)

        self.assertFalse(report["passed"])
        self.assertEqual(
            report["telemetry"]["validation_failures"],
            ["feature-06:health HUD was not bound"],
        )

    def test_scores_complete_survivor_runtime_scenario(self) -> None:
        design = build_game_logic_design(normalize_game_spec("뱀서류"))
        payload = {
            "completed": True,
            "elapsed_seconds": 12.0,
            "deaths": 0,
            "stuck_seconds": 0.0,
            "last_reached_zone": "survivor_mastery",
            "failed_transition": "",
            "unused_requested_features": [],
            "passed_scenarios": ["survivor_spawn_chase_attack_progression"],
            "passed_transitions": [
                "survivor.spawn_to_chase",
                "survivor.attack_to_damage",
                "survivor.death_to_progression",
                "survivor.xp_to_choices",
                "survivor.choice_to_stat",
            ],
            "validation_failures": [],
        }

        report = evaluate_game_quality(
            design,
            "UNITY_PLAYTEST_METRICS:" + json.dumps(payload),
        )

        self.assertTrue(report["passed"])
        self.assertEqual(report["score"], 100)

    def test_missing_causal_transition_fails_quality_gate(self) -> None:
        design = build_game_logic_design(normalize_game_spec("플랫포머"))
        payload = {
            "completed": True,
            "passed_scenarios": ["feature_binding", "checkpoint_recovery", "start_to_goal"],
            "passed_transitions": ["platformer.collectible_to_progress"],
        }

        report = evaluate_game_quality(
            design,
            "UNITY_PLAYTEST_METRICS:" + json.dumps(payload),
        )

        self.assertFalse(report["passed"])
        completion = next(
            metric for metric in report["metrics"] if metric["metric_id"] == "playtest_completion"
        )
        self.assertFalse(completion["passed"])
        self.assertIn("1/4 causal transitions", completion["evidence"])

    def test_transition_markers_merge_with_metrics_payload(self) -> None:
        log = (
            "UNITY_CAUSAL_TRANSITION_OK:survivor.spawn_to_chase\n"
            'UNITY_PLAYTEST_METRICS:{"completed":true,'
            '"passed_transitions":["survivor.attack_to_damage"]}'
        )

        metrics = parse_playtest_metrics(log)

        self.assertEqual(
            metrics["passed_transitions"],
            ["survivor.spawn_to_chase", "survivor.attack_to_damage"],
        )

    def test_classifies_binding_failure_separately_from_compile_failure(self) -> None:
        binding = UnityValidationOutcome(
            issues=[
                {
                    "code": "UNITY_RUNTIME_TEST_FAILED",
                    "severity": "error",
                    "message": "runtime.required_feature_unbound: air_dash",
                }
            ]
        )
        compile_error = UnityValidationOutcome(
            issues=[
                {
                    "code": "UNITY_BATCH_VALIDATION_FAILED",
                    "severity": "error",
                    "message": "error CS0246: missing type",
                }
            ]
        )
        editor_binding_error = UnityValidationOutcome(
            issues=[
                {
                    "code": "UNITY_BATCH_VALIDATION_FAILED",
                    "severity": "error",
                    "message": "missing batch markers",
                }
            ],
            unity_log=(
                "InvalidOperationException: Generated feature did not bind itself: "
                "GeneratedFeature03Module"
            ),
        )

        self.assertEqual(classify_failure(binding)["target"], "binding")
        self.assertEqual(classify_failure(compile_error)["target"], "code")
        self.assertEqual(classify_failure(editor_binding_error)["target"], "binding")

    def test_classifies_project_lock_as_infrastructure(self) -> None:
        locked = UnityValidationOutcome(
            issues=[
                {
                    "code": "UNITY_BATCH_VALIDATION_FAILED",
                    "severity": "error",
                    "message": "exit=1073741845, missing=UNITY_TEMPLATE_BUILD_OK",
                }
            ],
            unity_log=(
                "It looks like another Unity instance is running with this project open.\n"
                "HandleProjectAlreadyOpenInAnotherInstance"
            ),
        )

        self.assertEqual(classify_failure(locked)["target"], "infrastructure")

    def test_classifies_unity_cache_database_permission_as_infrastructure(self) -> None:
        denied = UnityValidationOutcome(
            issues=[
                {
                    "code": "UNITY_SOURCE_COMPILATION_FAILED",
                    "severity": "error",
                    "message": "attempt to write a readonly database",
                }
            ],
            unity_log="[CoreBusinessMetrics] Unable to lock db rows in cache",
        )
        self.assertEqual(classify_failure(denied)["target"], "infrastructure")

    def test_runtime_no_progress_bridges_gap_near_stopped_player(self) -> None:
        design = build_game_logic_design(normalize_game_spec("플랫포머"))
        platforms = sorted(
            [
                platform
                for zone in design["design_v2"]["level_plan"]["zones"]
                for platform in zone["platforms"]
            ],
            key=lambda item: item["x"],
        )
        previous_widths = {item["platform_id"]: item["width"] for item in platforms}
        evidence = (
            "runtime.route_no_progress: best_x=-12.12, "
            "current=(-12.15,-2.37), velocity=(0,0), goal_x=63.90"
        )

        revised, actions = repair_design(design, "level_plan", evidence)

        revised_platforms = [
            platform
            for zone in revised["design_v2"]["level_plan"]["zones"]
            for platform in zone["platforms"]
        ]
        self.assertTrue(any("runtime route gap" in action for action in actions))
        self.assertTrue(
            any(
                platform["width"] > previous_widths[platform["platform_id"]]
                for platform in revised_platforms
            )
        )


if __name__ == "__main__":
    unittest.main()
