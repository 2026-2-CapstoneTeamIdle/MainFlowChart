"""VLM-driven visual review with bounded Unity source repair."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter, sleep, time_ns
from typing import Any, Protocol, cast

from PIL import Image

from game_pipeline.codex_cli import CodexCliRunner, CodexHarnessSettings
from game_pipeline.feature_checklist_validation import (
    ChecklistResult,
    FeatureChecklistRepairAI,
    FeatureChecklistWorkflow,
    RepairPlan,
)
from game_pipeline.unity_project_validator import UnityProjectValidator
from game_pipeline.visual_asset_regeneration import (
    image_asset_catalog,
    regenerate_visual_assets,
)
from mainflow.contracts import (
    ArtifactReference,
    GameLogicDraft,
    LogicAnalysis,
    ParsedRequest,
    VisualValidationAttempt,
    VisualValidationResult,
)
from MCP.llm_config import LLMSettings
from MCP.llm_providers import create_llm_provider
from MCP.llm_types import LLMConversationMessage

VISUAL_VALIDATION_ENV = "MAINFLOW_VISUAL_VALIDATION"
VISUAL_ATTEMPTS_ENV = "MAINFLOW_VISUAL_VALIDATION_ATTEMPTS"
VISUAL_PROVIDER_ENV = "LLM_VISUAL_VALIDATION_PROVIDER"
VISUAL_MODEL_ENV = "LLM_VISUAL_VALIDATION_MODEL"
VISUAL_MAX_TOKENS_ENV = "LLM_VISUAL_VALIDATION_MAX_TOKENS"
VISUAL_REVIEW_ATTEMPTS_ENV = "LLM_VISUAL_VALIDATION_RESPONSE_ATTEMPTS"
VISUAL_FORCE_ROUNDS_ENV = "MAINFLOW_VISUAL_VALIDATION_FORCE_ROUNDS"
VISUAL_REVIEW_MODE_ENV = "MAINFLOW_VISUAL_REVIEW_MODE"
VISUAL_SCENE_REBUILD_TIMEOUT_ENV = "MAINFLOW_VISUAL_SCENE_REBUILD_TIMEOUT_SECONDS"
DEFAULT_VLM_MODEL = "qwen3-vl-4b-instruct-q4-k-m"
MAX_VISUAL_ATTEMPTS = 3
VISUAL_SCENE_PATH = Path("Assets/Scenes/Bootstrap.unity")
VISUAL_SCENE_BUILD_METHOD = "TeamIdle.GameTemplate.Editor.TemplateProjectBuilder.BuildForPreview"
VISUAL_SCENE_BUILD_MARKER = "UNITY_PREVIEW_SCENE_READY"
REQUIRED_VISUAL_IDS = frozenset(
    [*(f"VC{index:02d}" for index in range(1, 9)), "VC11", "VC12", "VC13"]
)
VISUAL_CAPTURE_TEST = "TeamIdle.GameTemplate.VisualTests.VisualCaptureTests"
VISUAL_PROJECT_ROOT = Path("game/unity_project")
VISUAL_REPAIR_POLICY = """VISUAL-ONLY REPAIR POLICY:
- For VC11, fix Tilemap cell/tile layout or SpriteRenderer DrawMode.Tiled and size. Preserve
  repeat scale, pixel density, and seamless edges; never stretch the gameplay root to fake tiling.
- For VC12, preserve source aspect ratio and adjust only the renderer, presentation child, or UI
  RectTransform placement/size.
- For VC13, fix visible strings, font fallback, Text/TMP presentation, or UI layout only. Do not
  change gameplay state or acceptance thresholds to match the displayed text.
- Do not change root gameplay Transform values, Collider/Rigidbody geometry, gameplay coordinates,
  tests, Packages, or ProjectSettings. Preserve already working features.
