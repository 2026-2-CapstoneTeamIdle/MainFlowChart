"""Optional checklist-based visual review and bounded repair Node."""

from __future__ import annotations

import asyncio
import base64
import json
import os
from pathlib import Path
from typing import cast

from game_pipeline import UnityProjectGenerator
from game_pipeline.unity_project_validator import UnityProjectValidator
from game_pipeline.visual_quality_report import (
    DEFAULT_VISUAL_QUALITY_MODEL,
    VISUAL_QUALITY_MODEL_ENV,
    UnityVisualQualityCapture,
    VisualQualityReviewer,
    build_visual_quality_report,
    compare_source_snapshots,
    create_visual_quality_run_id,
    render_visual_quality_html,
    snapshot_project_source,
    visual_quality_enabled,
)
from game_pipeline.visual_validation import (
    DEFAULT_VLM_MODEL,
    VISUAL_MODEL_ENV,
    VISUAL_PROJECT_ROOT,
    UnityVisualCapture,
    VisualValidationWorkflow,
    build_visual_target_prompt,
    visual_attempt_limit,
    visual_force_rounds_enabled,
    visual_review_mode,
    visual_validation_enabled,
)
from mainflow.ArtifactManager import ArtifactManager
from mainflow.contracts import (
    CONTRACT_VERSION,
    ArtifactReference,
    GameLogicDraft,
    GameValidationResult,
    LogicAnalysis,
    ParsedRequest,
    VisualQualityReport,
    VisualValidationAgentInput,
    VisualValidationAgentOutput,
    VisualValidationResult,
)
from mainflow.nodes._common import log
from MCP import ImageGenerationOptions, ImageRunResult, run_node_llm

VISUAL_TARGET_AI_ENV = "MAINFLOW_VISUAL_TARGET_AI"
VISUAL_TARGET_PROVIDER_ENV = "LLM_VISUAL_TARGET_IMAGE_PROVIDER"
VISUAL_TARGET_MODEL_ENV = "LLM_VISUAL_TARGET_IMAGE_MODEL"
VISUAL_TARGET_SIZE_ENV = "MAINFLOW_VISUAL_TARGET_SIZE"
VISUAL_TARGET_STEPS_ENV = "MAINFLOW_VISUAL_TARGET_STEPS"
DEFAULT_VISUAL_TARGET_AI = "sd_turbo"
DEFAULT_VISUAL_TARGET_SIZE = "512x288"
DEFAULT_VISUAL_TARGET_STEPS = 2
VISUAL_CAPTURE_TIMEOUT_ENV = "MAINFLOW_VISUAL_CAPTURE_TIMEOUT_SECONDS"
DEFAULT_VISUAL_CAPTURE_TIMEOUT_SECONDS = 900


def _visual_capture_timeout_seconds() -> int:
    timeout = int(
        os.environ.get(
            VISUAL_CAPTURE_TIMEOUT_ENV,
            str(DEFAULT_VISUAL_CAPTURE_TIMEOUT_SECONDS),
        )
    )
    if timeout < 1:
        raise ValueError(f"{VISUAL_CAPTURE_TIMEOUT_ENV} must be positive")
    return timeout


class RunNodeLLMVisualTargetGenerator:
    """Generate a comparison-only target without touching the asset backend."""

    def __init__(self, manager: ArtifactManager) -> None:
        self.manager = manager

    def generate(self, request: ParsedRequest, logic: LogicAnalysis) -> bytes:
        prompt = build_visual_target_prompt(request, logic)
        named_ai = os.environ.get(VISUAL_TARGET_AI_ENV, DEFAULT_VISUAL_TARGET_AI).strip()
        provider = os.environ.get(VISUAL_TARGET_PROVIDER_ENV, "local").strip().lower()
        if provider == "openai":
            model = os.environ.get(VISUAL_TARGET_MODEL_ENV, "gpt-image-2.5-sunburst")
            from openai import OpenAI

            response = OpenAI().images.generate(
                model=model,
                prompt=(
                    "Create one comparison-only gameplay reference image. "
                    "Do not create reusable sprites or textures. " + prompt
                ),
                size="1536x1024",
                quality="medium",
            )
            if not response.data or not response.data[0].b64_json:
                raise RuntimeError("OpenAI visual target returned no image data")
            return base64.b64decode(response.data[0].b64_json, validate=True)
        model_arguments = (
            {"ai": named_ai}
            if named_ai
            else {
                "provider": provider,
                "model": os.environ.get(VISUAL_TARGET_MODEL_ENV, "sd-turbo"),
            }
        )
        result = asyncio.run(
            run_node_llm(
                prompt,
                system_prompt=(
                    "Create one coherent gameplay reference image for visual validation only. "
                    "Do not create reusable sprites, textures, logos, captions, or a device frame."
                ),
                **model_arguments,
                output="image",
                image_options=ImageGenerationOptions(
                    size=os.environ.get(VISUAL_TARGET_SIZE_ENV, DEFAULT_VISUAL_TARGET_SIZE),
                    steps=int(
                        os.environ.get(
                            VISUAL_TARGET_STEPS_ENV,
                            str(DEFAULT_VISUAL_TARGET_STEPS),
                        )
                    ),
                    negative_prompt=(
                        "key art, poster, logo, watermark, caption, device frame, blurry UI, "
                        "unreadable gameplay"
                    ),
                    filename_prefix="visual_target_source",
                    artifact_category="validation",
                ),
            )
        )
        if not isinstance(result, ImageRunResult) or len(result.artifacts) != 1:
            raise RuntimeError("Visual target generation must return exactly one image artifact")
        return self.manager.read_bytes(result.artifacts[0])


