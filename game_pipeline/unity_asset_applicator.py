"""Stage validated generated assets in a mutable Unity project."""

from __future__ import annotations

import hashlib
import io
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

from PIL import Image, ImageDraw

from game_pipeline.asset_specs import classify_sound_cue
from game_pipeline.scene_visual_assets import STAGE_BACKGROUND_ASSET_ID
from mainflow.ArtifactManager import ArtifactManager
from mainflow.contracts import (
    CONTRACT_VERSION,
    AssetBindingEntry,
    AssetBindingManifest,
    AssetGenerationItem,
    AssetGenerationRequest,
    ImageDraft,
    ImageValidationResult,
    SoundDraft,
    SoundValidationResult,
)


@dataclass(frozen=True)
class UnityAssetApplicationResult:
    """Files and IDs produced while staging validated assets."""

    manifest: AssetBindingManifest
    manifest_path: Path
    applied_image_asset_ids: list[str]
    applied_sound_asset_ids: list[str]
    suppressed_placeholder_image_asset_ids: list[str]


# Only the side-view platformer scrolls its background horizontally alone; Unity's
# PrototypeBackgroundScroller repeats every other genre's background in both directions.
SIDE_VIEW_GENRE = "Platformer"
SPRITE_SHEET_NOTE_PREFIX = "sprite_sheet:"


