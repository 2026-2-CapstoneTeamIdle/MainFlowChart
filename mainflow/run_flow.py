"""Headless command-line entry point for the production LangGraph workflow."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, cast, get_args

from dotenv import load_dotenv

from mainflow.ArtifactManager import ArtifactManager
from mainflow.contracts import GameGenre, ImageStyle, MoodStyle, Viewpoint, WorkflowState
from mainflow.langgraph_game_flow_skeleton import (
    build_configurable_graph,
    build_fast_track_graph,
    build_game_test_graph,
    build_graph,
)
from mainflow.request_compatibility import validate_genre_condition_compatibility
from mainflow.unity_editor_launcher import UnityEditorAutoLauncher

IMAGE_STYLES = cast(tuple[str, ...], get_args(ImageStyle))
GAME_GENRES = cast(tuple[str, ...], get_args(GameGenre))
MOOD_STYLES = cast(tuple[str, ...], get_args(MoodStyle))
VIEWPOINTS = cast(tuple[str, ...], get_args(Viewpoint))
REPOSITORY_ROOT = Path(__file__).resolve().parent.parent


def load_repository_environment() -> None:
    """Load ignored local secrets without replacing explicit shell environment values."""

    load_dotenv(REPOSITORY_ROOT / ".env", override=False)


def configure_console_encoding() -> None:
    """Keep CLI output Unicode-safe on Windows terminals that default to CP949."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            reconfigure(encoding="utf-8", errors="backslashreplace")


def configure_game_builder_environment(game_builder: str | None) -> None:
    if game_builder is None:
        return
    normalized = game_builder.replace("-", "_")
    os.environ["MAINFLOW_GAME_BUILDER"] = normalized
    if normalized not in {"codex_cli", "claude_code"}:
        return
    # The Codex harness reads project files directly. Keep preliminary contracts deterministic so
    # this mode never silently falls back to LocalAI or an API-key-backed provider.
    os.environ["MAINFLOW_CONDITION_FEATURE_PROVIDER"] = "off"
    os.environ["MAINFLOW_GENRE_FEATURE_PROVIDER"] = "off"
    os.environ["MAINFLOW_DESIGN_V2_PROVIDER"] = "deterministic"
    os.environ["MAINFLOW_BLUEPRINT_PROVIDER"] = "deterministic"
    os.environ["MAINFLOW_CODEX_STATIC_CHECKLISTS"] = "1"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run MainFlowChart without a desktop GUI.",
    )
    parser.add_argument(
        "--request-file",
        type=Path,
        help="UTF-8 JSON file containing image_style, mood_style, genre, viewpoint, and condition.",
    )
    parser.add_argument("--image-style", choices=IMAGE_STYLES)
    parser.add_argument("--mood-style", choices=MOOD_STYLES)
    parser.add_argument("--genre", choices=GAME_GENRES)
    parser.add_argument("--viewpoint", choices=VIEWPOINTS)
    parser.add_argument("--condition")
    parser.add_argument(
        "--game-builder",
        choices=("pipeline", "codex-cli", "claude-code"),
        help=(
            "Select the existing per-feature generation pipeline, Codex CLI, or Claude Code to "
            "implement the whole generated Unity project."
        ),
    )
    parser.add_argument(
        "--custom-image",
        type=Path,
        help=(
            "PNG/JPG art style reference. Its analyzed art style is applied to every "
            "generated image ahead of --image-style. Required for --image-style Custom."
        ),
    )
    parser.add_argument(
        "--workspace",
        type=Path,
        help="Override the workspace directory (default: ./workspace).",
    )
    parser.add_argument(
        "--result-file",
        type=Path,
        help="Write the complete final result JSON to this file.",
    )
    parser.add_argument(
        "--quiet-result",
        action="store_true",
        help="Do not print the complete final result JSON to stdout (requires --result-file).",
    )
    execution_mode = parser.add_mutually_exclusive_group()
    execution_mode.add_argument(
        "--game-test",
        action="store_true",
        help=(
            "Skip image/sound generation and application; run module composition, Unity compile, "
            "feature checklists, and visual checklists."
        ),
    )
    execution_mode.add_argument(
        "--fast-track",
        action="store_true",
        help="Implement from approved feature checklists and apply assets without Unity gameplay tests.",
    )
    execution_mode.add_argument(
        "--configurable-generate",
        action="store_true",
        help="Generate with independent image, sound, feature, and visual options.",
    )
    parser.add_argument("--skip-image-assets", action="store_true")
    parser.add_argument("--skip-sound-assets", action="store_true")
    parser.add_argument("--skip-feature-validation", action="store_true")
    parser.add_argument("--feature-validation-retries", type=int, choices=range(0, 11), default=10)
    parser.add_argument("--visual-repair-rounds", type=int, choices=range(1, 4), default=3)
    visual_mode = parser.add_mutually_exclusive_group()
    visual_mode.add_argument(
        "--visual-validation",
        dest="visual_validation",
        action="store_true",
        help="Enable Unity screenshot, VLM comparison, and bounded visual repair.",
    )
    visual_mode.add_argument(
        "--skip-visual-validation",
        dest="visual_validation",
        action="store_false",
        help="Skip screenshot/VLM validation even when the environment enables it.",
    )
    parser.set_defaults(visual_validation=None)
    quality_mode = parser.add_mutually_exclusive_group()
    quality_mode.add_argument(
        "--visual-quality-report",
        dest="visual_quality_report",
        action="store_true",
        help=("Capture timed and directional Unity frames and create a read-only VLM HTML report."),
    )
    quality_mode.add_argument(
        "--skip-visual-quality-report",
        dest="visual_quality_report",
        action="store_false",
        help="Skip the read-only visual quality report even when the environment enables it.",
    )
    parser.set_defaults(visual_quality_report=None)
    return parser


