"""Stage-by-stage LLM refinement for the design_game_logic v2 documents."""

from __future__ import annotations

import json
import os
import time
from collections.abc import Mapping
from typing import Any, Literal, cast

from game_pipeline.design_v2 import build_design_v2, validate_design_v2
from game_pipeline.gameplay_contracts import requested_collectible_count
from game_pipeline.feature_contract import build_generation_contract
from game_pipeline.gemini_feature_generator import (
    GeminiApiClient,
    LocalAIJsonClient,
    OpenAIJsonClient,
    StructuredJsonClient,
    resolve_feature_provider_from_environment,
)
from game_pipeline.runtime_invariants import runtime_invariants_for_genre
from mainflow.contracts import DesignV2Bundle, GameSpec

DesignProvider = Literal["deterministic", "openai", "local", "gemini"]
DEFAULT_DESIGN_V2_MODEL = "gemma4-12b-it-qat-q4-0"
STAGE_ORDER = (
    "game_design",
    "system_design",
    "content_plan",
    "level_plan",
    "balance_plan",
    "presentation_plan",
    "validation_plan",
)
REVISION_STAGE = "level_plan_revision"
MIN_CUSTOMIZED_LEAVES = 2

STAGE_CUSTOMIZATION_GUIDANCE = {
    "game_design": (
        "Create a distinctive title, concrete differentiators, and an opening/midgame/endgame "
        "experience that could only belong to this request."
    ),
    "system_design": (
        "Specialize abilities, state transitions, resources, progression, formulas, and events "
        "around the requested mechanics."
    ),
    "content_plan": (
        "Define request-specific enemy roles, obstacles, rewards, stage beats, and a final goal. "
        "You may add or remove content definitions and create request-specific content IDs when "
        "that changes the playable composition. Avoid generic tutorial wording."
    ),
    "level_plan": (
        "Choose three to five zones, vary the platform and placement counts per zone, and give "
        "every zone a request-specific challenge and reward. You may create new zone, platform, "
        "enemy, hazard, collectible, and checkpoint IDs while keeping the route traversable."
    ),
    "balance_plan": (
        "Tune bounded statistics, formulas, difficulty steps, and reward costs for the requested "
        "mechanics instead of repeating generic defaults."
    ),
    "presentation_plan": (
        "Design a complete request-specific Unity uGUI presentation: choose a coherent palette "
        "and typography direction, divide the HUD into intentional anchored regions, specify the "
        "visible data hierarchy, and define concrete pause/result/failure or choice-screen "
        "elements. Every metric the user requests on screen must appear in the live playing HUD "
        "and update from gameplay state; result-screen statistics alone do not satisfy a HUD "
        "request. Keep gameplay readable at 16:9 and preserve required asset identifiers."
    ),
    "validation_plan": (
        "Turn the requested mechanics and generated content into concrete automated steps and "
        "assertions while preserving executable scenario identifiers."
    ),
}

_STRUCTURAL_FIELDS = {
    "design_version",
    "plan_version",
    "genre",
    "purpose",
    "required_image_asset_ids",
    "required_sound_asset_ids",
    "required_scene_objects",
    "required_feature_bindings",
}

STAGE_ROLES = {
    "game_design": "game director: define the player experience and preserve only explicit duration requests",
    "system_design": "systems designer: connect player, enemy, combat, progress, save, and events",
    "content_plan": "content designer: define concrete enemy, obstacle, reward, and goal data",
    "level_plan": "2D level designer: make a traversable zone/challenge/reward/checkpoint route",
    "balance_plan": "balance designer: provide bounded initial values and difficulty progression",
    "presentation_plan": "presentation designer: connect UI, feedback, camera, particles, and assets",
    "validation_plan": "critical playtest lead: find progression risks and specify automated checks",
}


