import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from game_pipeline.feature_checklist_validation import ChecklistResult, FeatureChecklistOutcome
from game_pipeline.unity_project_validator import UnityValidationOutcome
from mainflow.langgraph_game_flow_skeleton import build_graph
from mainflow.nodes.generate_image import generate_image_node
from mainflow.nodes.generate_sound import generate_sound_node
from mainflow.nodes.validate_game import (
    _append_checklist_evidence,
    _complete_agent_validation_tasks,
    _hard_validation_passed,
    _has_error_issues,
    _pre_asset_source_criteria,
    validate_game_node,
)


def test_unity_validation_precedes_external_asset_generation() -> None:
    edges = {(edge.source, edge.target) for edge in build_graph().get_graph().edges}
    assert ("design_game_logic", "validate_game") in edges
    assert ("validate_game", "generate_image") in edges
    assert ("validate_game", "generate_sound") in edges
    assert ("design_game_logic", "generate_image") not in edges


def test_failed_unity_gate_skips_image_and_sound_providers(tmp_path: Path) -> None:
    state = {
        "project_id": "test",
        "game_logic_draft": {"kind": "draft"},
        "game_validation_result": {"kind": "validation"},
    }
    for module, node, output_key in (
        ("mainflow.nodes.generate_image", generate_image_node, "image_draft"),
        ("mainflow.nodes.generate_sound", generate_sound_node, "sound_draft"),
    ):
        manager = MagicMock()
        manager.read_json.side_effect = lambda ref: {
            "status": "generated" if ref["kind"] == "draft" else "failed"
        }
        manager.ensure_project.return_value = tmp_path
        manager.write_json.return_value = {"artifact_id": output_key}
        with (
            patch(f"{module}.ArtifactManager", return_value=manager),
            patch(f"{module}.ApiUsageRecorder"),
            patch(
                f"{module}.create_image_generator"
                if output_key == "image_draft"
                else f"{module}.primary_provider",
                side_effect=AssertionError("external provider must not be called"),
            ),
        ):
            assert node(state)[output_key] == {"artifact_id": output_key}


@pytest.mark.parametrize(
    "module,node,planning_function",
    [
        ("mainflow.nodes.generate_image", generate_image_node, "plan_assets"),
        ("mainflow.nodes.generate_sound", generate_sound_node, "plan_sound_assets"),
    ],
)
def test_core_unity_pass_allows_assets_after_quality_failure(
    tmp_path: Path, module, node, planning_function: str
) -> None:
    manager = MagicMock()
    manager.read_json.side_effect = lambda ref: (
        {"status": "generated"}
        if ref["kind"] == "draft"
        else {"status": "failed", "asset_generation_ready": True}
        if ref["kind"] == "validation"
        else {"reference_image": None, "image_style": "Pixel Art"}
        if ref["kind"] == "assets"
        else {}
    )
    manager.ensure_project.return_value = tmp_path
    state = {
        "project_id": "test",
        "game_logic_draft": {"kind": "draft"},
        "game_validation_result": {"kind": "validation"},
        "parsed_request": {"kind": "request"},
        "analysis": {"kind": "analysis"},
        "logic_analysis": {"kind": "logic"},
        "image_asset_request": {"kind": "assets"},
        "sound_asset_request": {"kind": "assets"},
    }
    with (
        patch(f"{module}.ArtifactManager", return_value=manager),
        patch(f"{module}.{planning_function}", side_effect=RuntimeError("asset planning reached")),
    ):
        with pytest.raises(RuntimeError, match="asset planning reached"):
            node(state)


def test_early_source_audit_excludes_asset_only_requirements() -> None:
    logic = {
        "features": [
            {"feature_id": "user-1", "origin": "user"},
            {"feature_id": "user-2", "origin": "user"},
        ],
        "criteria": [
            {
                "criterion_id": "logic-user-1",
                "target": "game",
                "description": "회전 발판 위에서 이동하고 점프한다",
            },
            {
                "criterion_id": "logic-user-2",
                "target": "game",
                "description": "이미지와 사운드를 적용한다",
            },
        ],
    }
    assert [item["criterion_id"] for item in _pre_asset_source_criteria(logic)] == ["logic-user-1"]


def test_early_source_audit_excludes_visual_requirements_before_assets() -> None:
    logic = {
        "features": [
            {"feature_id": "user-1", "origin": "user"},
            {"feature_id": "user-2", "origin": "user"},
        ],
        "criteria": [
            {
                "criterion_id": "logic-user-1",
                "target": "game",
                "description": "수정 칼날은 빛나며 플레이어 주변을 회전한다",
            },
            {
                "criterion_id": "logic-user-2",
                "target": "game",
                "description": "보스를 처치하면 승리 상태가 된다",
            },
        ],
    }
    assert [item["criterion_id"] for item in _pre_asset_source_criteria(logic)] == ["logic-user-2"]


