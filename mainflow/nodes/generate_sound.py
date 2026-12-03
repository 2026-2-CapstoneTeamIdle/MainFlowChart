"""Generate sound assets for the requested game."""

from __future__ import annotations

from typing import cast

from mainflow.api_usage import ApiUsageRecorder
from mainflow.ArtifactManager import ArtifactManager
from mainflow.contracts import (
    CONTRACT_VERSION,
    AnalysisResult,
    AssetGenerationRequest,
    GenerateSoundAgentInput,
    GenerateSoundAgentOutput,
    LogicAnalysis,
    ParsedRequest,
    SoundAsset,
    SoundDraft,
)
from mainflow.nodes._common import log
from sound_pipeline import (
    ProviderResult,
    SoundPlan,
    SoundProviderError,
    audio_duration,
    fallback_provider,
    plan_sound_assets,
    primary_provider,
)
from sound_pipeline.providers import ElevenLabsSoundProvider
from sound_pipeline.validation import SOUND_CRITERIA, check_asset

_QC_CRITERIA = {criterion_id: required for criterion_id, _, required in SOUND_CRITERIA}


def _qc_failures(result: ProviderResult, plan: SoundPlan) -> list[str]:
    """Required G1 failures that G2 cannot repair: the same check validate_sound runs."""
    qc = check_asset(result.audio, result.file_format, plan, _QC_CRITERIA, placeholder=False)
    return qc.failed if qc.decision == "REGENERATE" else []


# Node 계약
# - 이전 Node: design_game_logic
# - 입력 State: project_id, parsed_request, analysis, logic_analysis, sound_asset_request
# - 입력 파일: data/*.json, game/asset_requests/sound_asset_request.json
# - 출력 State: sound_draft(ArtifactReference)
# - 출력 파일: generated/sounds/sound_draft.json, generated/sounds/<asset>.wav
# - 다음 Node: validate_sound (asset_validation_spec과 합류)
def generate_sound_node(
    state: GenerateSoundAgentInput,
) -> GenerateSoundAgentOutput:
    """Generate one WAV per requested sound asset and return the draft reference."""
    manager = ArtifactManager()
    game_draft_reference = state.get("game_logic_draft")
    validation_reference = state.get("game_validation_result")
    game_failed = (
        game_draft_reference is not None
        and manager.read_json(game_draft_reference)["status"] == "failed"
    )
    validation = (
        manager.read_json(validation_reference) if validation_reference is not None else None
    )
    validation_failed = validation is not None and (
        validation["status"] != "passed" and not validation.get("asset_generation_ready", False)
    )
    if game_failed or validation_failed:
        ApiUsageRecorder(manager.ensure_project(state["project_id"]), "elevenlabs").record(
            {
                "event": "provider_skipped",
                "reason": "game_generation_failed" if game_failed else "game_validation_failed",
            }
        )
        log("게임 구현 또는 Unity 검증 실패로 사운드 API 호출을 생략합니다.")
        draft: SoundDraft = {
            "contract_version": CONTRACT_VERSION,
            "draft_id": "sound-draft",
            "status": "failed",
            "assets": [],
            "missing_required_asset_ids": [],
            "notes": ["skipped: game generation or Unity validation failed"],
        }
        return {
            "sound_draft": manager.write_json(
                state["project_id"], "sound", "sound_draft.json", draft, producer="generate_sound"
            )
        }
    parsed = cast(ParsedRequest, manager.read_json(state["parsed_request"]))
    cast(AnalysisResult, manager.read_json(state["analysis"]))
    cast(LogicAnalysis, manager.read_json(state["logic_analysis"]))
    asset_request = cast(
        AssetGenerationRequest,
        manager.read_json(state["sound_asset_request"]),
    )

    plans = plan_sound_assets(asset_request, parsed)
    provider = primary_provider()
    usage_recorder = ApiUsageRecorder(manager.ensure_project(state["project_id"]), "elevenlabs")
    usage_recorder.record({"event": "provider_selected", "backend": provider.name})
    if isinstance(provider, ElevenLabsSoundProvider):
        provider.usage_recorder = usage_recorder.record
    fallback = fallback_provider()
    log(f"사운드 에셋 {len(plans)}개를 생성합니다. (provider={provider.name})")

    assets: list[SoundAsset] = []
    notes: list[str] = [
        f"provider={provider.name}",
        f"mood={parsed['mood_style']} genre={parsed['genre']}",
    ]
    missing_required: list[str] = []
    tripped: SoundProviderError | None = None
    for plan in plans:
        used = provider
        try:
            if tripped is not None:  # circuit breaker: don't wait out the same failure per asset
                raise SoundProviderError(f"이전 에셋 오류로 호출 생략 - {tripped}")
            result = provider.generate(plan)
            # Procedural output is seeded per asset, so only a non-deterministic provider retries.
            failures = _qc_failures(result, plan) if provider.name != "procedural" else []
            if failures:
                notes.append(f"{plan.asset_id}: 기술 QC 실패({', '.join(failures)})로 1회 재생성")
                result = provider.generate(plan)
                failures = _qc_failures(result, plan)
            if failures:
                if fallback is not None and fallback.name != provider.name:
                    raise SoundProviderError(f"재생성 후에도 기술 QC 실패: {', '.join(failures)}")
                # No fallback: keep the take so validate_sound reports the defect.
                notes.append(f"{plan.asset_id}: 재생성 후에도 기술 QC 실패, 대체 없음")
        except SoundProviderError as error:
            if error.fatal:
                tripped = error
            if fallback is None or fallback.name == provider.name:
                notes.append(f"{plan.asset_id}: 생성 실패 - {error}")
                if plan.required:
                    missing_required.append(plan.asset_id)
                continue
            notes.append(f"{plan.asset_id}: {provider.name} 실패로 {fallback.name} 대체 - {error}")
            used, result = fallback, fallback.generate(plan)

        reference = manager.write_bytes(
            state["project_id"],
            "sound",
            f"{plan.file_stem}.{result.file_format}",
            result.audio,
            producer="generate_sound",
            media_type=result.media_type,
        )
        duration = audio_duration(result.audio, result.file_format)
        assets.append(
            {
                "asset_id": plan.asset_id,
                "name": plan.name,
                "kind": plan.kind,
                "unity_binding_key": plan.unity_binding_key,
                "artifact": reference,
                "file_format": result.file_format,
                "duration_seconds": duration,
                "loop": plan.loop,
                "mixer_group": plan.mixer_group,
                "prompt": plan.prompt,
                "provider": used.name,
            }
        )
        notes.append(
            f"{plan.asset_id}: kind={plan.kind} category={plan.category} loop={plan.loop} "
            f"provider={used.name} endpoint={result.endpoint} model={result.model_id} "
            f"format={result.file_format} requested={plan.duration_seconds}s actual={duration}s "
            f"request_id={result.request_id}"
        )
        log(f"  - {plan.asset_id} ({plan.kind}/{plan.category}) → {reference['relative_path']}")

    draft: SoundDraft = {
        "contract_version": CONTRACT_VERSION,
        "draft_id": f"{asset_request['request_id']}-draft",
        "status": "failed" if missing_required else "generated",
        "assets": assets,
        "missing_required_asset_ids": missing_required,
        "notes": notes,
    }
    return {
        "sound_draft": manager.write_json(
            state["project_id"],
            "sound",
            "sound_draft.json",
            draft,
            producer="generate_sound",
        )
    }