# Node 계약
# - 이전 Node: apply_assets_to_game(운영) 또는 validate_game(game-test)
# - 입력 State: project_id, parsed_request, logic_analysis, game_logic_draft,
#   game_validation_result, integrated_game(운영에서만)
# - 입력 파일: game/unity_project, Visual Checklist.md
# - 출력 State: visual_validation_result(ArtifactReference)
# - 출력 파일: validation/visual_validation_result.json,
#   validation/visual/initial.png, validation/visual/vlm_round_NN.png,
#   validation/visual/target.png(Legacy 전용),
#   validation/visual_quality/{run_id}/report.json,
#   validation/visual_quality/{run_id}/report.html(선택)
# - 다음 Node: final_validation
def visual_validation_node(
    state: VisualValidationAgentInput,
) -> VisualValidationAgentOutput:
    manager = ArtifactManager()
    project_id = state["project_id"]
    review_mode = visual_review_mode()
    allow_failed_game = False
    ui_readability = (
        None
        if os.environ.get("MAINFLOW_SKIP_VISUAL_CAPTURE") == "1"
        else _audit_applied_ui(manager, state)
    )

    if not visual_validation_enabled():
        log("시각 검증 모드가 꺼져 있어 VLM 캡처/수정 단계를 건너뜁니다.")
        result: VisualValidationResult = {
            "report_version": "1.0.0",
            "contract_version": CONTRACT_VERSION,
            "mode": "disabled",
            "review_mode": review_mode,
            "status": "skipped",
            "model": "none",
            "max_attempts": visual_attempt_limit() + 1,
            "max_repair_rounds": visual_attempt_limit(),
            "attempts": [],
            "target_image": None,
            "summary": "MAINFLOW_VISUAL_VALIDATION is disabled.",
        }
        if ui_readability is not None:
            result["ui_readability"] = ui_readability
        quality_report = run_visual_quality_report(manager, state)
        _attach_quality_report(result, quality_report)
        return _write_result(manager, project_id, result)

    log(
        (
            "목표 화면과 Unity 캡처를 비교하는 Legacy 검증을 실행합니다."
            if review_mode == "legacy"
            else "Unity 화면을 캡처해 시각 체크리스트로 평가합니다."
        )
        + f" 최대 {visual_attempt_limit()}회 수정합니다."
    )
    try:
        request = cast(ParsedRequest, manager.read_json(state["parsed_request"]))
        logic = cast(LogicAnalysis, manager.read_json(state["logic_analysis"]))
        draft = cast(GameLogicDraft, manager.read_json(state["game_logic_draft"]))
        game_validation = cast(
            GameValidationResult,
            manager.read_json(state["game_validation_result"]),
        )
        allow_failed_game = game_validation["status"] != "passed" or draft["status"] == "failed"
        if allow_failed_game:
            log(
                "게임 기능 검증은 실패했지만 실행 가능한 진단용 프로젝트로 "
                "화면 캡처와 VLM 검증을 계속합니다."
            )

        workspace_root = manager.ensure_project(project_id)
        project_root = manager.resolve_project_path(project_id, VISUAL_PROJECT_ROOT)
        required_version = UnityProjectValidator._read_project_version(project_root)
        editor = UnityProjectValidator.find_unity_editor(required_version)
        if editor is None:
            raise RuntimeError(
                "Visual validation mode requires a Unity Editor with graphical rendering support"
            )

        repository_root = Path(__file__).resolve().parents[2]

        def record_image(filename: str, content: bytes):
            return manager.write_bytes(
                project_id,
                "validation",
                filename,
                content,
                producer="visual_validation",
                media_type="image/png",
            )

        result = VisualValidationWorkflow(
            editor=editor,
            timeout_seconds=int(os.environ.get("MAINFLOW_UNITY_VALIDATION_TIMEOUT_SECONDS", "300")),
            checklist_path=repository_root
            / ("Visual Checklist Legacy.md" if review_mode == "legacy" else "Visual Checklist.md"),
            source_docs=repository_root / "docs",
            attempts=visual_attempt_limit(),
            target_generator=(
                RunNodeLLMVisualTargetGenerator(manager) if review_mode == "legacy" else None
            ),
            review_mode=review_mode,
            capture=UnityVisualCapture(editor, _visual_capture_timeout_seconds()),
            force_all_rounds=visual_force_rounds_enabled(),
            skip_feature_checks=os.environ.get("MAINFLOW_SKIP_FEATURE_CHECKLISTS") == "1",
        ).run(
            project_root=project_root,
            workspace_root=workspace_root,
            request=request,
            logic=logic,
            draft=draft,
            record_image=record_image,
            allow_failed_game=allow_failed_game,
        )
    except Exception as error:  # noqa: BLE001 - persist failure at the workflow boundary
        result = {
            "report_version": "1.0.0",
            "contract_version": CONTRACT_VERSION,
            "mode": "enabled",
            "review_mode": review_mode,
            "status": "failed",
            "model": os.environ.get(VISUAL_MODEL_ENV, DEFAULT_VLM_MODEL),
            "max_attempts": visual_attempt_limit() + 1,
            "max_repair_rounds": visual_attempt_limit(),
            "attempts": [],
            "target_image": None,
            "summary": f"{type(error).__name__}: {error}",
        }
        if allow_failed_game:
            result["scope"] = "diagnostic"
            result["limitations"] = [
                "Upstream game validation did not pass. Visual results are diagnostic and "
                "must not be treated as evidence of a complete or playable game."
            ]
    if ui_readability is not None:
        result["ui_readability"] = ui_readability
    quality_report = run_visual_quality_report(
        manager,
        state,
        allow_failed_game=allow_failed_game,
    )
    _attach_quality_report(result, quality_report)
    try:
        asset_patch = _reconcile_regenerated_images(manager, state, result)
    except Exception as error:  # noqa: BLE001 - keep VLM evidence when asset reconciliation fails
        result["status"] = "failed"
        result["summary"] += f" Asset reconciliation failed: {type(error).__name__}: {error}"
        asset_patch = {}
    return {**_write_result(manager, project_id, result), **asset_patch}