"""


def visual_validation_enabled(value: str | None = None) -> bool:
    """Resolve the explicit visual-validation mode without surprising existing runs."""

    normalized = value if value is not None else os.environ.get(VISUAL_VALIDATION_ENV, "0")
    normalized = normalized.strip().lower()
    if normalized in {"1", "true", "yes", "on", "enabled"}:
        return True
    if normalized in {"0", "false", "no", "off", "disabled"}:
        return False
    raise ValueError(f"{VISUAL_VALIDATION_ENV} must be enabled or disabled")


def visual_attempt_limit(value: str | None = None) -> int:
    attempts = int(value if value is not None else os.environ.get(VISUAL_ATTEMPTS_ENV, "3"))
    if not 1 <= attempts <= MAX_VISUAL_ATTEMPTS:
        raise ValueError(f"{VISUAL_ATTEMPTS_ENV} must be between 1 and 3")
    return attempts


def visual_force_rounds_enabled(value: str | None = None) -> bool:
    normalized = value if value is not None else os.environ.get(VISUAL_FORCE_ROUNDS_ENV, "0")
    normalized = normalized.strip().lower()
    if normalized in {"1", "true", "yes", "on", "enabled"}:
        return True
    if normalized in {"0", "false", "no", "off", "disabled"}:
        return False
    raise ValueError(f"{VISUAL_FORCE_ROUNDS_ENV} must be enabled or disabled")


def visual_review_mode(value: str | None = None) -> str:
    """Use capture-only checklist review by default; retain target comparison as Legacy."""
    mode = value if value is not None else os.environ.get(VISUAL_REVIEW_MODE_ENV, "checklist")
    mode = mode.strip().lower()
    if mode not in {"checklist", "legacy"}:
        raise ValueError(f"{VISUAL_REVIEW_MODE_ENV} must be checklist or legacy")
    return mode


def load_visual_checklist(path: Path) -> tuple[str, tuple[str, ...]]:
    text = path.read_text(encoding="utf-8")
    ids = tuple(dict.fromkeys(re.findall(r"\|\s*(VC\d{2})\s*\|", text)))
    if not ids:
        raise ValueError(f"Visual checklist contains no VC identifiers: {path}")
    return text, ids


def _data_url(content: bytes) -> str:
    return "data:image/png;base64," + base64.b64encode(content).decode("ascii")


def _strict_json(text: str) -> dict[str, Any]:
    candidate = text.strip()
    if candidate.startswith("```"):
        candidate = re.sub(r"^```(?:json)?\s*|\s*```$", "", candidate, flags=re.IGNORECASE)
    payload = json.loads(candidate)
    if not isinstance(payload, dict):
        raise TypeError("VLM response must be one JSON object")
    return cast(dict[str, Any], payload)


def _codex_token_usage(events: tuple[dict[str, Any], ...]) -> dict[str, int] | None:
    """Collect actual CLI usage before its temporary audit directory is removed."""

    if not isinstance(events, (tuple, list)):
        return None
    totals = {
        "input_tokens": 0,
        "cached_input_tokens": 0,
        "output_tokens": 0,
        "reasoning_output_tokens": 0,
    }
    found = False
    for event in events:
        if event.get("type") != "turn.completed" or not isinstance(event.get("usage"), dict):
            continue
        usage = event["usage"]
        for key in totals:
            value = usage.get(key)
            if isinstance(value, int) and value >= 0:
                totals[key] += value
                found = True
    if not found:
        return None
    totals["total_tokens"] = totals["input_tokens"] + totals["output_tokens"]
    return totals


def _codex_visual_review_schema(checklist_ids: tuple[str, ...]) -> dict[str, Any]:
    """Constrain Codex image review to the compact visual checklist contract."""

    return {
        "type": "object",
        "properties": {
            "status": {"type": "string", "enum": ["passed", "needs_revision"]},
            "score": {"type": "number", "minimum": 0, "maximum": 100},
            "summary": {"type": "string"},
            "results": {
                "type": "array",
                "minItems": len(checklist_ids),
                "maxItems": len(checklist_ids),
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string", "enum": list(checklist_ids)},
                        "s": {"type": "string", "enum": ["passed", "failed", "unverifiable"]},
                        "m": {"type": "string"},
                    },
                    "required": ["id", "s", "m"],
                    "additionalProperties": False,
                },
            },
            "findings": {
                "type": "array",
                "maxItems": 3,
                "items": {
                    "type": "object",
                    "properties": {
                        "sev": {"type": "string", "enum": ["warning", "error"]},
                        "id": {"type": "string", "enum": list(checklist_ids)},
                        "problem": {"type": "string"},
                        "fix": {"type": "string"},
                        "files": {"type": "array", "items": {"type": "string"}},
                        "action": {
                            "type": "string",
                            "enum": ["regenerate_asset", "adjust_placement"],
                        },
                        "asset_id": {"type": "string"},
                    },
                    "required": ["sev", "id", "problem", "fix", "files", "action", "asset_id"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["status", "score", "summary", "results", "findings"],
        "additionalProperties": False,
    }


def analyze_visual_findings(
    review: dict[str, Any], inventory: list[str], asset_ids: set[str] | None = None
) -> list[dict[str, Any]]:
    """Turn untrusted VLM findings into bounded requests for the file repair layer."""

    categories = {
        "VC11": "tile_surface",
        "VC12": "sprite_placement",
        "VC13": "ui_text",
    }
    inventory_set = set(inventory)
    asset_ids = asset_ids or set()
    directives: list[dict[str, Any]] = []
    for index, finding in enumerate(review.get("findings", []), start=1):
        if not isinstance(finding, dict):
            continue
        criterion_id = str(finding.get("criterion_id", "VISUAL"))
        suggested_files = finding.get("suggested_files", [])
        if not isinstance(suggested_files, list):
            suggested_files = []
        target_files = [
            path for path in suggested_files if isinstance(path, str) and path in inventory_set
        ]
        action = str(finding.get("action", "adjust_placement"))
        if action not in {"regenerate_asset", "adjust_placement"}:
            raise ValueError(f"Unknown visual repair action: {action}")
        asset_id = str(finding.get("asset_id", "")).strip()
        if action == "regenerate_asset" and asset_id not in asset_ids:
            raise ValueError(f"VLM requested an unknown image asset ID: {asset_id}")
        directives.append(
            {
                "directive_id": f"VR{index:02d}",
                "criterion_id": criterion_id,
                "category": categories.get(criterion_id, "visual_presentation"),
                "severity": finding.get("severity", "warning"),
                "problem": str(finding.get("message", "")).strip(),
                "required_change": str(finding.get("recommendation", "")).strip(),
                "target_files": list(dict.fromkeys(target_files)),
                "action": action,
                "asset_id": asset_id if action == "regenerate_asset" else "",
                "protected_systems": [
                    "root gameplay Transform",
                    "Collider and Rigidbody geometry",
                    "gameplay state and acceptance thresholds",
                    "Assets/Tests, Packages, and ProjectSettings",
                ],
            }
        )
    return directives


class VisualTargetGenerator(Protocol):
    """Boundary implemented by the workflow layer, independent of asset backends."""

    def generate(self, request: ParsedRequest, logic: LogicAnalysis) -> bytes:
        """Return one comparison-only gameplay target image."""


def build_visual_target_prompt(request: ParsedRequest, logic: LogicAnalysis) -> str:
    """Build the comparison-image prompt without selecting an image backend."""

    features = ", ".join(item["name"] for item in logic["features"])
    return (
        "A polished but feasible 2D Unity gameplay screenshot, not key art or a poster. "
        f"Genre: {request['genre']}; viewpoint: {request['viewpoint']}; "
        f"art style: {request['image_style']}; mood: {request['mood_style']}. "
        f"User request: {request['condition']}. Visible gameplay features: {features}. "
        "Show the player, traversable play space, threats or objectives, and a readable minimal "
        "HUD. Show repeatable terrain at a consistent tile scale without stretched textures, and "
        "keep gameplay sprites at readable, role-appropriate sizes with their aspect ratios intact. "
        "Render HUD and instructions as complete, readable text without clipping, broken glyphs, "
        "placeholder copy, or unintended language mixing. "
        "Use a 16:9 composition, no logos, no mock-device frame, no explanatory text."
    )


class VisualVLMReviewer:
    """Score a Unity capture against the checklist, with optional Legacy target comparison."""

    def review(
        self,
        *,
        current: bytes,
        checklist: str,
        checklist_ids: tuple[str, ...],
        request: ParsedRequest,
        inventory: list[str],
        target: bytes | None = None,
        asset_catalog: list[dict[str, str]] | None = None,
    ) -> tuple[dict[str, Any], str]:
        self.last_token_usage: dict[str, int] | None = None
        provider_name = os.environ.get(VISUAL_PROVIDER_ENV, "codex_cli")
        if provider_name.strip().lower() == "codex_cli":
            return self._review_with_codex(
                target=target,
                current=current,
                checklist=checklist,
                checklist_ids=checklist_ids,
                request=request,
                inventory=inventory,
                asset_catalog=asset_catalog,
            )
        if provider_name.strip().lower() in {"vast", "vastai", "vast.ai", "vllm"}:
            from VastAI.settings import load_vastai_settings

            remote = load_vastai_settings("vlm")
            settings = LLMSettings(
                provider="vastai",
                model=remote.model,
                api_key=remote.api_key,
                base_url=remote.base_url,
                timeout_seconds=remote.timeout_seconds,
            )
        else:
            model = os.environ.get(VISUAL_MODEL_ENV, DEFAULT_VLM_MODEL)
            settings = LLMSettings.from_environment(
                node_name="visual_validation",
                provider=provider_name,
                model=model,
            )
        if settings.provider not in {"local", "openai", "vastai"}:
            raise ValueError(
                "Visual image inputs currently require a local or OpenAI-compatible provider"
            )
        max_tokens = int(os.environ.get(VISUAL_MAX_TOKENS_ENV, "768"))
        if not 256 <= max_tokens <= 2048:
            raise ValueError(f"{VISUAL_MAX_TOKENS_ENV} must be between 256 and 2048")

        async def call() -> str:
            provider = create_llm_provider(settings)
            try:
                content: list[dict[str, Any]] = [
                    {
                        "type": "text",
                        "text": self._prompt(
                            checklist,
                            checklist_ids,
                            request,
                            inventory,
                            asset_catalog=asset_catalog,
                            legacy=target is not None,
                        ),
                    }
                ]
                if target is not None:
                    content.append(
                        {
                            "type": "image_url",
                            "image_url": {"url": _data_url(target), "detail": "high"},
                        }
                    )
                content.append(
                    {
                        "type": "image_url",
                        "image_url": {"url": _data_url(current), "detail": "high"},
                    }
                )
                response = await provider.complete(
                    [
                        LLMConversationMessage(
                            role="user",
                            content=content,
                        )
                    ],
                    [],
                    system_prompt=(
                        "You are a strict 2D game visual QA lead. Evaluate the current Unity "
                        "capture against the user request and visual checklist. A second image "
                        "exists only in Legacy mode. Judge visible evidence only and return "
                        "strict JSON without markdown."
                    ),
                    temperature=0.0,
                    require_tool=False,
                    max_tokens=max_tokens,
                )
                return response.text
            finally:
                await provider.aclose()

        response_attempts = int(os.environ.get(VISUAL_REVIEW_ATTEMPTS_ENV, "2"))
        if not 1 <= response_attempts <= 3:
            raise ValueError(f"{VISUAL_REVIEW_ATTEMPTS_ENV} must be between 1 and 3")
        last_error: ValueError | None = None
        last_payload: dict[str, Any] | None = None
        for _ in range(response_attempts):
            try:
                last_payload = self._normalize(_strict_json(asyncio.run(call())))
                payload = self._validate(last_payload, checklist_ids)
                return payload, settings.model
            except ValueError as error:
                last_error = error
        if (
            last_payload is not None
            and last_error is not None
            and "every checklist criterion exactly once" in str(last_error)
        ):
            completed = self._complete_missing_results(last_payload, checklist_ids)
            return self._validate(completed, checklist_ids), settings.model
        raise ValueError(
            f"Visual review returned an invalid checklist after {response_attempts} attempts: "
            f"{last_error}"
        )

    def _review_with_codex(
        self,
        *,
        current: bytes,
        checklist: str,
        checklist_ids: tuple[str, ...],
        request: ParsedRequest,
        inventory: list[str],
        target: bytes | None = None,
        asset_catalog: list[dict[str, str]] | None = None,
    ) -> tuple[dict[str, Any], str]:
        from dataclasses import replace

        settings = CodexHarnessSettings.from_environment()
        selected_model = os.environ.get(VISUAL_MODEL_ENV, "").strip()
        if selected_model and selected_model != "builder":
            settings = replace(settings, model=selected_model)
        with tempfile.TemporaryDirectory(prefix="mainflow-codex-vlm-") as directory:
            root = Path(directory)
            current_path = root / "current.png"
            current_path.write_bytes(current)
            image_paths = (current_path,)
            if target is not None:
                target_path = root / "target.png"
                target_path.write_bytes(target)
                image_paths = (target_path, current_path)
            result = CodexCliRunner(settings).run(
                project_root=root,
                prompt=(
                    "You are a strict 2D game visual QA lead. "
                    + (
                        "Legacy images are ordered: target first, current Unity capture second. "
                        if target is not None
                        else "The single attached image is the current Unity capture. "
                    )
                    + "Judge visible evidence against the visual checklist and user request. "
                    "Return exactly the requested JSON object.\n\n"
                    + self._prompt(
                        checklist,
                        checklist_ids,
                        request,
                        inventory,
                        asset_catalog=asset_catalog,
                        legacy=target is not None,
                    )
                ),
                schema=_codex_visual_review_schema(checklist_ids),
                audit_directory=root / "audit",
                sandbox="read-only",
                timeout_seconds=int(os.environ.get("LLM_TIMEOUT_SECONDS", "600")),
                image_paths=image_paths,
            )
            self.last_token_usage = _codex_token_usage(result.events)
            payload = self._normalize(result.final_response)
            if payload.get("status") == "passed":
                results = payload.get("checklist_results", [])
                findings = payload.get("findings", [])
                if (
                    float(payload.get("score", 0)) < 80
                    or any(item.get("severity") == "error" for item in findings)
                    or any(
                        item.get("criterion_id") in REQUIRED_VISUAL_IDS
                        and item.get("status") != "passed"
                        for item in results
                    )
                ):
                    payload["status"] = "needs_revision"
            return self._validate(payload, checklist_ids), settings.model or "account-default"

    @staticmethod
    def _complete_missing_results(
        payload: dict[str, Any], checklist_ids: tuple[str, ...]
    ) -> dict[str, Any]:
        """Preserve valid local-VLM evidence and mark omitted criteria unverifiable."""

        raw_results = payload.get("checklist_results")
        if not isinstance(raw_results, list):
            raise ValueError("Visual review requires checklist_results before completion")
        by_id = {
            str(item.get("criterion_id")): item
            for item in raw_results
            if isinstance(item, dict) and item.get("criterion_id") in checklist_ids
        }
        missing = [criterion_id for criterion_id in checklist_ids if criterion_id not in by_id]
        if not missing:
            raise ValueError("Visual review contained duplicate checklist criteria")
        payload["checklist_results"] = [
            by_id.get(
                criterion_id,
                {
                    "criterion_id": criterion_id,
                    "status": "unverifiable",
                    "message": "Local VLM omitted this criterion.",
                    "evidence": [],
                },
            )
            for criterion_id in checklist_ids
        ]
        payload["status"] = "needs_revision"
        score = payload.get("score")
        payload["score"] = min(float(score), 79.0) if isinstance(score, (int, float)) else 0.0
        summary = str(payload.get("summary", "")).strip()
        payload["summary"] = (
            f"{summary} Missing criteria marked unverifiable: {', '.join(missing)}."
        ).strip()
        return payload

    @staticmethod
    def _prompt(
        checklist: str,
        checklist_ids: tuple[str, ...],
        request: ParsedRequest,
        inventory: list[str],
        *,
        legacy: bool = False,
        asset_catalog: list[dict[str, str]] | None = None,
    ) -> str:
        task = (
            "Compare image 1 (Legacy target) with image 2 (current Unity game)."
            if legacy
            else "Inspect the single current Unity gameplay capture. Score every checklist "
            "criterion against the user request. There is no target image. Do not invent "
            "a reference composition."
        )
        return f"""{task}