def load_request(arguments: argparse.Namespace) -> WorkflowState:
    if arguments.request_file:
        with arguments.request_file.open("r", encoding="utf-8") as file:
            request = json.load(file)
        if not isinstance(request, dict):
            raise ValueError("request file must contain one JSON object")
    else:
        request = {
            "image_style": arguments.image_style,
            "mood_style": arguments.mood_style,
            "genre": arguments.genre,
            "viewpoint": arguments.viewpoint,
            "condition": arguments.condition,
        }
        if arguments.custom_image:
            request["custom_image_path"] = str(arguments.custom_image.resolve())

    required = {"image_style", "mood_style", "genre", "viewpoint", "condition"}
    missing = required - request.keys()
    if missing or any(request[key] is None for key in required):
        raise ValueError(
            "Provide --request-file or all of --image-style, --mood-style, --genre, "
            "--viewpoint, --condition"
        )
    if request["image_style"] not in IMAGE_STYLES:
        raise ValueError(f"Unsupported image_style: {request['image_style']}")
    if request["genre"] not in GAME_GENRES:
        raise ValueError(f"Unsupported genre: {request['genre']}")
    if request["mood_style"] not in MOOD_STYLES:
        raise ValueError(f"Unsupported mood_style: {request['mood_style']}")
    if request["viewpoint"] not in VIEWPOINTS:
        raise ValueError(f"Unsupported viewpoint: {request['viewpoint']}")
    if not isinstance(request["condition"], str) or not request["condition"].strip():
        raise ValueError("condition must be one non-empty sentence")
    validate_genre_condition_compatibility(request["genre"], request["condition"])
    if request["image_style"] == "Custom":
        custom_image = request.get("custom_image_path")
        if not custom_image:
            raise ValueError("Custom image style requires custom_image_path")
        custom_path = Path(custom_image)
        if not custom_path.is_file() or custom_path.suffix.lower() not in {
            ".png",
            ".jpg",
            ".jpeg",
        }:
            raise ValueError("custom_image_path must point to a PNG or JPG file")
    return cast(WorkflowState, request)