class StagedDesignV2Planner:
    """Use seven small structured calls instead of one oversized generation request."""

    def __init__(
        self,
        client: StructuredJsonClient,
        provider: Literal["openai", "local", "vastai", "gemini"],
    ) -> None:
        self.client = client
        self.provider = provider
        self.fallback_stages: list[str] = []
        self.customization_reports: list[dict[str, Any]] = []

    def generate(
        self,
        game_spec: GameSpec,
        design_intent: str,
        selected_module_ids: list[str] | None = None,
        *,
        variation_seed: str = "",
    ) -> DesignV2Bundle:
        self.fallback_stages.clear()
        self.customization_reports.clear()
        fallback = build_design_v2(
            game_spec,
            design_intent,
            variation_seed=variation_seed,
        )
        implementation_index = build_generation_contract(selected_module_ids)
        result = cast(DesignV2Bundle, {})
        customization_retries = int(
            os.environ.get(
                "MAINFLOW_DESIGN_V2_CUSTOMIZATION_RETRIES",
                "0" if self.provider == "local" else "1",
            )
        )
        if not 0 <= customization_retries <= 1:
            raise ValueError("MAINFLOW_DESIGN_V2_CUSTOMIZATION_RETRIES must be 0 or 1")
        for stage in STAGE_ORDER:
            baseline = fallback[stage]  # type: ignore[literal-required]
            context = {name: result[name] for name in STAGE_ORDER if name in result}
            attempts = 0
            changed_paths: list[str] = []
            started_at = time.monotonic()
            print(f"[FLOW] design v2 단계 시작: {stage}")
            try:
                response = self.client.generate_json(
                    self._prompt(
                        stage,
                        game_spec,
                        design_intent,
                        context,
                        baseline,
                        implementation_index,
                        variation_seed,
                    ),
                    _schema_for(baseline),
                )
                response = cast(Mapping[str, Any], _coerce_to_baseline_shape(response, baseline))
                attempts = 1
                try:
                    self._validate_stage_response(stage, response, baseline, fallback, result)
                except (TypeError, ValueError) as validation_error:
                    if customization_retries <= 0:
                        raise
                    response = self.client.generate_json(
                        self._validation_repair_prompt(
                            stage,
                            game_spec,
                            design_intent,
                            context,
                            baseline,
                            response,
                            str(validation_error),
                            implementation_index,
                            variation_seed,
                        ),
                        _schema_for(baseline),
                    )
                    response = cast(
                        Mapping[str, Any], _coerce_to_baseline_shape(response, baseline)
                    )
                    attempts = 2
                    self._validate_stage_response(stage, response, baseline, fallback, result)
                changed_paths = _changed_design_paths(response, baseline)
                if (
                    len(changed_paths) < MIN_CUSTOMIZED_LEAVES
                    and customization_retries > 0
                    and attempts == 1
                ):
                    response = self.client.generate_json(
                        self._customization_prompt(
                            stage,
                            game_spec,
                            design_intent,
                            context,
                            baseline,
                            response,
                            implementation_index,
                            variation_seed,
                        ),
                        _schema_for(baseline),
                    )
                    response = cast(
                        Mapping[str, Any], _coerce_to_baseline_shape(response, baseline)
                    )
                    attempts = 2
                    self._validate_stage_response(stage, response, baseline, fallback, result)
                    changed_paths = _changed_design_paths(response, baseline)
                # Similarity to the deterministic baseline is not a failure condition.
                # A good short design can legitimately keep most values unchanged;
                # requirement coverage and Unity behavior are checked separately.
                result[stage] = response  # type: ignore[literal-required]
                print(
                    f"[FLOW] design v2 단계 완료: {stage} ({time.monotonic() - started_at:.1f}초)"
                )
            except Exception as error:  # noqa: BLE001 - optional stage has a safe fallback
                result[stage] = baseline  # type: ignore[literal-required]
                # A customized content plan can introduce archetypes that an invalid level plan
                # never placed. Keeping that content while falling back only the level makes all
                # later documents fail the same cross-document count check. Roll the coupled pair
                # back together and let later stages specialize a consistent bundle.
                if stage == "level_plan" and "content_plan" in result:
                    candidate = cast(DesignV2Bundle, {**fallback, **result})
                    try:
                        validate_design_v2(candidate)
                    except (TypeError, ValueError):
                        result["content_plan"] = fallback["content_plan"]
                        if "content_plan" not in self.fallback_stages:
                            self.fallback_stages.append("content_plan")
                self.fallback_stages.append(stage)
                print(
                    f"[FLOW] design v2 단계 fallback: {stage} "
                    f"({time.monotonic() - started_at:.1f}초, "
                    f"{type(error).__name__}: {error})"
                )
            self.customization_reports.append(
                {
                    "stage": stage,
                    "attempts": attempts,
                    "changed_leaf_count": len(changed_paths),
                    "changed_paths": changed_paths[:12],
                    "used_fallback": stage in self.fallback_stages,
                }
            )

        if game_spec["genre"] == "Platformer":
            revision_started_at = time.monotonic()
            print(f"[FLOW] design v2 단계 시작: {REVISION_STAGE}")
            try:
                revised_level = self.client.generate_json(
                    self._revision_prompt(
                        game_spec,
                        design_intent,
                        result,
                        implementation_index,
                        variation_seed,
                    ),
                    _schema_for(result["level_plan"]),
                )
                _require_same_shape(revised_level, result["level_plan"], REVISION_STAGE)
                if len(revised_level["zones"]) < len(fallback["level_plan"]["zones"]):
                    raise ValueError("revised level_plan removed required progression zones")
                self._validate_requested_collectibles(revised_level, fallback)
                candidate = {**result, "level_plan": revised_level}
                validate_design_v2(cast(DesignV2Bundle, candidate))
                result["level_plan"] = revised_level  # type: ignore[typeddict-item]
                print(
                    f"[FLOW] design v2 단계 완료: {REVISION_STAGE} "
                    f"({time.monotonic() - revision_started_at:.1f}초)"
                )
            except Exception as error:  # noqa: BLE001 - retain last validated plan
                self.fallback_stages.append(REVISION_STAGE)
                print(
                    f"[FLOW] design v2 단계 fallback: {REVISION_STAGE} "
                    f"({time.monotonic() - revision_started_at:.1f}초, "
                    f"{type(error).__name__}: {error})"
                )
        validate_design_v2(result)
        return result

    @staticmethod
    def _validate_stage_response(
        stage: str,
        response: Mapping[str, Any],
        baseline: Any,
        fallback: DesignV2Bundle,
        result: DesignV2Bundle,
    ) -> None:
        _require_same_shape(response, baseline, stage)
        if stage == "game_design":
            if response["target_play_minutes"] != baseline["target_play_minutes"]:
                raise ValueError("target_play_minutes must preserve the requested playtime")
            if response["player_experience"] != baseline["player_experience"]:
                raise ValueError("player_experience must preserve the user's exact condition")
        if stage == "level_plan" and len(response["zones"]) < len(baseline["zones"]):
            raise ValueError("level_plan removed required progression zones")
        if stage == "level_plan":
            StagedDesignV2Planner._validate_requested_collectibles(response, fallback)
        if stage == "presentation_plan":
            if fallback["level_plan"]["genre"] == "Platformer":
                baseline_screens = {item["screen_id"] for item in baseline["screen_requirements"]}
                added_screens = {
                    item["screen_id"] for item in response["screen_requirements"]
                } - baseline_screens
                if added_screens & {"pause", "ability", "score"}:
                    raise ValueError("presentation_plan added an unrequested UI screen")
                baseline_values = {
                    value for region in baseline["hud_layout"] for value in region["visible_data"]
                }
                added_values = {
                    value for region in response["hud_layout"] for value in region["visible_data"]
                } - baseline_values
                if added_values & {"score", "current ability state"}:
                    raise ValueError("presentation_plan added unrequested HUD data")
            required_hud = next(
                screen["required_elements"]
                for screen in baseline["screen_requirements"]
                if screen["screen_id"] == "hud"
            )
            actual_hud = next(
                screen["required_elements"]
                for screen in response["screen_requirements"]
                if screen["screen_id"] == "hud"
            )
            missing_hud = set(required_hud) - set(actual_hud)
            if missing_hud:
                raise ValueError(
                    "presentation_plan removed required live HUD elements: "
                    + ", ".join(sorted(missing_hud))
                )
        if stage in {"level_plan", "balance_plan", "presentation_plan", "validation_plan"}:
            candidate = cast(DesignV2Bundle, {**fallback, **result, stage: response})
            validate_design_v2(candidate)

    @staticmethod
    def _validate_requested_collectibles(
        level: Mapping[str, Any], fallback: DesignV2Bundle
    ) -> None:
        if fallback["level_plan"]["genre"] != "Platformer":
            return
        requested = requested_collectible_count(fallback["game_design"]["player_experience"])
        if requested is None:
            return
        actual = sum(len(zone["collectibles"]) for zone in level["zones"])
        if actual != requested:
            raise ValueError(f"level_plan requires {requested} collectibles, found {actual}")

    @staticmethod
    def _revision_prompt(
        game_spec: GameSpec,
        design_intent: str,
        design: DesignV2Bundle,
        implementation_index: Mapping[str, Any],
        variation_seed: str = "",
    ) -> str:
        return (
            "You are a senior 2D platformer director revising only level_plan after a critical "
            "playtest review. Return only the complete level_plan JSON object required by the "
            "schema. Resolve every risk in validation_plan without removing the tutorial, "
            "challenge, or mastery zones. Keep all routes within movement limits, place every "
            "planned enemy/hazard/reward intentionally, keep spawn safe, and make the requested "
            "mechanic necessary to progress. Do not emit Markdown or C#.\n\n"
            f"USER_INTENT={design_intent}\n"
            f"VARIATION_SEED={variation_seed}\n"
            f"GAME_SPEC={json.dumps(game_spec, ensure_ascii=False, separators=(',', ':'))}\n"
            "IMPLEMENTATION_INDEX="
            f"{json.dumps(implementation_index, ensure_ascii=False, separators=(',', ':'))}\n"
            f"DESIGN={json.dumps(design, ensure_ascii=False, separators=(',', ':'))}"
        )

    @staticmethod
    def _prompt(
        stage: str,
        game_spec: GameSpec,
        design_intent: str,
        upstream: Mapping[str, Any],
        baseline: Any,
        implementation_index: Mapping[str, Any],
        variation_seed: str = "",
    ) -> str:
        critique = (
            "Critique the upstream design for blocked progression, missing scene content, and "
            "unbound requested mechanics before writing executable playtest scenarios."
            if stage == "validation_plan"
            else "Keep every decision implementable by the supplied Unity 2D modules."
        )
        runtime_invariants = runtime_invariants_for_genre(game_spec["genre"])
        return (
            f"You are the {STAGE_ROLES[stage]}. Return only the JSON object required by the "
            "schema. Do not emit Markdown, C#, file paths, or commentary. The safety baseline is "
            "a constraint example, not an answer to copy. Keep schema keys, version fields, asset "
            "references, and cross-document references valid, but rewrite gameplay values "
            f"for the user's exact request. {STAGE_CUSTOMIZATION_GUIDANCE[stage]} Change at least "
            f"{MIN_CUSTOMIZED_LEAVES} non-structural values compared with the baseline. For "
            "Platformer, keep at least three ordered zones (tutorial, challenge, "
            "mastery), landing widths >= minimum_landing_width, horizontal gaps <= "
            "max_horizontal_gap, and upward steps <= max_step_up. Put every required reward, "
            "checkpoint, and goal within jump/dash reach of the connected platform route. "
            "Only require a human playtime target when the user explicitly requests one; "
            "otherwise preserve the requested gameplay loop without a duration floor. "
            "Accelerated smoke-test duration is not normal playtime evidence. The requested mechanic must be "
            "used by progression rather than decorative. Treat RUNTIME_INVARIANTS as mandatory "
            "genre rules even when the user did not spell them out; design their initialization, "
            "runtime loop, feedback, and validation explicitly. GAME_SPEC features whose origin "
            "is requirement_dependency are mandatory functional closure for the feature ids in "
            "supports_feature_ids: wire them into the same runtime systems and preserve their "
            f"acceptance_criteria in the validation design. {critique}\n\n"
            f"USER_INTENT={design_intent}\n"
            f"VARIATION_SEED={variation_seed}\n"
            f"GAME_SPEC={json.dumps(game_spec, ensure_ascii=False, separators=(',', ':'))}\n"
            "RUNTIME_INVARIANTS="
            f"{json.dumps(runtime_invariants, ensure_ascii=False, separators=(',', ':'))}\n"
            "IMPLEMENTATION_INDEX="
            f"{json.dumps(implementation_index, ensure_ascii=False, separators=(',', ':'))}\n"
            f"UPSTREAM={json.dumps(upstream, ensure_ascii=False, separators=(',', ':'))}\n"
            "SAFETY_CONSTRAINT_EXAMPLE="
            f"{json.dumps(baseline, ensure_ascii=False, separators=(',', ':'))}"
        )

    @staticmethod
    def _customization_prompt(
        stage: str,
        game_spec: GameSpec,
        design_intent: str,
        upstream: Mapping[str, Any],
        baseline: Any,
        previous_response: Mapping[str, Any],
        implementation_index: Mapping[str, Any],
        variation_seed: str = "",
    ) -> str:
        return (
            f"Your previous {stage} response copied the safety example too closely. Return only "
            "a complete replacement JSON object matching the same schema. Preserve schema keys, "
            "versions, asset references, and valid cross-document references. Content and level "
            "IDs may be replaced when their definitions and placements remain consistent. Do not merely "
            "paraphrase generic text. Make concrete gameplay decisions that visibly express the "
            f"user's requested mechanics. {STAGE_CUSTOMIZATION_GUIDANCE[stage]} Change at least "
            f"{MIN_CUSTOMIZED_LEAVES} non-structural values from the safety example without "
            "breaking traversal, content counts, or validation rules. Do not emit Markdown, C#, "
            "file paths, or commentary.\n\n"
            f"USER_INTENT={design_intent}\n"
            f"VARIATION_SEED={variation_seed}\n"
            f"GAME_SPEC={json.dumps(game_spec, ensure_ascii=False, separators=(',', ':'))}\n"
            "IMPLEMENTATION_INDEX="
            f"{json.dumps(implementation_index, ensure_ascii=False, separators=(',', ':'))}\n"
            f"UPSTREAM={json.dumps(upstream, ensure_ascii=False, separators=(',', ':'))}\n"
            "SAFETY_CONSTRAINT_EXAMPLE="
            f"{json.dumps(baseline, ensure_ascii=False, separators=(',', ':'))}\n"
            "REJECTED_COPY="
            f"{json.dumps(previous_response, ensure_ascii=False, separators=(',', ':'))}"
        )

    @staticmethod
    def _validation_repair_prompt(
        stage: str,
        game_spec: GameSpec,
        design_intent: str,
        upstream: Mapping[str, Any],
        baseline: Any,
        previous_response: Mapping[str, Any],
        validation_error: str,
        implementation_index: Mapping[str, Any],
        variation_seed: str = "",
    ) -> str:
        return (
            f"Your previous {stage} response matched the JSON shape but failed the project's "
            "deterministic design validator. Return only one complete corrected JSON object "
            "matching the same schema. Fix the exact validator error while preserving every "
            "valid upstream reference, required ID, executable scenario, HUD requirement, and "
            "positive bounded initial statistic. Do not emit Markdown, C#, file paths, or "
            "commentary.\n\n"
            f"VALIDATION_ERROR={validation_error}\n"
            f"USER_INTENT={design_intent}\n"
            f"VARIATION_SEED={variation_seed}\n"
            f"GAME_SPEC={json.dumps(game_spec, ensure_ascii=False, separators=(',', ':'))}\n"
            "IMPLEMENTATION_INDEX="
            f"{json.dumps(implementation_index, ensure_ascii=False, separators=(',', ':'))}\n"
            f"UPSTREAM={json.dumps(upstream, ensure_ascii=False, separators=(',', ':'))}\n"
            "SAFETY_CONSTRAINT_EXAMPLE="
            f"{json.dumps(baseline, ensure_ascii=False, separators=(',', ':'))}\n"
            "REJECTED_RESPONSE="
            f"{json.dumps(previous_response, ensure_ascii=False, separators=(',', ':'))}"
        )


