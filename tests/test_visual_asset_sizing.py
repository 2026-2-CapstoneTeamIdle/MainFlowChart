from __future__ import annotations

from pathlib import Path
from typing import cast

from game_pipeline.visual_asset_sizing import size_image_request_for_project
from mainflow.contracts import AssetGenerationRequest


def _request() -> AssetGenerationRequest:
    return cast(
        AssetGenerationRequest,
        {
            "asset_type": "image",
            "assets": [
                {
                    "asset_id": "player_sprite",
                    "unity_binding_key": "asset_registry:player_sprite",
                    "generation_spec": {
                        "kind": "sprite",
                        "width": 64,
                        "height": 64,
                        "pixels_per_unit": 32,
                    },
                },
                {
                    "asset_id": "visual_drone",
                    "unity_binding_key": "scene_object_prefix:Drone_",
                    "generation_spec": {
                        "kind": "sprite",
                        "width": 64,
                        "height": 64,
                        "pixels_per_unit": 32,
                    },
                },
                {
                    "asset_id": "hud_panel_frame",
                    "unity_binding_key": "ui_object_prefix:HudArt_",
                    "generation_spec": {
                        "kind": "ui",
                        "width": 128,
                        "height": 128,
                        "pixels_per_unit": 32,
                    },
                },
                {
                    "asset_id": "stage_background",
                    "unity_binding_key": "asset_registry:stage_background",
                    "generation_spec": {
                        "kind": "background",
                        "width": 1024,
                        "height": 768,
                        "pixels_per_unit": 32,
                    },
                },
            ],
        },
    )


def test_uses_authored_world_and_ui_sizes(tmp_path: Path) -> None:
    scenes = tmp_path / "Assets" / "Scenes"
    scenes.mkdir(parents=True)
    (scenes / "Bootstrap.unity").write_text(
        """--- !u!20 &1
Camera:
  orthographic size: 6
--- !u!1 &10
GameObject:
  m_Name: Player
--- !u!4 &11
Transform:
  m_GameObject: {fileID: 10}
  m_LocalScale: {x: 2, y: 2, z: 1}
  m_Father: {fileID: 0}
--- !u!212 &12
SpriteRenderer:
  m_GameObject: {fileID: 10}
  m_Size: {x: 1.5, y: 1.5}
--- !u!1 &20
GameObject:
  m_Name: Drone_1
--- !u!4 &21
Transform:
  m_GameObject: {fileID: 20}
  m_LocalScale: {x: 4, y: 4, z: 1}
  m_Father: {fileID: 0}
--- !u!212 &22
SpriteRenderer:
  m_GameObject: {fileID: 20}
  m_Size: {x: 1, y: 1}
--- !u!1 &30
GameObject:
  m_Name: HudArt_Status
--- !u!224 &31
RectTransform:
  m_GameObject: {fileID: 30}
  m_LocalScale: {x: 1, y: 1, z: 1}
  m_SizeDelta: {x: 700, y: 180}
  m_Father: {fileID: 0}
""",
        encoding="utf-8",
    )

    request, evidence = size_image_request_for_project(_request(), tmp_path)
    sizes = {item["asset_id"]: item["generation_spec"] for item in request["assets"]}
    assert sizes["player_sprite"]["width"] >= 3 * 1080 / 12, evidence
    assert sizes["visual_drone"]["width"] >= 4 * 1080 / 12
    assert sizes["hud_panel_frame"]["width"] >= 700
    assert sizes["stage_background"]["width"] == 1024
    assert evidence["player_sprite"]["source"] == "scene"
    assert evidence["hud_panel_frame"]["source"] == "scene"


def test_unknown_runtime_art_keeps_high_resolution_fallback(tmp_path: Path) -> None:
    request, evidence = size_image_request_for_project(_request(), tmp_path)
    sizes = {item["asset_id"]: item["generation_spec"] for item in request["assets"]}
    assert sizes["player_sprite"]["width"] >= 256
    assert sizes["hud_panel_frame"]["width"] >= 512
    assert evidence["player_sprite"]["source"] == "high_resolution_fallback"

    request["assets"][0]["generation_spec"].update(width=48, height=80)
    resized, _ = size_image_request_for_project(request, tmp_path)
    portrait_sprite = resized["assets"][0]["generation_spec"]
    assert abs(portrait_sprite["width"] / portrait_sprite["height"] - 48 / 80) < 0.01


def test_runtime_hud_panels_use_authored_canvas_dimensions(tmp_path: Path) -> None:
    runtime = tmp_path / "Assets" / "GameTemplate" / "Runtime"
    runtime.mkdir(parents=True)
    (runtime / "Hud.cs").write_text(
        "scaler.referenceResolution = new Vector2(1280f, 720f);\n"
        'var status = MakePanel("Status", new Vector2(0f, 1f), '
        "new Vector2(0f, 1f), new Vector2(20f, 20f), new Vector2(620f, 180f));\n"
        'AddArt(status.transform, "HudArt_Status");\n',
        encoding="utf-8",
    )

    request, evidence = size_image_request_for_project(_request(), tmp_path)
    panel = next(item for item in request["assets"] if item["asset_id"] == "hud_panel_frame")
    assert panel["generation_spec"]["width"] >= 620 * 1080 / 720
    assert evidence["hud_panel_frame"]["source"] == "runtime_ui_source"