class UnityAssetApplicator:
    """Copy validated artifacts and describe deterministic Unity bindings."""

    UNITY_PROJECT_ROOT = Path("game/unity_project")
    GENERATED_ASSET_ROOT = Path("Assets/GameTemplate/Generated/AppliedAssets")
    MANIFEST_PATH = Path("Assets/GameTemplate/Generated/AssetBindingManifest.json")
    REBUILD_REQUEST_PATH = Path("Assets/GameTemplate/Generated/GenerationRequest.json")
    _SAFE_ID = re.compile(r"[^A-Za-z0-9_.-]+")
    _IMAGE_EXTENSIONS: ClassVar[set[str]] = {"png", "jpg", "jpeg", "tga", "psd"}
    _SOUND_EXTENSIONS: ClassVar[set[str]] = {"wav", "ogg", "mp3", "aiff", "aif"}

    def __init__(self, manager: ArtifactManager) -> None:
        self.manager = manager

    def reapply_visual_images(
        self,
        project_id: str,
        image_request: AssetGenerationRequest,
        image_draft: ImageDraft,
        validated_asset_ids: list[str],
    ) -> list[str]:
        """Stage replacement images without touching the existing sound bindings."""

        project_root = self.manager.resolve_project_path(project_id, self.UNITY_PROJECT_ROOT)
        manifest_path = project_root / self.MANIFEST_PATH
        if not manifest_path.is_file():
            raise FileNotFoundError(f"Asset binding manifest is missing: {manifest_path}")
        manifest: AssetBindingManifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        entries = [entry for entry in manifest["entries"] if entry["asset_type"] != "image"]
        warnings: list[str] = []
        applied = self._stage_assets(
            project_id,
            "image",
            image_request,
            [asset for asset in image_draft["assets"] if asset["asset_id"] in validated_asset_ids],
            set(validated_asset_ids),
            entries,
            warnings,
            sprite_sheets=self._sprite_sheet_artifacts(image_draft),
        )
        missing = set(validated_asset_ids) - set(applied)
        if missing:
            raise RuntimeError(f"Replacement images were not applied: {sorted(missing)}")
        manifest["entries"] = sorted(
            entries, key=lambda item: (item["asset_type"], item["asset_id"])
        )
        manifest["image_style"] = (
            image_draft.get("effective_image_style") or image_request["image_style"]
        )
        manifest["missing_required_asset_ids"] = [
            item for item in manifest["missing_required_asset_ids"] if item not in applied
        ]
        manifest["suppressed_placeholder_image_asset_ids"] = [
            item
            for item in manifest.get("suppressed_placeholder_image_asset_ids", [])
            if item not in applied
        ]
        manifest["warnings"].extend(warnings)
        self._write_mutable(
            project_id,
            self.UNITY_PROJECT_ROOT / self.MANIFEST_PATH,
            (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
        )
        self._write_mutable(
            project_id,
            self.UNITY_PROJECT_ROOT / self.REBUILD_REQUEST_PATH,
            (
                json.dumps({"reason": "visual_image_regeneration", "asset_ids": applied}) + "\n"
            ).encode("utf-8"),
        )
        return applied

    def apply(
        self,
        project_id: str,
        image_request: AssetGenerationRequest,
        sound_request: AssetGenerationRequest,
        image_draft: ImageDraft,
        sound_draft: SoundDraft,
        image_validation: ImageValidationResult,
        sound_validation: SoundValidationResult,
        *,
        include_unvalidated_drafts: bool = False,
        exclude_placeholder_images: bool = False,
        skip_image_application: bool = False,
    ) -> UnityAssetApplicationResult:
        project_root = self.manager.resolve_project_path(project_id, self.UNITY_PROJECT_ROOT)
        if not (project_root / "ProjectSettings/ProjectVersion.txt").is_file():
            raise FileNotFoundError(f"Generated Unity project is missing: {project_root}")

        entries: list[AssetBindingEntry] = []
        warnings: list[str] = []
        # Suppressed images are generated but deliberately left out of Unity, so the
        # required-asset and final image checks waive them instead of failing.
        suppressed_placeholder_image_ids: set[str] = set()
        if skip_image_application:
            image_assets, image_ids = [], set()
            suppressed_placeholder_image_ids = {
                str(asset["asset_id"]) for asset in image_draft["assets"]
            }
            warnings.append(
                "Image application is disabled; generated images stay in generated/images and "
                "Unity keeps its primitive visuals."
            )
        elif exclude_placeholder_images and "generator=placeholder" in image_draft["notes"]:
            image_assets, image_ids = [], set()
            suppressed_placeholder_image_ids = {
                str(asset["asset_id"]) for asset in image_draft["assets"]
            }
            warnings.append(
                "Placeholder image assets were intentionally not applied; Unity keeps its "
                "clean primitive visuals until a real image backend is configured."
            )
        else:
            image_assets, image_ids = self._application_selection(
                "image",
                image_draft,
                image_validation,
                include_unvalidated_drafts,
                warnings,
            )
        sound_assets, sound_ids = self._application_selection(
            "sound",
            sound_draft,
            sound_validation,
            include_unvalidated_drafts,
            warnings,
        )
        applied_images = self._stage_assets(
            project_id,
            "image",
            image_request,
            image_assets,
            image_ids,
            entries,
            warnings,
            sprite_sheets=self._sprite_sheet_artifacts(image_draft),
        )
        applied_sounds = self._stage_assets(
            project_id,
            "sound",
            sound_request,
            sound_assets,
            sound_ids,
            entries,
            warnings,
        )

        applied_ids = set(applied_images) | set(applied_sounds)
        required_items = [
            item
            for request in (image_request, sound_request)
            for item in request["assets"]
            if item["required"]
        ]
        missing_required = sorted(
            item["asset_id"]
            for item in required_items
            if item["asset_id"] not in applied_ids
            and item["asset_id"] not in suppressed_placeholder_image_ids
        )
        if missing_required:
            warnings.append("Required assets not applied: " + ", ".join(missing_required))

        manifest: AssetBindingManifest = {
            "binding_version": "1.0.0",
            "contract_version": CONTRACT_VERSION,
            # Unity picks point filtering for pixel art; use the style the images were
            # actually drawn in (a pixel art reference image overrides the selection).
            "image_style": image_draft.get("effective_image_style") or image_request["image_style"],
            "entries": sorted(entries, key=lambda item: (item["asset_type"], item["asset_id"])),
            "missing_required_asset_ids": missing_required,
            "suppressed_placeholder_image_asset_ids": sorted(suppressed_placeholder_image_ids),
            "warnings": warnings,
        }
        manifest_relative = self.UNITY_PROJECT_ROOT / self.MANIFEST_PATH
        manifest_path = self._write_mutable(
            project_id,
            manifest_relative,
            (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
        )
        # The first Unity validation builds the scene before the parallel image/sound branches
        # finish and deletes its original request marker. Recreate the marker so the next Unity
        # open (including visual validation) imports the new files and rebinds the scene/prefabs.
        self._write_mutable(
            project_id,
            self.UNITY_PROJECT_ROOT / self.REBUILD_REQUEST_PATH,
            (
                json.dumps(
                    {
                        "reason": "validated_assets_applied",
                        "asset_ids": sorted(applied_ids),
                    },
                    ensure_ascii=False,
                    indent=2,
                )
                + "\n"
            ).encode("utf-8"),
        )
        return UnityAssetApplicationResult(
            manifest=manifest,
            manifest_path=manifest_path,
            applied_image_asset_ids=applied_images,
            applied_sound_asset_ids=applied_sounds,
            suppressed_placeholder_image_asset_ids=sorted(suppressed_placeholder_image_ids),
        )

    @classmethod
    def _application_selection(
        cls,
        asset_type: str,
        draft: ImageDraft | SoundDraft,
        validation: ImageValidationResult | SoundValidationResult,
        include_unvalidated_drafts: bool,
        warnings: list[str],
    ) -> tuple[list[dict[str, Any]], set[str]]:
        selected = cls._selected_assets(draft, validation)
        selected_ids = set(validation["validated_asset_ids"])
        if not include_unvalidated_drafts:
            return selected, selected_ids

        draft_assets = [dict(asset) for asset in draft["assets"]]
        draft_ids = {str(asset["asset_id"]) for asset in draft_assets}
        unvalidated = sorted(draft_ids - selected_ids)
        if unvalidated:
            warnings.append(
                "Diagnostic project includes generated but unvalidated "
                f"{asset_type} assets: " + ", ".join(unvalidated)
            )
        # Keep validated replacements (including normalized audio) in diagnostic builds.
        selected_by_id = {str(asset["asset_id"]): asset for asset in selected}
        return [
            selected_by_id.get(str(asset["asset_id"]), asset) for asset in draft_assets
        ], draft_ids

    @staticmethod
    def _selected_assets(
        draft: ImageDraft | SoundDraft,
        validation: ImageValidationResult | SoundValidationResult,
    ) -> list[dict[str, Any]]:
        manifest = validation.get("validated_assets")
        # Legacy results can still be staged; final validation requires explicit selection.
        if manifest is None:
            return [dict(asset) for asset in draft["assets"]]
        if (
            manifest["contract_version"] != CONTRACT_VERSION
            or manifest["manifest_version"] != "1.0.0"
        ):
            raise ValueError("Unsupported validated asset manifest")
        assets = manifest["assets"]
        ids = [asset["asset_id"] for asset in assets]
        if len(ids) != len(set(ids)) or set(ids) != set(validation["validated_asset_ids"]):
            raise ValueError("Validated asset manifest IDs are inconsistent")
        return [dict(asset) for asset in assets]

    def _stage_assets(
        self,
        project_id: str,
        asset_type: str,
        request: AssetGenerationRequest,
        draft_assets: list[dict[str, Any]],
        validated_ids: set[str],
        entries: list[AssetBindingEntry],
        warnings: list[str],
        sprite_sheets: dict[str, tuple[str, str]] | None = None,
    ) -> list[str]:
        if request["asset_type"] != asset_type:
            raise ValueError(f"Expected {asset_type} request, got {request['asset_type']}")
        requested = {item["asset_id"]: item for item in request["assets"]}
        drafted = {item["asset_id"]: item for item in draft_assets}
        applied: list[str] = []
        allowed_extensions = (
            self._IMAGE_EXTENSIONS if asset_type == "image" else self._SOUND_EXTENSIONS
        )
        unity_folder = "Images" if asset_type == "image" else "Sounds"

        for asset_id in sorted(validated_ids):
            item = requested.get(asset_id)
            asset = drafted.get(asset_id)
            if item is None or asset is None:
                warnings.append(f"Validated {asset_type} asset has no request/draft: {asset_id}")
                continue
            if asset.get("asset_type", asset_type) != asset_type:
                raise ValueError("Validated asset type mismatch")
            if asset["artifact"]["project_id"] != project_id:
                raise ValueError("Validated asset belongs to another project")
            if asset["unity_binding_key"] != item["unity_binding_key"]:
                warnings.append(f"Binding key mismatch prevented applying asset: {asset_id}")
                continue

            extension = str(asset["file_format"]).lower().lstrip(".")
            if extension not in allowed_extensions:
                warnings.append(
                    f"Unsupported {asset_type} format prevented applying {asset_id}: {extension}"
                )
                continue
            safe_id = self._SAFE_ID.sub("_", asset_id).strip("._") or "generated_asset"
            unity_path = (
                self.GENERATED_ASSET_ROOT / unity_folder / f"{safe_id}.{extension}"
            ).as_posix()
            content = self.manager.read_bytes(asset["artifact"])
            self._write_mutable(
                project_id,
                self.UNITY_PROJECT_ROOT / unity_path,
                content,
            )
            entry = self._binding_entry(item, unity_path)
            if asset_type == "image" and sprite_sheets and asset_id in sprite_sheets:
                sheet_id, metadata_id = sprite_sheets[asset_id]
                animation_folder = self.GENERATED_ASSET_ROOT / "Animations"
                sheet_path = (animation_folder / f"{safe_id}_sheet.png").as_posix()
                metadata_path = (animation_folder / f"{safe_id}_sheet.json").as_posix()
                sheet_bytes = self.manager.read_bytes(
                    self.manager.get_artifact(project_id, sheet_id)
                )
                self._write_mutable(
                    project_id,
                    self.UNITY_PROJECT_ROOT / sheet_path,
                    sheet_bytes,
                )
                metadata = self.manager.read_json(
                    self.manager.get_artifact(project_id, metadata_id)
                )
                animations = []
                frame_width = int(metadata["frame_width"])
                frame_height = int(metadata["frame_height"])
                with Image.open(io.BytesIO(sheet_bytes)) as sheet:
                    for name, animation in metadata["animations"].items():
                        paths = []
                        row = int(animation["row"])
                        for frame_index in range(int(animation["frames"])):
                            frame_path = (
                                animation_folder / safe_id / f"{name}_{frame_index:02d}.png"
                            ).as_posix()
                            frame = sheet.crop(
                                (
                                    frame_index * frame_width,
                                    row * frame_height,
                                    (frame_index + 1) * frame_width,
                                    (row + 1) * frame_height,
                                )
                            )
                            self._write_png(project_id, frame_path, frame)
                            paths.append(frame_path)
                        animations.append({"name": name, **animation, "frame_paths": paths})
                unity_metadata = {
                    "asset_id": asset_id,
                    "frame_width": metadata["frame_width"],
                    "frame_height": metadata["frame_height"],
                    "columns": metadata["columns"],
                    "rows": metadata["rows"],
                    "animations": animations,
                }
                self._write_mutable(
                    project_id,
                    self.UNITY_PROJECT_ROOT / metadata_path,
                    (json.dumps(unity_metadata, ensure_ascii=False, indent=2) + "\n").encode(
                        "utf-8"
                    ),
                )
                entry["animation_sheet_path"] = sheet_path
                entry["animation_metadata_path"] = metadata_path
            entry.update(self._stage_surface_tiles(project_id, item, unity_path, content, warnings))
            entry.update(
                self._stage_scroll_background(
                    project_id, item, unity_path, content, warnings, request["genre"]
                )
            )
            if asset_type == "sound" and not entry["audio_cue"]:
                warnings.append(f"No gameplay event matches sound; it will not play: {asset_id}")
            entries.append(entry)
            applied.append(asset_id)
        return applied

    @staticmethod
    def _sprite_sheet_artifacts(draft: ImageDraft) -> dict[str, tuple[str, str]]:
        sheets: dict[str, tuple[str, str]] = {}
        for note in draft["notes"]:
            if not note.startswith(SPRITE_SHEET_NOTE_PREFIX):
                continue
            asset_id, separator, identifiers = note.removeprefix(
                SPRITE_SHEET_NOTE_PREFIX
            ).partition("=")
            if separator and identifiers.count(",") == 1:
                sheet_id, metadata_id = identifiers.split(",", 1)
                sheets[asset_id] = (sheet_id, metadata_id)
        return sheets

    def _stage_surface_tiles(
        self,
        project_id: str,
        item: AssetGenerationItem,
        unity_path: str,
        content: bytes,
        warnings: list[str],
    ) -> dict[str, Any]:
        """Copy the tileset's ground surface and fill tiles as their own sprite files.

        Platforms repeat the surface tile (top-left) and fill thick ground below it with
        the fill tile (first tile of the second row). Cutting them here keeps the tiled
        ground independent of Unity's sprite-sheet slicing, which is unavailable in some
        2D Sprite package versions; without it Unity repeats the whole sheet. The validated
        sheet itself is still staged unchanged.

        ``surface_top_inset`` is the fraction of the surface tile above its solid ground
        edge (cleared sky plus grass or rock decorations). Unity lines the solid edge up
        with the platform's collider so characters stand on the ground, not on the sky.
        """

        spec = item["generation_spec"]
        if item["asset_type"] != "image" or spec.get("kind") != "tileset":
            return {}
        tile_width = int(spec.get("tile_width", 0))
        tile_height = int(spec.get("tile_height", 0))
        try:
            if tile_width <= 0 or tile_height <= 0:
                raise ValueError("tileset has no tile size")
            with Image.open(io.BytesIO(content)) as sheet:
                if sheet.width < tile_width or sheet.height < tile_height:
                    raise ValueError("tileset is smaller than one tile")
                rgba = sheet.convert("RGBA")
                surface = self._clear_surface_sky(rgba.crop((0, 0, tile_width, tile_height)))
                fill = (
                    rgba.crop((0, tile_height, tile_width, tile_height * 2))
                    if sheet.height >= tile_height * 2
                    else None
                )
        except (OSError, ValueError) as error:
            warnings.append(f"Surface tile not extracted for {item['asset_id']}: {error}")
            return {}

        base = unity_path.rsplit(".", 1)[0]
        fields: dict[str, Any] = {
            "surface_tile_path": self._write_png(project_id, base + "_surface.png", surface),
            "surface_top_inset": self._solid_top_inset(surface),
        }
        if fill is not None and fill.getchannel("A").getextrema()[0] == 255:
            fields["surface_fill_path"] = self._write_png(project_id, base + "_fill.png", fill)
        return fields

    def _stage_scroll_background(
        self,
        project_id: str,
        item: AssetGenerationItem,
        unity_path: str,
        content: bytes,
        warnings: list[str],
        genre: str = SIDE_VIEW_GENRE,
    ) -> dict[str, Any]:
        """Stage a seamlessly repeatable copy of the stage background.

        Generated backgrounds rarely match opposite edges, which shows a hard seam every
        time the background repeats. Mirrored copies make every join continuous by
        construction. The side-view platformer only repeats horizontally, so the original
        is followed by a left-right mirror; other genres also repeat vertically
        (``PrototypeBackgroundScroller.tileVertically``), so they get a 2x2 block with
        up-down mirrors as well.
        """

        if item["asset_id"] != STAGE_BACKGROUND_ASSET_ID or item["asset_type"] != "image":
            return {}
        try:
            with Image.open(io.BytesIO(content)) as source:
                image = source.convert("RGBA")
        except OSError as error:
            warnings.append(f"Scrolling background not prepared: {error}")
            return {}
        mirrored = image.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        repeats_vertically = genre != SIDE_VIEW_GENRE
        strip = Image.new(
            "RGBA", (image.width * 2, image.height * (2 if repeats_vertically else 1))
        )
        strip.paste(image, (0, 0))
        strip.paste(mirrored, (image.width, 0))
        if repeats_vertically:
            strip.paste(image.transpose(Image.Transpose.FLIP_TOP_BOTTOM), (0, image.height))
            strip.paste(
                mirrored.transpose(Image.Transpose.FLIP_TOP_BOTTOM), (image.width, image.height)
            )
        base = unity_path.rsplit(".", 1)[0]
        return {"scroll_tile_path": self._write_png(project_id, base + "_scroll.png", strip)}

    def _write_png(self, project_id: str, unity_path: str, image: Image.Image) -> str:
        output = io.BytesIO()
        image.save(output, format="PNG")
        self._write_mutable(project_id, self.UNITY_PROJECT_ROOT / unity_path, output.getvalue())
        return unity_path

    SURFACE_SOLID_COVERAGE = 0.95
    SURFACE_MAX_TOP_INSET = 0.6

    @classmethod
    def _solid_top_inset(cls, tile: Image.Image) -> float:
        """Fraction of the tile above the first (nearly) fully opaque row."""

        alpha = tile.getchannel("A")
        width, height = tile.size
        for row in range(height):
            opaque = sum(1 for x in range(width) if alpha.getpixel((x, row)) >= 128)
            if opaque >= width * cls.SURFACE_SOLID_COVERAGE:
                inset = row / height
                return round(inset, 4) if inset <= cls.SURFACE_MAX_TOP_INSET else 0.0
        return 0.0

    SURFACE_SKY_THRESHOLD = 40
    SURFACE_SKY_MAX_FRACTION = 0.5

    @classmethod
    def _clear_surface_sky(cls, tile: Image.Image) -> Image.Image:
        """Make the flat sky above the ground edge transparent.

        Tilesets are generated opaque, so the surface tile usually carries a band of
        background color above the grass. Left in place it draws a dark strip on top of
        every platform. Only regions connected to the two top corners are cleared, and
        the original tile is kept when the result does not look like sky above ground.
        """

        width, height = tile.size
        top_left = tile.getpixel((0, 0))
        top_right = tile.getpixel((width - 1, 0))
        if top_left[3] == 0 or top_right[3] == 0:
            return tile
        if max(abs(a - b) for a, b in zip(top_left[:3], top_right[:3], strict=True)) > (
            cls.SURFACE_SKY_THRESHOLD
        ):
            return tile

        cleared = tile.copy()
        for corner in ((0, 0), (width - 1, 0)):
            if cleared.getpixel(corner)[3]:
                ImageDraw.floodfill(cleared, corner, (0, 0, 0, 0), thresh=cls.SURFACE_SKY_THRESHOLD)
        alpha = cleared.getchannel("A")
        removed = alpha.histogram()[0] - tile.getchannel("A").histogram()[0]
        bottom_intact = all(alpha.getpixel((x, height - 1)) == 255 for x in range(width))
        if not bottom_intact or removed > width * height * cls.SURFACE_SKY_MAX_FRACTION:
            return tile
        return cls._trim_above_surface(cleared)

    SURFACE_EDGE_COVERAGE = 0.95
    SURFACE_MAX_DECORATION = 0.6

    @classmethod
    def _trim_above_surface(cls, tile: Image.Image) -> Image.Image:
        """Clear rocks, plants and props that stick up above the solid ground edge.

        The ground edge is the first row that is (nearly) fully opaque. Anything drawn
        above it would repeat on every platform as a row of identical decorations, so the
        repeated surface keeps only a flat top edge, whatever the model drew.
        """

        width, height = tile.size
        alpha = tile.getchannel("A")
        edge = next(
            (
                row
                for row in range(height)
                if sum(1 for x in range(width) if alpha.getpixel((x, row)) >= 128)
                >= width * cls.SURFACE_EDGE_COVERAGE
            ),
            None,
        )
        if edge is None or edge == 0 or edge > height * cls.SURFACE_MAX_DECORATION:
            return tile
        trimmed = tile.copy()
        trimmed.paste((0, 0, 0, 0), (0, 0, width, edge))
        return trimmed

    @staticmethod
    def _binding_entry(item: AssetGenerationItem, unity_path: str) -> AssetBindingEntry:
        spec = item["generation_spec"]
        is_image = item["asset_type"] == "image"
        return {
            "asset_id": item["asset_id"],
            "asset_type": item["asset_type"],
            "kind": str(spec["kind"]),
            "unity_binding_key": item["unity_binding_key"],
            "unity_path": unity_path,
            "required": item["required"],
            "sprite_mode": str(spec.get("sprite_mode", "single")) if is_image else "",
            "pixels_per_unit": int(spec.get("pixels_per_unit", 100)) if is_image else 0,
            "transparent": bool(spec.get("transparent", False)) if is_image else False,
            "tile_width": int(spec.get("tile_width", 0)) if is_image else 0,
            "tile_height": int(spec.get("tile_height", 0)) if is_image else 0,
            "columns": int(spec.get("columns", 0)) if is_image else 0,
            "rows": int(spec.get("rows", 0)) if is_image else 0,
            "loop": bool(spec.get("loop", False)) if not is_image else False,
            "unity_load_type": str(spec.get("unity_load_type", "")) if not is_image else "",
            "mixer_group": str(spec.get("mixer_group", "")) if not is_image else "",
            "spatial_blend": float(spec.get("spatial_blend", 0.0)) if not is_image else 0.0,
            "audio_cue": (
                ""
                if is_image
                else str(spec.get("audio_cue", ""))
                or classify_sound_cue(item["purpose"], item["description"], str(spec["kind"]))
            ),
        }

    def _write_mutable(self, project_id: str, relative_path: Path, content: bytes) -> Path:
        target = self.manager.resolve_project_path(project_id, relative_path)
        expected_hash = None
        if target.is_file():
            expected_hash = hashlib.sha256(target.read_bytes()).hexdigest()
        return self.manager.write_project_file(
            project_id,
            relative_path,
            content,
            expected_sha256=expected_hash,
        )
