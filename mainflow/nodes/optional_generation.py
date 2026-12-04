"""Explicit results for generation stages disabled by the web run options."""

from __future__ import annotations

import os

from game_pipeline.agent_harness_repair import repair_with_configured_agent_harness
from game_pipeline.unity_project_validator import UnityProjectValidator
from mainflow.ArtifactManager import ArtifactManager
from mainflow.contracts import CONTRACT_VERSION, WorkflowState
from mainflow.nodes._common import log


def compile_without_feature_checks(state: WorkflowState) -> WorkflowState:
    """Keep compilation as a safety gate while omitting Unity feature tests."""
    manager = ArtifactManager()
    project_id = state["project_id"]
    draft = manager.read_json(state["game_logic_draft"])
    project_root = manager.ensure_project(project_id) / "game" / "unity_project"
    if draft["status"] != "generated":
        passed, message = False, "Game implementation did not complete."
    else:
        try:
            validator = UnityProjectValidator(
                mode="required",
                unity_editor=os.environ.get("UNITY_EDITOR_PATH"),
                timeout_seconds=int(
                    os.environ.get("MAINFLOW_UNITY_VALIDATION_TIMEOUT_SECONDS", "300")
                ),
            )
            outcome = validator.compile_sources(project_root)
            if outcome.status == "failed":
                log("Unity 컴파일 오류를 CLI Agent에 전달해 수정한 뒤 다시 컴파일합니다.")
                repair_result = repair_with_configured_agent_harness(
                    project_root=project_root,
                    workspace_root=manager.ensure_project(project_id),
                    draft=draft,
                    request=manager.read_json(state["parsed_request"]),
                    initial_outcome=outcome,
                    phase="compile_only",
                    compile_only=True,
                )
                if repair_result is not None:
                    outcome = repair_result.outcome
            passed = outcome.status == "passed"
            message = (
                "Unity compilation passed; feature tests were disabled."
                if passed
                else (
                    outcome.checks[-1]["message"] if outcome.checks else outcome.unity_log[-4000:]
                )
            )
        except Exception as error:  # noqa: BLE001 - persist infrastructure failure
            passed = False
            message = f"{type(error).__name__}: {error}"
    log("기능 검증을 생략하고 Unity 컴파일을 확인합니다.")
    result = {
        "contract_version": CONTRACT_VERSION,
        "status": "passed" if passed else "failed",
        "feature_checklist_skipped": True,
        "asset_generation_ready": passed,
        "checks": [{"criterion_id": "unity.compile_only", "passed": passed, "message": message}],
        "issues": []
        if passed
        else [{"code": "UNITY_COMPILE_FAILED", "severity": "error", "message": message}],
    }
    return {
        "game_validation_result": manager.write_json(
            project_id,
            "validation",
            "game_validation_result.json",
            result,
            producer="compile_without_feature_checks",
        )
    }


def skip_image_generation(state: WorkflowState) -> WorkflowState:
    """Emit an empty image draft while preserving the normal artifact handoff."""
    return _skip_asset(state, "image")


def skip_sound_generation(state: WorkflowState) -> WorkflowState:
    """Emit an empty sound draft while preserving the normal artifact handoff."""
    return _skip_asset(state, "sound")


def _skip_asset(state: WorkflowState, kind: str) -> WorkflowState:
    manager = ArtifactManager()
    log(f"{kind} 생성 옵션이 꺼져 있어 에셋 생성을 생략합니다.")
    return {
        f"{kind}_draft": manager.write_json(
            state["project_id"],
            kind,
            f"{kind}_draft.json",
            {
                "contract_version": CONTRACT_VERSION,
                "draft_id": f"{kind}-draft",
                "status": "generated",
                "assets": [],
                "missing_required_asset_ids": [],
                "notes": ["disabled by generation options"],
            },
            producer=f"skip_{kind}_generation",
        )
    }


def skip_image_validation(state: WorkflowState) -> WorkflowState:
    return _skip_asset_validation(state, "image")


def skip_sound_validation(state: WorkflowState) -> WorkflowState:
    return _skip_asset_validation(state, "sound")


def _skip_asset_validation(state: WorkflowState, kind: str) -> WorkflowState:
    manager = ArtifactManager()
    return {
        f"{kind}_validation_result": manager.write_json(
            state["project_id"],
            "validation",
            f"{kind}_validation_result.json",
            {
                "contract_version": CONTRACT_VERSION,
                "status": "passed",
                "checks": [],
                "issues": [],
                "validated_asset_ids": [],
                "disabled": True,
            },
            producer=f"skip_{kind}_validation",
        )
    }
