"""Run the read-only VLM visual quality report for an existing workspace project."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import cast

from mainflow.ArtifactManager import ArtifactManager
from mainflow.contracts import ArtifactReference, VisualValidationAgentInput
from mainflow.nodes.visual_validation import run_visual_quality_report
from mainflow.run_flow import configure_console_encoding, load_repository_environment


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Capture and assess an existing generated Unity game without modifying it."
    )
    parser.add_argument("--project-id", required=True)
    parser.add_argument(
        "--workspace",
        type=Path,
        help="Override the workspace directory (default: ./workspace).",
    )
    parser.add_argument(
        "--result-file",
        type=Path,
        help="Write the report summary JSON to this file.",
    )
    parser.add_argument(
        "--diagnostic",
        action="store_true",
        help=(
            "Assess an existing project even when upstream game validation failed. "
            "The report is marked diagnostic and is not completion evidence."
        ),
    )
    return parser


def _artifact_by_path(
    manager: ArtifactManager,
    project_id: str,
    relative_path: str,
) -> ArtifactReference:
    matches = [
        reference
        for reference in manager.list_artifacts(project_id)
        if reference["relative_path"] == relative_path
    ]
    if not matches:
        raise FileNotFoundError(f"Required project artifact is missing: {relative_path}")
    return matches[-1]


def main() -> int:
    load_repository_environment()
    configure_console_encoding()
    arguments = build_parser().parse_args()
    if arguments.workspace is not None:
        os.environ["MAINFLOW_WORKSPACE"] = str(arguments.workspace.resolve())
    os.environ["MAINFLOW_VISUAL_QUALITY_REPORT"] = "1"
    manager = ArtifactManager()
    state = cast(
        VisualValidationAgentInput,
        {
            "project_id": arguments.project_id,
            "parsed_request": _artifact_by_path(
                manager, arguments.project_id, "data/parsed_request.json"
            ),
            "game_validation_result": _artifact_by_path(
                manager,
                arguments.project_id,
                "validation/game_validation_result.json",
            ),
        },
    )
    references = run_visual_quality_report(
        manager,
        state,
        allow_failed_game=arguments.diagnostic,
    )
    if references is None:
        raise RuntimeError("Visual quality reporting was unexpectedly disabled")
    report = manager.read_json(references["json"])
    output = {
        "project_id": arguments.project_id,
        "status": report.get("status"),
        "scope": report.get("scope"),
        "score": report.get("score"),
        "summary": report.get("summary"),
        "report": references["json"],
        "report_html": references.get("html"),
    }
    rendered = json.dumps(output, ensure_ascii=False, indent=2)
    if arguments.result_file is not None:
        arguments.result_file.parent.mkdir(parents=True, exist_ok=True)
        arguments.result_file.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return 0 if report.get("status") == "completed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