def create_design_v2_planner_from_environment() -> StagedDesignV2Planner | None:
    configured = os.environ.get("MAINFLOW_DESIGN_V2_PROVIDER", "").strip().lower()
    provider = configured or (
        "openai" if resolve_feature_provider_from_environment() == "openai" else "deterministic"
    )
    if provider == "deterministic":
        return None
    if provider == "openai":
        return StagedDesignV2Planner(
            OpenAIJsonClient.from_environment(node_name="design_v2"),
            "openai",
        )
    if provider == "local":
        return StagedDesignV2Planner(
            LocalAIJsonClient.from_environment(
                node_name="design_v2",
                default_model=DEFAULT_DESIGN_V2_MODEL,
            ),
            "local",
        )
    if provider in {"vast", "vastai", "vast.ai", "vllm"}:
        return StagedDesignV2Planner(LocalAIJsonClient.from_environment("vastai"), "vastai")
    if provider == "gemini":
        return StagedDesignV2Planner(
            GeminiApiClient.from_environment(node_name="design_v2"),
            "gemini",
        )
    raise ValueError(f"Unsupported MAINFLOW_DESIGN_V2_PROVIDER: {provider}")


def _schema_for(value: Any) -> dict[str, Any]:
    return _schema_for_samples([value])


def _schema_for_samples(samples: list[Any]) -> dict[str, Any]:
    """Infer one strict schema from all sibling examples instead of the first item only.

    A level's first zone may legitimately have no hazards while later zones contain hazard
    placement objects. Looking only at the first zone produced ``items: {}``, which the OpenAI
    strict-schema endpoint rejects before inference. Aggregating sibling samples preserves the
    known object shape. A collection that is empty in every sample is constrained to remain
    empty while still carrying the explicit item type required by the endpoint.
    """

    non_null = [sample for sample in samples if sample is not None]
    if not non_null:
        return {"type": "null"}
    if all(isinstance(sample, Mapping) for sample in non_null):
        mappings = [cast(Mapping[str, Any], sample) for sample in non_null]
        property_names = list(mappings[0])
        properties = {
            key: _schema_for_samples([mapping[key] for mapping in mappings if key in mapping])
            for key in property_names
        }
        return {
            "type": "object",
            "additionalProperties": False,
            "required": list(properties),
            "properties": properties,
        }
    if all(isinstance(sample, list) for sample in non_null):
        items = [item for sample in non_null for item in cast(list[Any], sample)]
        if not items:
            return {
                "type": "array",
                "maxItems": 0,
                "items": {"type": "string"},
            }
        return {
            "type": "array",
            "items": _schema_for_samples(items),
        }
    if all(isinstance(sample, bool) for sample in non_null):
        return {"type": "boolean"}
    if all(
        not isinstance(sample, bool) and isinstance(sample, (int, float)) for sample in non_null
    ):
        return {"type": "number"}
    return {"type": "string"}


