"""Regenerate requested visual assets through the existing image backend."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, cast

from game_pipeline.unity_asset_applicator import UnityAssetApplicator
from mainflow.ArtifactManager import ArtifactManager
from mainflow.api_usage import ApiUsageRecorder
from mainflow.contracts import AssetGenerationRequest, ImageDraft, ImageValidationResult
from mainflow.image_backends import OpenAIImageGenerator, create_image_generator
from mainflow.image_generation import (
    ImageGenerator,
    ImageRequest,
    ReferenceImage,
    build_prompt,
    inspect_png,
    plan_assets,
)
from mainflow.image_spritesheet import (
    animations_for,
    build_sprite_sheet,
    metadata_filename,
    sheet_filename,
    sprite_sheets_enabled,
)


def image_asset_catalog(workspace_root: Path) -> list[dict[str, str]]:
    """Expose requested asset IDs to VLM without exposing provider credentials."""

    if os.environ.get("MAINFLOW_IMAGE_ASSETS_ENABLED", "1") == "0" or os.environ.get(
        "MAINFLOW_APPLY_IMAGE_ASSETS", "on"
    ).strip().lower() not in {"on", "true", "1", "yes"}:
        return []
    if os.environ.get("MAINFLOW_IMAGE_BACKEND", "placeholder").strip().lower() == "placeholder":
        return []
    path = workspace_root / "game/asset_requests/image_asset_request.json"
    if not path.is_file():
        return []
    request = json.loads(path.read_text(encoding="utf-8"))
    return [
        {
            "asset_id": str(item["asset_id"]),
            "purpose": str(item["purpose"]),
            "description": str(item["description"]),
        }
        for item in request["assets"]
        if item["asset_type"] == "image"
    ]


def regenerate_visual_assets(
    workspace_root: Path,
    directives: list[dict[str, Any]],
    round_number: int,
    *,
    generator: ImageGenerator | None = None,
) -> list[str]:
    """Generate, verify, archive, and rebind only selected image asset IDs."""

    if not directives:
        return []
    if os.environ.get("MAINFLOW_IMAGE_ASSETS_ENABLED", "1") == "0":
        raise RuntimeError("VLM image regeneration is disabled with image assets")
    if os.environ.get("MAINFLOW_APPLY_IMAGE_ASSETS", "on").strip().lower() not in {
        "on",
        "true",
        "1",
        "yes",
    }:
        raise RuntimeError("VLM image regeneration requires image application to be enabled")
    manager = ArtifactManager(workspace_root.parent)
    project_id = workspace_root.name
    image_request = cast(
        AssetGenerationRequest,
        json.loads(
            (workspace_root / "game/asset_requests/image_asset_request.json").read_text(
                encoding="utf-8"
            )
        ),
    )
    previous_rounds = sorted(
        (workspace_root / "validation/visual").glob("round_*/image_draft.json")
    )
    draft_path = (
        previous_rounds[-1]
        if previous_rounds
        else workspace_root / "generated/images/image_draft.json"
    )
    image_draft = cast(ImageDraft, json.loads(draft_path.read_text(encoding="utf-8")))
    validation_path = (
        previous_rounds[-1].with_name("image_validation.json")
        if previous_rounds
        else workspace_root / "validation/image_validation_result.json"
    )
    image_validation = cast(
        ImageValidationResult, json.loads(validation_path.read_text(encoding="utf-8"))
    )
    plans = {plan.asset_id: plan for plan in plan_assets(image_request)}
    requested_ids = list(dict.fromkeys(str(item["asset_id"]) for item in directives))
    unknown = set(requested_ids) - set(plans)
    if unknown:
        raise ValueError(f"Unknown image asset IDs in VLM regeneration request: {sorted(unknown)}")
    generator = generator or create_image_generator()
    if generator.name == "placeholder":
        raise RuntimeError(
            "VLM image regeneration requires a configured non-placeholder image backend"
        )
    usage = ApiUsageRecorder(workspace_root, "openai_image")
    usage.record(
        {
            "event": "visual_regeneration_selected",
            "backend": generator.name,
            "asset_ids": requested_ids,
        }
    )
    if isinstance(generator, OpenAIImageGenerator):
        generator.usage_recorder = usage.record
    reference = None
    if image_request["reference_image"] is not None:
        reference_record = image_request["reference_image"]
        reference = ReferenceImage(
            manager.read_bytes(reference_record), reference_record["media_type"]
        )
    style = image_draft.get("effective_image_style") or image_request["image_style"]
    style_path = workspace_root / "generated/images/references/reference_style.json"
    style_prompt = (
        str(json.loads(style_path.read_text(encoding="utf-8"))["prompt"])
        if style_path.is_file()
        else None
    )
    generated: list[tuple[str, bytes, str, bytes | None, dict[str, Any] | None]] = []
    for asset_id in requested_ids:
        plan = plans[asset_id]
        instructions = " ".join(
            str(item["required_change"]) for item in directives if item["asset_id"] == asset_id
        )
        prompt = (
            build_prompt(plan, image_request, style_prompt)
            + " Visual QA correction: "
            + instructions
        )
        image = generator.generate(
            ImageRequest(
                plan=plan,
                style=style,
                mood_style=image_request["mood_style"],
                viewpoint=image_request["viewpoint"],
                genre=image_request["genre"],
                width=plan.size[0],
                height=plan.size[1],
                prompt=prompt,
                reference=reference,
                style_prompt=style_prompt,
            )
        )
        info = inspect_png(image)
        if (info.width, info.height) != plan.size:
            raise ValueError(f"Regenerated {asset_id} has wrong dimensions")
        if plan.generation_spec["transparent"] and not info.has_transparent_pixel:
            raise ValueError(f"Regenerated {asset_id} requires transparency")
        sheet = None
        metadata = None
        animations = animations_for(plan, image_request["genre"])
        if animations and sprite_sheets_enabled():
            sheet, metadata = build_sprite_sheet(image, plan, animations, style)
        generated.append((asset_id, image, prompt, sheet, metadata))

    replacements = {asset["asset_id"]: asset for asset in image_draft["assets"]}
    notes = [
        note
        for note in image_draft["notes"]
        if not any(note.startswith(f"sprite_sheet:{asset_id}=") for asset_id in requested_ids)
    ]
    for asset_id, image, prompt, sheet, metadata in generated:
        plan = plans[asset_id]
        base = f"visual_repair/round_{round_number:02d}/{asset_id}"
        artifact = manager.write_bytes(
            project_id,
            "image",
            f"{base}.png",
            image,
            producer="visual_validation",
            media_type="image/png",
        )
        replacements[asset_id] = {
            "asset_id": asset_id,
            "name": plan.purpose,
            "kind": plan.kind,
            "unity_binding_key": plan.unity_binding_key,
            "artifact": artifact,
            "file_format": "png",
            "width": plan.size[0],
            "height": plan.size[1],
            "prompt": prompt,
        }
        if sheet is not None and metadata is not None:
            sheet_artifact = manager.write_bytes(
                project_id,
                "image",
                f"visual_repair/round_{round_number:02d}/{sheet_filename(plan)}",
                sheet,
                producer="visual_validation",
                media_type="image/png",
            )
            metadata["sheet_relative_path"] = sheet_artifact["relative_path"]
            metadata_artifact = manager.write_json(
                project_id,
                "image",
                f"visual_repair/round_{round_number:02d}/{metadata_filename(plan)}",
                metadata,
                producer="visual_validation",
            )
            notes.append(
                f"sprite_sheet:{asset_id}={sheet_artifact['artifact_id']},{metadata_artifact['artifact_id']}"
            )
    image_draft["assets"] = list(replacements.values())
    image_draft["notes"] = notes
    image_draft["missing_required_asset_ids"] = [
        item for item in image_draft["missing_required_asset_ids"] if item not in requested_ids
    ]
    image_draft["status"] = (
        "generated" if not image_draft["missing_required_asset_ids"] else "failed"
    )
    validated = list(dict.fromkeys([*image_validation["validated_asset_ids"], *requested_ids]))
    image_validation["validated_asset_ids"] = validated
    image_validation["issues"] = [
        issue for issue in image_validation["issues"] if issue.get("target_id") not in requested_ids
    ]
    failed_codes = {
        issue["code"] for issue in image_validation["issues"] if issue["severity"] == "error"
    }
    for check in image_validation["checks"]:
        check["passed"] = check["criterion_id"] not in failed_codes
        check["message"] = "통과" if check["passed"] else "실패 - issues 참고"
    image_validation["status"] = (
        "passed" if image_draft["status"] == "generated" and not failed_codes else "failed"
    )
    image_validation["validated_assets"] = {
        "manifest_version": "1.0.0",
        "contract_version": image_draft["contract_version"],
        "assets": [
            {
                "asset_id": asset["asset_id"],
                "unity_binding_key": asset["unity_binding_key"],
                "artifact": asset["artifact"],
                "file_format": asset["file_format"],
                "asset_type": "image",
            }
            for asset in image_draft["assets"]
            if asset["asset_id"] in validated
        ],
    }
    applied = UnityAssetApplicator(manager).reapply_visual_images(
        project_id, image_request, image_draft, validated
    )
    manager.write_json(
        project_id,
        "validation",
        f"visual/round_{round_number:02d}/image_draft.json",
        image_draft,
        producer="visual_validation",
    )
    manager.write_json(
        project_id,
        "validation",
        f"visual/round_{round_number:02d}/image_validation.json",
        image_validation,
        producer="visual_validation",
    )
    return [asset_id for asset_id in requested_ids if asset_id in applied]
