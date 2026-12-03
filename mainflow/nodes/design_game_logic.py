"""Design the game logic before generated assets are applied."""

from __future__ import annotations

import json
import os
from copy import deepcopy
from pathlib import Path
from time import monotonic
from typing import cast

from game_pipeline import (
    ClaudeCodeGameHarness,
    ClaudeCodeHarnessSettings,
    CodexGameHarness,
    CodexHarnessSettings,
    GameDevelopmentLoop,
    UnityProjectGenerator,
    attach_generated_modules,
    build_game_logic_design,
    build_implementation_tasks,
    create_blueprint_planner_from_environment,
    create_design_v2_planner_from_environment,
    create_feature_generator_from_environment,
    create_project_context_reviewer_from_environment,
    normalize_game_spec,
    plan_feature_mechanics,
    prepare_design_for_codex,
    resolve_feature_provider_from_environment,
    resolve_game_builder,
    review_feedback,
)
from game_pipeline.agent_sound_assets import with_agent_sound_assets
from game_pipeline.agent_visual_assets import with_agent_visual_assets
from game_pipeline.condition_visual_assets import with_condition_visual_assets
from game_pipeline.feature_contract import build_feature_contract
from game_pipeline.final_design_assets import reconcile_final_design_assets
from game_pipeline.gameplay_contracts import (
    build_pacing_contract,
    build_ui_contract,
    trim_compact_platformer_spec,
    validate_implementation_contracts,
)
from game_pipeline.presentation_sound_assets import with_presentation_sound_assets
from game_pipeline.presentation_ui_assets import with_presentation_ui_assets
from game_pipeline.project_context_index import build_project_context_index
from game_pipeline.repair_loop import validate_and_repair
from game_pipeline.requirement_traceability import requirement_traceability
from game_pipeline.requirement_constraints import forbids_player_projectiles
from game_pipeline.scene_visual_assets import with_scene_visual_assets
from game_pipeline.unity_project_validator import UnityProjectValidator
from game_pipeline.visual_asset_sizing import size_image_request_for_project
from mainflow.ArtifactManager import ArtifactManager
from mainflow.contracts import (
    CONTRACT_VERSION,
    DesignGameLogicAgentInput,
    DesignGameLogicAgentOutput,
    GameLogicDraft,
    LogicAnalysis,
    ParsedRequest,
)
from mainflow.nodes._common import log