REQUEST:
{json.dumps(request, ensure_ascii=False, default=str)}

VISUAL CHECKLIST:
{checklist}

EDITABLE PROJECT FILE INVENTORY (hints only; do not claim you read contents):
{json.dumps(inventory[:600], ensure_ascii=False)}

REQUESTED IMAGE ASSETS (IDs permitted for regeneration; empty means unavailable):
{json.dumps(asset_catalog or [], ensure_ascii=False)}

{VISUAL_REPAIR_POLICY}

Keep every message under 12 words and return at most 3 findings. Return exactly this compact JSON
shape and include every criterion ID {list(checklist_ids)}:
{{
  "status": "passed|needs_revision",
  "score": 0,
  "summary": "short visual assessment",
  "results": [
    {{"id": "VC01", "s": "passed|failed|unverifiable", "m": "visible evidence"}}
  ],
  "findings": [
    {{"sev": "warning|error", "id": "VC01", "problem": "problem", "fix": "change", "files": ["path from inventory"], "action": "regenerate_asset|adjust_placement", "asset_id": "requested asset ID or empty"}}
  ]
}}

Passing requires score >= 80, no error finding, and all required visible criteria passing.
Use regenerate_asset when the image pixels or missing art must change; select an ID from
REQUESTED IMAGE ASSETS. Use adjust_placement for Unity layout, scale, binding or text.
If both are necessary, return two findings. Regeneration runs before placement.
Do not fail hidden runtime behavior that a still image cannot prove; mark it unverifiable.
"""

    @staticmethod
    def _normalize(payload: dict[str, Any]) -> dict[str, Any]:
        """Expand the VLM's compact wire JSON into the stable workflow contract."""

        if "results" not in payload:
            return payload
        compact_results = payload.get("results")
        compact_findings = payload.get("findings")
        if not isinstance(compact_results, list) or not isinstance(compact_findings, list):
            raise TypeError("Compact visual response requires results and findings lists")
        results = []
        for item in compact_results:
            if not isinstance(item, dict):
                raise TypeError("Compact checklist entries must be objects")
            message = str(item.get("m", "")).strip()
            results.append(
                {
                    "criterion_id": item.get("id"),
                    "status": VisualVLMReviewer._enum_alias(
                        item.get("s"),
                        {
                            "pass": "passed",
                            "ok": "passed",
                            "fail": "failed",
                            "unknown": "unverifiable",
                            "not_visible": "unverifiable",
                        },
                    ),
                    "message": message,
                    "evidence": [message] if message else [],
                }
            )
        findings = []
        for item in compact_findings:
            if not isinstance(item, dict):
                raise TypeError("Compact finding entries must be objects")
            findings.append(
                {
                    "severity": VisualVLMReviewer._enum_alias(
                        item.get("sev"),
                        {"warn": "warning", "critical": "error", "failed": "error"},
                    ),
                    "criterion_id": item.get("id"),
                    "message": str(item.get("problem", "")).strip(),
                    "recommendation": str(item.get("fix", "")).strip(),
                    "suggested_files": item.get("files") or [],
                    "action": item.get("action", "adjust_placement"),
                    "asset_id": str(item.get("asset_id", "")),
                }
            )
        return {
            "status": VisualVLMReviewer._enum_alias(
                payload.get("status"),
                {
                    "pass": "passed",
                    "ok": "passed",
                    "fail": "needs_revision",
                    "failed": "needs_revision",
                    "revision": "needs_revision",
                },
            ),
            "score": payload.get("score"),
            "summary": str(payload.get("summary", "")).strip(),
            "checklist_results": results,
            "findings": findings,
        }

    @staticmethod
    def _enum_alias(value: Any, aliases: dict[str, str]) -> Any:
        if not isinstance(value, str):
            return value
        normalized = value.strip().lower().replace(" ", "_").replace("-", "_")
        return aliases.get(normalized, normalized)

    @staticmethod
    def _validate(payload: dict[str, Any], checklist_ids: tuple[str, ...]) -> dict[str, Any]:
        status = payload.get("status")
        score = payload.get("score")
        results = payload.get("checklist_results")
        findings = payload.get("findings")
        if status not in {"passed", "needs_revision"}:
            raise ValueError("Visual review status must be passed or needs_revision")
        if not isinstance(score, (int, float)) or not 0 <= float(score) <= 100:
            raise ValueError("Visual review score must be between 0 and 100")
        if not isinstance(results, list) or not isinstance(findings, list):
            raise TypeError("Visual review requires checklist_results and findings lists")
        if len(findings) > 3:
            raise ValueError("Visual review may return at most three findings")
        if any(
            not isinstance(item, dict)
            or item.get("status") not in {"passed", "failed", "unverifiable"}
            for item in results
        ):
            raise ValueError("Visual checklist result contains an unsupported status")
        if any(
            not isinstance(item, dict) or item.get("severity") not in {"warning", "error"}
            for item in findings
        ):
            raise ValueError("Visual finding contains an unsupported severity")
        if any(
            item.get("action", "adjust_placement") not in {"regenerate_asset", "adjust_placement"}
            for item in findings
        ):
            raise ValueError("Visual finding contains an unsupported repair action")
        returned_ids = [item.get("criterion_id") for item in results if isinstance(item, dict)]
        if len(returned_ids) != len(checklist_ids) or set(returned_ids) != set(checklist_ids):
            raise ValueError("Visual review must return every checklist criterion exactly once")
        has_error = any(
            isinstance(item, dict) and item.get("severity") == "error" for item in findings
        )
        failed_required = any(
            isinstance(item, dict)
            and item.get("criterion_id") in REQUIRED_VISUAL_IDS
            and item.get("status") != "passed"
            for item in results
        )
        if status == "passed" and (float(score) < 80 or has_error or failed_required):
            raise ValueError(
                "Visual review cannot pass below score 80, with an error, or with an unmet "
                "required criterion"
            )
        return payload