def main() -> int:
    load_repository_environment()
    configure_console_encoding()
    parser = build_parser()
    arguments = parser.parse_args()
    if arguments.quiet_result and arguments.result_file is None:
        parser.error("--quiet-result requires --result-file")
    if arguments.game_test and arguments.visual_validation is False:
        parser.error("--game-test cannot be combined with --skip-visual-validation")
    if not arguments.configurable_generate and any(
        (
            arguments.skip_image_assets,
            arguments.skip_sound_assets,
            arguments.skip_feature_validation,
        )
    ):
        parser.error("asset and feature skip options require --configurable-generate")
    os.environ["MAINFLOW_FAST_TRACK"] = (
        "1"
        if arguments.fast_track
        or (arguments.configurable_generate and arguments.skip_feature_validation)
        else "0"
    )
    if arguments.configurable_generate:
        os.environ["MAINFLOW_IMAGE_ASSETS_ENABLED"] = "0" if arguments.skip_image_assets else "1"
        os.environ["MAINFLOW_IMPLEMENT_FROM_CHECKLIST"] = "1"
        os.environ["MAINFLOW_FEATURE_CHECKLIST_RETRIES"] = str(arguments.feature_validation_retries)
        os.environ["MAINFLOW_FEATURE_CHECKLIST_AGENT_REPAIRS"] = "0"
        os.environ["MAINFLOW_DYNAMIC_CHECKLIST_STRICT"] = "1"
        os.environ["MAINFLOW_VISUAL_VALIDATION_ATTEMPTS"] = str(arguments.visual_repair_rounds)
        os.environ["MAINFLOW_SKIP_FEATURE_CHECKLISTS"] = (
            "1" if arguments.skip_feature_validation else "0"
        )
        os.environ["MAINFLOW_SKIP_VISUAL_CAPTURE"] = (
            "1" if arguments.visual_validation is False else "0"
        )
    if arguments.workspace:
        os.environ["MAINFLOW_WORKSPACE"] = str(arguments.workspace.resolve())
    configure_game_builder_environment(
        arguments.game_builder or os.environ.get("MAINFLOW_GAME_BUILDER")
    )
    if arguments.game_test:
        os.environ["MAINFLOW_IMAGE_ASSETS_ENABLED"] = "0"
        os.environ["MAINFLOW_VISUAL_VALIDATION"] = "1"
    elif arguments.visual_validation is not None:
        os.environ["MAINFLOW_VISUAL_VALIDATION"] = "1" if arguments.visual_validation else "0"
    if arguments.visual_quality_report is not None:
        os.environ["MAINFLOW_VISUAL_QUALITY_REPORT"] = (
            "1" if arguments.visual_quality_report else "0"
        )
    if arguments.configurable_generate and arguments.visual_validation is False:
        os.environ["MAINFLOW_VISUAL_QUALITY_REPORT"] = "0"

    launcher = UnityEditorAutoLauncher.capture(ArtifactManager().workspace_root)
    try:
        return _execute_workflow(arguments)
    finally:
        launcher.open_latest()


