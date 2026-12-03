"""Derive asset requirements from the final authored game design."""

from __future__ import annotations

from typing import cast

from game_pipeline.presentation_sound_assets import (
    feedback_sound_asset_id,
    with_presentation_sound_assets,
)
from game_pipeline.scene_visual_assets import with_scene_visual_assets
from mainflow.contracts import GameLogicDesign, GameSpec


def reconcile_final_design_assets(
    design: GameLogicDesign, game_spec: GameSpec, base_asset_ids: set[str]
) -> GameSpec:
    """Discard preliminary derived assets and rebuild them from the final plan."""

    base = cast(
        GameSpec,
        {
            **game_spec,
            "asset_requirements": [
                item
                for item in game_spec["asset_requirements"]
                if item["asset_id"] in base_asset_ids
            ],
        },
    )
    final = with_scene_visual_assets(base, design["design_v2"]["level_plan"])
    presentation = design["design_v2"]["presentation_plan"]
    final = with_presentation_sound_assets(final, presentation)
    design["game_spec"] = final
    presentation["required_image_asset_ids"] = [
        item["asset_id"] for item in final["asset_requirements"] if item["asset_type"] == "image"
    ]
    presentation["required_sound_asset_ids"] = [
        item["asset_id"] for item in final["asset_requirements"] if item["asset_type"] == "sound"
    ]
    for cue in presentation["feedback_cues"]:
        asset_id = feedback_sound_asset_id(cue["cue_id"])
        if asset_id in presentation["required_sound_asset_ids"]:
            cue["audio_asset_id"] = asset_id
    return final
