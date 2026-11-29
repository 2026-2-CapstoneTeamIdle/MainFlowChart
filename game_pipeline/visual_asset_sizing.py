"""Size generated art from the Unity objects that will display it."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from mainflow.contracts import AssetGenerationRequest

REFERENCE_HEIGHT = 1080
DEFAULT_ORTHOGRAPHIC_SIZE = 6.0
MIN_SPRITE_PIXELS = 256
MIN_UI_PANEL_PIXELS = 512
MIN_UI_ICON_PIXELS = 256
MAX_SPRITE_PIXELS = 768
MAX_UI_PIXELS = 1024
_DOCUMENT = re.compile(r"(?m)^--- !u!(\d+) &(\d+)\s*$")
_FILE_ID = re.compile(r"m_GameObject: \{fileID: (\d+)\}")
_VECTOR = re.compile(r"\{x: ([\d.eE+-]+), y: ([\d.eE+-]+)")
_CORE_PREFIXES: dict[str, tuple[str, ...]] = {
    "player_sprite": ("Player",),
    "platformer_player": ("Player",),
    "enemy_sprite": ("Enemy_", "SurvivorEnemy"),
    "platformer_enemy": ("PatrolEnemy_",),
    "primary_attack_visual": ("RotatingSword_", "MagicOrb"),
    "platformer_collectible": ("Collectible_",),
    "platformer_hazard": ("Hazard_",),
    "platformer_checkpoint": ("Checkpoint_",),
    "platformer_goal": ("StageGoal",),
    "tower_sprite": ("Tower",),
    "tower_enemy": ("TowerEnemy",),
    "tower_build_slot": ("TowerBuildSlot_", "BuildPoint_"),
}


def _vector(body: str, field: str) -> tuple[float, float] | None:
    match = re.search(rf"(?m)^\s*{re.escape(field)}: (\{{[^\n]+\}})", body)
    if match is None:
        return None
    values = _VECTOR.search(match.group(1))
    if values is None:
        return None
    return float(values.group(1)), float(values.group(2))


def _documents(source: str) -> list[tuple[str, str, str]]:
    matches = list(_DOCUMENT.finditer(source))
    return [
        (
            match.group(1),
            match.group(2),
            source[
                match.end() : matches[index + 1].start()
                if index + 1 < len(matches)
                else len(source)
            ],
        )
        for index, match in enumerate(matches)
    ]


def _observed_sizes(
    project_root: Path,
) -> tuple[dict[str, tuple[float, float]], dict[str, tuple[float, float]], float]:
    world: dict[str, tuple[float, float]] = {}
    ui: dict[str, tuple[float, float]] = {}
    orthographic_size = DEFAULT_ORTHOGRAPHIC_SIZE
    assets = project_root / "Assets"
    if not assets.is_dir():
        return world, ui, orthographic_size
    paths = sorted(assets.rglob("*.unity")) + sorted(assets.rglob("*.prefab"))
    for path in paths:
        if any(
            part in {"Library", "Temp", "PackageCache"} for part in path.relative_to(assets).parts
        ):
            continue
        source = path.read_text(encoding="utf-8", errors="replace")
        documents = _documents(source)
        names: dict[str, str] = {}
        transforms: dict[str, tuple[str, tuple[float, float], str]] = {}
        renderers: dict[str, tuple[float, float]] = {}
        rects: dict[str, tuple[float, float]] = {}
        for class_id, file_id, body in documents:
            object_id = _FILE_ID.search(body)
            if class_id == "1":
                name = re.search(r"(?m)^  m_Name: (.+)$", body)
                if name is not None:
                    names[file_id] = name.group(1).strip()
            elif class_id in {"4", "224"} and object_id is not None:
                scale = _vector(body, "m_LocalScale") or (1.0, 1.0)
                parent = re.search(r"m_Father: \{fileID: (\d+)\}", body)
                transforms[file_id] = (
                    object_id.group(1),
                    scale,
                    parent.group(1) if parent else "0",
                )
                if class_id == "224":
                    size = _vector(body, "m_SizeDelta")
                    if size is not None and min(size) > 0:
                        rects[object_id.group(1)] = size
            elif class_id == "212" and object_id is not None:
                size = _vector(body, "m_Size") or (1.0, 1.0)
                renderers[object_id.group(1)] = size
            elif class_id == "20":
                camera_size = re.search(r"orthographic size: ([\d.eE+-]+)", body)
                if camera_size is not None:
                    orthographic_size = max(0.1, float(camera_size.group(1)))
        for transform_id, (object_id, scale, parent) in transforms.items():
            name = names.get(object_id)
            if not name:
                continue
            if object_id in renderers:
                width, height = renderers[object_id]
                sx, sy = abs(scale[0]), abs(scale[1])
                visited = {transform_id}
                while parent in transforms and parent not in visited:
                    visited.add(parent)
                    _, parent_scale, parent = transforms[parent]
                    sx *= abs(parent_scale[0])
                    sy *= abs(parent_scale[1])
                candidate = width * sx, height * sy
                previous = world.get(name, (0.0, 0.0))
                world[name] = max(previous[0], candidate[0]), max(previous[1], candidate[1])
            if object_id in rects:
                previous = ui.get(name, (0.0, 0.0))
                candidate = rects[object_id]
                ui[name] = max(previous[0], candidate[0]), max(previous[1], candidate[1])
    return world, ui, orthographic_size


def _matching_size(
    sizes: Mapping[str, tuple[float, float]], prefixes: tuple[str, ...]
) -> tuple[float, float] | None:
    matched = [
        size
        for name, size in sizes.items()
        if any(
            name == prefix or (prefix.endswith("_") and name.startswith(prefix))
            for prefix in prefixes
        )
    ]
    if not matched:
        return None
    return max(size[0] for size in matched), max(size[1] for size in matched)


def _round_pixels(value: float, minimum: int, maximum: int) -> int:
    return min(maximum, max(minimum, 64 * math.ceil(value / 64)))


def _runtime_panel_pixels(project_root: Path) -> float | None:
    """Read panel dimensions from authored UI code when panels are created at runtime."""

    largest = 0.0
    for path in (project_root / "Assets").rglob("*.cs"):
        if any(
            part in {"Library", "Temp", "PackageCache"}
            for part in path.relative_to(project_root / "Assets").parts
        ):
            continue
        source = path.read_text(encoding="utf-8", errors="replace")
        if "HudArt_" not in source:
            continue
        reference = re.search(
            r"referenceResolution\s*=\s*new Vector2\(\s*\d+(?:\.\d+)?f?\s*,\s*(\d+(?:\.\d+)?)f?\s*\)",
            source,
        )
        reference_height = float(reference.group(1)) if reference else REFERENCE_HEIGHT
        source_largest = 0.0
        for match in re.finditer(r"\b(?:Make|Create|Build)\w*Panel\s*\(", source):
            start = match.end()
            depth = 1
            end = start
            while end < len(source) and depth:
                if source[end] == "(":
                    depth += 1
                elif source[end] == ")":
                    depth -= 1
                end += 1
            if depth:
                continue
            arguments = source[start : end - 1]
            vectors = re.findall(r"new Vector2\(\s*([\d.]+)f?\s*,\s*([\d.]+)f?\s*\)", arguments)
            if vectors:
                width, height = map(float, vectors[-1])
                if min(width, height) > 32:
                    source_largest = max(source_largest, width, height)
        largest = max(largest, source_largest * REFERENCE_HEIGHT / reference_height)
    return largest or None


def size_image_request_for_project(
    request: AssetGenerationRequest, project_root: Path
) -> tuple[AssetGenerationRequest, dict[str, dict[str, Any]]]:
    """Raise asset resolution to the authored screen footprint, preserving aspect ratio."""

    world, ui, camera_size = _observed_sizes(project_root)
    pixels_per_unit = REFERENCE_HEIGHT / (2 * camera_size)
    runtime_panel_pixels = _runtime_panel_pixels(project_root)
    assets = []
    measurements: dict[str, dict[str, Any]] = {}
    for item in request["assets"]:
        spec = item["generation_spec"]
        kind = spec["kind"]
        if kind not in {"sprite", "ui", "portrait"}:
            assets.append(item)
            continue
        asset_id = item["asset_id"]
        binding_key = item.get("unity_binding_key", "")
        prefix = binding_key.split(":", 1)[1] if ":" in binding_key else ""
        prefixes = (
            (prefix,)
            if binding_key.startswith(("scene_object_prefix:", "ui_object_prefix:"))
            else _CORE_PREFIXES.get(asset_id, ())
        )
        observed = _matching_size(ui if kind == "ui" else world, prefixes)
        if kind == "ui":
            minimum = (
                MIN_UI_PANEL_PIXELS
                if "panel" in asset_id or "frame" in asset_id
                else MIN_UI_ICON_PIXELS
            )
            maximum = MAX_UI_PIXELS
            if asset_id == "hud_panel_frame" and runtime_panel_pixels is not None:
                target = max(max(observed) if observed else 0, runtime_panel_pixels)
                evidence_source = "runtime_ui_source"
            else:
                target = max(observed) if observed else minimum
                evidence_source = "scene" if observed else "high_resolution_fallback"
        else:
            minimum = MIN_SPRITE_PIXELS
            maximum = MAX_SPRITE_PIXELS
            target = max(observed) * pixels_per_unit if observed else minimum
            evidence_source = "scene" if observed else "high_resolution_fallback"
        width, height = int(spec["width"]), int(spec["height"])
        longer = _round_pixels(target, max(minimum, width, height), max(maximum, width, height))
        factor = max(1.0, longer / max(width, height))
        new_spec = {
            **spec,
            "width": max(width, round(width * factor)),
            "height": max(height, round(height * factor)),
        }
        if kind != "ui" and factor > 1:
            # Unity derives the world footprint from pixel size / PPU. Keep
            # that footprint stable when requesting a sharper source image.
            new_spec["pixels_per_unit"] = max(
                1,
                round(int(spec["pixels_per_unit"]) * new_spec["width"] / width),
            )
        assets.append({**item, "generation_spec": new_spec})
        measurements[asset_id] = {
            "observed_size": list(observed) if observed else None,
            "output_size": [new_spec["width"], new_spec["height"]],
            "source": evidence_source,
        }
    return {**request, "assets": assets}, measurements