# Node 계약
# - 이전 Node: logic_analysis
# - 입력 State: project_id, parsed_request, analysis, logic_analysis
# - 입력 파일: data/parsed_request.json, data/analysis.json, data/logic_analysis.json
# - 출력 State: game_logic_draft, image_asset_request, sound_asset_request
# - 출력 파일: game/game_logic_draft.json, game/asset_requests/*.json,
#   game/unity_project/, game/unity_project.zip
# - 다음 Node: validate_game, generate_image, generate_sound
def design_game_logic_node(
    state: DesignGameLogicAgentInput,
) -> DesignGameLogicAgentOutput:
    """Create a game-logic draft using temporary asset assumptions."""
    log("게임 로직을 설계합니다. (이미지/사운드는 임시 에셋으로 가정)")

    manager = ArtifactManager()
    fast_track = os.environ.get("MAINFLOW_FAST_TRACK") == "1"
    request = cast(ParsedRequest, manager.read_json(state["parsed_request"]))
    logic_analysis = cast(LogicAnalysis, manager.read_json(state["logic_analysis"]))

    # logic_analysis contains the user's explicit requirements plus the LLM-inferred
    # genre-essential closure. The original analysis artifact remains immutable evidence.
    feature_plan = plan_feature_mechanics(logic_analysis["features"], request["genre"])
    mechanics = feature_plan.mechanics
    if forbids_player_projectiles(request["condition"]):
        # AutoTargetSystemModule is a player-owned projectile attack. Enemy and boss
        # projectile_system remains available for their explicitly requested shots.
        mechanics = [item for item in mechanics if item != "auto_target"]
    game_spec = normalize_game_spec(
        request["genre"],
        {
            "viewpoint": request["viewpoint"],
            "features": feature_plan.game_features,
            "mechanics": mechanics,
        },
    )
    game_spec = trim_compact_platformer_spec(game_spec, request["condition"])
    game_spec = with_condition_visual_assets(game_spec, request["condition"])
    base_asset_ids = {item["asset_id"] for item in game_spec["asset_requirements"]}
    variation_seed = os.environ.get("MAINFLOW_GENERATION_SEED", "").strip() or state["project_id"]
    log(f"이번 실행의 콘텐츠 변형 시드: {variation_seed}")
    design = build_game_logic_design(
        game_spec,
        design_intent=request["condition"],
        variation_seed=variation_seed,
    )
    # The genre preset only names the core images. Request one image per object category
    # the level plan actually places (enemies, hazards, goal, background, ...) and rebuild
    # the design so every downstream consumer sees the same asset list.
    visual_game_spec = with_scene_visual_assets(game_spec, design["design_v2"]["level_plan"])
    if visual_game_spec is not game_spec:
        preset_ids = {item["asset_id"] for item in game_spec["asset_requirements"]}
        game_spec = visual_game_spec
        design = build_game_logic_design(
            game_spec,
            design_intent=request["condition"],
            variation_seed=variation_seed,
        )
        added_ids = [
            item["asset_id"]
            for item in game_spec["asset_requirements"]
            if item["asset_id"] not in preset_ids
        ]
        log(f"레벨에 배치된 오브젝트 이미지 요청을 추가합니다: {', '.join(added_ids)}")
    presentation_game_spec = with_presentation_sound_assets(
        game_spec, design["design_v2"]["presentation_plan"]
    )
    if presentation_game_spec is not game_spec:
        previous_ids = {item["asset_id"] for item in game_spec["asset_requirements"]}
        game_spec = presentation_game_spec
        design = build_game_logic_design(
            game_spec,
            design_intent=request["condition"],
            variation_seed=variation_seed,
        )
        added_ids = [
            item["asset_id"]
            for item in game_spec["asset_requirements"]
            if item["asset_id"] not in previous_ids
        ]
        log(f"UI·게임 피드백 효과음 요청을 추가합니다: {', '.join(added_ids)}")
    unity_generator = UnityProjectGenerator()
    image_request = unity_generator.build_asset_request(
        design,
        "image",
        image_style=request["image_style"],
        mood_style=request["mood_style"],
        viewpoint=request["viewpoint"],
        reference_image=request["custom_image"],
    )
    sound_request = unity_generator.build_asset_request(
        design,
        "sound",
        image_style=request["image_style"],
        mood_style=request["mood_style"],
        viewpoint=request["viewpoint"],
        reference_image=None,
    )
    image_request_reference = manager.write_json(
        state["project_id"],
        "game",
        "asset_requests/image_asset_request.json",
        image_request,
        producer="design_game_logic",
    )
    sound_request_reference = manager.write_json(
        state["project_id"],
        "game",
        "asset_requests/sound_asset_request.json",
        sound_request,
        producer="design_game_logic",
    )
    request_references = [image_request_reference, sound_request_reference]
    feature_provider = resolve_feature_provider_from_environment()
    game_builder = resolve_game_builder()
    blueprint_reference = None
    development_loop = None
    implementation_tasks_reference = None
    quality_report_reference = None
    project_context_index_reference = None
    generated_modules = []
    feature_generation_failures: list[tuple[str, Exception]] = []
    try:
        design_v2_provider = os.environ.get("MAINFLOW_DESIGN_V2_PROVIDER", "").strip().lower()
        if not design_v2_provider:
            design_v2_provider = "openai" if feature_provider == "openai" else "deterministic"
        try:
            design_v2_planner = create_design_v2_planner_from_environment()
            if design_v2_planner is not None:
                log(f"design_game_logic v2 문서 7개를 {design_v2_provider} 모델로 단계 생성합니다.")
                design_v2 = design_v2_planner.generate(
                    game_spec,
                    request["condition"],
                    design["selected_modules"],
                    variation_seed=variation_seed,
                )
                design = {
                    **design,
                    "design_v2": design_v2,
                }
                rewritten_stages = [
                    report["stage"]
                    for report in design_v2_planner.customization_reports
                    if report["attempts"] > 1
                ]
                if rewritten_stages:
                    log(
                        "안전 템플릿과 너무 유사해 사용자 요구 중심으로 다시 작성한 단계: "
                        + ", ".join(rewritten_stages)
                    )
                if design_v2_planner.fallback_stages:
                    log(
                        "검증 실패 단계는 안전한 설계로 복구했습니다: "
                        + ", ".join(design_v2_planner.fallback_stages)
                    )
        except Exception as error:  # noqa: BLE001 - optional staged quality enhancement
            log(f"단계별 v2 설계에 실패해 검증된 기본 설계를 사용합니다: {error}")

        blueprint_provider = os.environ.get("MAINFLOW_BLUEPRINT_PROVIDER", "").strip().lower()
        if not blueprint_provider:
            blueprint_provider = "openai" if feature_provider == "openai" else "deterministic"
        try:
            blueprint_planner = create_blueprint_planner_from_environment()
            if blueprint_planner is not None:
                log(f"요청별 씬 Blueprint를 {blueprint_provider} 모델로 보강합니다.")
                design = {
                    **design,
                    "game_blueprint": blueprint_planner.generate(
                        game_spec,
                        request["condition"],
                        variation_seed=variation_seed,
                    ),
                }
        except Exception as error:  # noqa: BLE001 - optional quality enhancement
            log(f"LLM Blueprint 검증에 실패해 안전한 기본 Blueprint를 사용합니다: {error}")

        agent_harness_enabled = game_builder in {"codex_cli", "claude_code"}
        if agent_harness_enabled:
            design = prepare_design_for_codex(design)

        # The staged planner can change placed objects and feedback cues. The preliminary
        # requests above were built from the safety plan; replace their derived entries
        # with requirements from the final validated design before implementation starts.
        game_spec = reconcile_final_design_assets(design, game_spec, base_asset_ids)
        image_request = unity_generator.build_asset_request(
            design,
            "image",
            image_style=request["image_style"],
            mood_style=request["mood_style"],
            viewpoint=request["viewpoint"],
            reference_image=request["custom_image"],
        )
        sound_request = unity_generator.build_asset_request(
            design,
            "sound",
            image_style=request["image_style"],
            mood_style=request["mood_style"],
            viewpoint=request["viewpoint"],
            reference_image=None,
        )
        image_request_reference = manager.write_json(
            state["project_id"],
            "game",
            "asset_requests/image_asset_request.json",
            image_request,
            producer="design_game_logic",
            overwrite=True,
        )
        sound_request_reference = manager.write_json(
            state["project_id"],
            "game",
            "asset_requests/sound_asset_request.json",
            sound_request,
            producer="design_game_logic",
            overwrite=True,
        )
        request_references[:] = [image_request_reference, sound_request_reference]

        pacing_contract = build_pacing_contract(
            game_spec, design["design_v2"], request["condition"]
        )
        ui_contract = build_ui_contract(game_spec, design["design_v2"])
        if agent_harness_enabled:
            image_request, hud_art_ids = with_presentation_ui_assets(image_request, ui_contract)
            if hud_art_ids:
                for item in image_request["assets"]:
                    if item["asset_id"] in hud_art_ids:
                        design["game_spec"]["asset_requirements"].append(
                            {
                                "asset_id": item["asset_id"],
                                "asset_type": "image",
                                "purpose": item["purpose"],
                                "description": item["description"],
                                "required": False,
                            }
                        )
                image_request_reference = manager.write_json(
                    state["project_id"],
                    "game",
                    "asset_requests/image_asset_request.json",
                    image_request,
                    producer="design_game_logic",
                    overwrite=True,
                )
                request_references[0] = image_request_reference
                log("HUD 패널·상태 아이콘 이미지 요청을 추가합니다: " + ", ".join(hud_art_ids))

        traceability = requirement_traceability(
            logic_analysis, design, agent_harness=agent_harness_enabled
        )
        manager.write_json(
            state["project_id"],
            "validation",
            "design_requirement_traceability.json",
            traceability,
            producer="design_game_logic",
        )
        if traceability["status"] != "passed":
            raise ValueError(
                "User features lost before Unity implementation: "
                + ", ".join(traceability["missing_feature_ids"])
            )
        validate_implementation_contracts(
            design["design_v2"],
            pacing_contract,
            ui_contract,
            {item["asset_id"] for item in image_request["assets"]},
            {item["asset_id"] for item in sound_request["assets"]},
        )
        log("Unity 구현 전 설계·플레이 시간·UI·에셋 계약 일치 확인 완료")
        design["implementation_tasks"] = build_implementation_tasks(
            design,
            time_budget_seconds=int(
                os.environ.get(
                    "MAINFLOW_GAME_TIME_BUDGET_SECONDS",
                    "7200" if agent_harness_enabled else "1800",
                )
            ),
        )
        development_loop = GameDevelopmentLoop(
            design["implementation_tasks"],
            record=lambda name, data: manager.write_json(
                state["project_id"],
                "validation",
                f"development/{name}.json",
                data,
                producer="design_game_logic",
            ),
        )
        development_loop.mark_passed(
            "design-review",
            "design v2 documents and validation plan passed deterministic validation",
        )
        if not agent_harness_enabled:
            development_loop.mark_passed(
                "module-selection",
                f"selected {len(design['selected_modules'])} reusable Unity modules",
            )
            for module_id in design["selected_modules"]:
                development_loop.mark_passed(
                    f"bind-module-{module_id.replace('_', '-')}",
                    f"catalog resolved {module_id} to a repository-owned component",
                )
            development_loop.mark_passed(
                "configure-content",
                "content definitions and placement counts passed design v2 validation",
            )
            for zone in design["design_v2"]["level_plan"]["zones"]:
                development_loop.mark_passed(
                    f"assemble-zone-{zone['zone_id'].replace('_', '-')}",
                    f"zone {zone['zone_id']} route and planned content passed deterministic checks",
                )
            development_loop.mark_passed(
                "bind-presentation",
                "HUD, transition, camera, and feedback requirements are present in presentation_plan",
            )
        feature_generator = None
        if design["unsupported_mechanics"] and game_builder == "pipeline":
            log(f"기존 모듈에 없는 기능을 {feature_provider} 모델로 생성합니다.")
            feature_generator = create_feature_generator_from_environment()
            feature_budget_seconds = int(
                os.environ.get("MAINFLOW_FEATURE_GENERATION_BUDGET_SECONDS", "420")
            )
            if not 60 <= feature_budget_seconds <= 1_800:
                raise ValueError(
                    "MAINFLOW_FEATURE_GENERATION_BUDGET_SECONDS must be between 60 and 1800"
                )
            attempt_sequence = 0

            def record_generation_attempt(data):
                nonlocal attempt_sequence
                attempt_sequence += 1
                module_id = str(data.get("module_id", "unknown")).replace("_", "-")
                stage = str(data.get("stage", "unknown")).replace("_", "-")
                manager.write_json(
                    state["project_id"],
                    "validation",
                    (
                        f"generation_attempts/{attempt_sequence:03d}_{module_id}_{stage}_"
                        f"attempt_{data.get('attempt', 0)}.json"
                    ),
                    dict(data),
                    producer="design_game_logic",
                )

            feature_generator.attempt_recorder = record_generation_attempt
            for module_id in list(design["unsupported_mechanics"]):
                task_id = f"generate-{module_id.replace('_', '-')}"
                requirement = {module_id: feature_plan.generation_requirements[module_id]}

                def generate_one_feature(
                    module_id: str = module_id,
                    requirement: dict[str, dict[str, str]] = requirement,
                ):
                    feature_generator.set_deadline(
                        min(
                            development_loop.deadline_monotonic,
                            monotonic() + feature_budget_seconds,
                        )
                    )
                    focused_design = deepcopy(design)
                    focused_design["unsupported_mechanics"] = [module_id]
                    return feature_generator.generate(focused_design, requirement)

                try:
                    newly_generated = development_loop.run_task(
                        task_id,
                        generate_one_feature,
                        evidence=lambda modules, module_id=module_id: (
                            f"generated {module_id}: {modules[0]['class_name']}"
                        ),
                    )
                    generated_modules.extend(newly_generated)
                    # Later generated features need the exact integration surface produced by
                    # earlier siblings, such as a perk configuring an already generated weapon.
                    design["generated_modules"] = deepcopy(generated_modules)
                except Exception as error:  # noqa: BLE001 - isolate one generated feature
                    feature_generation_failures.append((module_id, error))
                    log(
                        f"{module_id} 생성은 최종 실패했지만 다른 요청 기능 생성을 계속합니다: "
                        f"{type(error).__name__}: {error}"
                    )
            if feature_generation_failures:
                # A failed sibling feature must not bypass compiler repair for modules that were
                # generated successfully. Assemble the usable subset, run the normal Unity
                # compile/repair loop, and only then report the unresolved required features.
                # This keeps the diagnostic project compile-clean whenever bounded repair can
                # fix it, while the overall draft correctly remains failed.
                if generated_modules and fast_track:
                    log("Fast Track: 생성된 모듈의 부분 Unity 검증을 생략합니다.")
                elif generated_modules:
                    successful_ids = [module["module_id"] for module in generated_modules]
                    failed_ids = {module_id for module_id, _ in feature_generation_failures}
                    partial_design = deepcopy(design)
                    partial_design["generated_modules"] = deepcopy(generated_modules)
                    partial_design["selected_modules"] = list(
                        dict.fromkeys(partial_design["selected_modules"] + successful_ids)
                    )
                    partial_design["unsupported_mechanics"] = []
                    validation_plan = partial_design.get("design_v2", {}).get("validation_plan")
                    if isinstance(validation_plan, dict):
                        required_bindings = validation_plan.get("required_feature_bindings")
                        if isinstance(required_bindings, list):
                            validation_plan["required_feature_bindings"] = [
                                binding
                                for binding in required_bindings
                                if binding not in failed_ids
                            ]
                    partial_design["implementation_tasks"] = development_loop.snapshot()
                    workspace_project_root = manager.ensure_project(state["project_id"])
                    partial_project_root = workspace_project_root / "game" / "unity_project"
                    try:
                        partial_generation = unity_generator.generate(
                            partial_design,
                            partial_project_root,
                            image_style=request["image_style"],
                            mood_style=request["mood_style"],
                            viewpoint=request["viewpoint"],
                            reference_image=request["custom_image"],
                        )
                        log(
                            "성공한 생성 기능만 먼저 Unity 컴파일·수정 루프로 검증합니다: "
                            + ", ".join(successful_ids)
                        )
                        partial_design, partial_generation = validate_and_repair(
                            design=partial_design,
                            generation=partial_generation,
                            request=request,
                            generator=unity_generator,
                            feature_generator=feature_generator,
                            max_repairs=int(os.environ.get("MAINFLOW_GAME_MAX_REPAIRS", "4")),
                            record=lambda name, data: manager.write_json(
                                state["project_id"],
                                "validation",
                                f"partial_repair/{name}.json",
                                data,
                                producer="design_game_logic",
                            ),
                        )
                        generated_modules = deepcopy(partial_design["generated_modules"])
                        design["generated_modules"] = deepcopy(generated_modules)
                    except Exception as partial_error:  # noqa: BLE001 - preserve root failures
                        feature_generation_failures.append(
                            ("generated_subset_unity_validation", partial_error)
                        )
                        log(
                            "성공한 생성 기능의 Unity 수정 루프도 실패했습니다: "
                            f"{type(partial_error).__name__}: {partial_error}"
                        )
                else:
                    design["generated_modules"] = []
                design["implementation_tasks"] = development_loop.snapshot()
                details = "; ".join(
                    f"{module_id}: {type(error).__name__}: {error}"
                    for module_id, error in feature_generation_failures
                )
                raise RuntimeError(
                    "Required generated features did not pass validation after bounded repairs: "
                    + details
                )
            design = attach_generated_modules(design, generated_modules)

        design["implementation_tasks"] = development_loop.snapshot()

        design_document_references = [
            manager.write_json(
                state["project_id"],
                "game",
                f"design/{filename}",
                design["design_v2"][key],  # type: ignore[literal-required]
                producer="design_game_logic",
            )
            for key, filename in UnityProjectGenerator.DESIGN_DOCUMENT_NAMES.items()
        ]
        for filename, contract in (
            ("pacing_contract.json", pacing_contract),
            ("ui_contract.json", ui_contract),
        ):
            design_document_references.append(
                manager.write_json(
                    state["project_id"],
                    "game",
                    f"design/{filename}",
                    contract,
                    producer="design_game_logic",
                )
            )
        design_reference = manager.write_json(
            state["project_id"],
            "game",
            "game_logic_design.json",
            design,
            producer="design_game_logic",
        )
        blueprint_reference = manager.write_json(
            state["project_id"],
            "game",
            "game_blueprint.json",
            design["game_blueprint"],
            producer="design_game_logic",
        )
        workspace_project_root = manager.ensure_project(state["project_id"])
        unity_project_root = workspace_project_root / "game" / "unity_project"
        generation = development_loop.run_task(
            "unity-project-generation",
            lambda: unity_generator.generate(
                design,
                unity_project_root,
                image_style=request["image_style"],
                mood_style=request["mood_style"],
                viewpoint=request["viewpoint"],
                reference_image=request["custom_image"],
            ),
            evidence=lambda result: f"generated Unity project at {result.project_root}",
        )
        if fast_track:
            checklist_path = (
                workspace_project_root
                / "validation"
                / "feature_checklists"
                / "generated"
                / "checklist.json"
            )
            if not checklist_path.is_file():
                raise ValueError(
                    "Fast Track requires generated feature checklists before implementation"
                )
            checklist_destination = (
                generation.project_root
                / UnityProjectGenerator.DESIGN_DOCUMENT_ROOT
                / "feature_checklist.json"
            )
            checklist_destination.parent.mkdir(parents=True, exist_ok=True)
            checklist_destination.write_bytes(checklist_path.read_bytes())
            log("Fast Track: 승인된 Feature Checklist를 Unity 구현 입력으로 전달합니다.")
        if agent_harness_enabled:
            _synchronize_agent_asset_contracts(
                generation.project_root, design, image_request, sound_request
            )
        generated_contract_directory = (
            generation.project_root / UnityProjectGenerator.DESIGN_DOCUMENT_ROOT
        )
        generated_contract_directory.mkdir(parents=True, exist_ok=True)
        for filename, contract in (
            ("pacing_contract.json", pacing_contract),
            ("ui_contract.json", ui_contract),
        ):
            (generated_contract_directory / filename).write_text(
                json.dumps(contract, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
        agent_harness = None
        agent_implementation = None

        def add_agent_visuals(reports: list[dict[str, object]]) -> None:
            nonlocal image_request, image_request_reference, design_reference
            updated, added_ids = with_agent_visual_assets(image_request, reports)
            if not added_ids:
                return
            image_request = updated
            image_request_reference = manager.write_json(
                state["project_id"],
                "game",
                "asset_requests/image_asset_request.json",
                image_request,
                producer="design_game_logic",
                overwrite=True,
            )
            request_references[0] = image_request_reference
            for item in image_request["assets"]:
                if item["asset_id"] in added_ids:
                    design["game_spec"]["asset_requirements"].append(
                        {
                            "asset_id": item["asset_id"],
                            "asset_type": "image",
                            "purpose": item["purpose"],
                            "description": item["description"],
                            "required": False,
                        }
                    )
            design_reference = manager.write_json(
                state["project_id"],
                "game",
                "game_logic_design.json",
                design,
                producer="design_game_logic",
                overwrite=True,
            )
            _synchronize_agent_asset_contracts(
                generation.project_root, design, image_request, sound_request
            )
            log("요청·구현 오브젝트 이미지 요청을 추가합니다: " + ", ".join(added_ids))

        def add_agent_sounds(reports: list[dict[str, object]]) -> None:
            nonlocal sound_request, sound_request_reference, design_reference
            updated, added_ids = with_agent_sound_assets(sound_request, reports)
            if not added_ids:
                return
            sound_request = updated
            sound_request_reference = manager.write_json(
                state["project_id"],
                "game",
                "asset_requests/sound_asset_request.json",
                sound_request,
                producer="design_game_logic",
                overwrite=True,
            )
            request_references[1] = sound_request_reference
            for item in sound_request["assets"]:
                if item["asset_id"] in added_ids:
                    design["game_spec"]["asset_requirements"].append(
                        {
                            "asset_id": item["asset_id"],
                            "asset_type": "sound",
                            "purpose": item["purpose"],
                            "description": item["description"],
                            "required": False,
                        }
                    )
            design_reference = manager.write_json(
                state["project_id"],
                "game",
                "game_logic_design.json",
                design,
                producer="design_game_logic",
                overwrite=True,
            )
            _synchronize_agent_asset_contracts(
                generation.project_root, design, image_request, sound_request
            )
            log("요청·구현 이벤트 사운드 요청을 추가합니다: " + ", ".join(added_ids))

        if agent_harness_enabled:
            is_claude = game_builder == "claude_code"
            agent_label = "Claude Code" if is_claude else "Codex CLI"
            audit_name = "claude_code" if is_claude else "codex"
            log(f"설치된 {agent_label}가 Unity 프로젝트 전체 문맥을 읽고 게임을 구현합니다.")
            harness_type = ClaudeCodeGameHarness if is_claude else CodexGameHarness
            settings = (
                ClaudeCodeHarnessSettings.from_environment()
                if is_claude
                else CodexHarnessSettings.from_environment()
            )
            agent_harness = harness_type(
                settings,
                audit_root=workspace_project_root / "validation" / audit_name,
                record=lambda name, data: manager.write_json(
                    state["project_id"],
                    "validation",
                    f"{audit_name}/{name}.json",
                    data,
                    producer="design_game_logic",
                ),
            )
            agent_implementation = development_loop.run_task(
                "project-context-review",
                lambda: agent_harness.implement_project(
                    project_root=generation.project_root,
                    design=design,
                    request=request,
                ),
                evidence=lambda result: (
                    f"{agent_label} edited {len(result.final_response['changed_files'])} files in "
                    f"{result.elapsed_seconds:.1f}s"
                ),
            )
            add_agent_visuals([agent_implementation.final_response])
            add_agent_sounds([agent_implementation.final_response])
        if agent_harness_enabled:
            assert agent_implementation is not None
            context_review_report = {
                "approved": not bool(
                    agent_implementation.final_response["unresolved_requirements"]
                ),
                "summary": agent_implementation.final_response["summary"],
                "inspected_files": agent_implementation.final_response["changed_files"],
                "issues": [
                    {
                        "severity": "warning",
                        "category": "requirement",
                        "relative_path": "game/unity_project",
                        "line": None,
                        "message": item,
                        "suggested_fix": (
                            "Pass this requirement to the CLI agent repair iteration."
                        ),
                    }
                    for item in agent_implementation.final_response["unresolved_requirements"]
                ],
                "provider": game_builder,
                "model": os.environ.get(
                    "MAINFLOW_CLAUDE_MODEL" if is_claude else "MAINFLOW_CODEX_MODEL",
                    "user-default",
                ),
                "turns": 1,
                "tool_calls": [],
                "repair_applied": False,
            }
        elif design["generated_modules"]:
            manager.write_json(
                state["project_id"],
                "game",
                "feature_code_contract.json",
                build_feature_contract(),
                producer="design_game_logic",
            )

        context_review_report: dict[str, object]
        if agent_harness_enabled:
            # The CLI agent already completed this implementation-plan task above. Do not route the
            # project through the legacy generated-module reviewer or mark the task twice.
            pass
        elif design["generated_modules"]:
            log("MCP로 조립된 Unity 프로젝트 문맥을 검수하고 필요한 코드를 사전 수정합니다.")

            def review_project_context():
                max_repairs = int(os.environ.get("MAINFLOW_PROJECT_REVIEW_REPAIRS", "1"))
                if not 0 <= max_repairs <= 2:
                    raise ValueError("MAINFLOW_PROJECT_REVIEW_REPAIRS must be between 0 and 2")
                current_design = design
                current_generation = generation
                history: list[dict[str, object]] = []
                preserved_projects: list[str] = []
                repair_applied = False
                for review_index in range(max_repairs + 1):
                    project_index = build_project_context_index(
                        current_generation.project_root,
                        design=current_design,
                        request=request,
                        logic_analysis=logic_analysis,
                    )
                    manager.write_json(
                        state["project_id"],
                        "validation",
                        f"project_context_index_attempt_{review_index}.json",
                        project_index,
                        producer="design_game_logic",
                    )
                    reviewer = create_project_context_reviewer_from_environment(
                        state["project_id"],
                        provider=feature_provider,
                    )
                    try:
                        report = reviewer.review(state["project_id"], current_design, project_index)
                    except Exception as error:  # noqa: BLE001 - Unity remains authoritative
                        report = {
                            "approved": True,
                            "summary": (
                                "Project-context preflight exhausted its bounded retries; "
                                "Unity compilation must provide the authoritative diagnosis."
                            ),
                            "inspected_files": [],
                            "issues": [
                                {
                                    "severity": "warning",
                                    "category": "maintainability",
                                    "relative_path": "game/unity_project",
                                    "line": None,
                                    "message": f"{type(error).__name__}: {error}",
                                    "suggested_fix": (
                                        "Inspect the Unity compiler log and retry contextual review."
                                    ),
                                }
                            ],
                            "provider": feature_provider,
                            "model": "unknown",
                            "turns": 0,
                            "tool_calls": [],
                            "review_execution_failed": True,
                        }
                    history.append(
                        {
                            "review_index": review_index,
                            "approved": report["approved"],
                            "summary": report["summary"],
                            "issues": report["issues"],
                        }
                    )
                    manager.write_json(
                        state["project_id"],
                        "validation",
                        f"project_context_review_attempt_{review_index}.json",
                        report,
                        producer="design_game_logic",
                    )
                    if (
                        report["approved"]
                        or report.get("review_execution_failed") is True
                        or review_index >= max_repairs
                    ):
                        return (
                            current_design,
                            current_generation,
                            {
                                **report,
                                "repair_applied": repair_applied,
                                "preserved_projects": preserved_projects,
                                "review_history": history,
                                "review_exhausted": (
                                    report.get("review_execution_failed") is True
                                    or not report["approved"]
                                ),
                            },
                        )
                    if feature_generator is None:
                        return (
                            current_design,
                            current_generation,
                            {
                                **report,
                                "repair_applied": False,
                                "preserved_projects": preserved_projects,
                                "review_history": history,
                                "review_exhausted": True,
                            },
                        )
                    revised = deepcopy(current_design)
                    revised["generated_modules"] = feature_generator.repair(
                        current_design,
                        review_feedback(report),
                        project_index=project_index,
                    )
                    backup = _available_context_review_backup(current_generation.project_root)
                    current_generation.project_root.rename(backup)
                    current_generation = unity_generator.generate(
                        revised,
                        current_generation.project_root,
                        image_style=request["image_style"],
                        mood_style=request["mood_style"],
                        viewpoint=request["viewpoint"],
                        reference_image=request["custom_image"],
                    )
                    current_design = revised
                    repair_applied = True
                    preserved_projects.append(backup.name)
                raise AssertionError("unreachable")

            design, generation, context_review_report = development_loop.run_task(
                "project-context-review",
                review_project_context,
                evidence=lambda result: (
                    f"inspected {len(result[2]['inspected_files'])} files with "
                    f"{len(result[2]['issues'])} findings; "
                    f"repair_applied={result[2]['repair_applied']}; "
                    f"review_exhausted={result[2]['review_exhausted']}"
                ),
            )
        else:
            context_review_report = {
                "approved": True,
                "summary": "No AI-generated Unity modules required contextual LLM review.",
                "inspected_files": [],
                "issues": [],
                "provider": "none",
                "model": "none",
                "turns": 0,
                "tool_calls": [],
                "repair_applied": False,
                "skipped": True,
            }
            development_loop.mark_passed(
                "project-context-review",
                "skipped because the project contains no AI-generated modules",
            )
        manager.write_json(
            state["project_id"],
            "validation",
            "project_context_review.json",
            context_review_report,
            producer="design_game_logic",
        )

        if not agent_harness_enabled and not fast_track:
            log("Unity 컴파일·Play Mode 검증 후 필요하면 생성 코드를 수정합니다.")

        def validate_unity_project():
            return validate_and_repair(
                design=design,
                generation=generation,
                request=request,
                generator=unity_generator,
                feature_generator=feature_generator,
                max_repairs=int(os.environ.get("MAINFLOW_GAME_MAX_REPAIRS", "4")),
                record=lambda name, data: manager.write_json(
                    state["project_id"],
                    "validation",
                    f"repair/{name}.json",
                    data,
                    producer="design_game_logic",
                ),
            )

        if fast_track:
            log("Fast Track: Unity Test Framework와 Play Mode 검증을 생략합니다.")
        elif agent_harness_enabled:
            log("구현된 Unity 프로젝트의 컴파일·Play Mode 검증을 validate_game 단계로 넘깁니다.")
        else:
            design, generation = development_loop.run_task(
                "unity-playmode-validation",
                validate_unity_project,
                evidence=lambda _: "Unity compilation, scene assembly, and Play Mode checks passed",
            )
        quality_report = design.get("quality_report")
        if quality_report is not None:
            unity_generator.update_quality_report(generation.project_root, quality_report)
            quality_report_reference = manager.write_json(
                state["project_id"],
                "game",
                "game_quality_report.json",
                quality_report,
                producer="design_game_logic",
            )
        project_context_index_reference = manager.write_json(
            state["project_id"],
            "game",
            "project_context_index.json",
            build_project_context_index(
                generation.project_root,
                design=design,
                request=request,
                logic_analysis=logic_analysis,
            ),
            producer="design_game_logic",
        )
        if not agent_harness_enabled and not fast_track:
            development_loop.mark_passed(
                "quality-evaluation",
                (
                    f"objective quality score {quality_report['score']}/100 "
                    f"(threshold {quality_report['threshold']})"
                    if quality_report is not None
                    else "Unity validation passed; objective telemetry was unavailable in static mode"
                ),
            )
        if design["generated_modules"]:
            design_reference = manager.write_json(
                state["project_id"],
                "game",
                "repaired_game_logic_design.json",
                design,
                producer="design_game_logic",
            )

        if not agent_harness_enabled:
            development_loop.run_task(
                "package-project",
                lambda: unity_generator.create_archive(generation.project_root),
                evidence=lambda content: f"created deterministic archive with {len(content)} bytes",
            )
        if not agent_harness_enabled and not fast_track:
            development_loop.require_complete()
        design["implementation_tasks"] = development_loop.snapshot()
        unity_generator.update_implementation_tasks(
            generation.project_root,
            design["implementation_tasks"],
        )
        design_reference = manager.write_json(
            state["project_id"],
            "game",
            (
                "implemented_game_logic_design.json"
                if agent_harness_enabled
                else "completed_game_logic_design.json"
            ),
            design,
            producer="design_game_logic",
        )
        implementation_tasks_reference = manager.write_json(
            state["project_id"],
            "game",
            "implementation_tasks.json",
            design["implementation_tasks"],
            producer="design_game_logic",
        )
        manifest_reference = manager.import_file(
            state["project_id"],
            "game",
            generation.manifest_path,
            producer="design_game_logic",
            filename="unity_project_manifest.json",
            media_type="application/json",
        )
        archive_reference = (
            manager.write_bytes(
                state["project_id"],
                "game",
                "unity_project.zip",
                unity_generator.create_archive(generation.project_root),
                producer="design_game_logic",
                media_type="application/zip",
            )
            if not agent_harness_enabled
            else None
        )
        notes = [
            f"{game_spec['genre']} 프리셋과 공통 모듈을 조합한 Unity 설계 초안",
            (
                "Unity 프로젝트 생성 완료; 최종 검증 후 배포용 ZIP을 생성함"
                if agent_harness_enabled
                else "Unity 프로젝트와 배포용 ZIP 생성 완료"
            ),
            "Unity에서 처음 열면 선택 모듈로 Bootstrap 씬을 자동 재구성",
        ]
        if design["generated_modules"]:
            notes.append(
                f"{feature_provider} 생성 모듈: "
                + ", ".join(module["module_id"] for module in design["generated_modules"])
            )
        if agent_harness_enabled:
            notes.append(
                f"사용자 PC의 {'Claude Code' if game_builder == 'claude_code' else 'Codex CLI'} "
                "Agent Harness로 전체 Unity 프로젝트 구현"
            )
        notes.append(f"씬 Blueprint 제공자: {design['game_blueprint']['source']}")
        if agent_harness_enabled:
            notes.append(
                f"개발 작업 {len(design['implementation_tasks']['tasks'])}개 중 "
                "Unity 검증 작업은 후속 단계에서 완료"
            )
        else:
            notes.append(
                f"개발 작업 {len(design['implementation_tasks']['tasks'])}개 실행 및 증거 기록 완료"
            )
        image_asset_ids = [item["asset_id"] for item in image_request["assets"]]
        sound_asset_ids = [item["asset_id"] for item in sound_request["assets"]]
        draft: GameLogicDraft = {
            "contract_version": CONTRACT_VERSION,
            "draft_id": f"{game_spec['genre'].lower()}-game-logic-draft",
            "status": "generated",
            "engine": "Unity",
            "entry_scene": str(
                Path(generation.entry_scene).relative_to(workspace_project_root).as_posix()
            ),
            "source_artifacts": [
                design_reference,
                manifest_reference,
                *([archive_reference] if archive_reference is not None else []),
                blueprint_reference,
                implementation_tasks_reference,
                *([quality_report_reference] if quality_report_reference is not None else []),
                *(
                    [project_context_index_reference]
                    if project_context_index_reference is not None
                    else []
                ),
                *design_document_references,
                *request_references,
            ],
            "required_image_asset_ids": image_asset_ids,
            "required_sound_asset_ids": sound_asset_ids,
            "notes": notes,
        }
    except Exception as error:  # noqa: BLE001 - intentional workflow failure boundary
        # Record the failure as data so downstream validation can report it.
        # Asset-generation nodes skip API calls for any failed game draft.
        log(f"게임 생성 실패를 기록하고 이미지/사운드 API 호출을 생략합니다: {error}")
        # Preserve every source-validated module in failure artifacts and in the diagnostic Unity
        # project. A failed sibling feature must not discard modules that were generated
        # successfully; Unity validation can then compile and inspect the usable subset.
        if generated_modules:
            design["generated_modules"] = deepcopy(generated_modules)
        if development_loop is not None:
            design["implementation_tasks"] = development_loop.snapshot()
            implementation_tasks_reference = manager.write_json(
                state["project_id"],
                "game",
                "failed_implementation_tasks.json",
                design["implementation_tasks"],
                producer="design_game_logic",
            )
        design_document_references = [
            manager.write_json(
                state["project_id"],
                "game",
                f"design/failed_{filename}",
                design["design_v2"][key],  # type: ignore[literal-required]
                producer="design_game_logic",
            )
            for key, filename in UnityProjectGenerator.DESIGN_DOCUMENT_NAMES.items()
        ]
        design_reference = manager.write_json(
            state["project_id"],
            "game",
            "failed_game_logic_design.json",
            design,
            producer="design_game_logic",
        )
        if blueprint_reference is None:
            blueprint_reference = manager.write_json(
                state["project_id"],
                "game",
                "failed_game_blueprint.json",
                design["game_blueprint"],
                producer="design_game_logic",
            )
        failure_reference = manager.write_json(
            state["project_id"],
            "validation",
            "game_generation_failure.json",
            {
                "contract_version": CONTRACT_VERSION,
                "status": "failed",
                "stage": "design_game_logic",
                "error_type": type(error).__name__,
                "message": str(error),
            },
            producer="design_game_logic",
        )
        diagnostic_entry_scene = None
        diagnostic_compile_passed = False
        diagnostic_references = []
        diagnostic_note = ""
        try:
            workspace_project_root = manager.ensure_project(state["project_id"])
            unity_project_root = workspace_project_root / "game" / "unity_project"
            manifest_path = unity_project_root / UnityProjectGenerator.MANIFEST_PATH
            entry_scene_path = unity_project_root / UnityProjectGenerator.ENTRY_SCENE
            if not manifest_path.is_file() or not entry_scene_path.is_file():
                diagnostic_design = deepcopy(design)
                generated_ids = [module["module_id"] for module in generated_modules]
                generated_id_set = set(generated_ids)
                unresolved_ids = set(diagnostic_design["unsupported_mechanics"])
                failed_generated_ids = unresolved_ids - generated_id_set
                diagnostic_design["generated_modules"] = deepcopy(generated_modules)
                diagnostic_design["selected_modules"] = list(
                    dict.fromkeys(
                        [
                            module_id
                            for module_id in diagnostic_design["selected_modules"]
                            if module_id not in failed_generated_ids
                        ]
                        + generated_ids
                    )
                )
                diagnostic_design["unsupported_mechanics"] = []
                validation_plan = diagnostic_design.get("design_v2", {}).get("validation_plan")
                if isinstance(validation_plan, dict):
                    required_bindings = validation_plan.get("required_feature_bindings")
                    if isinstance(required_bindings, list):
                        validation_plan["required_feature_bindings"] = [
                            binding
                            for binding in required_bindings
                            if binding not in failed_generated_ids
                        ]
                diagnostic_generation = unity_generator.generate(
                    diagnostic_design,
                    unity_project_root,
                    image_style=request["image_style"],
                    mood_style=request["mood_style"],
                    viewpoint=request["viewpoint"],
                    reference_image=request["custom_image"],
                )
                manifest_path = diagnostic_generation.manifest_path
                entry_scene_path = diagnostic_generation.entry_scene
            diagnostic_entry_scene = str(
                entry_scene_path.relative_to(workspace_project_root).as_posix()
            )
            compile_outcome = UnityProjectValidator(mode="required").compile_sources(
                unity_project_root, timeout_seconds=180
            )
            diagnostic_compile_passed = compile_outcome.status == "passed"
            if not diagnostic_compile_passed and compile_outcome.checks:
                log("진단용 Unity 소스 컴파일 결과: " + compile_outcome.checks[-1]["message"])
            log(
                "진단용 Unity 프로젝트 소스 컴파일 "
                + (
                    "통과: 진단용 프로젝트를 보존하고 이미지·사운드 API 호출을 생략합니다."
                    if diagnostic_compile_passed
                    else "실패: 이미지·사운드 API 호출을 생략합니다."
                )
            )
            diagnostic_references.append(
                manager.import_file(
                    state["project_id"],
                    "game",
                    manifest_path,
                    filename="diagnostic_unity_project_manifest.json",
                    producer="design_game_logic",
                    media_type="application/json",
                )
            )
            diagnostic_note = (
                "요청 기능 생성은 실패했지만 컴파일·문맥 검사를 위한 진단용 Unity "
                "프로젝트를 game/unity_project에 보존했습니다. 성공적으로 생성된 기능 "
                f"모듈 {len(generated_modules)}개도 Generated/Scripts에 반영했습니다."
            )
            log(diagnostic_note)
        except Exception as diagnostic_error:  # noqa: BLE001 - preserve original failure
            diagnostic_note = (
                "진단용 Unity 프로젝트 생성도 실패했습니다: "
                f"{type(diagnostic_error).__name__}: {diagnostic_error}"
            )
            log(diagnostic_note)
        image_asset_ids = [item["asset_id"] for item in image_request["assets"]]
        sound_asset_ids = [item["asset_id"] for item in sound_request["assets"]]
        draft = {
            "contract_version": CONTRACT_VERSION,
            "draft_id": f"{game_spec['genre'].lower()}-game-logic-draft",
            "status": "failed",
            "engine": "Unity",
            "entry_scene": diagnostic_entry_scene,
            "diagnostic_compile_passed": diagnostic_compile_passed,
            "source_artifacts": [
                design_reference,
                failure_reference,
                blueprint_reference,
                *diagnostic_references,
                *(
                    [implementation_tasks_reference]
                    if implementation_tasks_reference is not None
                    else []
                ),
                *design_document_references,
                *request_references,
            ],
            "required_image_asset_ids": image_asset_ids,
            "required_sound_asset_ids": sound_asset_ids,
            "notes": [
                "게임 생성 실패로 Unity 프로젝트를 완성하지 못했습니다.",
                f"{type(error).__name__}: {error}",
                diagnostic_note,
                "진단용 Unity 소스 컴파일에 통과하면 이미지·사운드 생성과 적용을 계속합니다.",
            ],
        }
    if draft["status"] == "generated":
        try:
            resized_request, measurements = size_image_request_for_project(
                image_request, generation.project_root
            )
            if measurements:
                if agent_harness_enabled:
                    _synchronize_agent_asset_contracts(
                        generation.project_root, design, resized_request, sound_request
                    )
                previous_image_reference = image_request_reference
                image_request_reference = manager.write_json(
                    state["project_id"],
                    "game",
                    "asset_requests/image_asset_request.json",
                    resized_request,
                    producer="design_game_logic",
                    overwrite=True,
                )
                image_request = resized_request
                draft["source_artifacts"] = [
                    image_request_reference if reference == previous_image_reference else reference
                    for reference in draft["source_artifacts"]
                ]
                size_evidence_reference = manager.write_json(
                    state["project_id"],
                    "game",
                    "asset_requests/image_size_evidence.json",
                    measurements,
                    producer="design_game_logic",
                )
                draft["source_artifacts"].append(size_evidence_reference)
                log("씬 표시 크기에 맞춰 캐릭터·오브젝트·UI 이미지 해상도를 조정합니다.")
        except (OSError, ValueError, KeyError) as sizing_error:
            log(f"씬 이미지 크기 분석에 실패해 기존 요청을 유지합니다: {sizing_error}")
    return {
        "game_logic_draft": manager.write_json(
            state["project_id"],
            "game",
            "game_logic_draft.json",
            draft,
            producer="design_game_logic",
        ),
        "image_asset_request": image_request_reference,
        "sound_asset_request": sound_request_reference,
    }


def _synchronize_agent_asset_contracts(
    project_root: Path,
    design: dict,
    image_request: dict,
    sound_request: dict,
) -> None:
    """Keep host-owned Unity contracts aligned after an agent discovers new assets."""
    requested = {
        item["asset_id"]: item["asset_type"]
        for request in (image_request, sound_request)
        for item in request["assets"]
    }
    designed = {
        item["asset_id"]: item["asset_type"] for item in design["game_spec"]["asset_requirements"]
    }
    if requested != designed:
        raise ValueError(
            "Agent asset contract mismatch: "
            f"request_only={sorted(requested.keys() - designed.keys())}, "
            f"design_only={sorted(designed.keys() - requested.keys())}"
        )

    manifest_path = project_root / UnityProjectGenerator.MANIFEST_PATH
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["asset_requirements"] = design["game_spec"]["asset_requirements"]
    for path, payload in (
        (project_root / UnityProjectGenerator.DESIGN_PATH, design),
        (project_root / UnityProjectGenerator.IMAGE_ASSET_REQUEST_PATH, image_request),
        (project_root / UnityProjectGenerator.SOUND_ASSET_REQUEST_PATH, sound_request),
        (manifest_path, manifest),
    ):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _available_context_review_backup(root: Path) -> Path:
    """Preserve the project inspected by the LLM before regenerating repaired code."""

    base = root.with_name(f"{root.name}_before_context_repair")
    if not base.exists():
        return base
    for suffix in range(1, 100):
        candidate = root.with_name(f"{root.name}_before_context_repair_{suffix}")
        if not candidate.exists():
            return candidate
    raise FileExistsError(f"Too many preserved context-review projects beside {root}")
