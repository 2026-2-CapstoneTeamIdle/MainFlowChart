"""Read-only VLM assessment for Unity UI, sprites, tiles, and animation."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import html
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import uuid
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from PIL import Image

from game_pipeline.codex_cli import CodexCliRunner, CodexHarnessSettings
from mainflow.contracts import ArtifactReference, ParsedRequest
from MCP.llm_config import LLMSettings
from MCP.llm_providers import create_llm_provider
from MCP.llm_types import LLMConversationMessage

VISUAL_QUALITY_ENV = "MAINFLOW_VISUAL_QUALITY_REPORT"
VISUAL_QUALITY_PROVIDER_ENV = "LLM_VISUAL_QUALITY_PROVIDER"
VISUAL_QUALITY_MODEL_ENV = "LLM_VISUAL_QUALITY_MODEL"
VISUAL_QUALITY_MAX_TOKENS_ENV = "LLM_VISUAL_QUALITY_MAX_TOKENS"
VISUAL_QUALITY_RESPONSE_ATTEMPTS_ENV = "LLM_VISUAL_QUALITY_RESPONSE_ATTEMPTS"
DEFAULT_VISUAL_QUALITY_MODEL = "qwen3-vl-4b-instruct-q4-k-m"
CODEX_VISUAL_QUALITY_MODEL_ENV = "MAINFLOW_CODEX_VISUAL_QUALITY_MODEL"
VISUAL_QUALITY_TIMEOUT_ENV = "LLM_VISUAL_QUALITY_TIMEOUT_SECONDS"
VISUAL_QUALITY_CAPTURE_TEST = "TeamIdle.GameTemplate.VisualTests.VisualQualityCaptureTests"
SOURCE_SCOPES = ("Assets", "Packages", "ProjectSettings")


@dataclass(frozen=True)
class VisualQualityCriterion:
    criterion_id: str
    category: str
    name: str
    weight: float
    description: str


VISUAL_QUALITY_CRITERIA = (
    VisualQualityCriterion(
        "UQ01",
        "UI",
        "가독성과 대비",
        12.0,
        "중요한 텍스트와 아이콘을 배경과 명확히 구분하여 읽을 수 있다.",
    ),
    VisualQualityCriterion(
        "UQ02",
        "UI",
        "정보 위계와 HUD 명료성",
        12.0,
        "핵심 상태와 현재 필요한 행동이 보조 정보보다 쉽게 눈에 들어온다.",
    ),
    VisualQualityCriterion(
        "UQ03",
        "UI",
        "배치·여백·화면 경계",
        12.0,
        "UI가 잘리지 않고 정렬과 여백을 유지하며 게임 영역을 과도하게 가리지 않는다.",
    ),
    VisualQualityCriterion(
        "UQ04",
        "UI",
        "시각적 일관성",
        9.0,
        "글꼴, 색상 역할, 아이콘과 패널 표현이 일관된 체계를 이룬다.",
    ),
    VisualQualityCriterion(
        "UQ05",
        "UI",
        "조작 가능성과 상태 표현",
        9.0,
        "보이는 조작 요소의 용도와 선택·활성·비활성 상태를 이해할 수 있다.",
    ),
    VisualQualityCriterion(
        "UQ06",
        "UI",
        "색상 외 단서와 시각적 접근성",
        6.0,
        "중요한 의미가 색상에만 의존하지 않고 텍스트, 아이콘 또는 형태로 전달된다.",
    ),
    VisualQualityCriterion(
        "UQ07",
        "UI Text",
        "텍스트 렌더링 완전성",
        8.0,
        "HUD, 버튼과 안내문에 잘림, 겹침이나 깨진 글리프가 없고 읽을 수 있게 표시된다.",
    ),
    VisualQualityCriterion(
        "UQ08",
        "UI Text",
        "텍스트 내용 품질",
        8.0,
        "보이는 문구에 오탈자, 미완성 문장, placeholder나 의도하지 않은 언어 혼용이 없다.",
    ),
    VisualQualityCriterion(
        "SQ01",
        "Sprites & Tiles",
        "캐릭터·맵 스프라이트 스타일 일관성",
        8.0,
        "캐릭터와 환경이 픽셀 밀도, 윤곽선, 시점, 명암과 디테일에서 조화를 이룬다.",
    ),
    VisualQualityCriterion(
        "SQ02",
        "Sprites & Tiles",
        "타일 경계와 지형 연결",
        10.0,
        "타일 이웃, 모서리와 지형 전환이 틈이나 부자연스러운 단절 없이 연결된다.",
    ),
    VisualQualityCriterion(
        "SQ03",
        "Sprites & Tiles",
        "타일맵·반복 이미지 크기",
        10.0,
        "Tilemap 또는 반복 이미지의 셀 크기, 간격과 픽셀 밀도가 일정하며 늘어짐이나 이음새가 없다.",
    ),
    VisualQualityCriterion(
        "SQ04",
        "Sprites & Tiles",
        "오브젝트 배치 크기와 비율",
        10.0,
        "오브젝트가 역할과 월드에 맞는 상대 크기와 종횡비를 유지하며 잘림이나 겹침이 없다.",
    ),
    VisualQualityCriterion(
        "AQ01",
        "Sprite Animation Continuity",
        "스프라이트 애니메이션의 시각적 연속성",
        15.0,
        "이동과 방향 전환에서 정체성, 기준점, 발 접지와 프레임 흐름이 유지된다.",
    ),
)


def _codex_visual_quality_schema() -> dict[str, Any]:
    evidence = {
        "type": "array",
        "items": {"type": "string"},
        "minItems": 1,
    }
    box = {
        "type": ["object", "null"],
        "properties": {
            "capture_id": {"type": "string"},
            "x": {"type": "number", "minimum": 0, "maximum": 1},
            "y": {"type": "number", "minimum": 0, "maximum": 1},
            "width": {"type": "number", "minimum": 0, "maximum": 1},
            "height": {"type": "number", "minimum": 0, "maximum": 1},
        },
        "required": ["capture_id", "x", "y", "width", "height"],
        "additionalProperties": False,
    }
    return {
        "type": "object",
        "properties": {
            "summary": {"type": "string"},
            "criteria": {
                "type": "array",
                "minItems": len(VISUAL_QUALITY_CRITERIA),
                "maxItems": len(VISUAL_QUALITY_CRITERIA),
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string"},
                        "rating": {"type": "number", "minimum": 1, "maximum": 5},
                        "reason": {"type": "string"},
                        "evidence": evidence,
                    },
                    "required": ["id", "rating", "reason", "evidence"],
                    "additionalProperties": False,
                },
            },
            "mood": {
                "type": "object",
                "properties": {
                    "rating": {"type": ["number", "null"], "minimum": 1, "maximum": 5},
                    "reason": {"type": "string"},
                    "uncertainty": {"type": "string"},
                    "evidence": evidence,
                },
                "required": ["rating", "reason", "uncertainty", "evidence"],
                "additionalProperties": False,
            },
            "findings": {
                "type": "array",
                "maxItems": 10,
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string"},
                        "criterion_id": {"type": "string"},
                        "severity": {"type": "string", "enum": ["low", "medium", "high"]},
                        "message": {"type": "string"},
                        "recommendation": {"type": "string"},
                        "evidence": evidence,
                        "box": box,
                    },
                    "required": [
                        "id",
                        "criterion_id",
                        "severity",
                        "message",
                        "recommendation",
                        "evidence",
                        "box",
                    ],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["summary", "criteria", "mood", "findings"],
        "additionalProperties": False,
    }


def visual_quality_enabled(value: str | None = None) -> bool:
    normalized = value if value is not None else os.environ.get(VISUAL_QUALITY_ENV, "0")
    normalized = normalized.strip().lower()
    if normalized in {"1", "true", "yes", "on", "enabled"}:
        return True
    if normalized in {"0", "false", "no", "off", "disabled"}:
        return False
    raise ValueError(f"{VISUAL_QUALITY_ENV} must be enabled or disabled")


def create_visual_quality_run_id() -> str:
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
    return f"{timestamp}_{uuid.uuid4().hex[:8]}"


@dataclass(frozen=True)
class VisualQualityCaptureFrame:
    capture_id: str
    label: str
    png: bytes
    seconds: float
    sequence_id: str | None
    frame_index: int | None
    direction: str | None


def _data_url(content: bytes, media_type: str = "image/png") -> str:
    return f"data:{media_type};base64," + base64.b64encode(content).decode("ascii")


def _review_image(capture: VisualQualityCaptureFrame) -> bytes:
    """Bound VLM image tokens while preserving full-resolution evidence on disk."""
    maximum_width = 960 if capture.sequence_id is None else 512
    with Image.open(io.BytesIO(capture.png)) as image:
        converted = image.convert("RGB")
        if converted.width > maximum_width:
            height = max(1, round(converted.height * maximum_width / converted.width))
            converted = converted.resize((maximum_width, height), Image.Resampling.LANCZOS)
        output = io.BytesIO()
        converted.save(output, format="JPEG", quality=85, optimize=True)
        return output.getvalue()


def _strict_json(text: str) -> dict[str, Any]:
    candidate = text.strip()
    if candidate.startswith("```"):
        candidate = re.sub(r"^```(?:json)?\s*|\s*```$", "", candidate, flags=re.IGNORECASE)
    payload = json.loads(candidate)
    if not isinstance(payload, dict):
        raise TypeError("Visual quality response must be one JSON object")
    return cast(dict[str, Any], payload)


class UnityVisualQualityCapture:
    """Capture three timed frames and 28 directional motion frames in one Play Mode run."""

    def __init__(self, editor: Path, timeout_seconds: int) -> None:
        self.editor = editor
        self.timeout_seconds = timeout_seconds

    def capture(self, project_root: Path) -> tuple[list[VisualQualityCaptureFrame], str]:
        temporary = Path(tempfile.mkdtemp(prefix="mainflow-visual-quality-"))
        try:
            capture_directory = temporary / "captures"
            manifest_path = temporary / "capture_manifest.json"
            results_path = temporary / "results.xml"
            log_path = temporary / "capture.log"
            environment = os.environ.copy()
            environment["MAINFLOW_VISUAL_QUALITY_CAPTURE_DIR"] = str(capture_directory)
            environment["MAINFLOW_VISUAL_QUALITY_MANIFEST"] = str(manifest_path)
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
                    VISUAL_QUALITY_CAPTURE_TEST,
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
            if completed.returncode != 0 or not manifest_path.is_file():
                raise RuntimeError(
                    "Unity visual quality capture failed "
                    f"(exit={completed.returncode}); inspect: {log[-4000:]}"
                )
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            records = manifest.get("captures")
            if not isinstance(records, list) or len(records) != 31:
                raise RuntimeError("Visual quality capture must produce exactly 31 frames")
            capture_ids = [
                str(record.get("captureId", "")) for record in records if isinstance(record, dict)
            ]
            expected_capture_ids = {
                "game_3s",
                "game_5s",
                "game_10s",
                *(f"motion_{index:02d}" for index in range(28)),
            }
            if len(capture_ids) != 31 or len(set(capture_ids)) != 31:
                raise RuntimeError("Visual quality capture IDs must be 31 unique values")
            if set(capture_ids) != expected_capture_ids:
                raise RuntimeError("Visual quality capture IDs do not match the required frame set")
            frames: list[VisualQualityCaptureFrame] = []
            for record in records:
                if not isinstance(record, dict):
                    raise TypeError("Visual quality capture manifest entries must be objects")
                capture_id = str(record.get("captureId", ""))
                if not re.fullmatch(r"[a-z0-9_]+", capture_id):
                    raise ValueError(f"Unsafe visual quality capture ID: {capture_id}")
                source = capture_directory / str(record.get("filename", ""))
                if not source.is_file():
                    raise FileNotFoundError(f"Visual quality capture is missing: {source.name}")
                with Image.open(source) as image:
                    output = io.BytesIO()
                    image.convert("RGB").save(output, format="PNG", optimize=True)
                frames.append(
                    VisualQualityCaptureFrame(
                        capture_id=capture_id,
                        label=str(record.get("label", capture_id)),
                        png=output.getvalue(),
                        seconds=float(record.get("seconds", 0.0)),
                        sequence_id=(
                            str(record["sequenceId"]) if record.get("sequenceId") else None
                        ),
                        frame_index=(
                            int(record["frameIndex"])
                            if int(record.get("frameIndex", -1)) >= 0
                            else None
                        ),
                        direction=(str(record["direction"]) if record.get("direction") else None),
                    )
                )
            return frames, log
        finally:
            shutil.rmtree(temporary, ignore_errors=True)


class VisualQualityReviewer:
    """Ask a multimodal provider for rubric ratings grounded in named captures."""

    def review(
        self,
        *,
        captures: list[VisualQualityCaptureFrame],
        request: ParsedRequest,
    ) -> tuple[dict[str, Any], str, str]:
        provider_name = os.environ.get(VISUAL_QUALITY_PROVIDER_ENV, "codex_cli").strip().lower()
        if provider_name in {"codex", "codex_cli", "codex-cli"}:
            return self._review_with_codex(captures=captures, request=request)
        settings = self._settings()
        max_tokens = int(os.environ.get(VISUAL_QUALITY_MAX_TOKENS_ENV, "4096"))
        if not 1024 <= max_tokens <= 8192:
            raise ValueError(f"{VISUAL_QUALITY_MAX_TOKENS_ENV} must be between 1024 and 8192")

        async def call() -> str:
            provider = create_llm_provider(settings)
            content: list[dict[str, Any]] = [{"type": "text", "text": self._prompt(request)}]
            for capture in captures:
                content.extend(
                    [
                        {
                            "type": "text",
                            "text": (
                                f"CAPTURE {capture.capture_id}: {capture.label}; "
                                f"seconds={capture.seconds:.3f}; direction={capture.direction or 'none'}"
                            ),
                        },
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": _data_url(_review_image(capture), "image/jpeg"),
                                "detail": "high" if capture.sequence_id is None else "low",
                            },
                        },
                    ]
                )
            try:
                response = await provider.complete(
                    [LLMConversationMessage(role="user", content=content)],
                    [],
                    system_prompt=(
                        "You are a strict 2D game visual QA evaluator. Use only visible evidence. "
                        "Do not infer hidden gameplay, do not modify files, and return strict JSON."
                    ),
                    temperature=0.0,
                    require_tool=False,
                    max_tokens=max_tokens,
                )
                return response.text
            finally:
                await provider.aclose()

        attempts = int(os.environ.get(VISUAL_QUALITY_RESPONSE_ATTEMPTS_ENV, "2"))
        if not 1 <= attempts <= 3:
            raise ValueError(f"{VISUAL_QUALITY_RESPONSE_ATTEMPTS_ENV} must be between 1 and 3")
        last_error: Exception | None = None
        capture_ids = {capture.capture_id for capture in captures}
        for _ in range(attempts):
            try:
                result = self._validate(_strict_json(asyncio.run(call())), capture_ids)
                return result, settings.provider, settings.model
            except (TypeError, ValueError, json.JSONDecodeError) as error:
                last_error = error
        raise ValueError(
            f"Visual quality review returned invalid JSON after {attempts} attempts: {last_error}"
        )

    def _review_with_codex(
        self,
        *,
        captures: list[VisualQualityCaptureFrame],
        request: ParsedRequest,
    ) -> tuple[dict[str, Any], str, str]:
        settings = CodexHarnessSettings.from_environment()
        configured_model = os.environ.get(CODEX_VISUAL_QUALITY_MODEL_ENV, "").strip()
        if configured_model:
            settings = replace(settings, model=configured_model)
        timeout_seconds = int(os.environ.get(VISUAL_QUALITY_TIMEOUT_ENV, "1200"))
        if not 60 <= timeout_seconds <= 7200:
            raise ValueError(f"{VISUAL_QUALITY_TIMEOUT_ENV} must be between 60 and 7200")

        temporary = Path(tempfile.mkdtemp(prefix="mainflow-codex-visual-quality-"))
        try:
            image_paths: list[Path] = []
            for capture in captures:
                image_path = temporary / f"{capture.capture_id}.jpg"
                image_path.write_bytes(_review_image(capture))
                image_paths.append(image_path)
            result = CodexCliRunner(settings).run(
                project_root=temporary,
                prompt=(
                    self._prompt(request)
                    + "\nThe attached images are ordered exactly like the CAPTURE list below:\n"
                    + "\n".join(
                        f"- {capture.capture_id}: {capture.label}; "
                        f"seconds={capture.seconds:.3f}; direction={capture.direction or 'none'}"
                        for capture in captures
                    )
                ),
                schema=_codex_visual_quality_schema(),
                audit_directory=temporary / "audit",
                sandbox="read-only",
                timeout_seconds=timeout_seconds,
                image_paths=image_paths,
            )
            evaluation = self._validate(
                result.final_response,
                {capture.capture_id for capture in captures},
            )
            return evaluation, "codex_cli", settings.model or "account-default"
        finally:
            shutil.rmtree(temporary, ignore_errors=True)

    @staticmethod
    def _settings() -> LLMSettings:
        provider_name = os.environ.get(VISUAL_QUALITY_PROVIDER_ENV, "local")
        if provider_name.strip().lower() in {"vast", "vastai", "vast.ai", "vllm"}:
            from VastAI.settings import load_vastai_settings

            remote = load_vastai_settings("vlm")
            return LLMSettings(
                provider="vastai",
                model=remote.model,
                api_key=remote.api_key,
                base_url=remote.base_url,
                timeout_seconds=remote.timeout_seconds,
            )
        model = os.environ.get(VISUAL_QUALITY_MODEL_ENV, DEFAULT_VISUAL_QUALITY_MODEL)
        settings = LLMSettings.from_environment(
            node_name="visual_validation",
            provider=provider_name,
            model=model,
        )
        if settings.provider not in {"local", "openai", "vastai"}:
            raise ValueError(
                "Visual quality image inputs require local, OpenAI, or VastAI providers"
            )
        return settings

    @staticmethod
    def _prompt(request: ParsedRequest) -> str:
        rubric = [
            {
                "id": item.criterion_id,
                "category": item.category,
                "name": item.name,
                "weight": item.weight,
                "description": item.description,
            }
            for item in VISUAL_QUALITY_CRITERIA
        ]
        return f"""Evaluate all supplied captures of one Unity game.

