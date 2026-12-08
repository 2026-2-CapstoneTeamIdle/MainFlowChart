"""Validate the game-logic draft before asset-specific validation."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import cast

from game_pipeline import GameDevelopmentLoop, UnityProjectGenerator, UnityProjectValidator
from game_pipeline.agent_harness_repair import (
    repair_feature_audit_with_configured_agent,
    repair_with_configured_agent_harness,
)
from game_pipeline.feature_checklist_validation import (
    FeatureChecklistOutcome,
    FeatureChecklistWorkflow,
)
from game_pipeline.feature_evidence_audit import audit_feature_evidence
from game_pipeline.requirement_constraints import forbids_player_projectiles
from game_pipeline.unity_project_validator import UnityValidationOutcome
from mainflow.ArtifactManager import ArtifactManager
from mainflow.contracts import (
    CONTRACT_VERSION,
    GameLogicDraft,
    GameValidationResult,
    LogicAnalysis,
    ParsedRequest,
    ValidateGameAgentInput,
    ValidateGameAgentOutput,
)
from mainflow.nodes._common import log


# Node 계약
# - 이전 Node: design_game_logic
# - 입력 State: project_id, parsed_request, logic_analysis,
#   game_logic_draft
# - 입력 파일: data/parsed_request.json,
#   data/logic_analysis.json, game/game_logic_draft.json
# - 출력 State: game_validation_result(ArtifactReference)
# - 출력 파일: validation/game_validation_result.json
# - 다음 Node: create_asset_validation_spec
def validate_game_node(
    state: ValidateGameAgentInput,
) -> ValidateGameAgentOutput:
    """Validate the draft game using temporary assets."""
    log("임시 에셋을 사용해 설계된 게임을 검증합니다.")

    manager = ArtifactManager()
    try:
        request = cast(ParsedRequest, manager.read_json(state["parsed_request"]))
        logic_analysis = cast(LogicAnalysis, manager.read_json(state["logic_analysis"]))
        draft = cast(GameLogicDraft, manager.read_json(state["game_logic_draft"]))
    except (OSError, ValueError, TypeError, KeyError, UnicodeError) as error:
        result: GameValidationResult = {
            "contract_version": CONTRACT_VERSION,
            "status": "failed",
            "checks": [
                {
                    "criterion_id": "validation.input_artifacts",
                    "passed": False,
                    "message": f"Validation input artifact could not be read: {error}",
                }
            ],
            "issues": [
                {
                    "code": "VALIDATION_INPUT_ARTIFACT_INVALID",
                    "severity": "error",
                    "message": str(error),
                }
            ],
        }
        return _write_result(manager, state["project_id"], result)

    generation_failed = draft["status"] == "failed"
    if generation_failed and draft["entry_scene"] is None:
        result = {
            "contract_version": CONTRACT_VERSION,
            "status": "failed",
            "checks": [
                {
                    "criterion_id": "game.generation",
                    "passed": False,
                    "message": "Game generation failed before Unity validation.",
                }
            ],
            "issues": [
                {
                    "code": "GAME_GENERATION_FAILED",
                    "severity": "error",
                    "message": "; ".join(draft["notes"]),
                }
            ],
        }
        return _write_result(manager, state["project_id"], result)

    source_errors: list[str] = []
    for reference in draft["source_artifacts"]:
        try:
            manager.read_bytes(reference)
        except (OSError, ValueError, TypeError, KeyError, UnicodeError) as error:
            source_errors.append(f"{reference.get('artifact_id', 'unknown')}: {error}")

    mode = os.environ.get("MAINFLOW_UNITY_VALIDATION_MODE", "auto").lower()
    timeout_text = os.environ.get("MAINFLOW_UNITY_VALIDATION_TIMEOUT_SECONDS", "300")
    try:
        timeout_seconds = int(timeout_text)
        validator = UnityProjectValidator(
            mode=mode,  # type: ignore[arg-type]
            unity_editor=os.environ.get("UNITY_EDITOR_PATH"),
            timeout_seconds=timeout_seconds,
        )
        project_root = manager.ensure_project(state["project_id"]) / "game" / "unity_project"
        outcome = validator.validate(
            project_root,
            draft,
            request,
            allow_failed_diagnostic=generation_failed,
        )
        if outcome.status == "failed" and not generation_failed and not source_errors:
            log("후속 게임 검증 실패를 CLI Agent Harness에 전달해 다시 수정합니다.")
            try:
                repair_result = repair_with_configured_agent_harness(
                    project_root=project_root,
                    workspace_root=manager.ensure_project(state["project_id"]),
                    draft=draft,
                    request=request,
                    initial_outcome=outcome,
                    phase="validate_game",
                    record=lambda name, data: manager.write_json(
                        state["project_id"],
                        "validation",
                        f"agent_repair/validate_game/{name}.json",
                        data,
                        producer="validate_game",
                    ),
                )
                if repair_result is not None:
                    outcome = repair_result.outcome
                    manager.write_json(
                        state["project_id"],
                        "validation",
                        "agent_repair/validate_game/result.json",
                        repair_result.to_dict(),
                        producer="validate_game",
                    )
                    log(
                        "CLI Agent Harness가 후속 게임 검증을 "
                        f"{len(repair_result.repair_results)}회 수정 후 통과했습니다."
                    )
            except Exception as repair_error:  # noqa: BLE001 - preserve original evidence
                outcome.checks.append(
                    {
                        "criterion_id": "agent_harness.validate_game_repair",
                        "passed": False,
                        "message": f"Downstream agent repair failed: {repair_error}",
                    }
                )
                outcome.issues.append(
                    {
                        "code": "AGENT_POST_VALIDATION_REPAIR_FAILED",
                        "severity": "error",
                        "message": f"{type(repair_error).__name__}: {repair_error}",
                    }
                )
    except (TypeError, ValueError) as error:
        result = {
            "contract_version": CONTRACT_VERSION,
            "status": "failed",
            "checks": [
                {
                    "criterion_id": "validation.configuration",
                    "passed": False,
                    "message": str(error),
                }
            ],
            "issues": [
                {
                    "code": "VALIDATION_CONFIGURATION_INVALID",
                    "severity": "error",
                    "message": str(error),
                }
            ],
        }
        return _write_result(manager, state["project_id"], result)
    except Exception as error:  # noqa: BLE001 - intentional workflow failure boundary
        # Unity process, filesystem, or adapter failures must not cancel the
        # independent image and sound branches.
        result = {
            "contract_version": CONTRACT_VERSION,
            "status": "failed",
            "checks": [
                {
                    "criterion_id": "unity.validation_execution",
                    "passed": False,
                    "message": f"Unity validation could not complete: {error}",
                }
            ],
            "issues": [
                {
                    "code": "UNITY_VALIDATION_EXECUTION_FAILED",
                    "severity": "error",
                    "message": f"{type(error).__name__}: {error}",
                }
            ],
        }
        return _write_result(manager, state["project_id"], result)

    source_passed = not source_errors
    core_unity_passed = (
        not generation_failed and source_passed and _core_unity_checks_passed(outcome)
    )
    outcome.checks.insert(
        0,
        {
            "criterion_id": "validation.source_artifacts",
            "passed": source_passed,
            "message": (
                "All game source artifacts passed integrity checks"
                if source_passed
                else "Invalid source artifacts: " + "; ".join(source_errors)
            ),
        },
    )
    if source_errors:
        outcome.issues.insert(
            0,
            {
                "code": "GAME_SOURCE_ARTIFACT_INVALID",
                "severity": "error",
                "message": "; ".join(source_errors),
            },
        )

    if generation_failed:
        outcome.checks.insert(
            0,
            {
                "criterion_id": "game.generation",
                "passed": False,
                "message": (
                    "Requested feature generation failed; the diagnostic Unity project was "
                    "validated to collect compile and scene evidence."
                ),
            },
        )
        outcome.issues.insert(
            0,
            {
                "code": "GAME_GENERATION_FAILED",
                "severity": "error",
                "message": "; ".join(draft["notes"]),
            },
        )

    checklist_setting = os.environ.get("MAINFLOW_FEATURE_CHECKLIST_VALIDATION", "1")
    dynamic_checklists = not (
        os.environ.get("MAINFLOW_CODEX_STATIC_CHECKLISTS") == "1"
        and os.environ.get("MAINFLOW_EARLY_FEATURE_CHECKLISTS") != "1"
    )
    strict_dynamic_checklists = os.environ.get("MAINFLOW_DYNAMIC_CHECKLIST_STRICT", "0") == "1"
    checklist_outcome: FeatureChecklistOutcome | None = None
    if (
        not generation_failed
        and outcome.status == "passed"
        and mode != "static"
        and checklist_setting == "1"
    ):
        required_version = validator._read_project_version(project_root)
        editor = validator.unity_editor or validator.find_unity_editor(required_version)
        if editor is None:
            outcome.checks.append(
                {
                    "criterion_id": "unity.feature_checklists",
                    "passed": False,
                    "message": "Unity Editor is required for feature checklist tests.",
                }
            )
            outcome.issues.append(
                {
                    "code": "FEATURE_CHECKLIST_EDITOR_NOT_FOUND",
                    "severity": "error",
                    "message": "Unity Test Framework could not start without a Unity Editor.",
                }
            )
        else:
            checklist_source = Path(
                os.environ.get(
                    "MAINFLOW_FEATURE_CHECKLIST_SOURCE",
                    str(Path(__file__).resolve().parents[2] / "docs"),
                )
            ).resolve()
            checklist_workflow = FeatureChecklistWorkflow(
                unity_editor=editor,
                timeout_seconds=timeout_seconds,
                max_retries=(
                    0
                    if (dynamic_checklists and not strict_dynamic_checklists)
                    or (
                        os.environ.get("MAINFLOW_CODEX_STATIC_CHECKLISTS") == "1"
                        and not strict_dynamic_checklists
                    )
                    else int(os.environ.get("MAINFLOW_FEATURE_CHECKLIST_RETRIES", "10"))
                ),
            )
            try:

                def run_feature_checklists() -> FeatureChecklistOutcome:
                    return checklist_workflow.run(
                        project_root=project_root,
                        workspace_root=manager.ensure_project(state["project_id"]),
                        source_root=checklist_source,
                        compile_validation=lambda changed_root: validator.validate(
                            changed_root,
                            draft,
                            request,
                            allow_failed_diagnostic=False,
                        ),
                        project_id=state["project_id"],
                        logic_analysis=logic_analysis if dynamic_checklists else None,
                        feature_requirements=logic_analysis["features"],
                        excluded_static_feature_ids=(
                            {"FC03"} if forbids_player_projectiles(request["condition"]) else set()
                        ),
                    )

                checklist_outcome = run_feature_checklists()
                checklist_log = checklist_outcome.log
                agent_repair_issues: list[dict[str, str]] = []
                agent_repair_limit = _feature_checklist_agent_repairs()
                if dynamic_checklists and not strict_dynamic_checklists:
                    agent_repair_limit = 0
                for repair_attempt in range(1, agent_repair_limit + 1):
                    if checklist_outcome.status in {"passed", "skipped"}:
                        break
                    if any(
                        issue["code"]
                        in {
                            "DYNAMIC_FEATURE_CHECKLIST_FAILED",
                            "DYNAMIC_TEST_SOURCE_FAILED",
                            "DYNAMIC_TEST_INFRASTRUCTURE_FAILED",
                        }
                        for issue in checklist_outcome.issues
                    ):
                        log("동적 테스트 생성·실행 문제는 게임 코드 수리 대상으로 보내지 않습니다.")
                        break
                    checklist_failure = _checklist_failure_outcome(checklist_outcome)
                    log(
                        "Feature 체크리스트 실패를 CLI Agent Harness에 전달해 "
                        f"다시 수정합니다 ({repair_attempt}/{agent_repair_limit})."
                    )
                    try:
                        repair_result = repair_with_configured_agent_harness(
                            project_root=project_root,
                            workspace_root=manager.ensure_project(state["project_id"]),
                            draft=draft,
                            request=request,
                            initial_outcome=checklist_failure,
                            phase=f"feature_checklist_{repair_attempt}",
                            record=lambda name, data, current_attempt=repair_attempt: (
                                manager.write_json(
                                    state["project_id"],
                                    "validation",
                                    "agent_repair/feature_checklist/"
                                    f"attempt_{current_attempt}/{name}.json",
                                    data,
                                    producer="validate_game",
                                )
                            ),
                        )
                        if repair_result is None:
                            break
                        manager.write_json(
                            state["project_id"],
                            "validation",
                            f"agent_repair/feature_checklist/attempt_{repair_attempt}/result.json",
                            repair_result.to_dict(),
                            producer="validate_game",
                        )
                        checklist_outcome = run_feature_checklists()
                        checklist_log += (
                            "\n--- AGENT FEATURE CHECKLIST REPAIR "
                            f"{repair_attempt} ---\n{checklist_outcome.log}"
                        )
                    except Exception as repair_error:  # noqa: BLE001 - preserve evidence
                        agent_repair_issues.append(
                            {
                                "code": "FEATURE_CHECKLIST_AGENT_REPAIR_FAILED",
                                "severity": "error",
                                "message": f"{type(repair_error).__name__}: {repair_error}",
                            }
                        )
                        break

                _append_checklist_evidence(
                    outcome,
                    checklist_outcome,
                    strict_dynamic=strict_dynamic_checklists,
                    log_text=checklist_log,
                )
                outcome.issues.extend(agent_repair_issues)
            except Exception as error:  # noqa: BLE001 - independent validation boundary
                outcome.checks.append(
                    {
                        "criterion_id": "unity.feature_checklists",
                        "passed": False,
                        "message": f"Feature checklist validation could not complete: {error}",
                    }
                )
                outcome.issues.append(
                    {
                        "code": "FEATURE_CHECKLIST_EXECUTION_FAILED",
                        "severity": "error",
                        "message": f"{type(error).__name__}: {error}",
                    }
                )

    source_repair_applied = False
    if _hard_validation_passed(outcome) and os.environ.get(
        "MAINFLOW_GAME_BUILDER", ""
    ).strip().lower() in {"codex_cli", "claude_code"}:
        critical = _pre_asset_source_criteria(logic_analysis)
        if critical:
            builder = os.environ["MAINFLOW_GAME_BUILDER"].strip().lower()
            workspace = manager.ensure_project(state["project_id"])
            audit_root = workspace / "validation" / "pre_asset_feature_audit"
            for attempt in range(3):
                try:
                    audited = audit_feature_evidence(
                        builder=builder,
                        project_root=project_root,
                        audit_root=audit_root,
                        criteria=critical,
                        features=logic_analysis["features"],
                    )
                except Exception as error:  # noqa: BLE001 - report a bounded audit failure
                    outcome.issues.append(
                        {
                            "code": "PRE_ASSET_SEMANTIC_AUDIT_FAILED",
                            "severity": "error",
                            "message": f"{type(error).__name__}: {error}",
                        }
                    )
                    break
                manager.write_json(
                    state["project_id"],
                    "validation",
                    f"pre_asset_feature_audit_attempt_{attempt}.json",
                    audited,
                    producer="validate_game",
                )
                missing = [
                    item
                    for item in critical
                    if not audited.get(item["criterion_id"], {}).get("satisfied")
                ]
                if not missing:
                    break
                repairable = [
                    item
                    for item in missing
                    if audited.get(item["criterion_id"], {}).get("verification_status")
                    == "unsatisfied"
                ]
                if not repairable or attempt >= 2:
                    for item in missing:
                        evidence = audited.get(item["criterion_id"], {})
                        uncertain = evidence.get("verification_status") in {
                            "audit_unavailable",
                            "evidence_invalid",
                        }
                        outcome.issues.append(
                            {
                                "code": (
                                    "PRE_ASSET_SEMANTIC_UNVERIFIED"
                                    if uncertain
                                    else "PRE_ASSET_SEMANTIC_UNSATISFIED"
                                ),
                                "severity": "warning" if uncertain else "error",
                                "message": f"{item['description']}: {evidence.get('reason', 'No verified source evidence')}",
                            }
                        )
                    break
                log(
                    f"에셋 적용 전 게임 규칙 {len(repairable)}개를 CLI Agent가 수정합니다 ({attempt + 1}/2)."
                )
                try:
                    repaired = repair_feature_audit_with_configured_agent(
                        project_root=project_root,
                        workspace_root=workspace,
                        draft=draft,
                        request=request,
                        findings=[
                            {
                                "criterion_id": item["criterion_id"],
                                "requirement": item["description"],
                                "reason": audited[item["criterion_id"]]["reason"],
                            }
                            for item in repairable
                        ],
                        iteration=attempt + 1,
                    )
                    if repaired is None:
                        break
                    outcome = repaired
                    source_repair_applied = True
                    if outcome.status != "passed":
                        break
                except Exception as error:  # noqa: BLE001 - preserve the failed gate
                    outcome.issues.append(
                        {
                            "code": "PRE_ASSET_SEMANTIC_REPAIR_FAILED",
                            "severity": "error",
                            "message": f"{type(error).__name__}: {error}",
                        }
                    )
                    break

    if (
        source_repair_applied
        and _hard_validation_passed(outcome)
        and checklist_outcome is not None
        and not any(
            check["criterion_id"] == "quality.feature_checklists" for check in outcome.checks
        )
    ):
        # A source repair invalidates checklist evidence gathered from the old code.
        try:
            recheck = FeatureChecklistWorkflow(
                unity_editor=editor,
                timeout_seconds=timeout_seconds,
                max_retries=0,
            ).run(
                project_root=project_root,
                workspace_root=manager.ensure_project(state["project_id"]),
                source_root=checklist_source,
                compile_validation=lambda changed_root: validator.validate(
                    changed_root, draft, request, allow_failed_diagnostic=False
                ),
                project_id=state["project_id"],
                logic_analysis=None,
                feature_requirements=logic_analysis["features"],
                excluded_static_feature_ids=(
                    {"FC03"} if forbids_player_projectiles(request["condition"]) else set()
                ),
            )
            _append_checklist_evidence(outcome, recheck, strict_dynamic=strict_dynamic_checklists)
            log("소스 수리 후 저장된 Feature Checklist를 다시 실행했습니다.")
        except Exception as error:  # noqa: BLE001 - stale evidence must not be accepted
            outcome.issues.append(
                {
                    "code": "POST_REPAIR_CHECKLIST_RECHECK_FAILED",
                    "severity": "error",
                    "message": f"{type(error).__name__}: {error}",
                }
            )

    if outcome.unity_log:
        log_reference = manager.write_text(
            state["project_id"],
            "validation",
            "unity_validation.log",
            outcome.unity_log,
            producer="validate_game",
        )
        for check in outcome.checks:
            if check["criterion_id"] == "unity.batchmode":
                check["message"] += f" (log: {log_reference['artifact_id']})"
                break

    status = "failed" if generation_failed or not _hard_validation_passed(outcome) else "passed"
    result = {
        "contract_version": CONTRACT_VERSION,
        "status": status,
        "asset_generation_ready": core_unity_passed and _core_unity_checks_passed(outcome),
        "checks": outcome.checks,
        "issues": outcome.issues,
    }
    if status == "passed" and os.environ.get("MAINFLOW_GAME_BUILDER", "").strip().lower() in {
        "codex_cli",
        "claude_code",
    }:
        _complete_agent_validation_tasks(manager, state["project_id"], project_root)
    return _write_result(manager, state["project_id"], result)


def _has_error_issues(outcome: UnityValidationOutcome) -> bool:
    return any(issue["severity"] == "error" for issue in outcome.issues)


def _core_unity_checks_passed(outcome: UnityValidationOutcome) -> bool:
    return all(
        any(check["criterion_id"] == criterion_id and check["passed"] for check in outcome.checks)
        for criterion_id in ("unity.batchmode", "unity.runtime_smoke")
    ) and not any(
        issue["severity"] == "error" and issue["code"].startswith("UNITY_")
        for issue in outcome.issues
    )


def _hard_validation_passed(outcome: UnityValidationOutcome) -> bool:
    if _has_error_issues(outcome):
        return False
    advisory_features = {
        match.group(1).lower()
        for issue in outcome.issues
        if issue["code"] == "DYNAMIC_CHECKLIST_ADVISORY"
        for match in [re.match(r"^(DFC\w+)\b", issue["message"])]
        if match is not None
    }
    return all(
        check["passed"]
        or check["criterion_id"].removeprefix("feature_checklist.") in advisory_features
        for check in outcome.checks
    )


def _append_checklist_evidence(
    outcome: UnityValidationOutcome,
    checklist: FeatureChecklistOutcome,
    *,
    strict_dynamic: bool,
    log_text: str | None = None,
) -> None:
    """Keep generated-test findings visible without treating uncorroborated AI tests as hard gates."""

    outcome.unity_log += log_text if log_text is not None else checklist.log
    for item in checklist.results:
        outcome.checks.append(
            {
                "criterion_id": f"feature_checklist.{item.feature_id.lower()}",
                "passed": item.status in {"passed", "skipped"},
                "message": f"{item.feature_name}: {item.status} — {item.message}",
            }
        )
    for issue in checklist.issues:
        is_dynamic_failure = issue["code"] in {
            "FEATURE_CHECKLIST_FAILED",
            "DYNAMIC_TEST_INFRASTRUCTURE_FAILED",
        } and issue["message"].startswith("DFC")
        if is_dynamic_failure and not strict_dynamic:
            outcome.issues.append(
                {
                    **issue,
                    "code": "DYNAMIC_CHECKLIST_ADVISORY",
                    "severity": "warning",
                }
            )
        else:
            outcome.issues.append(issue)


def _pre_asset_source_criteria(logic_analysis: LogicAnalysis) -> list[dict]:
    """Audit a bounded set of explicit mechanics before paying for external art."""

    try:
        limit = int(os.environ.get("MAINFLOW_PRE_ASSET_AUDIT_FEATURE_LIMIT", "8"))
    except ValueError as error:
        raise ValueError("MAINFLOW_PRE_ASSET_AUDIT_FEATURE_LIMIT must be an integer") from error
    if not 0 <= limit <= 20:
        raise ValueError("MAINFLOW_PRE_ASSET_AUDIT_FEATURE_LIMIT must be between 0 and 20")
    user_features = {
        item["feature_id"]: item
        for item in logic_analysis["features"]
        if item.get("origin") == "user"
    }
    asset_terms = (
        "이미지",
        "그림체",
        "스프라이트",
        "실루엣",
        "외형",
        "빛",
        "조명",
        "색",
        "화면",
        "시각",
        "배경",
        "애니메이션",
        "투명",
        "패널",
        "글자",
        "버튼",
        "해상도",
        "여백",
        "겹치",
        "잘리",
        "플레이 시간",
        "진행 시간",
        "분량",
        "1920",
        "1280",
        "hud",
        "ui",
        "사운드",
        "음악",
        "효과음",
        "에셋",
        "image",
        "sprite",
        "audio",
        "sound",
    )
    return [
        item
        for item in logic_analysis["criteria"]
        if item["target"] == "game"
        and item.get("required", True)
        and item["criterion_id"].startswith("logic-")
        and item["criterion_id"][len("logic-") :] in user_features
        and not any(term in item["description"].lower() for term in asset_terms)
        and not re.search(r"\d+(?:\.\d+)?\s*분", item["description"])
    ][:limit]


def _complete_agent_validation_tasks(
    manager: ArtifactManager, project_id: str, project_root: Path
) -> None:
    """Close only the task gates for which validate_game now owns evidence."""

    task_path = project_root / UnityProjectGenerator.IMPLEMENTATION_TASKS_PATH
    if not task_path.is_file():
        return
    plan = json.loads(task_path.read_text(encoding="utf-8"))
    tasks = {item["task_id"]: item for item in plan.get("tasks", [])}
    if "unity-playmode-validation" not in tasks:
        return
    loop = GameDevelopmentLoop(plan)
    if tasks["unity-playmode-validation"]["status"] != "passed":
        loop.mark_passed(
            "unity-playmode-validation", "validate_game Unity compile and Play Mode passed"
        )
    if "quality-evaluation" in tasks and tasks["quality-evaluation"]["status"] != "passed":
        loop.mark_passed("quality-evaluation", "pre-asset source and runtime checks passed")
    loop.require_complete()
    updated = loop.snapshot()
    UnityProjectGenerator().update_implementation_tasks(project_root, updated)
    manager.write_json(
        project_id,
        "game",
        "validated_implementation_tasks.json",
        updated,
        producer="validate_game",
        overwrite=True,
    )


def _feature_checklist_agent_repairs() -> int:
    name = "MAINFLOW_FEATURE_CHECKLIST_AGENT_REPAIRS"
    try:
        value = int(os.environ.get(name, "1"))
    except ValueError as error:
        raise ValueError(f"{name} must be an integer") from error
    if not 0 <= value <= 3:
        raise ValueError(f"{name} must be between 0 and 3")
    return value


def _checklist_failure_outcome(checklist: FeatureChecklistOutcome) -> UnityValidationOutcome:
    from game_pipeline.feature_checklist_validation import prioritize_game_failures

    selected = prioritize_game_failures(checklist.results)
    checks = [
        {
            "criterion_id": f"feature_checklist.{item.feature_id.lower()}",
            "passed": item.status in {"passed", "skipped"},
            "message": f"{item.feature_name}: {item.status} — {item.message}",
        }
        for item in selected
    ]
    issues = [
        {
            "code": item["code"],
            "severity": item["severity"],
            "message": item["message"],
        }
        for item in checklist.issues
        if item["severity"] == "error"
        and any(item["message"].startswith(result.feature_id + " ") for result in selected)
    ]
    if not issues:
        issues = [
            {
                "code": "FEATURE_CHECKLIST_FAILED",
                "severity": "error",
                "message": check["message"],
            }
            for check in checks
            if not check["passed"]
        ]
    return UnityValidationOutcome(checks=checks, issues=issues, unity_log=checklist.log)


def _write_result(
    manager: ArtifactManager,
    project_id: str,
    result: GameValidationResult,
) -> ValidateGameAgentOutput:
    return {
        "game_validation_result": manager.write_json(
            project_id,
            "validation",
            "game_validation_result.json",
            result,
            producer="validate_game",
        )
    }