def _require_same_shape(value: Any, baseline: Any, path: str) -> None:
    if isinstance(baseline, Mapping):
        if not isinstance(value, Mapping) or set(value) != set(baseline):
            raise ValueError(f"{path} does not match the required object shape")
        for key, baseline_item in baseline.items():
            _require_same_shape(value[key], baseline_item, f"{path}.{key}")
        return
    if isinstance(baseline, list):
        if not isinstance(value, list):
            raise TypeError(f"{path} must be an array")
        if baseline:
            for index, item in enumerate(value):
                exemplar = baseline[index] if index < len(baseline) else baseline[0]
                _require_same_shape(item, exemplar, f"{path}[{index}]")
        return
    if baseline is None:
        if value is not None and not isinstance(value, Mapping):
            raise ValueError(f"{path} must be an object or null")
        return
    if isinstance(baseline, bool):
        matches = isinstance(value, bool)
    elif isinstance(baseline, (int, float)):
        matches = not isinstance(value, bool) and isinstance(value, (int, float))
    else:
        matches = isinstance(value, str)
    if not matches:
        raise ValueError(f"{path} has the wrong value type")


def _coerce_to_baseline_shape(value: Any, baseline: Any) -> Any:
    """Repair harmless scalar typing drift before strict cross-document validation.

    Small local models frequently quote numeric values even under a JSON schema. Converting only
    values whose baseline is already numeric is deterministic and cannot invent design content.
    """

    if isinstance(baseline, Mapping) and isinstance(value, Mapping):
        return {
            key: _coerce_to_baseline_shape(item, baseline[key]) if key in baseline else item
            for key, item in value.items()
        }
    if isinstance(baseline, list) and isinstance(value, list) and baseline:
        return [
            _coerce_to_baseline_shape(
                item, baseline[index] if index < len(baseline) else baseline[0]
            )
            for index, item in enumerate(value)
        ]
    if isinstance(baseline, bool):
        return value
    if isinstance(baseline, (int, float)) and isinstance(value, str):
        stripped = value.strip()
        try:
            number = float(stripped)
        except ValueError:
            return value
        if isinstance(baseline, int) and number.is_integer():
            return int(number)
        return number
    return value


def _changed_design_paths(value: Any, baseline: Any, path: str = "") -> list[str]:
    """Return changed non-structural leaves used to reject baseline copies."""

    if isinstance(baseline, Mapping) and isinstance(value, Mapping):
        changed: list[str] = []
        for key, baseline_item in baseline.items():
            if key not in value or _is_structural_field(key):
                continue
            child_path = f"{path}.{key}" if path else key
            changed.extend(_changed_design_paths(value[key], baseline_item, child_path))
        return changed
    if isinstance(baseline, list) and isinstance(value, list):
        changed = []
        for index, (item, baseline_item) in enumerate(zip(value, baseline, strict=False)):
            changed.extend(_changed_design_paths(item, baseline_item, f"{path}[{index}]"))
        if len(value) != len(baseline):
            changed.append(f"{path}.length")
        return changed
    return [path] if value != baseline else []


def _is_structural_field(field_name: str) -> bool:
    return field_name in _STRUCTURAL_FIELDS or field_name.endswith("_id")
