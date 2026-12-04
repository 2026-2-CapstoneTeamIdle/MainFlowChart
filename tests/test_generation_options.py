"""Focused checks for the configurable Generate stage boundaries."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from game_pipeline.unity_project_validator import UnityValidationOutcome
from game_pipeline.visual_validation import VisualValidationWorkflow
from mainflow.nodes.visual_validation import visual_validation_node

from mainflow.nodes.optional_generation import (
    compile_without_feature_checks,
    skip_image_generation,
    skip_image_validation,
    skip_sound_generation,
    skip_sound_validation,
)


def test_disabled_asset_stages_emit_empty_handoff_without_generators() -> None:
    manager = MagicMock()
    manager.write_json.side_effect = lambda _project, _category, filename, data, **_kw: {
        "filename": filename,
        "payload": data,
    }
    with patch("mainflow.nodes.optional_generation.ArtifactManager", return_value=manager):
        image = skip_image_generation({"project_id": "20261204_01"})["image_draft"]
        sound = skip_sound_generation({"project_id": "20261204_01"})["sound_draft"]
        image_check = skip_image_validation({"project_id": "20261204_01"})[
            "image_validation_result"
        ]
        sound_check = skip_sound_validation({"project_id": "20261204_01"})[
            "sound_validation_result"
        ]
    assert image["payload"]["assets"] == []
    assert sound["payload"]["assets"] == []
    assert image_check["payload"]["disabled"] is True
    assert sound_check["payload"]["validated_asset_ids"] == []


def test_disabling_feature_checks_still_requires_unity_compilation() -> None:
    manager = MagicMock()
    manager.read_json.side_effect = lambda ref: (
        {"status": "generated"} if ref == "draft" else {"condition": "test"}
    )
    manager.write_json.side_effect = lambda _project, _category, _filename, data, **_kw: data
    validator = MagicMock()
    validator.compile_sources.return_value = UnityValidationOutcome(
        checks=[{"criterion_id": "unity.source_compile", "passed": False, "message": "CS1002"}],
        issues=[
            {"code": "UNITY_SOURCE_COMPILATION_FAILED", "severity": "error", "message": "CS1002"}
        ],
        unity_log="C# compilation error",
    )
    with (
        patch("mainflow.nodes.optional_generation.ArtifactManager", return_value=manager),
        patch("mainflow.nodes.optional_generation.UnityProjectValidator", return_value=validator),
        patch(
            "mainflow.nodes.optional_generation.repair_with_configured_agent_harness",
            return_value=None,
        ),
    ):
        result = compile_without_feature_checks(
            {
                "project_id": "20261204_01",
                "game_logic_draft": "draft",
                "parsed_request": "request",
            }
        )["game_validation_result"]
    validator.compile_sources.assert_called_once()
    assert result["status"] == "failed"
    assert result["feature_checklist_skipped"] is True
    assert result["issues"][0]["code"] == "UNITY_COMPILE_FAILED"


def test_compile_only_repair_keeps_feature_tests_disabled() -> None:
    manager = MagicMock()
    manager.read_json.side_effect = lambda ref: (
        {"status": "generated"} if ref == "draft" else {"condition": "test"}
    )
    manager.write_json.side_effect = lambda _project, _category, _filename, data, **_kw: data
    failed = UnityValidationOutcome(
        checks=[{"criterion_id": "unity.source_compile", "passed": False, "message": "CS7036"}],
        issues=[
            {"code": "UNITY_SOURCE_COMPILATION_FAILED", "severity": "error", "message": "CS7036"}
        ],
    )
    validator = MagicMock()
    validator.compile_sources.return_value = failed
    repaired = MagicMock(outcome=UnityValidationOutcome())
    with (
        patch("mainflow.nodes.optional_generation.ArtifactManager", return_value=manager),
        patch("mainflow.nodes.optional_generation.UnityProjectValidator", return_value=validator),
        patch(
            "mainflow.nodes.optional_generation.repair_with_configured_agent_harness",
            return_value=repaired,
        ) as repair,
    ):
        result = compile_without_feature_checks(
            {
                "project_id": "20261204_01",
                "game_logic_draft": "draft",
                "parsed_request": "request",
            }
        )["game_validation_result"]
    assert result["status"] == "passed"
    assert result["feature_checklist_skipped"] is True
    assert repair.call_args.kwargs["compile_only"] is True


def test_visual_repair_does_not_reenable_disabled_feature_tests(tmp_path) -> None:
    validator = MagicMock()
    validator.compile_sources.return_value.status = "passed"
    validator.compile_sources.return_value.unity_log = "compiled"
    workflow = VisualValidationWorkflow(
        editor=tmp_path / "Unity",
        timeout_seconds=30,
        checklist_path=tmp_path / "Visual Checklist.md",
        source_docs=tmp_path,
        attempts=1,
        target_generator=MagicMock(),
        capture=MagicMock(),
        skip_feature_checks=True,
    )
    with (
        patch("game_pipeline.visual_validation.UnityProjectValidator", return_value=validator),
        patch("game_pipeline.visual_validation.FeatureChecklistWorkflow") as feature_workflow,
    ):
        outcome = workflow._hard_validation(tmp_path, tmp_path, {}, {})
    assert outcome.compile_passed is True
    assert outcome.feature_checklist_passed is False
    feature_workflow.assert_not_called()


def test_visual_off_skips_ui_capture_as_well() -> None:
    manager = MagicMock()
    manager.write_json.side_effect = lambda _project, _category, _filename, data, **_kw: data
    with (
        patch.dict(
            "os.environ",
            {"MAINFLOW_VISUAL_VALIDATION": "0", "MAINFLOW_SKIP_VISUAL_CAPTURE": "1"},
        ),
        patch("mainflow.nodes.visual_validation.ArtifactManager", return_value=manager),
        patch("mainflow.nodes.visual_validation._audit_applied_ui") as audit,
        patch("mainflow.nodes.visual_validation.run_visual_quality_report", return_value=None),
    ):
        result = visual_validation_node({"project_id": "20261204_01"})["visual_validation_result"]
    assert result["status"] == "skipped"
    audit.assert_not_called()