class UnityVisualCapture:
    """Run the host-owned PlayMode capture test with graphics enabled."""

    def __init__(self, editor: Path, timeout_seconds: int) -> None:
        self.editor = editor
        self.timeout_seconds = timeout_seconds
        self.last_ui_audit: dict[str, Any] | None = None

    def capture(self, project_root: Path) -> tuple[bytes, str]:
        temporary = project_root.parents[1] / "validation/visual/capture_runs" / str(time_ns())
        temporary.mkdir(parents=True, exist_ok=False)
        try:
            image_path = temporary / "gameplay.ppm"
            audit_path = temporary / "ui_audit.json"
            results_path = temporary / "results.xml"
            log_path = temporary / "capture.log"
            environment = os.environ.copy()
            environment["MAINFLOW_VISUAL_CAPTURE_PATH"] = str(image_path)
            environment["MAINFLOW_UI_AUDIT_PATH"] = str(audit_path)
            self.last_ui_audit = None
            completed = subprocess.run(
                [
                    str(self.editor),
                    "-batchmode",
                    "-projectPath",
                    str(project_root),
                    "-runTests",
                    "-testPlatform",
                    "PlayMode",
                    "-testFilter",
                    VISUAL_CAPTURE_TEST,
                    "-testResults",
                    str(results_path),
                    "-logFile",
                    str(log_path),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.timeout_seconds,
                check=False,
                env=environment,
            )
            log = (completed.stdout or "") + (completed.stderr or "")
            if log_path.is_file():
                log += log_path.read_text(encoding="utf-8", errors="replace")
            if completed.returncode != 0 or not image_path.is_file():
                raise RuntimeError(
                    "Unity visual capture failed "
                    f"(exit={completed.returncode}); run without -nographics and inspect: {log[-4000:]}"
                )
            if audit_path.is_file():
                self.last_ui_audit = json.loads(audit_path.read_text(encoding="utf-8"))
            with Image.open(image_path) as image:
                output = io.BytesIO()
                image.convert("RGB").save(output, format="PNG", optimize=True)
            return output.getvalue(), log
        finally:
            # Keep the Unity test XML and log: a failed capture must remain diagnosable.
            print(f"[VLM] Unity capture diagnostics: {temporary}", flush=True)


@dataclass(frozen=True)
class VisualRepairOutcome:
    modified_files: list[str]
    compile_passed: bool
    feature_checklist_passed: bool
    log: str


class VisualValidationWorkflow:
    """Capture, checklist-score, repair, and revalidate with optional Legacy comparison."""

    def __init__(
        self,
        *,
        editor: Path,
        timeout_seconds: int,
        checklist_path: Path,
        source_docs: Path,
        attempts: int,
        target_generator: VisualTargetGenerator | None = None,
        reviewer_factory: Callable[[], VisualVLMReviewer] = VisualVLMReviewer,
        capture: UnityVisualCapture | None = None,
        repair_factory: Callable[[], FeatureChecklistRepairAI] = (
            FeatureChecklistRepairAI.from_environment
        ),
        force_all_rounds: bool = False,
        skip_feature_checks: bool = False,
        review_mode: str | None = None,
    ) -> None:
        if not 1 <= attempts <= MAX_VISUAL_ATTEMPTS:
            raise ValueError("Visual validation attempts must be between 1 and 3")
        self.editor = editor
        self.timeout_seconds = timeout_seconds
        self.checklist_path = checklist_path
        self.source_docs = source_docs
        self.attempts = attempts
        self.target_generator = target_generator
        selected_mode = review_mode or ("legacy" if target_generator is not None else "checklist")
        self.review_mode = visual_review_mode(selected_mode)
        if self.review_mode == "legacy" and target_generator is None:
            raise ValueError("Legacy visual review requires a target generator")
        self.reviewer_factory = reviewer_factory
        self.capture = capture or UnityVisualCapture(editor, timeout_seconds)
        self.repair_factory = repair_factory
        self.force_all_rounds = force_all_rounds
        self.skip_feature_checks = skip_feature_checks
        self._last_repair_token_usage: dict[str, int] | None = None

    def run(
        self,
        *,
        project_root: Path,
        workspace_root: Path,
        request: ParsedRequest,
        logic: LogicAnalysis,
        draft: GameLogicDraft,
        record_image: Callable[[str, bytes], ArtifactReference],
        allow_failed_game: bool = False,
    ) -> VisualValidationResult:
        started_at = perf_counter()
        checklist, checklist_ids = load_visual_checklist(self.checklist_path)
        inventory = self._inventory(project_root)
        asset_catalog = image_asset_catalog(workspace_root)
        target: bytes | None = None
        target_reference: ArtifactReference | None = None
        target_seconds = 0.0
        if self.review_mode == "legacy":
            assert self.target_generator is not None
            target_started = perf_counter()
            target = self.target_generator.generate(request, logic)
            target_reference = record_image("visual/target.png", target)
            target_seconds = round(perf_counter() - target_started, 3)
        attempts: list[VisualValidationAttempt] = []
        model = "none"

        def elapsed_times() -> dict[str, float]:
            timings = [item["timing_seconds"] for item in attempts]
            return {
                "total": round(perf_counter() - started_at, 3),
                "target_generation": target_seconds,
                "initial_validation": initial_validation_seconds,
                "capture": round(sum(item["capture"] for item in timings), 3),
                "review": round(sum(item["review"] for item in timings), 3),
                "repair_and_validation": round(
                    sum(item["repair_and_validation"] for item in timings), 3
                ),
            }

        diagnostic_limitations = (
            [
                "Upstream game validation did not pass. Visual results are diagnostic and "
                "must not be treated as evidence of a complete or playable game."
            ]
            if allow_failed_game
            else []
        )

        initial_validation_started = perf_counter()
        initial = self._hard_validation(
            project_root,
            workspace_root,
            draft,
            request,
            allow_failed_game=allow_failed_game,
        )
        initial_validation_seconds = round(perf_counter() - initial_validation_started, 3)
        if not initial.compile_passed or (
            not initial.feature_checklist_passed
            and not allow_failed_game
            and not self.skip_feature_checks
        ):
            return {
                "report_version": "1.0.0",
                "contract_version": request["contract_version"],
                "mode": "enabled",
                "review_mode": self.review_mode,
                "status": "failed",
                "model": model,
                "max_attempts": self.attempts + 1,
                "max_repair_rounds": self.attempts,
                "attempts": [],
                "target_image": target_reference,
                "scope": "diagnostic" if allow_failed_game else "validated_game",
                "limitations": diagnostic_limitations,
                "timing_seconds": elapsed_times(),
                "summary": "Visual capture was blocked because compilation failed."
                if not initial.compile_passed
                else "Visual capture was blocked because feature checks failed.",
            }

        for repair_round in range(self.attempts + 1):
            capture_started = perf_counter()
            current, _ = self.capture.capture(project_root)
            capture_name = (
                "visual/initial.png"
                if repair_round == 0
                else f"visual/vlm_round_{repair_round:02d}.png"
            )
            current_reference = record_image(capture_name, current)
            capture_seconds = round(perf_counter() - capture_started, 3)
            review_started = perf_counter()
            reviewer = self.reviewer_factory()
            review, model = reviewer.review(
                target=target,
                current=current,
                checklist=checklist,
                checklist_ids=checklist_ids,
                request=request,
                inventory=inventory,
                asset_catalog=asset_catalog,
            )
            attempt_timing = {
                "capture": capture_seconds,
                "review": round(perf_counter() - review_started, 3),
                "repair_and_validation": 0.0,
            }
            attempt: VisualValidationAttempt = {
                "attempt": repair_round,
                "status": review["status"],
                "score": float(review["score"]),
                "summary": str(review.get("summary", "")),
                "screenshot": current_reference,
                "checklist_results": review["checklist_results"],
                "findings": review["findings"],
                "modified_files": [],
                "compile_passed": None,
                "feature_checklist_passed": None,
                "timing_seconds": attempt_timing,
            }
            review_usage = getattr(reviewer, "last_token_usage", None)
            if review_usage is not None:
                attempt["token_usage"] = {"review": review_usage}
            attempts.append(attempt)
            if review["status"] == "passed":
                if not self.force_all_rounds or repair_round == self.attempts:
                    return {
                        "report_version": "1.0.0",
                        "contract_version": request["contract_version"],
                        "mode": "enabled",
                        "review_mode": self.review_mode,
                        "status": "passed",
                        "model": model,
                        "max_attempts": self.attempts + 1,
                        "max_repair_rounds": self.attempts,
                        "attempts": attempts,
                        "target_image": target_reference,
                        "scope": "diagnostic" if allow_failed_game else "validated_game",
                        "limitations": diagnostic_limitations,
                        "timing_seconds": elapsed_times(),
                        "summary": (
                            f"Diagnostic visual validation passed after repair round "
                            f"{repair_round}."
                            if allow_failed_game
                            else f"Visual validation passed after repair round {repair_round}."
                        ),
                    }
                continue
            repair_directives = analyze_visual_findings(
                review, inventory, {item["asset_id"] for item in asset_catalog}
            )
            regeneration_requests = [
                item for item in repair_directives if item["action"] == "regenerate_asset"
            ]
            placement_requests = [
                item for item in repair_directives if item["action"] == "adjust_placement"
            ]
            attempt["repair_directives"] = repair_directives
            attempt["regeneration_requests"] = regeneration_requests
            attempt["placement_requests"] = placement_requests
            if repair_round == self.attempts:
                break
            repair_started = perf_counter()
            try:
                self._last_repair_token_usage = None
                if regeneration_requests:
                    print("[VLM] 이미지 에셋을 먼저 재생성하고 Unity에 적용합니다.", flush=True)
                    attempt["regenerated_asset_ids"] = regenerate_visual_assets(
                        workspace_root, regeneration_requests, repair_round + 1
                    )
                    self._rebuild_scene(project_root)
                if placement_requests:
                    print("[VLM] 새 에셋이 반영된 프로젝트에서 배치를 수정합니다.", flush=True)
                    repair = self._repair(
                        project_root,
                        workspace_root,
                        draft,
                        request,
                        {
                            **review,
                            "findings": [
                                item
                                for item in review["findings"]
                                if item.get("action", "adjust_placement") == "adjust_placement"
                            ],
                        },
                        placement_requests,
                        allow_failed_game=allow_failed_game,
                    )
                else:
                    validation = self._hard_validation(
                        project_root,
                        workspace_root,
                        draft,
                        request,
                        allow_failed_game=allow_failed_game,
                    )
                    repair = VisualRepairOutcome(
                        modified_files=[],
                        compile_passed=validation.compile_passed,
                        feature_checklist_passed=validation.feature_checklist_passed,
                        log=validation.log,
                    )
                    if not validation.compile_passed:
                        raise RuntimeError("Regenerated image could not pass Unity compilation")
            except Exception as error:  # noqa: BLE001 - retain the completed visual evidence
                attempt["status"] = "failed"
                attempt["summary"] += f" Repair failed: {type(error).__name__}: {error}"
                if self.force_all_rounds:
                    continue
                break
            finally:
                attempt_timing["repair_and_validation"] = round(perf_counter() - repair_started, 3)
                if self._last_repair_token_usage is not None:
                    attempt.setdefault("token_usage", {})["repair"] = self._last_repair_token_usage
            attempt["modified_files"] = repair.modified_files
            attempt["compile_passed"] = repair.compile_passed
            attempt["feature_checklist_passed"] = repair.feature_checklist_passed

        return {
            "report_version": "1.0.0",
            "contract_version": request["contract_version"],
            "mode": "enabled",
            "review_mode": self.review_mode,
            "status": "failed",
            "model": model,
            "max_attempts": self.attempts + 1,
            "max_repair_rounds": self.attempts,
            "attempts": attempts,
            "target_image": target_reference,
            "scope": "diagnostic" if allow_failed_game else "validated_game",
            "limitations": diagnostic_limitations,
            "timing_seconds": elapsed_times(),
            "summary": (
                f"Diagnostic visual validation did not pass after {self.attempts} repair rounds."
                if allow_failed_game
                else f"Visual validation did not pass after {self.attempts} repair rounds."
            ),
        }

    def _repair(
        self,
        project_root: Path,
        workspace_root: Path,
        draft: GameLogicDraft,
        request: ParsedRequest,
        review: dict[str, Any],
        repair_directives: list[dict[str, Any]],
        *,
        allow_failed_game: bool = False,
    ) -> VisualRepairOutcome:
        snapshots = {
            path: (project_root / path).read_text(encoding="utf-8")
            for path in self._inventory(project_root)
        }
        failures = [
            ChecklistResult(
                feature_id=str(item.get("criterion_id", "VISUAL")),
                feature_name=f"시각 검증/{item.get('category', 'visual_presentation')}",
                status="failed",
                message=(
                    f"{item.get('problem', '')}; required_change={item.get('required_change', '')}"
                    f"; target_files={item.get('target_files', [])}"
                    f"; protected_systems={item.get('protected_systems', [])}"
                ),
                test_name="visual_validation",
            )
            for item in repair_directives
            if isinstance(item, dict)
        ]
        if not failures:
            failures.append(
                ChecklistResult(
                    "VISUAL",
                    "시각 검증",
                    "failed",
                    str(review.get("summary", "Visual checklist failure")),
                    "visual_validation",
                )
            )
        repair_context = (
            f"{VISUAL_REPAIR_POLICY}\n\nSTRUCTURED_REPAIR_DIRECTIVES:\n"
            f"{json.dumps(repair_directives, ensure_ascii=False)}\n\nVISUAL_REVIEW:\n"
            f"{json.dumps(review, ensure_ascii=False)}"
        )
        if os.environ.get(VISUAL_PROVIDER_ENV, "codex_cli").strip().lower() == "codex_cli":
            plan = self._repair_with_codex(project_root, repair_context, snapshots)
        else:
            repair_ai = self.repair_factory()
            plan = repair_ai.repair(project_root, failures, repair_context)
        rebuild_needed = self._scene_rebuild_needed(plan.target_files)
        rebuild_files = (
            VISUAL_SCENE_PATH,
            Path("Assets/GameTemplate/Generated/AssetBindingReport.json"),
            Path("Assets/GameTemplate/Generated/GameTemplateConfig.asset"),
            Path("ProjectSettings/EditorBuildSettings.asset"),
        )
        rebuild_snapshots = (
            {
                path: (project_root / path).read_bytes()
                if (project_root / path).is_file()
                else None
                for path in rebuild_files
            }
            if rebuild_needed
            else {}
        )

        def restore_repair() -> None:
            for path in plan.target_files:
                previous = snapshots.get(path)
                if previous is not None:
                    (project_root / path).write_text(previous, encoding="utf-8")
            for path, previous in rebuild_snapshots.items():
                target = project_root / path
                if previous is None:
                    target.unlink(missing_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(previous)

        try:
            if rebuild_needed:
                self._rebuild_scene(project_root)
                print(
                    "[VLM] 수정된 씬 생성 코드를 적용해 Bootstrap 씬을 다시 만들었습니다.",
                    flush=True,
                )
            validation = self._hard_validation(
                project_root,
                workspace_root,
                draft,
                request,
                allow_failed_game=allow_failed_game,
            )
        except Exception:
            restore_repair()
            raise
        if not validation.compile_passed or (
            not validation.feature_checklist_passed
            and not allow_failed_game
            and not self.skip_feature_checks
        ):
            restore_repair()
        modified_files = list(plan.target_files)
        if (
            rebuild_needed
            and validation.compile_passed
            and (project_root / VISUAL_SCENE_PATH).is_file()
            and (project_root / VISUAL_SCENE_PATH).read_bytes()
            != rebuild_snapshots[VISUAL_SCENE_PATH]
        ):
            modified_files.append(VISUAL_SCENE_PATH.as_posix())
        return VisualRepairOutcome(
            modified_files=modified_files,
            compile_passed=validation.compile_passed,
            feature_checklist_passed=validation.feature_checklist_passed,
            log=validation.log,
        )

    @staticmethod
    def _scene_rebuild_needed(changed_files: tuple[str, ...]) -> bool:
        return any(
            path.startswith("Assets/GameTemplate/Editor/")
            and path.endswith(".cs")
            or path
            in {
                "Assets/GameTemplate/Generated/GameTemplateConfig.asset",
                "Assets/GameTemplate/Generated/GenerationRequest.json",
            }
            for path in changed_files
        )

    def _rebuild_scene(self, project_root: Path) -> None:
        """Apply visual-repair scene builder edits to the saved Unity scene."""
        log_path = (
            project_root.parent.parent / "validation" / "visual" / f"scene_rebuild_{time_ns()}.log"
        )
        log_path.parent.mkdir(parents=True, exist_ok=True)
        timeout = int(os.environ.get(VISUAL_SCENE_REBUILD_TIMEOUT_ENV, "900"))
        if timeout < 1:
            raise ValueError(f"{VISUAL_SCENE_REBUILD_TIMEOUT_ENV} must be positive")
        try:
            completed = subprocess.run(
                [
                    str(self.editor),
                    "-batchmode",
                    "-nographics",
                    "-quit",
                    "-projectPath",
                    str(project_root),
                    "-executeMethod",
                    VISUAL_SCENE_BUILD_METHOD,
                    "-logFile",
                    str(log_path),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise RuntimeError(f"Visual repair scene rebuild could not finish: {error}") from error
        log_text = ""
        for _ in range(20):
            try:
                log_text = log_path.read_text(encoding="utf-8", errors="replace")
                break
            except PermissionError:
                sleep(0.25)
            except FileNotFoundError:
                break
        log = "\n".join(part for part in (completed.stdout, completed.stderr, log_text) if part)
        if (
            completed.returncode != 0
            or VISUAL_SCENE_BUILD_MARKER not in log
            or not (project_root / VISUAL_SCENE_PATH).is_file()
        ):
            raise RuntimeError(
                "Visual repair scene rebuild failed "
                f"(exit={completed.returncode}, marker={VISUAL_SCENE_BUILD_MARKER in log}): "
                f"{log[-2000:]}"
            )

    def _repair_with_codex(
        self,
        project_root: Path,
        repair_context: str,
        snapshots: dict[str, str],
    ) -> RepairPlan:
        protected_roots = [
            project_root / "Assets" / "Tests",
            project_root / "Packages",
            project_root / "ProjectSettings",
        ]
        protected_paths = {
            path.relative_to(project_root).as_posix(): path.read_bytes()
            for directory in protected_roots
            if directory.is_dir()
            for path in directory.rglob("*")
            if path.is_file()
        }
        smoke_validator = project_root / "Assets/GameTemplate/Editor/RuntimeSmokeValidator.cs"
        if smoke_validator.is_file():
            protected_paths[smoke_validator.relative_to(project_root).as_posix()] = (
                smoke_validator.read_bytes()
            )
        schema = {
            "type": "object",
            "properties": {
                "rationale": {"type": "string"},
                "required_changes": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["rationale", "required_changes"],
            "additionalProperties": False,
        }
        settings = CodexHarnessSettings.from_environment()
        with tempfile.TemporaryDirectory(prefix="mainflow-visual-repair-") as directory:
            result = CodexCliRunner(settings).run(
                project_root=project_root,
                prompt=(
                    "Fix the visible Unity presentation problems in existing project files. "
                    "Do not change gameplay behavior, tests, Packages, or ProjectSettings. "
                    "Only edit existing files listed in the inventory below. "
                    "If you edit Editor scene assembly code, the saved Bootstrap scene will be "
                    "rebuilt before capture; do not also edit Bootstrap.unity in that repair. "
                    "Return a concise JSON summary.\n\n"
                    f"INVENTORY: {json.dumps(list(snapshots), ensure_ascii=False)}\n\n"
                    + repair_context
                ),
                schema=schema,
                audit_directory=Path(directory),
                timeout_seconds=int(os.environ.get("LLM_TIMEOUT_SECONDS", "600")),
            )
            self._last_repair_token_usage = _codex_token_usage(result.events)
        changed = tuple(
            path
            for path, previous in snapshots.items()
            if (project_root / path).is_file()
            and (project_root / path).read_text(encoding="utf-8") != previous
        )
        protected_after = {
            path.relative_to(project_root).as_posix(): path.read_bytes()
            for directory in protected_roots
            if directory.is_dir()
            for path in directory.rglob("*")
            if path.is_file()
        }
        if smoke_validator.is_file():
            protected_after[smoke_validator.relative_to(project_root).as_posix()] = (
                smoke_validator.read_bytes()
            )
        protected_changes = {
            path
            for path in protected_paths.keys() | protected_after.keys()
            if protected_paths.get(path) != protected_after.get(path)
        }
        unexpected_files = set(VisualValidationWorkflow._inventory(project_root)) - set(snapshots)
        if protected_changes or unexpected_files:
            for path in changed:
                (project_root / path).write_text(snapshots[path], encoding="utf-8")
            for path in protected_changes:
                target = project_root / path
                original = protected_paths.get(path)
                if original is None:
                    target.unlink(missing_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(original)
            for path in unexpected_files:
                (project_root / path).unlink(missing_ok=True)
            raise RuntimeError(
                "Codex visual repair changed protected or new project files: "
                f"{sorted(protected_changes | unexpected_files)}"
            )
        return RepairPlan(
            changed,
            str(result.final_response["rationale"]),
            tuple(str(item) for item in result.final_response["required_changes"]),
        )

    def _hard_validation(
        self,
        project_root: Path,
        workspace_root: Path,
        draft: GameLogicDraft,
        request: ParsedRequest,
        *,
        allow_failed_game: bool = False,
    ) -> VisualRepairOutcome:
        validator = UnityProjectValidator(
            mode="required",
            unity_editor=self.editor,
            timeout_seconds=self.timeout_seconds,
        )
        compile_outcome = validator.compile_sources(project_root)
        if compile_outcome.status != "passed":
            return VisualRepairOutcome([], False, False, compile_outcome.unity_log)
        if allow_failed_game or self.skip_feature_checks:
            return VisualRepairOutcome(
                [],
                True,
                False,
                compile_outcome.unity_log
                + "\nVisual validation skipped feature checks by run option.",
            )
        checklist = FeatureChecklistWorkflow(
            unity_editor=self.editor,
            timeout_seconds=self.timeout_seconds,
            max_retries=0,
        ).run(
            project_root=project_root,
            workspace_root=workspace_root,
            source_root=self.source_docs,
            compile_validation=lambda root: validator.validate(
                root,
                draft,
                request,
                allow_failed_diagnostic=allow_failed_game,
            ),
        )
        return VisualRepairOutcome(
            [],
            True,
            checklist.status == "passed",
            compile_outcome.unity_log + checklist.log,
        )

    @staticmethod
    def _inventory(root: Path) -> list[str]:
        allowed = {".cs", ".json", ".asset", ".unity"}
        protected = ("Assets/Tests/", "Packages/", "ProjectSettings/")
        files: list[str] = []
        for path in sorted((root / "Assets").rglob("*")):
            if not path.is_file() or path.suffix.lower() not in allowed:
                continue
            relative = path.relative_to(root).as_posix()
            if any(relative.startswith(prefix) for prefix in protected):
                continue
            files.append(relative)
            if len(files) == 600:
                break
        return files