def test_early_source_audit_excludes_runtime_duration_and_hud_layout() -> None:
    logic = {
        "features": [
            {"feature_id": "user-1", "origin": "user"},
            {"feature_id": "user-2", "origin": "user"},
            {"feature_id": "user-3", "origin": "user"},
        ],
        "criteria": [
            {
                "criterion_id": "logic-user-1",
                "target": "game",
                "description": "한 판의 목표 진행 시간은 약 2분이다. 90초에 보스가 등장한다.",
            },
            {
                "criterion_id": "logic-user-2",
                "target": "game",
                "description": "패널 안쪽에 넉넉한 여백이 있다. 1920×1080에서 글자와 버튼이 겹치지 않는다.",
            },
            {
                "criterion_id": "logic-user-3",
                "target": "game",
                "description": "보스를 처치하면 승리 상태가 된다",
            },
        ],
    }
    assert [item["criterion_id"] for item in _pre_asset_source_criteria(logic)] == ["logic-user-3"]


def test_generated_checklist_failures_are_advisory_unless_strict() -> None:
    checklist = FeatureChecklistOutcome(
        "failed",
        1,
        [ChecklistResult("DFC003_01", "이동", "failed", "expected motion", "test")],
        [
            {
                "code": "FEATURE_CHECKLIST_FAILED",
                "severity": "error",
                "message": "DFC003_01: no motion",
            }
        ],
        "nunit evidence",
    )
    outcome = UnityValidationOutcome(checks=[], issues=[], unity_log="")
    _append_checklist_evidence(outcome, checklist, strict_dynamic=False)
    assert outcome.issues[0]["code"] == "DYNAMIC_CHECKLIST_ADVISORY"
    assert outcome.checks[0]["passed"] is False
    assert not _has_error_issues(outcome)
    assert _hard_validation_passed(outcome)

    strict = UnityValidationOutcome(checks=[], issues=[], unity_log="")
    _append_checklist_evidence(strict, checklist, strict_dynamic=True)
    assert _has_error_issues(strict)
    assert not _hard_validation_passed(strict)


def test_dynamic_infrastructure_failure_is_advisory_only_for_its_feature() -> None:
    checklist = FeatureChecklistOutcome(
        "failed",
        1,
        [
            ChecklistResult(
                "DFC003_01", "이동", "failed", "Unity timed out", "test", "infrastructure"
            ),
            ChecklistResult("DFC004_01", "공격", "failed", "no damage", "test"),
        ],
        [
            {
                "code": "DYNAMIC_TEST_INFRASTRUCTURE_FAILED",
                "severity": "warning",
                "message": "DFC003_01 이동: Unity timed out",
            }
        ],
        "nunit evidence",
    )
    outcome = UnityValidationOutcome(checks=[], issues=[], unity_log="")

    _append_checklist_evidence(outcome, checklist, strict_dynamic=False)

    assert outcome.issues[0]["code"] == "DYNAMIC_CHECKLIST_ADVISORY"
    assert not _hard_validation_passed(outcome)
    outcome.checks[1]["passed"] = True
    assert _hard_validation_passed(outcome)


def test_dynamic_checklist_failure_does_not_block_validated_game(tmp_path: Path) -> None:
    manager = MagicMock()
    manager.read_json.side_effect = [
        {"condition": "플레이어 이동"},
        {
            "features": [{"feature_id": "user-1", "origin": "user"}],
            "criteria": [
                {
                    "criterion_id": "logic-user-1",
                    "target": "game",
                    "description": "플레이어가 이동한다",
                }
            ],
        },
        {"status": "generated", "source_artifacts": [], "notes": []},
    ]
    manager.ensure_project.return_value = tmp_path
    manager.write_json.return_value = {"artifact_id": "result"}
    validator = MagicMock()
    validator.validate.return_value = UnityValidationOutcome(
        checks=[
            {"criterion_id": "unity.batchmode", "passed": True, "message": "passed"},
            {"criterion_id": "unity.runtime_smoke", "passed": True, "message": "passed"},
        ],
        issues=[],
        unity_log="",
    )
    validator._read_project_version.return_value = "6000.2.8f1"
    validator.unity_editor = tmp_path / "Unity.exe"
    checklist = FeatureChecklistOutcome(
        "failed",
        1,
        [ChecklistResult("DFC003_01", "이동", "failed", "expected motion", "test")],
        [
            {
                "code": "FEATURE_CHECKLIST_FAILED",
                "severity": "error",
                "message": "DFC003_01: no motion",
            }
        ],
        "nunit evidence",
    )
    workflow = MagicMock()
    workflow.run.return_value = checklist
    state = {
        "project_id": "test",
        "parsed_request": {"artifact_id": "request"},
        "logic_analysis": {"artifact_id": "logic"},
        "game_logic_draft": {"artifact_id": "draft"},
    }
    with (
        patch("mainflow.nodes.validate_game.ArtifactManager", return_value=manager),
        patch("mainflow.nodes.validate_game.UnityProjectValidator", return_value=validator),
        patch("mainflow.nodes.validate_game.FeatureChecklistWorkflow", return_value=workflow),
        patch(
            "mainflow.nodes.validate_game.audit_feature_evidence",
            return_value={"logic-user-1": {"satisfied": True}},
        ) as audit,
        patch(
            "mainflow.nodes.validate_game.repair_with_configured_agent_harness",
            side_effect=AssertionError("generated test must not modify game code"),
        ),
        patch.dict(
            "os.environ",
            {
                "MAINFLOW_GAME_BUILDER": "codex_cli",
                "MAINFLOW_FEATURE_CHECKLIST_VALIDATION": "1",
                "MAINFLOW_DYNAMIC_CHECKLIST_STRICT": "0",
            },
        ),
    ):
        assert validate_game_node(state)["game_validation_result"] == {"artifact_id": "result"}
    audit.assert_called_once()
    result = next(
        call.args[3]
        for call in manager.write_json.call_args_list
        if call.args[2] == "game_validation_result.json"
    )
    assert result["status"] == "passed"
    assert result["asset_generation_ready"] is True
    assert any(issue["code"] == "DYNAMIC_CHECKLIST_ADVISORY" for issue in result["issues"])