def _reconcile_regenerated_images(
    manager: ArtifactManager,
    state: VisualValidationAgentInput,
    result: VisualValidationResult,
) -> VisualValidationAgentOutput:
    """Publish the replacement selection and updated Unity package to downstream nodes."""

    if not any(attempt.get("regenerated_asset_ids") for attempt in result["attempts"]):
        return {}
    project_id = state["project_id"]
    project_root = manager.ensure_project(project_id)
    rounds = sorted((project_root / "validation/visual").glob("round_*/image_draft.json"))
    if not rounds:
        raise FileNotFoundError("Regenerated image draft is missing")
    draft = manager.write_json(
        project_id,
        "image",
        "visual_repair/image_draft_final.json",
        json.loads(rounds[-1].read_text(encoding="utf-8")),
        producer="visual_validation",
    )
    validation = manager.write_json(
        project_id,
        "validation",
        "visual/image_validation_final.json",
        json.loads(rounds[-1].with_name("image_validation.json").read_text(encoding="utf-8")),
        producer="visual_validation",
    )
    patch: VisualValidationAgentOutput = {
        "image_draft": draft,
        "image_validation_result": validation,
    }
    integrated_reference = state.get("integrated_game")
    if integrated_reference is None:
        return patch
    integrated = manager.read_json(integrated_reference)
    manifest_path = (
        project_root / "game/unity_project/Assets/GameTemplate/Generated/AssetBindingManifest.json"
    )
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest_reference = manager.write_json(
        project_id,
        "game",
        "asset_binding_manifest_visual.json",
        manifest,
        producer="visual_validation",
    )
    old_manifest = integrated.get("asset_binding_manifest")
    old_entry = integrated.get("entry_artifact")
    integrated["game_artifacts"] = [
        item
        for item in integrated["game_artifacts"]
        if item["artifact_id"]
        not in {ref["artifact_id"] for ref in (old_manifest, old_entry) if ref is not None}
    ]
    integrated["game_artifacts"].append(manifest_reference)
    integrated["asset_binding_manifest"] = manifest_reference
    integrated["applied_image_asset_ids"] = [
        entry["asset_id"] for entry in manifest["entries"] if entry["asset_type"] == "image"
    ]
    integrated["suppressed_placeholder_image_asset_ids"] = manifest.get(
        "suppressed_placeholder_image_asset_ids", []
    )
    if old_entry is not None:
        archive = manager.write_bytes(
            project_id,
            "game",
            "visual_integrated_unity_project.zip",
            UnityProjectGenerator().create_archive(project_root / "game/unity_project"),
            producer="visual_validation",
            media_type="application/zip",
        )
        integrated["entry_artifact"] = archive
        integrated["game_artifacts"].append(archive)
    integrated["notes"].append("VLM 요청으로 이미지를 재생성하고 Unity 바인딩을 갱신함")
    patch["integrated_game"] = manager.write_json(
        project_id,
        "game",
        "integrated_game_visual.json",
        integrated,
        producer="visual_validation",
    )
    return patch