REQUEST:
{json.dumps(request, ensure_ascii=False, default=str)}

RUBRIC:
{json.dumps(rubric, ensure_ascii=False)}

Use Likert ratings 1..5. Judge animation continuity from the 28 motion frames, not from one still.
Treat both Unity Tilemap and SpriteRenderer DrawMode.Tiled surfaces as tiled imagery. For SQ03,
check repeated scale, seams, gaps, overlap, stretching, and pixel-density consistency across captures.
For SQ04, compare the relative visual footprint and aspect ratio of player, enemies, collectibles,
terrain, decorations, and UI. Do not infer exact Collider values from pixels alone.
For UQ07 and UQ08, inspect only visible text for clipping, overlap, missing glyphs, readability,
spelling, incomplete or placeholder copy, unintended language mixing, and on-screen contradictions.
Use only supplied capture IDs as evidence. Mood is reference-only and excluded from the total score.
Return exactly one JSON object with this shape:
{{
  "summary": "concise Korean summary",
  "criteria": [
    {{"id": "UQ01", "rating": 3, "reason": "visible evidence", "evidence": ["game_3s"]}}
  ],
  "mood": {{"rating": 3, "reason": "fit to requested mood", "uncertainty": "limits", "evidence": ["game_10s"]}},
  "findings": [
    {{
      "id": "UI-01", "criterion_id": "UQ01", "severity": "low|medium|high",
      "message": "visible problem", "recommendation": "specific improvement",
      "evidence": ["game_3s"],
      "box": {{"capture_id": "game_3s", "x": 0.0, "y": 0.0, "width": 0.2, "height": 0.1}}
    }}
  ]
}}

