from __future__ import annotations

import json
import io
import tempfile
import unittest
import base64
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from PIL import Image

from game_pipeline.feature_checklist_validation import RepairPlan
from game_pipeline.visual_asset_regeneration import regenerate_visual_assets
from game_pipeline.visual_validation import (
    MAX_VISUAL_ATTEMPTS,
    VISUAL_SCENE_BUILD_MARKER,
    UnityVisualCapture,
    _codex_token_usage,
    VisualRepairOutcome,
    VisualValidationWorkflow,
    VisualVLMReviewer,
    analyze_visual_findings,
    load_visual_checklist,
    visual_attempt_limit,
    visual_force_rounds_enabled,
    visual_review_mode,
    visual_validation_enabled,
)
from mainflow.ArtifactManager import ArtifactManager
from mainflow.contracts import CONTRACT_VERSION
from mainflow.nodes.visual_validation import (
    RunNodeLLMVisualTargetGenerator,
    _reconcile_regenerated_images,
    visual_validation_node,
)
from MCP import ImageRunResult
from MCP.llm_types import LLMProviderResponse


class _Target:
    def generate(self, request, logic):
        return b"target-png"


class _Capture:
    def capture(self, project_root):
        return b"current-png", "capture log"


class _Reviewer:
    def __init__(self, statuses: list[str]) -> None:
        self.statuses = statuses

    def review(self, **kwargs):
        status = self.statuses.pop(0)
        return (
            {
                "status": status,
                "score": 90 if status == "passed" else 50,
                "summary": status,
                "checklist_results": [],
                "findings": []
                if status == "passed"
                else [
                    {
                        "severity": "error",
                        "criterion_id": "VC01",
                        "message": "layout mismatch",
                        "recommendation": "move player",
                        "suggested_files": ["Assets/GameTemplate/Generated/layout.json"],
                    }
                ],
            },
            "qwen3-vl-test",
        )


class _Repair:
    def repair(self, project_root, failures, compile_log):
        assert failures[0].feature_name == "시각 검증/visual_presentation"
        assert "STRUCTURED_REPAIR_DIRECTIVES" in compile_log
        assert "root gameplay Transform" in compile_log
        path = project_root / "Assets/GameTemplate/Generated/layout.json"
        path.write_text('{"x": 2}', encoding="utf-8")
        return RepairPlan(("Assets/GameTemplate/Generated/layout.json",), "layout", ("move",))