def run_visual_quality_report(
    manager: ArtifactManager,
    state: VisualValidationAgentInput,
    *,
    allow_failed_game: bool = False,
) -> dict[str, ArtifactReference] | None:
    """Create a read-only UI/sprite/animation report independently of target comparison."""
    if not visual_quality_enabled():
        return None

    project_id = state["project_id"]
    run_id = create_visual_quality_run_id()
    artifact_root = f"visual_quality/{run_id}"
    log("Unity 화면 31장을 캡처해 UI·스프라이트 시각 품질 보고서를 만듭니다.")
    try:
        request_reference = state.get("parsed_request")
        validation_reference = state.get("game_validation_result")
        if request_reference is None or validation_reference is None:
            raise RuntimeError(
                "Visual quality reporting requires parsed request and game validation"
            )
        game_validation = manager.read_json(validation_reference)
        game_validation_passed = game_validation.get("status") == "passed"
        if not game_validation_passed and not allow_failed_game:
            raise RuntimeError("Visual quality reporting requires passed game validation")
        request = cast(ParsedRequest, manager.read_json(request_reference))
        project_root = manager.resolve_project_path(project_id, VISUAL_PROJECT_ROOT)
        required_version = UnityProjectValidator._read_project_version(project_root)
        editor = UnityProjectValidator.find_unity_editor(required_version)
        if editor is None:
            raise RuntimeError(
                "Visual quality reporting requires a Unity Editor with graphical rendering support"
            )

        before = snapshot_project_source(project_root)
        captures, capture_log = UnityVisualQualityCapture(
            editor,
            int(os.environ.get("MAINFLOW_UNITY_VALIDATION_TIMEOUT_SECONDS", "600")),
        ).capture(project_root)
        capture_artifacts: dict[str, ArtifactReference] = {}
        for capture in captures:
            reference = manager.write_bytes(
                project_id,
                "validation",
                f"{artifact_root}/captures/{capture.capture_id}.png",
                capture.png,
                producer="visual_quality_report",
                media_type="image/png",
            )
            capture_artifacts[capture.capture_id] = reference
        manager.write_text(
            project_id,
            "validation",
            f"{artifact_root}/capture.log",
            capture_log,
            producer="visual_quality_report",
        )

        evaluation, provider, model = VisualQualityReviewer().review(
            captures=captures,
            request=request,
        )
        source_integrity = compare_source_snapshots(
            before,
            snapshot_project_source(project_root),
            project_root,
        )
        report = build_visual_quality_report(
            run_id=run_id,
            project_id=project_id,
            request=request,
            captures=captures,
            capture_artifacts=capture_artifacts,
            evaluation=evaluation,
            provider=provider,
            model=model,
            source_integrity=source_integrity,
            scope="validated_game" if game_validation_passed else "diagnostic",
        )
        if not game_validation_passed:
            report["limitations"].insert(
                0,
                "Upstream game validation did not pass; this diagnostic report must not be "
                "treated as evidence of a complete or playable game.",
            )
        json_reference = manager.write_json(
            project_id,
            "validation",
            f"{artifact_root}/report.json",
            report,
            producer="visual_quality_report",
        )
        html_reference = manager.write_text(
            project_id,
            "validation",
            f"{artifact_root}/report.html",
            render_visual_quality_html(report),
            producer="visual_quality_report",
            media_type="text/html; charset=utf-8",
        )
        log(
            "시각 품질 평가를 완료했습니다: "
            f"{report['score']:.2f}/100, {len(report['findings'])}개 finding"
        )
        return {"json": json_reference, "html": html_reference}
    except Exception as error:  # noqa: BLE001 - persist optional report failures
        failed: VisualQualityReport = {
            "report_version": "1.0.0",
            "status": "failed",
            "scope": "diagnostic" if allow_failed_game else "validated_game",
            "run_id": run_id,
            "project_id": project_id,
            "provider": os.environ.get("LLM_VISUAL_QUALITY_PROVIDER", "codex_cli"),
            "model": os.environ.get(VISUAL_QUALITY_MODEL_ENV, DEFAULT_VISUAL_QUALITY_MODEL),
            "summary": f"{type(error).__name__}: {error}",
        }
        reference = manager.write_json(
            project_id,
            "validation",
            f"{artifact_root}/report.json",
            failed,
            producer="visual_quality_report",
        )
        log(f"시각 품질 보고서를 만들지 못했습니다: {error}")
        return {"json": reference}