Return every rubric ID exactly once and at most 10 findings. Set box to null when a location cannot
be identified; otherwise coordinates are normalized 0..1. Do not claim measurements that the
pixels do not prove.
"""

    @staticmethod
    def _validate(payload: dict[str, Any], capture_ids: set[str]) -> dict[str, Any]:
        summary = payload.get("summary")
        criteria = payload.get("criteria")
        mood = payload.get("mood")
        findings = payload.get("findings")
        if not isinstance(summary, str) or not summary.strip():
            raise ValueError("Visual quality summary must be non-empty")
        if not isinstance(criteria, list) or not isinstance(mood, dict):
            raise TypeError("Visual quality response requires criteria and mood")
        if not isinstance(findings, list) or len(findings) > 10:
            raise ValueError("Visual quality response requires at most 10 findings")
        expected_ids = [item.criterion_id for item in VISUAL_QUALITY_CRITERIA]
        returned_ids = [item.get("id") for item in criteria if isinstance(item, dict)]
        if returned_ids != expected_ids:
            raise ValueError("Visual quality criteria must match the rubric order exactly")
        for item in criteria:
            VisualQualityReviewer._validate_rating(item, capture_ids)
        mood_rating = mood.get("rating")
        if mood_rating is not None and (
            isinstance(mood_rating, bool)
            or not isinstance(mood_rating, (int, float))
            or not 1 <= float(mood_rating) <= 5
        ):
            raise ValueError("Mood rating must be 1..5 or null")
        VisualQualityReviewer._validate_evidence(mood.get("evidence"), capture_ids)
        for finding in findings:
            if not isinstance(finding, dict):
                raise TypeError("Visual quality findings must be objects")
            for key in ("id", "message", "recommendation"):
                if not isinstance(finding.get(key), str) or not finding[key].strip():
                    raise ValueError(f"Visual quality finding {key} must be non-empty")
            if finding.get("severity") not in {"low", "medium", "high"}:
                raise ValueError("Visual quality finding severity is invalid")
            if finding.get("criterion_id") not in expected_ids:
                raise ValueError("Visual quality finding criterion ID is invalid")
            VisualQualityReviewer._validate_evidence(finding.get("evidence"), capture_ids)
            box = finding.get("box")
            if box is None:
                continue
            if not isinstance(box, dict) or box.get("capture_id") not in capture_ids:
                raise ValueError("Visual quality finding box has invalid capture")
            for key in ("x", "y", "width", "height"):
                value = box.get(key)
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise TypeError("Visual quality box coordinates must be numeric")
                if not 0 <= float(value) <= 1:
                    raise ValueError("Visual quality box coordinates must be normalized")
            if (
                float(box["x"]) + float(box["width"]) > 1.001
                or float(box["y"]) + float(box["height"]) > 1.001
            ):
                raise ValueError("Visual quality box extends outside the capture")
        return payload

    @staticmethod
    def _validate_rating(item: Any, capture_ids: set[str]) -> None:
        if not isinstance(item, dict):
            raise TypeError("Visual quality criteria must be objects")
        rating = item.get("rating")
        if (
            isinstance(rating, bool)
            or not isinstance(rating, (int, float))
            or not 1 <= float(rating) <= 5
        ):
            raise ValueError("Visual quality criterion rating must be 1..5")
        if not isinstance(item.get("reason"), str) or not item["reason"].strip():
            raise ValueError("Visual quality criterion reason must be non-empty")
        VisualQualityReviewer._validate_evidence(item.get("evidence"), capture_ids)

    @staticmethod
    def _validate_evidence(value: Any, capture_ids: set[str]) -> None:
        if (
            not isinstance(value, list)
            or not value
            or any(item not in capture_ids for item in value)
        ):
            raise ValueError("Visual quality evidence must contain supplied capture IDs")


def snapshot_project_source(project_root: Path) -> dict[str, str]:
    snapshot: dict[str, str] = {}
    for scope in SOURCE_SCOPES:
        root = project_root / scope
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*")):
            if path.is_file():
                relative = path.relative_to(project_root).as_posix()
                snapshot[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
    return snapshot


def compare_source_snapshots(
    before: dict[str, str], after: dict[str, str], project_root: Path
) -> dict[str, Any]:
    before_paths = set(before)
    after_paths = set(after)
    modified = sorted(path for path in before_paths & after_paths if before[path] != after[path])
    added = sorted(after_paths - before_paths)
    removed = sorted(before_paths - after_paths)
    return {
        "changes": {"added": added, "modified": modified, "removed": removed},
        "project": str(project_root),
        "scope": list(SOURCE_SCOPES),
        "unchanged": not (added or modified or removed),
    }


def analyze_visual_quality_findings(evaluation: dict[str, Any]) -> list[dict[str, Any]]:
    """Create permission-free repair handoffs from evidence-grounded VLM findings."""

    categories = {
        "SQ02": "tile_surface",
        "SQ03": "tile_surface",
        "SQ04": "sprite_placement",
        "UQ07": "ui_text",
        "UQ08": "ui_text",
    }
    severity_map = {"low": "warning", "medium": "warning", "high": "error"}
    directives: list[dict[str, Any]] = []
    for index, finding in enumerate(evaluation.get("findings", []), start=1):
        if not isinstance(finding, dict):
            continue
        criterion_id = str(finding.get("criterion_id", "VISUAL"))
        directives.append(
            {
                "directive_id": f"VQ{index:02d}",
                "criterion_id": criterion_id,
                "category": categories.get(criterion_id, "visual_presentation"),
                "severity": severity_map.get(str(finding.get("severity", "low")), "warning"),
                "problem": str(finding.get("message", "")).strip(),
                "required_change": str(finding.get("recommendation", "")).strip(),
                "target_files": [],
                "protected_systems": [
                    "root gameplay Transform",
                    "Collider and Rigidbody geometry",
                    "gameplay state and acceptance thresholds",
                    "validated asset bytes and manifests",
                ],
                "evidence": list(finding.get("evidence", [])),
            }
        )
    return directives


def build_visual_quality_report(
    *,
    run_id: str,
    project_id: str,
    request: ParsedRequest,
    captures: list[VisualQualityCaptureFrame],
    capture_artifacts: dict[str, ArtifactReference],
    evaluation: dict[str, Any],
    provider: str,
    model: str,
    source_integrity: dict[str, Any],
    scope: str = "validated_game",
) -> dict[str, Any]:
    raw_by_id = {item["id"]: item for item in evaluation["criteria"]}
    criteria: list[dict[str, Any]] = []
    categories: dict[str, list[tuple[float, float]]] = {}
    weighted_sum = 0.0
    total_weight = 0.0
    for definition in VISUAL_QUALITY_CRITERIA:
        raw = raw_by_id[definition.criterion_id]
        rating = float(raw["rating"])
        weighted_sum += rating * definition.weight
        total_weight += definition.weight
        categories.setdefault(definition.category, []).append((rating, definition.weight))
        criteria.append(
            {
                "id": definition.criterion_id,
                "category": definition.category,
                "name": definition.name,
                "weight": definition.weight,
                "rating": rating,
                "reason": raw["reason"],
                "evidence": raw["evidence"],
            }
        )
    weighted_likert = weighted_sum / total_weight
    category_scores = {
        category: round(
            ((sum(rating * weight for rating, weight in values) / sum(w for _, w in values)) - 1)
            / 4
            * 100,
            2,
        )
        for category, values in categories.items()
    }
    return {
        "report_version": "1.0.0",
        "status": "completed",
        "scope": scope,
        "run_id": run_id,
        "project_id": project_id,
        "request": dict(request),
        "provider": provider,
        "model": model,
        "score": round((weighted_likert - 1) / 4 * 100, 2),
        "weighted_likert": round(weighted_likert, 3),
        "evaluated_weight_percent": 100.0,
        "category_scores": category_scores,
        "summary": evaluation["summary"],
        "criteria": criteria,
        "mood": evaluation["mood"],
        "findings": evaluation["findings"],
        "repair_directives": analyze_visual_quality_findings(evaluation),
        "captures": [
            {
                "capture_id": capture.capture_id,
                "label": capture.label,
                "artifact": capture_artifacts[capture.capture_id],
                "relative_path": capture_artifacts[capture.capture_id]["relative_path"],
                "seconds": capture.seconds,
                "sequence_id": capture.sequence_id,
                "frame_index": capture.frame_index,
                "direction": capture.direction,
            }
            for capture in captures
        ],
        "source_integrity": source_integrity,
        "limitations": [
            "This is a model assessment, not a user survey or certified accessibility audit.",
            "Static captures do not prove hidden gameplay behavior or input responsiveness.",
            "Scores may vary between repeated VLM evaluations of the same game.",
        ],
    }


def render_visual_quality_html(report: dict[str, Any]) -> str:
    def e(value: Any) -> str:
        return html.escape(str(value), quote=True)

    category_rows = "".join(
        f"<tr><td>{e(category)}</td><td>{score:.2f}</td></tr>"
        for category, score in report["category_scores"].items()
    )
    criterion_rows = "".join(
        "<tr>"
        f"<td>{e(item['name'])}</td><td>{item['weight']:.1f}</td>"
        f"<td>{item['rating']:.0f}</td><td>{e(item['reason'])}<br>"
        f"<small>{e(', '.join(item['evidence']))}</small></td></tr>"
        for item in report["criteria"]
    )
    findings_by_capture: dict[str, list[dict[str, Any]]] = {}
    for finding in report["findings"]:
        box = finding.get("box")
        if isinstance(box, dict):
            findings_by_capture.setdefault(str(box["capture_id"]), []).append(finding)
    gallery = []
    for capture in report["captures"]:
        capture_id = capture["capture_id"]
        boxes = []
        notes = []
        for finding in findings_by_capture.get(capture_id, []):
            box = finding["box"]
            boxes.append(
                f'<span class="box" title="{e(finding["id"])}" '
                f'style="left:{float(box["x"]) * 100:.2f}%;'
                f"top:{float(box['y']) * 100:.2f}%;"
                f"width:{float(box['width']) * 100:.2f}%;"
                f'height:{float(box["height"]) * 100:.2f}%"></span>'
            )
            notes.append(
                f"<p><strong>{e(finding['id'])}</strong>: {e(finding['message'])} — "
                f"{e(finding['recommendation'])}</p>"
            )
        relative = Path(capture["relative_path"])
        src = "captures/" + relative.name
        gallery.append(
            f"<article><h3>{e(capture['label'])}</h3>"
            f"<p>{capture['seconds']:.3f}s · direction={e(capture['direction'] or 'none')}</p>"
            f'<div class="frame"><img src="{e(src)}" alt="{e(capture_id)}">'
            f"{''.join(boxes)}</div>{''.join(notes)}</article>"
        )
    mood = report["mood"]
    mood_rating = "N/A" if mood.get("rating") is None else f"{float(mood['rating']):.0f} / 5"
    integrity = html.escape(
        json.dumps(report["source_integrity"], ensure_ascii=False, indent=2), quote=False
    )
    return f"""<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Visual QA — {e(report["project_id"])}</title>
