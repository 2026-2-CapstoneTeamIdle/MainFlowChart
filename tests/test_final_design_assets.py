from game_pipeline import build_game_logic_design, normalize_game_spec
from game_pipeline.final_design_assets import reconcile_final_design_assets


def test_final_asset_requirements_replace_preliminary_derived_assets() -> None:
    base = normalize_game_spec("타워 디펜스", {})
    base_ids = {item["asset_id"] for item in base["asset_requirements"]}
    preliminary = {
        **base,
        "asset_requirements": [
            *base["asset_requirements"],
            {
                "asset_id": "stale_preliminary_image",
                "asset_type": "image",
                "purpose": "obsolete",
                "description": "Preliminary scene object removed from final design",
                "required": False,
            },
        ],
    }
    design = build_game_logic_design(
        base, design_intent="기지를 지키는 타워 디펜스", variation_seed="final-assets"
    )

    final = reconcile_final_design_assets(design, preliminary, base_ids)

    final_ids = {item["asset_id"] for item in final["asset_requirements"]}
    assert "stale_preliminary_image" not in final_ids
    assert design["game_spec"] is final
    presentation = design["design_v2"]["presentation_plan"]
    assert set(presentation["required_image_asset_ids"]) == {
        item["asset_id"] for item in final["asset_requirements"] if item["asset_type"] == "image"
    }
    assert set(presentation["required_sound_asset_ids"]) == {
        item["asset_id"] for item in final["asset_requirements"] if item["asset_type"] == "sound"
    }
