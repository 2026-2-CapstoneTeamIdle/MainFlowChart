"""Convert request analysis into shared game, image, and sound requirements."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, cast

from game_pipeline.condition_feature_analysis import (
    create_condition_feature_analyzer_from_environment,
)
from game_pipeline.design_catalog import normalize_game_spec
from game_pipeline.genre_feature_enricher import (
    create_genre_feature_enricher_from_environment,
)
from game_pipeline.requirement_constraints import (
    filter_conflicting_features,
    filter_genre_conflicting_features,
)
from mainflow.ArtifactManager import ArtifactManager
from mainflow.contracts import (
    CONTRACT_VERSION,
    AnalysisResult,
    LogicAnalysis,
    LogicAnalysisAgentInput,
    LogicAnalysisAgentOutput,
    MAX_APPROVED_FEATURES,
    ParsedRequest,
    ValidationCriterion,
)
from mainflow.nodes._common import log

CORE_LOOPS = {
    "플랫포머": "이동과 점프로 구간을 돌파하고 목표 지점에 도달한다.",
    "타워 디펜스": "방어 시설을 배치하고 몰려오는 적의 경로를 차단한다.",
    "카드": "카드를 선택·사용해 자원을 관리하고 상대를 제압한다.",
    "비주얼 노벨": "이야기를 읽고 선택지를 골라 분기된 결말에 도달한다.",
    "육성 시뮬레이션": "행동을 선택해 능력치를 성장시키고 목표를 달성한다.",
    "뱀서류": "지속적으로 몰려오는 적을 상대하며 성장 선택을 반복한다.",
}


# Node 계약
# - 이전 Node: analysis
# - 입력 State: project_id, parsed_request, analysis(ArtifactReference)
# - 입력 파일: data/parsed_request.json, data/analysis.json
# - 출력 State: logic_analysis(ArtifactReference)
# - 출력 파일: data/logic_analysis.json
# - 다음 Node: design_game_logic
def logic_analysis_node(state: LogicAnalysisAgentInput) -> LogicAnalysisAgentOutput:
    """Create one authoritative requirement payload for downstream agents."""
    log("분석 결과를 공통 게임 로직과 최종 검증 기준으로 변환합니다.")

    manager = ArtifactManager()
    request: ParsedRequest = manager.read_json(state["parsed_request"])
    analysis: AnalysisResult = manager.read_json(state["analysis"])
    approved_logic = _load_approved_logic_analysis(manager, request)
    features = approved_logic["features"] if approved_logic is not None else analysis["features"]
    features, rejected_conflicts = filter_conflicting_features(features, request["condition"])
    if rejected_conflicts:
        log(
            "사용자가 명시적으로 제외한 기능을 요구사항에서 제거했습니다: "
            + ", ".join(item["name"] for item in rejected_conflicts)
        )
    condition_report: dict[str, object] = {
        "provider": "none",
        "model_role": "condition_feature_analysis",
        "detected_feature_count": len(features),
        "explicit_feature_count": len(features),
        "added_feature_count": 0,
        "explicit_constraint_rejections": rejected_conflicts,
        "status": "approved_preview" if approved_logic is not None else "disabled",
    }
    try:
        condition_analyzer = (
            create_condition_feature_analyzer_from_environment(
                manager.ensure_project(state["project_id"])
            )
            if approved_logic is None
            else None
        )
        if condition_analyzer is not None:
            log("사용자 Condition을 원자적인 구현 가능 기능으로 AI가 분해합니다.")
            condition_analysis = condition_analyzer.analyze(
                genre=request["genre"],
                viewpoint=request["viewpoint"],
                condition=request["condition"],
                detected_features=features,
            )
            features, newly_rejected = filter_conflicting_features(
                condition_analysis.features,
                request["condition"],
            )
            rejected_conflicts.extend(newly_rejected)
            condition_report = {
                **condition_analysis.report,
                "explicit_constraint_rejections": rejected_conflicts,
                "status": (
                    "partial"
                    if condition_analysis.report.get("failed_request_count", 0)
                    or condition_analysis.report.get("truncated_segment_count", 0)
                    else "passed"
                ),
            }
            log(f"사용자 명시 기능 {len(features)}개를 설계 입력으로 확정했습니다.")
    except Exception as error:  # noqa: BLE001 - deterministic parsing remains the fallback
        condition_report = {
            **condition_report,
            "status": "failed",
            "error": f"{type(error).__name__}: {error}",
        }
        log(f"Condition AI 파싱에 실패해 정적 파싱 결과를 사용합니다: {error}")

    manager.write_json(
        state["project_id"],
        "data",
        "condition_feature_analysis.json",
        condition_report,
        producer="logic_analysis",
    )
    enrichment_report: dict[str, object] = {
        "provider": "none",
        "genre": request["genre"],
        "viewpoint": request["viewpoint"],
        "input_feature_count": len(features),
        "input_features": [
            {
                "feature_id": feature["feature_id"],
                "name": feature["name"],
                "description": feature["description"],
            }
            for feature in features
        ],
        "added_feature_count": 0,
        "dependency_feature_count": 0,
        "genre_feature_count": 0,
        "added_features": [],
        "rejected_features": [],
        "explicit_constraint_rejections": rejected_conflicts,
        "status": "approved_preview" if approved_logic is not None else "disabled",
    }
    try:
        enricher = (
            create_genre_feature_enricher_from_environment(
                manager.ensure_project(state["project_id"])
            )
            if approved_logic is None
            else None
        )
        if enricher is not None:
            log("명시된 기능을 바탕으로 장르 필수 기능을 AI가 보강합니다.")
            baseline = normalize_game_spec(request["genre"], {"viewpoint": request["viewpoint"]})
            enrichment = enricher.enrich(
                genre=request["genre"],
                viewpoint=request["viewpoint"],
                user_condition=request["condition"],
                core_loop=CORE_LOOPS[request["genre"]],
                existing_features=features,
                baseline_contract={
                    "features": [feature["description"] for feature in baseline["features"]],
                    "mechanics": baseline["mechanics"],
                    "controls": baseline["controls"],
                    "win_conditions": baseline["win_conditions"],
                    "lose_conditions": baseline["lose_conditions"],
                },
            )
            features, newly_rejected = filter_conflicting_features(
                enrichment.features,
                request["condition"],
            )
            rejected_conflicts.extend(newly_rejected)
            enrichment_report = {
                **enrichment.report,
                "explicit_constraint_rejections": rejected_conflicts,
                "status": (
                    "partial" if enrichment.report.get("failed_request_count", 0) else "passed"
                ),
            }
            added_count = enrichment.report["added_feature_count"]
            dependency_count = enrichment.report.get("dependency_feature_count", 0)
            genre_count = enrichment.report.get(
                "genre_feature_count", added_count - dependency_count
            )
            log(
                f"사용자 요구 의존 기능 {dependency_count}개와 장르 필수 기능 "
                f"{genre_count}개(총 {added_count}개)를 설계 입력에 추가했습니다."
            )
    except Exception as error:  # noqa: BLE001 - enrichment must not discard user requirements
        enrichment_report = {
            **enrichment_report,
            "status": "failed",
            "error": f"{type(error).__name__}: {error}",
        }
        log(f"장르 필수 기능 보강에 실패해 사용자 기능만 사용합니다: {error}")

    # Run a final genre-aware pass after both LLM stages.  The condition and genre
    # enrichers can independently hallucinate a generic player attack from tower
    # attacks; that must not become a final validation requirement.
    features, genre_rejected = filter_genre_conflicting_features(
        features,
        request["condition"],
        request["genre"],
    )
    if genre_rejected:
        rejected_conflicts.extend(genre_rejected)
        condition_report["explicit_constraint_rejections"] = rejected_conflicts
        enrichment_report["explicit_constraint_rejections"] = rejected_conflicts
        log("장르 소유권 규칙에 따라 플레이어 공격으로 오인된 타워 공격 기능을 제거했습니다.")

    manager.write_json(
        state["project_id"],
        "data",
        "genre_feature_enrichment.json",
        enrichment_report,
        producer="logic_analysis",
    )
    inferred_checklists = _build_inferred_feature_checklists(features)
    manager.write_json(
        state["project_id"],
        "validation",
        "inferred_feature_checklists.json",
        {
            "contract_version": CONTRACT_VERSION,
            "checklists": inferred_checklists,
        },
        producer="logic_analysis",
    )
    manager.write_text(
        state["project_id"],
        "validation",
        "inferred_feature_checklists.md",
        _render_inferred_feature_checklists(inferred_checklists),
        producer="logic_analysis",
    )
    criteria: list[ValidationCriterion] = [
        {
            "criterion_id": f"logic-{feature['feature_id']}",
            "target": "game",
            "description": " ".join(feature.get("acceptance_items") or [feature["description"]]),
            "required": True,
        }
        for feature in features
    ]
    criteria.extend(
        [
            {
                "criterion_id": "visual-style",
                "target": "image",
                "description": (
                    f"이미지는 {request['image_style']} 스타일과 "
                    f"{request['mood_style']} 분위기를 일관되게 표현한다."
                ),
                "required": True,
            },
            {
                "criterion_id": "sound-mood",
                "target": "sound",
                "description": f"사운드는 {request['mood_style']} 분위기와 어울린다.",
                # The DSP validator can measure file and playback quality, not artistic mood.
                # Leave this subjective criterion to the independent quality review.
                "required": False,
            },
        ]
    )
    result: LogicAnalysis = {
        "contract_version": CONTRACT_VERSION,
        "logic_analysis_id": "logic-analysis",
        "genre": request["genre"],
        "viewpoint": request["viewpoint"],
        "mood_style": request["mood_style"],
        "core_loop": CORE_LOOPS[request["genre"]],
        "features": features,
        "criteria": criteria,
    }
    if approved_logic is not None and os.environ.get("MAINFLOW_EARLY_FEATURE_CHECKLISTS") == "1":
        from game_pipeline.dynamic_feature_checklist import (
            create_checklist_generator_from_environment,
            load_generated_checklist,
            persist_generated_checklist,
        )

        project_root = manager.ensure_project(state["project_id"])
        report = os.environ.get("MAINFLOW_FEATURE_CHECKLIST_PROJECT_REPORT", "")
        if report:
            Path(report).write_text(state["project_id"], encoding="utf-8")
        selected_total = os.environ.get("MAINFLOW_FEATURE_CHECKLIST_TOTAL_ITEMS")
        selected_count = os.environ.get("MAINFLOW_FEATURE_CHECKLIST_ITEMS_PER_FEATURE")
        if selected_total:
            log(f"핵심 Feature의 Checklist를 전체 최대 {selected_total}개 작성합니다.")
        elif selected_count:
            log(f"승인된 Feature별 Checklist를 Feature당 {selected_count}개 작성합니다.")
        else:
            log("승인된 Feature별 Checklist를 Feature당 기본 10개 항목부터 작성합니다.")
        generator = create_checklist_generator_from_environment(project_root)
        published_feature_ids: set[str] = set()

        def publish(checklist):
            persist_generated_checklist(checklist, workspace_root=project_root)
            feature = next(
                item
                for item in checklist.feature_checklists
                if item.feature_id not in published_feature_ids
            )
            published_feature_ids.add(feature.feature_id)
            log(f"Feature Checklist 작성 완료: {feature.feature_id} · {feature.feature_name}")

        try:
            generator.generate(
                project_id=state["project_id"],
                logic_analysis=result,
                existing=load_generated_checklist(project_root),
                source_root=Path(
                    os.environ.get(
                        "MAINFLOW_FEATURE_CHECKLIST_SOURCE",
                        str(Path(__file__).resolve().parents[2] / "docs"),
                    )
                ),
                on_feature_ready=publish,
                max_workers=3 if generator.provider in {"codex_cli", "claude_code"} else 1,
            )
        except Exception as error:  # noqa: BLE001 - surface the failed prerequisite before implementation
            log(
                "Feature Checklist 생성에 실패했습니다. 완료된 항목은 보존하고 "
                f"게임 구현 전에 중단합니다: {type(error).__name__}: {str(error)[:3000]}"
            )
            raise RuntimeError(
                "FEATURE_CHECKLIST_PREPARATION_FAILED: " + str(error)[:3000]
            ) from error
        else:
            log("선정된 핵심 Feature Checklist 작성 완료 · 게임 구현을 시작합니다.")
    return {
        "logic_analysis": manager.write_json(
            state["project_id"],
            "data",
            "logic_analysis.json",
            result,
            producer="logic_analysis",
        )
    }


def _load_approved_logic_analysis(
    manager: ArtifactManager,
    request: ParsedRequest,
) -> LogicAnalysis | None:
    """Load a LocalWeb-approved preview without allowing paths outside the workspace."""

    configured = os.environ.get("MAINFLOW_APPROVED_LOGIC_ANALYSIS", "").strip()
    if not configured:
        return None
    source = Path(configured).resolve()
    try:
        source.relative_to(manager.workspace_root)
    except ValueError as error:
        raise ValueError("Approved logic analysis must be inside MAINFLOW_WORKSPACE") from error
    payload = json.loads(source.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise TypeError("Approved logic analysis must be one JSON object")
    for key in ("genre", "viewpoint", "mood_style"):
        if payload.get(key) != request[key]:
            raise ValueError(f"Approved logic analysis {key} does not match the current request")
    raw_features = payload.get("features")
    if not isinstance(raw_features, list) or not raw_features:
        raise ValueError("Approved logic analysis must contain at least one Feature")
    if len(raw_features) > MAX_APPROVED_FEATURES:
        raise ValueError(
            "Approved logic analysis contains too many Features "
            f"({len(raw_features)} > {MAX_APPROVED_FEATURES})"
        )
    seen: set[str] = set()
    for feature in raw_features:
        if not isinstance(feature, dict):
            raise TypeError("Every approved Feature must be an object")
        for key in ("feature_id", "name", "description", "source_text"):
            if not isinstance(feature.get(key), str) or not feature[key].strip():
                raise ValueError(f"Approved Feature has an invalid {key}")
        feature_id = feature["feature_id"]
        if feature_id in seen:
            raise ValueError(f"Approved Feature ID is duplicated: {feature_id}")
        seen.add(feature_id)
    return cast(LogicAnalysis, payload)


def _build_inferred_feature_checklists(
    features: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    checklists: list[dict[str, Any]] = []
    for feature in features:
        origin = feature.get("origin", "user")
        checklist = feature.get("checklist")
        if origin not in {"genre_inferred", "requirement_dependency"} or not isinstance(
            checklist, dict
        ):
            continue
        checklists.append(
            {
                "checklist_id": f"IFC-{feature['feature_id']}",
                "feature_id": feature["feature_id"],
                "feature_name": feature["name"],
                "origin": origin,
                "description": feature["description"],
                "rationale": feature.get("rationale", ""),
                "acceptance_criteria": feature.get("acceptance_criteria", ""),
                "supports_feature_ids": feature.get("supports_feature_ids", []),
                "preconditions": checklist.get("preconditions", []),
                "steps": checklist.get("steps", []),
                "expected_results": checklist.get("expected_results", []),
                "failure_signals": checklist.get("failure_signals", []),
            }
        )
    return checklists


def _render_inferred_feature_checklists(checklists: list[dict[str, Any]]) -> str:
    lines = ["# AI 추론 기반 기능 체크리스트", ""]
    if not checklists:
        lines.extend(["> 이번 실행에서 추가된 기반 기능이 없습니다.", ""])
        return "\n".join(lines)
    lines.extend(
        [
            "> 사용자 입력 기능의 의존 기능과 장르 필수 기능을 생성한 직후 작성한 원본입니다.",
            "> 컴파일 이후 Feature 검증 단계에서 체크본과 검증 기록을 별도로 남깁니다.",
            "",
        ]
    )
    for item in checklists:
        lines.extend(
            [
                f"## {item['checklist_id']} · {item['feature_name']}",
                "",
                f"- Feature ID: `{item['feature_id']}`",
                f"- 출처: `{item['origin']}`",
                f"- 설명: {item['description']}",
                f"- 생성 근거: {item['rationale']}",
                f"- 최종 통과 기준: {item['acceptance_criteria']}",
            ]
        )
        if item["supports_feature_ids"]:
            lines.append(
                "- 지원하는 사용자 기능: "
                + ", ".join(f"`{value}`" for value in item["supports_feature_ids"])
            )
        for title, key in (
            ("사전 조건", "preconditions"),
            ("검증 절차", "steps"),
            ("기대 결과", "expected_results"),
            ("실패 신호", "failure_signals"),
        ):
            lines.extend(["", f"### {title}", ""])
            lines.extend(f"- [ ] {value}" for value in item[key])
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"