<style>
body{{font:16px system-ui;margin:2rem auto;max-width:1100px;padding:0 1rem;color:#182239;background:#f4f6fa}}
section,article{{background:white;padding:1rem;margin:1rem 0;border-radius:10px}}
table{{border-collapse:collapse;width:100%}}td,th{{text-align:left;padding:.5rem;border-bottom:1px solid #ddd}}
.gallery{{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:1rem}}
.frame{{position:relative;display:inline-block;width:100%}}.frame img{{width:100%;display:block}}
.box{{position:absolute;border:3px solid #ff1744;box-sizing:border-box;pointer-events:none}}
code,pre{{white-space:pre-wrap;overflow-wrap:anywhere}}small{{color:#506079}}
</style></head><body>
<h1>게임 UI·스프라이트 시각 품질 평가</h1>
<p>{e(report["project_id"])} · {e(report["run_id"])} · scope={e(report.get("scope", "validated_game"))}</p>
<section><h2>Evaluation</h2><p>Model: {e(report["provider"])} / {e(report["model"])}</p>
<p>확장 종합 환산 점수: {report["score"]:.2f} / 100</p>
<p>가중 리커트 평균: {report["weighted_likert"]:.3f} / 5</p>
<table><tr><th>평가 영역</th><th>점수 / 100</th></tr>{category_rows}</table>
<p>{e(report["summary"])}</p>
<table><tr><th>평가 항목</th><th>가중치</th><th>리커트 1–5</th><th>화면 근거</th></tr>
{criterion_rows}</table>
<h3>참고 평가 · 종합점수에서 제외</h3><p>목표 분위기 적합성: {mood_rating}</p>
<p>{e(mood.get("reason", ""))}</p><p>불확실성: {e(mood.get("uncertainty", ""))}</p></section>
<section><h2>적용 범위와 한계</h2><ul>{"".join(f"<li>{e(item)}</li>" for item in report["limitations"])}</ul></section>
<section><h2>Failures and source integrity</h2><pre>{integrity}</pre></section>
<h2>Captures and per-view evidence</h2><div class="gallery">{"".join(gallery)}</div>
</body></html>"""