def test_source_repair_rechecks_saved_checklist(tmp_path: Path) -> None:
    manager = MagicMock()
    manager.read_json.side_effect = [
        {"condition": "플레이어 이동"},
        {
            "features": [{"feature_id": "user-1", "origin": "user"}],
            "criteria": [
                {
                    "criterion_id": "logic-user-1",
                    "target": "game",
                    "description": "플레이어가 이동한다",
                }
            ],
        },
        {"status": "generated", "source_artifacts": [], "notes": []},
    ]
    manager.ensure_project.return_value = tmp_path
    manager.write_json.return_value = {"artifact_id": "result"}
    validator = MagicMock()
    validator.validate.return_value = UnityValidationOutcome()
    validator._read_project_version.return_value = "6000.2.8f1"
    validator.unity_editor = tmp_path / "Unity.exe"
    workflow = MagicMock()
    workflow.run.return_value = FeatureChecklistOutcome("passed", 1, [], [], "")
    state = {
        "project_id": "test",
        "parsed_request": {"artifact_id": "request"},
        "logic_analysis": {"artifact_id": "logic"},
        "game_logic_draft": {"artifact_id": "draft"},
    }
    with (
        patch("mainflow.nodes.validate_game.ArtifactManager", return_value=manager),
        patch("mainflow.nodes.validate_game.UnityProjectValidator", return_value=validator),
        patch("mainflow.nodes.validate_game.FeatureChecklistWorkflow", return_value=workflow),
        patch(
            "mainflow.nodes.validate_game.audit_feature_evidence",
            side_effect=[
                {
                    "logic-user-1": {
                        "satisfied": False,
                        "verification_status": "unsatisfied",
                        "reason": "missing movement",
                    }
                },
                {"logic-user-1": {"satisfied": True}},
            ],
        ),
        patch(
            "mainflow.nodes.validate_game.repair_feature_audit_with_configured_agent",
            return_value=UnityValidationOutcome(),
        ) as repair,
        patch.dict(
            "os.environ",
            {"MAINFLOW_GAME_BUILDER": "codex_cli", "MAINFLOW_FEATURE_CHECKLIST_VALIDATION": "1"},
        ),
    ):
        validate_game_node(state)
    repair.assert_called_once()
    assert workflow.run.call_count == 2
    assert workflow.run.call_args_list[1].kwargs["logic_analysis"] is None


def test_validate_game_closes_deferred_agent_tasks(tmp_path: Path) -> None:
    root = tmp_path / "unity"
    generated = root / "Assets/GameTemplate/Generated"
    generated.mkdir(parents=True)
    settings = root / "ProjectSettings"
    settings.mkdir()
    (settings / "ProjectVersion.txt").write_text("m_EditorVersion: 6000.2.8f1")
    tasks = []
    for task_id, status, dependency in (
        ("design-review", "passed", []),
        ("unity-project-generation", "passed", ["design-review"]),
        ("project-context-review", "passed", ["unity-project-generation"]),
        ("unity-playmode-validation", "pending", ["project-context-review"]),
        ("quality-evaluation", "pending", ["unity-playmode-validation"]),
    ):
        tasks.append(
            {
                "task_id": task_id,
                "status": status,
                "dependencies": dependency,
                "attempts": int(status == "passed"),
                "max_attempts": 1,
                "last_error": None,
                "evidence": [],
            }
        )
    plan = {
        "plan_version": "1.0.0",
        "genre": "Platformer",
        "time_budget_seconds": 600,
        "tasks": tasks,
    }
    (generated / "ImplementationTasks.json").write_text(json.dumps(plan), encoding="utf-8")
    (generated / "GameLogicDesign.json").write_text("{}", encoding="utf-8")
    manager = MagicMock()
    _complete_agent_validation_tasks(manager, "test", root)
    saved = json.loads((generated / "ImplementationTasks.json").read_text(encoding="utf-8"))
    assert all(item["status"] == "passed" for item in saved["tasks"])
    manager.write_json.assert_called_once()