def _execute_workflow(arguments: argparse.Namespace) -> int:

    initial_state = load_request(arguments)
    graph = (
        build_configurable_graph(
            image=not arguments.skip_image_assets,
            sound=not arguments.skip_sound_assets,
            feature_validation=not arguments.skip_feature_validation,
        )
        if arguments.configurable_generate
        else build_fast_track_graph()
        if arguments.fast_track
        else build_game_test_graph()
        if arguments.game_test
        else build_graph()
    )
    final_state = cast(WorkflowState, graph.invoke(initial_state))
    manager = ArtifactManager()
    if arguments.configurable_generate and (
        arguments.skip_image_assets
        or arguments.skip_sound_assets
        or arguments.skip_feature_validation
    ):
        project_id = final_state["project_id"]
        draft = manager.read_json(final_state["game_logic_draft"])
        game_validation = manager.read_json(final_state["game_validation_result"])
        image_generation = manager.read_json(final_state["image_draft"])
        sound_generation = manager.read_json(final_state["sound_draft"])
        image_validation = manager.read_json(final_state["image_validation_result"])
        sound_validation = manager.read_json(final_state["sound_validation_result"])
        integrated = manager.read_json(final_state["integrated_game"])
        visual = manager.read_json(final_state["visual_validation_result"])
        passed = all(
            (
                draft["status"] == "generated",
                game_validation["status"] == "passed",
                image_validation["status"] == "passed",
                sound_validation["status"] == "passed",
                integrated["status"] == "integrated",
                visual["status"] == "passed"
                if arguments.visual_validation
                else visual["status"] == "skipped",
            )
        )
        output = {
            "mode": "generate",
            "status": "generated_with_selected_checks" if passed else "failed",
            "options": {
                "image": not arguments.skip_image_assets,
                "sound": not arguments.skip_sound_assets,
                "feature_validation": not arguments.skip_feature_validation,
                "visual_validation": bool(arguments.visual_validation),
                "feature_validation_retries": arguments.feature_validation_retries,
                "visual_repair_rounds": arguments.visual_repair_rounds,
            },
            "project_id": project_id,
            "project_root": str(manager.ensure_project(project_id)),
            "game_validation": game_validation,
            "image_generation": image_generation,
            "sound_generation": sound_generation,
            "image_validation": image_validation,
            "sound_validation": sound_validation,
            "integrated_game": integrated,
            "visual_validation": visual,
            "final_state": final_state,
        }
        emit_result(output, arguments.result_file, quiet=arguments.quiet_result)
        return 0 if passed else 1
    if arguments.fast_track:
        draft = manager.read_json(final_state["game_logic_draft"])
        integrated = manager.read_json(final_state["integrated_game"])
        image_validation = manager.read_json(final_state["image_validation_result"])
        sound_validation = manager.read_json(final_state["sound_validation_result"])
        project_root = manager.ensure_project(final_state["project_id"])
        generated = draft.get("status") == "generated"
        applied = integrated.get("status") == "integrated"
        assets_validated = all(
            validation.get("status") == "passed"
            for validation in (image_validation, sound_validation)
        )
        output: dict[str, Any] = {
            "mode": "fast-track",
            "project_id": final_state["project_id"],
            "project_root": str(project_root),
            "status": "generated_unverified"
            if generated and applied and assets_validated
            else "failed",
            "game_validation": {
                "status": "skipped",
                "reason": "Fast Track does not run Unity Test Framework.",
            },
            "image_generation": manager.read_json(final_state["image_draft"]),
            "sound_generation": manager.read_json(final_state["sound_draft"]),
            "image_validation": image_validation,
            "sound_validation": sound_validation,
            "integrated_game": integrated,
            "final_state": final_state,
        }
        emit_result(output, arguments.result_file, quiet=arguments.quiet_result)
        if not generated or not applied or not assets_validated:
            print(
                "Fast Track could not produce a validated asset-integrated Unity project.",
                file=sys.stderr,
            )
            return 1
        return 0
    game_validation = manager.read_json(final_state["game_validation_result"])
    if arguments.game_test:
        visual_validation = manager.read_json(final_state["visual_validation_result"])
        project_root = manager.ensure_project(final_state["project_id"])
        output: dict[str, Any] = {
            "mode": "game-test",
            "project_id": final_state["project_id"],
            "project_root": str(project_root),
            "asset_generation": "skipped",
            "execution_order": [
                "module_composition",
                "compile_test",
                "feature_checklist_test",
                "visual_checklist_test",
            ],
            "game_validation": game_validation,
            "visual_validation": visual_validation,
            "final_state": final_state,
        }
        emit_result(output, arguments.result_file, quiet=arguments.quiet_result)
        if game_validation.get("status") != "passed":
            print(
                "Game test failed during compilation or feature checklist validation.",
                file=sys.stderr,
            )
            return 1
        if visual_validation.get("status") != "passed":
            print("Game test failed during visual checklist validation.", file=sys.stderr)
            return 1
        return 0

    image_generation = manager.read_json(final_state["image_draft"])
    sound_generation = manager.read_json(final_state["sound_draft"])
    final_validation = manager.read_json(final_state["final_validation_result"])
    visual_reference = final_state.get("visual_validation_result")
    visual_validation = (
        manager.read_json(visual_reference)
        if visual_reference is not None
        else {
            "mode": "disabled",
            "status": "skipped",
            "summary": "Visual validation result was not emitted by the invoked graph.",
        }
    )
    game_validator_ai = manager.read_json(final_state["game_validator_ai_result"])
    project_root = manager.ensure_project(final_state["project_id"])

    output: dict[str, Any] = {
        "project_id": final_state["project_id"],
        "project_root": str(project_root),
        "game_validation": game_validation,
        "image_generation": image_generation,
        "sound_generation": sound_generation,
        "final_validation": final_validation,
        "visual_validation": visual_validation,
        "game_validator_ai": game_validator_ai,
        "final_state": final_state,
    }
    emit_result(output, arguments.result_file, quiet=arguments.quiet_result)
    if final_validation.get("status") != "passed":
        print(
            "Game did not pass final validation. Do not distribute this project; "
            "inspect final_validation.issues first.",
            file=sys.stderr,
        )
        return 1
    if game_validator_ai.get("status") != "passed":
        print(
            "Game passed hard validation but did not pass the independent Validator AI review. "
            "Inspect game_validator_ai.findings before distribution.",
            file=sys.stderr,
        )
        return 1
    return 0


def emit_result(output: dict[str, Any], result_file: Path | None, *, quiet: bool) -> None:
    """Persist the full machine result while keeping CLI output backward-compatible."""

    serialized = json.dumps(output, ensure_ascii=False, indent=2) + "\n"
    if result_file is not None:
        destination = result_file.resolve()
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_suffix(destination.suffix + ".tmp")
        temporary.write_text(serialized, encoding="utf-8")
        os.replace(temporary, destination)
    if not quiet:
        print(serialized, end="")


if __name__ == "__main__":
    raise SystemExit(main())