class VisualValidationTest(unittest.TestCase):
    def test_failed_unity_capture_retains_test_xml_and_log(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory) / "20261207_01/game/unity_project"
            project.mkdir(parents=True)

            def fake_unity(arguments, **_kwargs):
                Path(arguments[arguments.index("-testResults") + 1]).write_text(
                    "<test-run failed='1'/>", encoding="utf-8"
                )
                Path(arguments[arguments.index("-logFile") + 1]).write_text(
                    "capture failed", encoding="utf-8"
                )
                return MagicMock(returncode=2, stdout="", stderr="")

            with patch("game_pipeline.visual_validation.subprocess.run", side_effect=fake_unity):
                with self.assertRaisesRegex(RuntimeError, "Unity visual capture failed"):
                    UnityVisualCapture(Path(directory) / "Unity.exe", 10).capture(project)
            runs = list((project.parents[1] / "validation/visual/capture_runs").iterdir())
            self.assertEqual(len(runs), 1)
            self.assertEqual(
                (runs[0] / "results.xml").read_text(encoding="utf-8"), "<test-run failed='1'/>"
            )
            self.assertIn("capture failed", (runs[0] / "capture.log").read_text(encoding="utf-8"))

    def test_scene_rebuild_keeps_log_outside_temporary_directory(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = root / "game" / "unity_project"
            scene = project / "Assets/Scenes/Bootstrap.unity"
            scene.parent.mkdir(parents=True)
            scene.write_text("scene", encoding="utf-8")
            workflow = VisualValidationWorkflow(
                editor=root / "Unity.exe",
                timeout_seconds=10,
                checklist_path=root / "Visual Checklist.md",
                source_docs=root,
                attempts=1,
                capture=_Capture(),
            )

            def fake_unity(arguments, **_kwargs):
                log_path = Path(arguments[arguments.index("-logFile") + 1])
                log_path.write_text(VISUAL_SCENE_BUILD_MARKER, encoding="utf-8")
                return MagicMock(returncode=0, stdout="", stderr="")

            with patch("game_pipeline.visual_validation.subprocess.run", side_effect=fake_unity):
                workflow._rebuild_scene(project)
            logs = list((root / "validation/visual").glob("scene_rebuild_*.log"))
            self.assertEqual(len(logs), 1)
            self.assertIn(VISUAL_SCENE_BUILD_MARKER, logs[0].read_text(encoding="utf-8"))

    def test_codex_vlm_token_usage_is_recorded_from_completed_turn(self) -> None:
        usage = _codex_token_usage(
            (
                {"type": "item.completed", "item": {}},
                {
                    "type": "turn.completed",
                    "usage": {
                        "input_tokens": 120,
                        "cached_input_tokens": 20,
                        "output_tokens": 30,
                        "reasoning_output_tokens": 10,
                    },
                },
            )
        )
        self.assertEqual(usage["total_tokens"], 150)
        self.assertEqual(usage["cached_input_tokens"], 20)

    def test_codex_vlm_receives_only_current_capture_in_checklist_mode(self) -> None:
        ids = ("VC01",)
        response = {
            "status": "passed",
            "score": 90,
            "summary": "visible",
            "results": [{"id": "VC01", "s": "passed", "m": "visible"}],
            "findings": [],
        }
        settings = MagicMock(model="codex-vision-test")
        runner = MagicMock()
        runner.run.return_value.final_response = response
        with (
            patch.dict("os.environ", {"LLM_VISUAL_VALIDATION_PROVIDER": "codex_cli"}),
            patch(
                "game_pipeline.visual_validation.CodexHarnessSettings.from_environment",
                return_value=settings,
            ),
            patch("game_pipeline.visual_validation.CodexCliRunner", return_value=runner),
        ):
            review, model = VisualVLMReviewer().review(
                current=b"capture",
                checklist="check",
                checklist_ids=ids,
                request={"genre": "뱀서류", "condition": "생존한다."},
                inventory=[],
            )
        self.assertEqual(review["status"], "passed")
        self.assertEqual(model, "codex-vision-test")
        self.assertEqual(len(runner.run.call_args.kwargs["image_paths"]), 1)
        self.assertIn("single attached image", runner.run.call_args.kwargs["prompt"])
        self.assertIn("regenerate_asset|adjust_placement", runner.run.call_args.kwargs["prompt"])
        finding_schema = runner.run.call_args.kwargs["schema"]["properties"]["findings"]["items"]
        self.assertIn("action", finding_schema["required"])
        self.assertIn("asset_id", finding_schema["required"])

    def test_codex_vlm_receives_both_images_without_local_provider(self) -> None:
        ids = tuple(f"VC{index:02d}" for index in range(1, 14))
        response = {
            "status": "passed",
            "score": 92,
            "summary": "matches",
            "results": [{"id": item, "s": "passed", "m": "visible"} for item in ids],
            "findings": [],
        }
        response["results"][0]["s"] = "unverifiable"
        settings = MagicMock(model="codex-vision-test")
        runner = MagicMock()
        runner.run.return_value.final_response = response
        with (
            patch.dict("os.environ", {"LLM_VISUAL_VALIDATION_PROVIDER": "codex_cli"}),
            patch(
                "game_pipeline.visual_validation.CodexHarnessSettings.from_environment",
                return_value=settings,
            ),
            patch("game_pipeline.visual_validation.CodexCliRunner", return_value=runner),
            patch("game_pipeline.visual_validation.create_llm_provider") as local_provider,
        ):
            review, model = VisualVLMReviewer().review(
                target=b"target",
                current=b"capture",
                checklist="check",
                checklist_ids=ids,
                request={"genre": "뱀서류", "condition": "생존한다."},
                inventory=[],
            )
        self.assertEqual(review["status"], "needs_revision")
        self.assertEqual(model, "codex-vision-test")
        self.assertEqual(len(runner.run.call_args.kwargs["image_paths"]), 2)
        local_provider.assert_not_called()

    def test_openai_target_uses_image_api_without_local_runner(self) -> None:
        manager = MagicMock()
        response = MagicMock()
        response.data = [MagicMock(b64_json=base64.b64encode(b"target-png").decode())]
        client = MagicMock()
        client.images.generate.return_value = response
        request = {
            "image_style": "Pixel Art",
            "mood_style": "Fantasy",
            "genre": "뱀서류",
            "viewpoint": "탑다운",
            "condition": "적을 피한다.",
        }
        logic = {"features": []}
        with (
            patch.dict(
                "os.environ",
                {
                    "LLM_VISUAL_TARGET_IMAGE_PROVIDER": "openai",
                    "LLM_VISUAL_TARGET_IMAGE_MODEL": "gpt-image-2.5-sunburst",
                },
            ),
            patch("openai.OpenAI", return_value=client),
            patch("mainflow.nodes.visual_validation.run_node_llm") as local_runner,
        ):
            content = RunNodeLLMVisualTargetGenerator(manager).generate(request, logic)
        self.assertEqual(content, b"target-png")
        self.assertEqual(client.images.generate.call_args.kwargs["model"], "gpt-image-2.5-sunburst")
        local_runner.assert_not_called()

    def test_read_only_quality_report_can_run_without_target_comparison(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            manager = ArtifactManager(directory)
            project_id = manager.create_project()
            report = manager.write_json(
                project_id,
                "validation",
                "visual_quality/test-run/report.json",
                {"status": "completed", "score": 75},
                producer="test",
            )
            report_html = manager.write_text(
                project_id,
                "validation",
                "visual_quality/test-run/report.html",
                "<html></html>",
                producer="test",
                media_type="text/html; charset=utf-8",
            )
            with (
                patch.dict(
                    "os.environ",
                    {
                        "MAINFLOW_VISUAL_VALIDATION": "0",
                        "MAINFLOW_VISUAL_QUALITY_REPORT": "1",
                    },
                    clear=True,
                ),
                patch("mainflow.nodes.visual_validation.ArtifactManager", return_value=manager),
                patch(
                    "mainflow.nodes.visual_validation.run_visual_quality_report",
                    return_value={"json": report, "html": report_html},
                ),
            ):
                reference = visual_validation_node({"project_id": project_id})[
                    "visual_validation_result"
                ]

            result = manager.read_json(reference)
            self.assertEqual(result["status"], "skipped")
            self.assertEqual(result["quality_report"], report)
            self.assertEqual(result["quality_report_html"], report_html)

    def test_disabled_vlm_still_audits_hud_after_real_image_application(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            manager = ArtifactManager(directory)
            project_id = manager.create_project()
            integrated = manager.write_json(
                project_id,
                "game",
                "integrated_game.json",
                {"applied_image_asset_ids": ["stage_background"]},
                producer="test",
            )
            game_validation = manager.write_json(
                project_id,
                "validation",
                "game_validation_result.json",
                {"status": "passed"},
                producer="test",
            )
            state = {
                "project_id": project_id,
                "integrated_game": integrated,
                "game_validation_result": game_validation,
            }
            capture = MagicMock()
            capture.capture.return_value = (b"captured-png", "capture log")
            capture.last_ui_audit = {
                "visibleTextCount": 3,
                "issues": ["missing_backing:GoldLabel"],
            }
            with (
                patch.dict("os.environ", {"MAINFLOW_VISUAL_VALIDATION": "0"}, clear=True),
                patch("mainflow.nodes.visual_validation.ArtifactManager", return_value=manager),
                patch(
                    "mainflow.nodes.visual_validation.UnityProjectValidator._read_project_version",
                    return_value="6000.0.71f1",
                ),
                patch(
                    "mainflow.nodes.visual_validation.UnityProjectValidator.find_unity_editor",
                    return_value=Path("Unity"),
                ),
                patch("mainflow.nodes.visual_validation.UnityVisualCapture", return_value=capture),
            ):
                reference = visual_validation_node(state)["visual_validation_result"]

            result = manager.read_json(reference)
            self.assertEqual(result["status"], "skipped")
            self.assertEqual(result["ui_readability"]["status"], "needs_revision")
            self.assertEqual(
                manager.read_bytes(result["ui_readability"]["screenshot"]), b"captured-png"
            )

    def test_failed_game_and_placeholder_assets_still_run_diagnostic_vlm(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            manager = ArtifactManager(directory)
            project_id = manager.create_project()
            parsed_request = manager.write_json(
                project_id,
                "data",
                "parsed_request.json",
                {
                    "contract_version": CONTRACT_VERSION,
                    "image_style": "Pixel Art",
                    "mood_style": "Fantasy",
                    "genre": "뱀서류",
                    "viewpoint": "탑다운",
                    "condition": "적을 자동 공격한다.",
                    "custom_image": None,
                },
                producer="test",
            )
            logic_analysis = manager.write_json(
                project_id,
                "data",
                "logic_analysis.json",
                {
                    "contract_version": CONTRACT_VERSION,
                    "logic_analysis_id": "logic",
                    "genre": "뱀서류",
                    "viewpoint": "탑다운",
                    "mood_style": "Fantasy",
                    "core_loop": "survive",
                    "features": [],
                    "criteria": [],
                },
                producer="test",
            )
            game_draft = manager.write_json(
                project_id,
                "game",
                "game_logic_draft.json",
                {
                    "contract_version": CONTRACT_VERSION,
                    "draft_id": "draft",
                    "status": "failed",
                    "engine": "Unity",
                    "entry_scene": "Assets/Scenes/Bootstrap.unity",
                    "source_artifacts": [],
                    "required_image_asset_ids": [],
                    "required_sound_asset_ids": [],
                    "notes": [],
                },
                producer="test",
            )
            game_validation = manager.write_json(
                project_id,
                "validation",
                "game_validation_result.json",
                {"status": "failed"},
                producer="test",
            )
            image_draft = manager.write_json(
                project_id,
                "image",
                "image_draft.json",
                {
                    "contract_version": CONTRACT_VERSION,
                    "assets": [],
                    "notes": ["generator=placeholder"],
                },
                producer="test",
            )
            state = {
                "project_id": project_id,
                "parsed_request": parsed_request,
                "logic_analysis": logic_analysis,
                "game_logic_draft": game_draft,
                "game_validation_result": game_validation,
                "image_draft": image_draft,
            }
            workflow = MagicMock()
            workflow.run.return_value = {
                "report_version": "1.0.0",
                "contract_version": CONTRACT_VERSION,
                "mode": "enabled",
                "status": "passed",
                "model": "test-vlm",
                "max_attempts": 3,
                "attempts": [],
                "target_image": None,
                "scope": "diagnostic",
                "limitations": ["upstream validation failed"],
                "summary": "diagnostic pass",
            }

            with (
                patch.dict("os.environ", {"MAINFLOW_VISUAL_VALIDATION": "1"}, clear=True),
                patch("mainflow.nodes.visual_validation.ArtifactManager", return_value=manager),
                patch(
                    "mainflow.nodes.visual_validation.UnityProjectValidator._read_project_version",
                    return_value="6000.0.71f1",
                ),
                patch(
                    "mainflow.nodes.visual_validation.UnityProjectValidator.find_unity_editor",
                    return_value=Path("Unity"),
                ),
                patch(
                    "mainflow.nodes.visual_validation.VisualValidationWorkflow",
                    return_value=workflow,
                ),
                patch(
                    "mainflow.nodes.visual_validation.run_visual_quality_report",
                    return_value=None,
                ),
            ):
                reference = visual_validation_node(state)["visual_validation_result"]

            result = manager.read_json(reference)
            self.assertEqual((result["mode"], result["status"]), ("enabled", "passed"))
            self.assertEqual(result["scope"], "diagnostic")
            self.assertTrue(workflow.run.call_args.kwargs["allow_failed_game"])

    def test_vlm_retries_incomplete_checklist_response(self) -> None:
        checklist_ids = tuple(f"VC{index:02d}" for index in range(1, 14))
        responses = []
        for count in (12, 13):
            responses.append(
                json.dumps(
                    {
                        "status": "passed",
                        "score": 90,
                        "summary": "ok",
                        "results": [
                            {"id": criterion_id, "s": "passed", "m": "visible"}
                            for criterion_id in checklist_ids[:count]
                        ],
                        "findings": [],
                    }
                )
            )

        class Provider:
            async def complete(self, *args, **kwargs):
                return LLMProviderResponse(text=responses.pop(0))

            async def aclose(self):
                return None

        with (
            patch(
                "game_pipeline.visual_validation.create_llm_provider",
                return_value=Provider(),
            ),
            patch.dict(
                "os.environ",
                {
                    "LLM_VISUAL_VALIDATION_PROVIDER": "local",
                    "LLM_VISUAL_VALIDATION_RESPONSE_ATTEMPTS": "2",
                },
                clear=True,
            ),
        ):
            result, _ = VisualVLMReviewer().review(
                target=b"target",
                current=b"current",
                checklist="visual checklist",
                checklist_ids=checklist_ids,
                request={
                    "contract_version": CONTRACT_VERSION,
                    "image_style": "Pixel Art",
                    "mood_style": "Fantasy",
                    "genre": "플랫포머",
                    "viewpoint": "사이드뷰",
                    "condition": "보석을 모은다.",
                    "custom_image": None,
                },
                inventory=[],
            )

        self.assertEqual(result["status"], "passed")
        self.assertEqual(responses, [])

    def test_local_vlm_omissions_are_recorded_as_unverifiable_after_retries(self) -> None:
        checklist_ids = tuple(f"VC{index:02d}" for index in range(1, 14))
        response = json.dumps(
            {
                "status": "needs_revision",
                "score": 50,
                "summary": "incomplete",
                "results": [
                    {"id": criterion_id, "s": "passed", "m": "visible"}
                    for criterion_id in checklist_ids[:-1]
                ],
                "findings": [],
            }
        )

        class Provider:
            async def complete(self, *args, **kwargs):
                return LLMProviderResponse(text=response)

            async def aclose(self):
                return None

        with (
            patch(
                "game_pipeline.visual_validation.create_llm_provider",
                return_value=Provider(),
            ),
            patch.dict(
                "os.environ",
                {
                    "LLM_VISUAL_VALIDATION_PROVIDER": "local",
                    "LLM_VISUAL_VALIDATION_RESPONSE_ATTEMPTS": "2",
                },
                clear=True,
            ),
        ):
            result, _ = VisualVLMReviewer().review(
                target=b"target",
                current=b"current",
                checklist="visual checklist",
                checklist_ids=checklist_ids,
                request={
                    "contract_version": CONTRACT_VERSION,
                    "image_style": "Pixel Art",
                    "mood_style": "Horror",
                    "genre": "뱀서류",
                    "viewpoint": "탑다운",
                    "condition": "생존한다.",
                    "custom_image": None,
                },
                inventory=[],
            )

        self.assertEqual(result["status"], "needs_revision")
        self.assertEqual(len(result["checklist_results"]), len(checklist_ids))
        self.assertEqual(result["checklist_results"][-1]["status"], "unverifiable")

    def test_target_generator_uses_validation_scoped_node_runner_image(self) -> None:
        reference = {
            "contract_version": CONTRACT_VERSION,
            "artifact_id": "validation-target",
            "project_id": "20261031_01",
            "category": "validation",
            "relative_path": "validation/visual_target_source_01.png",
            "media_type": "image/png",
            "size_bytes": 10,
            "sha256": "0" * 64,
            "created_at": "now",
            "producer": "visual_validation:run_node_llm",
        }
        manager = MagicMock()
        manager.read_bytes.return_value = b"target-png"
        llm_result = ImageRunResult(
            artifacts=(reference,),
            provider="local",
            model="sd-turbo",
            prompt="target",
            size="512x288",
        )
        request = {
            "contract_version": CONTRACT_VERSION,
            "image_style": "Pixel Art",
            "mood_style": "Fantasy",
            "genre": "플랫포머",
            "viewpoint": "사이드뷰",
            "condition": "보석을 모은다.",
            "custom_image": None,
        }
        logic = {
            "contract_version": CONTRACT_VERSION,
            "logic_analysis_id": "logic",
            "genre": "플랫포머",
            "viewpoint": "사이드뷰",
            "mood_style": "Fantasy",
            "core_loop": "collect",
            "features": [],
            "criteria": [],
        }

        with patch(
            "mainflow.nodes.visual_validation.run_node_llm",
            new=AsyncMock(return_value=llm_result),
        ) as run_node_llm:
            content = RunNodeLLMVisualTargetGenerator(manager).generate(request, logic)

        self.assertEqual(content, b"target-png")
        options = run_node_llm.await_args.kwargs["image_options"]
        self.assertEqual(options.artifact_category, "validation")
        self.assertEqual(run_node_llm.await_args.kwargs["output"], "image")
        manager.read_bytes.assert_called_once_with(reference)

    def test_mode_and_attempt_bounds(self) -> None:
        self.assertTrue(visual_validation_enabled("enabled"))
        self.assertFalse(visual_validation_enabled("off"))
        self.assertTrue(visual_force_rounds_enabled("enabled"))
        self.assertFalse(visual_force_rounds_enabled("off"))
        self.assertEqual(visual_attempt_limit("3"), MAX_VISUAL_ATTEMPTS)
        with self.assertRaises(ValueError):
            visual_attempt_limit("4")

    def test_repository_checklist_has_stable_ids(self) -> None:
        checklist = Path(__file__).resolve().parents[1] / "Visual Checklist.md"
        _, ids = load_visual_checklist(checklist)
        self.assertEqual(ids, tuple(f"VC{index:02d}" for index in range(1, 14)))

    def test_vlm_prompt_requires_tile_and_render_only_size_repairs(self) -> None:
        prompt = VisualVLMReviewer._prompt(
            "visual checklist",
            ("VC11", "VC12", "VC13"),
            {
                "contract_version": CONTRACT_VERSION,
                "image_style": "Pixel Art",
                "mood_style": "Fantasy",
                "genre": "플랫포머",
                "viewpoint": "사이드뷰",
                "condition": "보석을 모은다.",
                "custom_image": None,
            },
            [],
        )
        self.assertIn("SpriteRenderer DrawMode.Tiled", prompt)
        self.assertIn("preserve source aspect ratio", prompt)
        self.assertIn("Do not change root gameplay Transform", prompt)
        self.assertIn("visible strings", prompt)

    def test_visual_findings_are_bounded_for_file_repair_layer(self) -> None:
        directives = analyze_visual_findings(
            {
                "findings": [
                    {
                        "severity": "error",
                        "criterion_id": "VC13",
                        "message": "button text is clipped",
                        "recommendation": "resize text container",
                        "suggested_files": ["Assets/UI.cs", "../../outside.cs"],
                    }
                ]
            },
            ["Assets/UI.cs"],
        )
        self.assertEqual(directives[0]["category"], "ui_text")
        self.assertEqual(directives[0]["target_files"], ["Assets/UI.cs"])
        self.assertIn("Collider and Rigidbody geometry", directives[0]["protected_systems"])

    def test_regeneration_runs_before_placement_when_both_are_requested(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace = root / "20261206_01"
            request_path = workspace / "game/asset_requests/image_asset_request.json"
            request_path.parent.mkdir(parents=True)
            request_path.write_text(
                json.dumps(
                    {
                        "assets": [
                            {
                                "asset_id": "stage_background",
                                "asset_type": "image",
                                "purpose": "background",
                                "description": "repeatable ground",
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            project = workspace / "game/unity_project"
            generated = project / "Assets/GameTemplate/Generated"
            generated.mkdir(parents=True)
            (generated / "layout.json").write_text("{}", encoding="utf-8")
            checklist = root / "Visual Checklist.md"
            checklist.write_text("| VC11 | yes | tile | pass |", encoding="utf-8")
            statuses = ["needs_revision", "passed"]
            calls: list[str] = []

            class Reviewer:
                def review(self, **_kwargs):
                    status = statuses.pop(0)
                    return (
                        {
                            "status": status,
                            "score": 90 if status == "passed" else 40,
                            "summary": status,
                            "checklist_results": [],
                            "findings": []
                            if status == "passed"
                            else [
                                {
                                    "severity": "error",
                                    "criterion_id": "VC11",
                                    "message": "background seams",
                                    "recommendation": "draw seamless background",
                                    "suggested_files": [],
                                    "action": "regenerate_asset",
                                    "asset_id": "stage_background",
                                },
                                {
                                    "severity": "warning",
                                    "criterion_id": "VC11",
                                    "message": "background too large",
                                    "recommendation": "reduce renderer scale",
                                    "suggested_files": [
                                        "Assets/GameTemplate/Generated/layout.json"
                                    ],
                                    "action": "adjust_placement",
                                    "asset_id": "",
                                },
                            ],
                        },
                        "test-vlm",
                    )

            workflow = VisualValidationWorkflow(
                editor=root / "Unity.exe",
                timeout_seconds=10,
                checklist_path=checklist,
                source_docs=root,
                attempts=1,
                reviewer_factory=Reviewer,
                capture=_Capture(),
            )
            workflow._hard_validation = lambda *args, **kwargs: VisualRepairOutcome(  # type: ignore[method-assign]
                [], True, True, "ok"
            )
            workflow._rebuild_scene = lambda *_args: calls.append("rebuild")  # type: ignore[method-assign]

            def repair(*args, **kwargs):
                calls.append("placement")
                self.assertEqual(len(args[5]), 1)
                self.assertEqual(args[5][0]["action"], "adjust_placement")
                return VisualRepairOutcome([], True, True, "ok")

            workflow._repair = repair  # type: ignore[method-assign]

            def regenerate(_root, directives, _round):
                calls.append("regenerate")
                self.assertEqual([item["asset_id"] for item in directives], ["stage_background"])
                return ["stage_background"]

            with (
                patch("game_pipeline.visual_validation.regenerate_visual_assets", regenerate),
                patch.dict(
                    "os.environ",
                    {
                        "MAINFLOW_IMAGE_BACKEND": "openai",
                        "MAINFLOW_IMAGE_ASSETS_ENABLED": "1",
                        "MAINFLOW_APPLY_IMAGE_ASSETS": "on",
                    },
                ),
            ):
                result = workflow.run(
                    project_root=project,
                    workspace_root=workspace,
                    request={"contract_version": CONTRACT_VERSION},
                    logic={"features": []},
                    draft={"status": "generated"},
                    record_image=lambda name, _content: {
                        "artifact_id": name,
                        "project_id": workspace.name,
                    },
                )
            self.assertEqual(calls, ["regenerate", "rebuild", "placement"])
            self.assertEqual(result["status"], "passed")
            self.assertEqual(result["attempts"][0]["regenerated_asset_ids"], ["stage_background"])

    def test_visual_asset_regeneration_uses_existing_backend_and_rebinds_image(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            manager = ArtifactManager(directory)
            project_id = manager.create_project(sequence=1)
            workspace = manager.ensure_project(project_id)
            project = workspace / "game/unity_project"
            version = project / "ProjectSettings/ProjectVersion.txt"
            version.parent.mkdir(parents=True)
            version.write_text("m_EditorVersion: 6000.0.71f1", encoding="utf-8")
            manifest = project / "Assets/GameTemplate/Generated/AssetBindingManifest.json"
            manifest.parent.mkdir(parents=True)
            manifest.write_text(
                json.dumps(
                    {
                        "binding_version": "1.0.0",
                        "contract_version": CONTRACT_VERSION,
                        "image_style": "Pixel Art",
                        "entries": [],
                        "missing_required_asset_ids": ["player_icon"],
                        "suppressed_placeholder_image_asset_ids": [],
                        "warnings": [],
                    }
                ),
                encoding="utf-8",
            )
            manager.write_json(
                project_id,
                "game",
                "asset_requests/image_asset_request.json",
                {
                    "contract_version": CONTRACT_VERSION,
                    "request_id": "image-request",
                    "source_design_id": "design",
                    "game_title": "Test",
                    "genre": "Platformer",
                    "asset_type": "image",
                    "image_style": "Pixel Art",
                    "mood_style": "Fantasy",
                    "viewpoint": "사이드뷰",
                    "reference_image": None,
                    "output_directory": "generated/images",
                    "assets": [
                        {
                            "asset_id": "player_icon",
                            "asset_type": "image",
                            "purpose": "player icon",
                            "description": "blue player face",
                            "required": True,
                            "suggested_filename": "player_icon.png",
                            "unity_binding_key": "player_icon",
                            "generation_spec": {
                                "kind": "ui",
                                "width": 4,
                                "height": 4,
                                "transparent": False,
                                "sprite_mode": "single",
                                "pixels_per_unit": 16,
                            },
                        }
                    ],
                },
                producer="test",
            )
            manager.write_json(
                project_id,
                "image",
                "image_draft.json",
                {
                    "contract_version": CONTRACT_VERSION,
                    "draft_id": "image-draft",
                    "status": "failed",
                    "assets": [],
                    "missing_required_asset_ids": ["player_icon"],
                    "notes": ["generator=test"],
                },
                producer="test",
            )
            manager.write_json(
                project_id,
                "validation",
                "image_validation_result.json",
                {
                    "contract_version": CONTRACT_VERSION,
                    "status": "failed",
                    "checks": [
                        {
                            "criterion_id": "image-plan-complete",
                            "passed": False,
                            "message": "failed",
                        }
                    ],
                    "issues": [
                        {
                            "code": "image-plan-complete",
                            "severity": "error",
                            "message": "missing",
                            "target_id": "player_icon",
                        }
                    ],
                    "validated_asset_ids": [],
                    "validated_assets": {
                        "manifest_version": "1.0.0",
                        "contract_version": CONTRACT_VERSION,
                        "assets": [],
                    },
                },
                producer="test",
            )

            assert_in = self.assertIn

            class Generator:
                name = "test-image-backend"

                def generate(self, request):
                    assert_in("blue player face", request.prompt)
                    assert_in("make the face readable", request.prompt)
                    output = io.BytesIO()
                    Image.new("RGBA", (4, 4), (0, 0, 255, 255)).save(output, format="PNG")
                    return output.getvalue()

            generator = Generator()
            applied = regenerate_visual_assets(
                workspace,
                [
                    {
                        "asset_id": "player_icon",
                        "required_change": "make the face readable",
                    }
                ],
                1,
                generator=generator,
            )
            self.assertEqual(applied, ["player_icon"])
            self.assertTrue(
                (
                    project / "Assets/GameTemplate/Generated/AppliedAssets/Images/player_icon.png"
                ).is_file()
            )
            updated = json.loads(manifest.read_text(encoding="utf-8"))
            self.assertEqual(updated["entries"][0]["asset_id"], "player_icon")
            self.assertEqual(updated["missing_required_asset_ids"], [])

    def test_reconciliation_publishes_new_image_selection_and_unity_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            manager = ArtifactManager(directory)
            project_id = manager.create_project(sequence=1)
            workspace = manager.ensure_project(project_id)
            manifest = {
                "binding_version": "1.0.0",
                "contract_version": CONTRACT_VERSION,
                "image_style": "Pixel Art",
                "entries": [
                    {"asset_id": "player_icon", "asset_type": "image"},
                    {"asset_id": "theme", "asset_type": "sound"},
                ],
                "missing_required_asset_ids": [],
                "warnings": [],
            }
            manifest_path = (
                workspace
                / "game/unity_project/Assets/GameTemplate/Generated/AssetBindingManifest.json"
            )
            manifest_path.parent.mkdir(parents=True)
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            old_manifest = manager.write_json(
                project_id, "game", "asset_binding_manifest.json", {"entries": []}, producer="test"
            )
            integrated = manager.write_json(
                project_id,
                "game",
                "integrated_game.json",
                {
                    "status": "integrated",
                    "entry_artifact": None,
                    "game_artifacts": [old_manifest],
                    "asset_binding_manifest": old_manifest,
                    "applied_image_asset_ids": [],
                    "applied_sound_asset_ids": ["theme"],
                    "notes": [],
                },
                producer="test",
            )
            manager.write_json(
                project_id,
                "validation",
                "visual/round_01/image_draft.json",
                {"assets": [{"asset_id": "player_icon"}]},
                producer="test",
            )
            manager.write_json(
                project_id,
                "validation",
                "visual/round_01/image_validation.json",
                {"status": "passed", "validated_asset_ids": ["player_icon"]},
                producer="test",
            )
            patch_result = _reconcile_regenerated_images(
                manager,
                {"project_id": project_id, "integrated_game": integrated},
                {"attempts": [{"regenerated_asset_ids": ["player_icon"]}]},
            )
            updated_game = manager.read_json(patch_result["integrated_game"])
            self.assertEqual(updated_game["applied_image_asset_ids"], ["player_icon"])
            self.assertEqual(manager.read_json(updated_game["asset_binding_manifest"]), manifest)
            self.assertEqual(
                manager.read_json(patch_result["image_validation_result"])["status"],
                "passed",
            )

    def test_vlm_cannot_pass_with_failed_required_criterion(self) -> None:
        results = [
            {
                "criterion_id": f"VC{index:02d}",
                "status": "failed" if index == 1 else "passed",
                "message": "evidence",
                "evidence": [],
            }
            for index in range(1, 14)
        ]
        with self.assertRaises(ValueError):
            VisualVLMReviewer._validate(
                {
                    "status": "passed",
                    "score": 90,
                    "summary": "invalid pass",
                    "checklist_results": results,
                    "findings": [],
                },
                tuple(f"VC{index:02d}" for index in range(1, 14)),
            )

    def test_compact_vlm_payload_is_expanded_to_contract(self) -> None:
        payload = VisualVLMReviewer._normalize(
            {
                "status": "needs_revision",
                "score": 50,
                "summary": "different",
                "results": [{"id": "VC01", "s": "failed", "m": "layout differs"}],
                "findings": [
                    {
                        "sev": "error",
                        "id": "VC01",
                        "problem": "layout differs",
                        "fix": "move player",
                        "files": ["Assets/layout.json"],
                    }
                ],
            }
        )
        self.assertEqual(payload["checklist_results"][0]["criterion_id"], "VC01")
        self.assertEqual(payload["findings"][0]["recommendation"], "move player")

    def test_local_vlm_status_aliases_are_normalized(self) -> None:
        payload = VisualVLMReviewer._normalize(
            {
                "status": "failed",
                "score": 10,
                "summary": "different",
                "results": [{"id": "VC01", "s": "unknown", "m": "not visible"}],
                "findings": [
                    {
                        "sev": "critical",
                        "id": "VC01",
                        "problem": "missing",
                        "fix": "add it",
                        "files": [],
                    }
                ],
            }
        )
        self.assertEqual(payload["status"], "needs_revision")
        self.assertEqual(payload["checklist_results"][0]["status"], "unverifiable")
        self.assertEqual(payload["findings"][0]["severity"], "error")

    def test_workflow_repairs_then_passes_and_never_exceeds_three_attempts(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = root / "unity_project"
            generated = project / "Assets/GameTemplate/Generated"
            generated.mkdir(parents=True)
            (generated / "layout.json").write_text('{"x": 1}', encoding="utf-8")
            checklist = root / "Visual Checklist.md"
            checklist.write_text("| VC01 | yes | layout | pass |", encoding="utf-8")
            statuses = ["needs_revision", "passed"]
            workflow = VisualValidationWorkflow(
                editor=root / "Unity.exe",
                timeout_seconds=10,
                checklist_path=checklist,
                source_docs=root,
                attempts=3,
                target_generator=_Target(),
                reviewer_factory=lambda: _Reviewer(statuses),
                capture=_Capture(),
                repair_factory=_Repair,
            )
            workflow._hard_validation = lambda *args, **kwargs: VisualRepairOutcome(  # type: ignore[method-assign]
                [], True, True, "ok"
            )
            provider_patch = patch.dict("os.environ", {"LLM_VISUAL_VALIDATION_PROVIDER": "local"})
            provider_patch.start()
            self.addCleanup(provider_patch.stop)
            images = []

            def record(name, content):
                images.append(name)
                return {
                    "contract_version": CONTRACT_VERSION,
                    "artifact_id": name,
                    "project_id": "20261030_01",
                    "category": "validation",
                    "relative_path": name,
                    "media_type": "image/png",
                    "size_bytes": len(content),
                    "sha256": "0" * 64,
                    "created_at": "now",
                    "producer": "test",
                }

            result = workflow.run(
                project_root=project,
                workspace_root=root,
                request={
                    "contract_version": CONTRACT_VERSION,
                    "image_style": "Pixel Art",
                    "mood_style": "Fantasy",
                    "genre": "플랫포머",
                    "viewpoint": "사이드뷰",
                    "condition": "보석을 모은다.",
                    "custom_image": None,
                },
                logic={
                    "contract_version": CONTRACT_VERSION,
                    "logic_analysis_id": "logic",
                    "genre": "플랫포머",
                    "viewpoint": "사이드뷰",
                    "mood_style": "Fantasy",
                    "core_loop": "collect",
                    "features": [],
                    "criteria": [],
                },
                draft={
                    "contract_version": CONTRACT_VERSION,
                    "draft_id": "draft",
                    "status": "generated",
                    "engine": "Unity",
                    "entry_scene": "Assets/Scenes/Bootstrap.unity",
                    "source_artifacts": [],
                    "required_image_asset_ids": [],
                    "required_sound_asset_ids": [],
                    "notes": [],
                },
                record_image=record,
            )
            self.assertEqual(result["status"], "passed")
            self.assertEqual(len(result["attempts"]), 2)
            self.assertEqual(
                result["attempts"][0]["modified_files"],
                ["Assets/GameTemplate/Generated/layout.json"],
            )
            self.assertEqual(
                images,
                [
                    "visual/target.png",
                    "visual/initial.png",
                    "visual/vlm_round_01.png",
                ],
            )

    def test_checklist_workflow_does_not_generate_target_image(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = root / "unity_project"
            project.mkdir()
            checklist = root / "Visual Checklist.md"
            checklist.write_text("| VC01 | yes | layout | pass |", encoding="utf-8")
            images: list[str] = []
            target = MagicMock()
            workflow = VisualValidationWorkflow(
                editor=root / "Unity.exe",
                timeout_seconds=10,
                checklist_path=checklist,
                source_docs=root,
                attempts=1,
                target_generator=target,
                review_mode="checklist",
                reviewer_factory=lambda: _Reviewer(["passed"]),
                capture=_Capture(),
            )
            workflow._hard_validation = lambda *args, **kwargs: VisualRepairOutcome(  # type: ignore[method-assign]
                [], True, True, "ok"
            )

            def record(name: str, content: bytes):
                images.append(name)
                return {"artifact_id": name}

            result = workflow.run(
                project_root=project,
                workspace_root=root,
                request={"contract_version": CONTRACT_VERSION, "condition": "생존한다."},
                logic={},
                draft={},
                record_image=record,
            )
            target.generate.assert_not_called()
            self.assertEqual(result["status"], "passed")
            self.assertEqual(result["review_mode"], "checklist")
            self.assertIsNone(result["target_image"])
            self.assertEqual(images, ["visual/initial.png"])

    def test_visual_review_mode_defaults_to_checklist(self) -> None:
        with patch.dict("os.environ", {}, clear=True):
            self.assertEqual(visual_review_mode(), "checklist")
        self.assertEqual(visual_review_mode("legacy"), "legacy")
        with self.assertRaises(ValueError):
            visual_review_mode("unknown")

    def test_visual_repair_rebuilds_saved_scene_before_validation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = root / "unity_project"
            assembler = project / "Assets/GameTemplate/Editor/PresentationSceneAssembler.cs"
            scene = project / "Assets/Scenes/Bootstrap.unity"
            runtime = project / "Assets/GameTemplate/Runtime/Prototype/Presentation.cs"
            for path in (assembler, scene, runtime):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("before", encoding="utf-8")
            workflow = VisualValidationWorkflow(
                editor=root / "Unity.exe",
                timeout_seconds=10,
                checklist_path=root / "Visual Checklist.md",
                source_docs=root,
                attempts=1,
                target_generator=_Target(),
                skip_feature_checks=True,
            )
            events = []

            def codex_repair(_root, _context, _snapshots):
                assembler.write_text("after", encoding="utf-8")
                return RepairPlan(
                    ("Assets/GameTemplate/Editor/PresentationSceneAssembler.cs",),
                    "fix presentation",
                    (),
                )

            def rebuild(_root):
                events.append("rebuild")
                scene.write_text("rebuilt", encoding="utf-8")

            def validate(*_args, **_kwargs):
                events.append("compile")
                return VisualRepairOutcome([], True, False, "ok")

            with (
                patch.dict("os.environ", {"LLM_VISUAL_VALIDATION_PROVIDER": "codex_cli"}),
                patch.object(workflow, "_repair_with_codex", side_effect=codex_repair),
                patch.object(workflow, "_rebuild_scene", side_effect=rebuild),
                patch.object(workflow, "_hard_validation", side_effect=validate),
            ):
                outcome = workflow._repair(project, root, {}, {}, {"summary": "missing"}, [])

            self.assertEqual(events, ["rebuild", "compile"])
            self.assertEqual(scene.read_text(encoding="utf-8"), "rebuilt")
            self.assertIn("Assets/Scenes/Bootstrap.unity", outcome.modified_files)
            self.assertFalse(
                workflow._scene_rebuild_needed(
                    ("Assets/GameTemplate/Runtime/Prototype/Presentation.cs",)
                )
            )

    def test_forced_three_repair_rounds_record_four_gameplay_screens(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = root / "unity_project"
            (project / "Assets").mkdir(parents=True)
            checklist = root / "Visual Checklist.md"
            checklist.write_text("| VC01 | yes | layout | pass |", encoding="utf-8")
            workflow = VisualValidationWorkflow(
                editor=root / "Unity.exe",
                timeout_seconds=10,
                checklist_path=checklist,
                source_docs=root,
                attempts=3,
                target_generator=_Target(),
                reviewer_factory=lambda: _Reviewer(["passed"] * 4),
                capture=_Capture(),
                force_all_rounds=True,
            )
            workflow._hard_validation = lambda *args, **kwargs: VisualRepairOutcome(  # type: ignore[method-assign]
                [], True, True, "ok"
            )
            images = []

            def record(name, content):
                images.append(name)
                return {
                    "contract_version": CONTRACT_VERSION,
                    "artifact_id": name,
                    "project_id": "20261202_03",
                    "category": "validation",
                    "relative_path": name,
                    "media_type": "image/png",
                    "size_bytes": len(content),
                    "sha256": "0" * 64,
                    "created_at": "now",
                    "producer": "test",
                }

            result = workflow.run(
                project_root=project,
                workspace_root=root,
                request={
                    "contract_version": CONTRACT_VERSION,
                    "image_style": "Pixel Art",
                    "mood_style": "Horror",
                    "genre": "뱀서류",
                    "viewpoint": "탑다운",
                    "condition": "몰려오는 적을 피해 생존한다.",
                    "custom_image": None,
                },
                logic={
                    "contract_version": CONTRACT_VERSION,
                    "logic_analysis_id": "logic",
                    "genre": "뱀서류",
                    "viewpoint": "탑다운",
                    "mood_style": "Horror",
                    "core_loop": "survive",
                    "features": [],
                    "criteria": [],
                },
                draft={
                    "contract_version": CONTRACT_VERSION,
                    "draft_id": "draft",
                    "status": "generated",
                    "engine": "Unity",
                    "entry_scene": "Assets/Scenes/Bootstrap.unity",
                    "source_artifacts": [],
                    "required_image_asset_ids": [],
                    "required_sound_asset_ids": [],
                    "notes": [],
                },
                record_image=record,
            )

            self.assertEqual(result["status"], "passed")
            self.assertEqual(result["max_attempts"], 4)
            self.assertEqual(result["max_repair_rounds"], 3)
            self.assertEqual([attempt["attempt"] for attempt in result["attempts"]], [0, 1, 2, 3])
            self.assertEqual(len(result["attempts"]), 4)
            self.assertGreaterEqual(result["timing_seconds"]["total"], 0)
            self.assertGreaterEqual(result["timing_seconds"]["review"], 0)
            self.assertTrue(all("timing_seconds" in attempt for attempt in result["attempts"]))
            self.assertEqual(
                images,
                [
                    "visual/target.png",
                    "visual/initial.png",
                    "visual/vlm_round_01.png",
                    "visual/vlm_round_02.png",
                    "visual/vlm_round_03.png",
                ],
            )

    def test_workflow_captures_and_reviews_when_feature_validation_failed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = root / "unity_project"
            (project / "Assets").mkdir(parents=True)
            checklist = root / "Visual Checklist.md"
            checklist.write_text("| VC01 | yes | layout | pass |", encoding="utf-8")
            workflow = VisualValidationWorkflow(
                editor=root / "Unity.exe",
                timeout_seconds=10,
                checklist_path=checklist,
                source_docs=root,
                attempts=1,
                target_generator=_Target(),
                reviewer_factory=lambda: _Reviewer(["passed"]),
                capture=_Capture(),
            )
            workflow._hard_validation = lambda *args, **kwargs: VisualRepairOutcome(  # type: ignore[method-assign]
                [], True, False, "feature check failed"
            )
            images = []

            def record(name, content):
                images.append(name)
                return {
                    "contract_version": CONTRACT_VERSION,
                    "artifact_id": name,
                    "project_id": "20261202_01",
                    "category": "validation",
                    "relative_path": name,
                    "media_type": "image/png",
                    "size_bytes": len(content),
                    "sha256": "0" * 64,
                    "created_at": "now",
                    "producer": "test",
                }

            result = workflow.run(
                project_root=project,
                workspace_root=root,
                request={
                    "contract_version": CONTRACT_VERSION,
                    "image_style": "Pixel Art",
                    "mood_style": "Dark Fantasy",
                    "genre": "뱀서류",
                    "viewpoint": "탑다운",
                    "condition": "적을 자동 공격하며 생존한다.",
                    "custom_image": None,
                },
                logic={
                    "contract_version": CONTRACT_VERSION,
                    "logic_analysis_id": "logic",
                    "genre": "뱀서류",
                    "viewpoint": "탑다운",
                    "mood_style": "Dark Fantasy",
                    "core_loop": "survive",
                    "features": [],
                    "criteria": [],
                },
                draft={
                    "contract_version": CONTRACT_VERSION,
                    "draft_id": "draft",
                    "status": "failed",
                    "engine": "Unity",
                    "entry_scene": "Assets/Scenes/Bootstrap.unity",
                    "source_artifacts": [],
                    "required_image_asset_ids": [],
                    "required_sound_asset_ids": [],
                    "notes": [],
                },
                record_image=record,
                allow_failed_game=True,
            )

            self.assertEqual(result["status"], "passed")
            self.assertEqual(result["scope"], "diagnostic")
            self.assertEqual(images, ["visual/target.png", "visual/initial.png"])

    def test_diagnostic_hard_validation_skips_repeated_feature_checks(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            validator = MagicMock()
            validator.compile_sources.return_value = MagicMock(
                status="passed",
                unity_log="compiled",
            )
            workflow = VisualValidationWorkflow(
                editor=root / "Unity.exe",
                timeout_seconds=10,
                checklist_path=root / "Visual Checklist.md",
                source_docs=root,
                attempts=1,
                target_generator=_Target(),
            )
            with (
                patch(
                    "game_pipeline.visual_validation.UnityProjectValidator",
                    return_value=validator,
                ),
                patch(
                    "game_pipeline.visual_validation.FeatureChecklistWorkflow"
                ) as feature_workflow,
            ):
                outcome = workflow._hard_validation(
                    root / "unity_project",
                    root,
                    MagicMock(),
                    MagicMock(),
                    allow_failed_game=True,
                )

            self.assertTrue(outcome.compile_passed)
            self.assertFalse(outcome.feature_checklist_passed)
            feature_workflow.assert_not_called()

    def test_invalid_mode_value_is_rejected(self) -> None:
        with patch.dict("os.environ", {}, clear=True), self.assertRaises(ValueError):
            visual_validation_enabled("maybe")


if __name__ == "__main__":
    unittest.main()