def _attach_quality_report(
    result: VisualValidationResult,
    references: dict[str, ArtifactReference] | None,
) -> None:
    if references is None:
        return
    result["quality_report"] = references["json"]
    html_reference = references.get("html")
    if html_reference is not None:
        result["quality_report_html"] = html_reference


def _audit_applied_ui(
    manager: ArtifactManager,
    state: VisualValidationAgentInput,
    *,
    artifact_suffix: str = "",
) -> dict[str, object] | None:
    """Capture the final imported art and inspect visible uGUI text and backing panels."""
    integrated_reference = state.get("integrated_game")
    if integrated_reference is None:
        return None
    integrated = manager.read_json(integrated_reference)
    if not integrated.get("applied_image_asset_ids"):
        return None
    game_validation_reference = state.get("game_validation_result")
    if (
        game_validation_reference is None
        or manager.read_json(game_validation_reference).get("status") != "passed"
    ):
        return None

    project_id = state["project_id"]
    try:
        project_root = manager.resolve_project_path(project_id, VISUAL_PROJECT_ROOT)
        required_version = UnityProjectValidator._read_project_version(project_root)
        editor = UnityProjectValidator.find_unity_editor(required_version)
        if editor is None:
            raise RuntimeError("Matching graphical Unity Editor is unavailable")
        capture = UnityVisualCapture(
            editor,
            _visual_capture_timeout_seconds(),
        )
        screenshot, _ = capture.capture(project_root)
        screenshot_reference = manager.write_bytes(
            project_id,
            "validation",
            f"ui_readability_capture{artifact_suffix}.png",
            screenshot,
            producer="visual_validation",
            media_type="image/png",
        )
        audit = capture.last_ui_audit or {}
        issues = audit.get("issues", [])
        visible_text = int(audit.get("visibleTextCount", 0))
        result: dict[str, object] = {
            "status": (
                "unavailable"
                if visible_text == 0 or not isinstance(issues, list)
                else "needs_revision"
                if issues
                else "passed"
            ),
            "visible_text_count": visible_text,
            "issues": issues if isinstance(issues, list) else [],
            "screenshot": screenshot_reference,
        }
        if issues:
            log(f"이미지 적용 후 HUD 가독성 검사에서 {len(issues)}개 문제를 발견했습니다.")
        else:
            log("이미지 적용 후 HUD 배치·텍스트 대비 캡처 검사를 완료했습니다.")
    except Exception as error:  # noqa: BLE001 - keep optional capture diagnostic
        result = {
            "status": "unavailable",
            "visible_text_count": 0,
            "issues": [f"capture_unavailable:{type(error).__name__}:{error}"],
            "screenshot": None,
        }
        log(f"이미지 적용 후 HUD 캡처 검사를 수행하지 못했습니다: {error}")
    manager.write_json(
        project_id,
        "validation",
        f"ui_readability_result{artifact_suffix}.json",
        result,
        producer="visual_validation",
    )
    return result


def _write_result(
    manager: ArtifactManager,
    project_id: str,
    result: VisualValidationResult,
) -> VisualValidationAgentOutput:
    return {
        "visual_validation_result": manager.write_json(
            project_id,
            "validation",
            "visual_validation_result.json",
            result,
            producer="visual_validation",
        )
    }
