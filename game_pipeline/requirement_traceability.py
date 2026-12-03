"""Check that explicit user features survive planning into implementation and validation."""

from __future__ import annotations

from typing import Any

from game_pipeline.feature_planner import normalize_feature_id
from mainflow.contracts import GameLogicDesign, LogicAnalysis


def requirement_traceability(
    logic: LogicAnalysis, design: GameLogicDesign, *, agent_harness: bool
) -> dict[str, Any]:
    planned = {item["feature_id"] for item in design["game_spec"]["features"]}
    agent_input = {
        item["feature_id"] for item in design.get("agent_harness_feature_requirements", [])
    }
    criteria = {
        item["criterion_id"]
        for item in logic["criteria"]
        if item.get("required", True) and item["target"] == "game"
    }
    entries = []
    for feature in logic["features"]:
        if feature.get("origin") != "user":
            continue
        feature_id = feature["feature_id"]
        implementation_id = normalize_feature_id(feature_id, feature_id)
        entry = {
            "feature_id": feature_id,
            "source_text": feature["source_text"],
            "planned": implementation_id in planned,
            "agent_input": not agent_harness or implementation_id in agent_input,
            "validation_criterion": f"logic-{feature_id}" in criteria,
        }
        entries.append(entry)
    missing = [
        entry["feature_id"]
        for entry in entries
        if not all(entry[key] for key in ("planned", "agent_input", "validation_criterion"))
    ]
    return {
        "status": "passed" if not missing else "failed",
        "user_feature_count": len(entries),
        "missing_feature_ids": missing,
        "entries": entries,
    }
