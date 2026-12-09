"""Local-only workflow orchestration and secret-safe model configuration."""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Literal, cast, get_args

from pydantic import BaseModel, Field, field_validator, model_validator

from mainflow.contracts import GameGenre, ImageStyle, MoodStyle, Viewpoint
from mainflow.request_compatibility import validate_genre_condition_compatibility
from mainflow.unity_editor_launcher import open_unity_project
from mainflow.webgl_preview import WebGLPreviewBuildError, build_webgl_preview

REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
WORKSPACE_ROOT = Path(os.environ.get("MAINFLOW_WORKSPACE", REPOSITORY_ROOT / "workspace")).resolve()
LOCAL_WEB_STATE_ROOT = WORKSPACE_ROOT / ".localweb"
JOB_ROOT = LOCAL_WEB_STATE_ROOT / "jobs"
SETTINGS_PATH = LOCAL_WEB_STATE_ROOT / "settings.json"
SECRETS_PATH = LOCAL_WEB_STATE_ROOT / "secrets.env"

MAX_UPLOAD_BYTES = 10 * 1024 * 1024
MAX_LOG_LINES = 10_000


def browse_project_directories(path: str | None = None) -> dict[str, Any]:
    """List folders on the local generation server without creating or uploading files."""
    root = Path(path).expanduser().resolve() if path else WORKSPACE_ROOT
    if not root.is_dir():
        raise ValueError("선택한 폴더를 찾을 수 없습니다.")
    children = []
    for child in root.iterdir():
        try:
            if child.is_dir() and not child.name.startswith("."):
                children.append({"name": child.name, "path": str(child.resolve())})
        except OSError:
            continue
    return {
        "path": str(root),
        "parent": str(root.parent) if root.parent != root else None,
        "separator": os.sep,
        "directories": sorted(children, key=lambda item: item["name"].casefold()),
    }


CANCELLED_RETURN_CODE = -2
MODEL_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,199}$")
SAFE_FILENAME_PATTERN = re.compile(r"[^A-Za-z0-9._-]+")
PROJECT_ID_PATTERN = re.compile(r"^\d{8}_\d{2,}$")

LOCAL_TEXT_MODELS = (
    "gemma4-12b-it-qat-q4-0",
    "qwen2.5-coder-7b-q5-k-m",
    "gemma4-e2b-q4",
    "gemma4-e4b",
)
LOCAL_VISION_MODELS = ("qwen3-vl-4b-instruct-q4-k-m",)
LOCAL_IMAGE_MODELS = ("sd-turbo",)


@dataclass(frozen=True)
class ModelRole:
    """One selectable AI responsibility and its runtime environment names."""

    label: str
    description: str
    provider_environment: str
    model_environment: str
    providers: tuple[str, ...] = ("local", "openai", "gemini")
    local_models: tuple[str, ...] = LOCAL_TEXT_MODELS
    default_provider: str = "local"
    default_model: str = "gemma4-12b-it-qat-q4-0"


MODEL_ROLES: dict[str, ModelRole] = {
    "image_asset_generation": ModelRole(
        "게임 이미지 에셋",
        "실제 게임에 적용할 이미지와 스프라이트를 생성합니다.",
        "MAINFLOW_IMAGE_BACKEND",
        "MAINFLOW_IMAGE_ASSET_MODEL",
        providers=("placeholder", "local", "openai"),
        local_models=LOCAL_IMAGE_MODELS,
        default_provider="placeholder",
        default_model="placeholder",
    ),
    "sound_asset_generation": ModelRole(
        "게임 사운드 에셋",
        "실제 게임에 적용할 효과음과 BGM을 생성합니다.",
        "SOUND_PROVIDER",
        "ELEVENLABS_SFX_MODEL",
        providers=("procedural", "elevenlabs"),
        local_models=("procedural",),
        default_provider="procedural",
        default_model="procedural",
    ),
    "condition_feature_analysis": ModelRole(
        "Condition → Feature",
        "사용자 조건을 원자적인 구현 기능으로 분해합니다.",
        "MAINFLOW_CONDITION_FEATURE_PROVIDER",
        "LLM_CONDITION_FEATURE_ANALYSIS_MODEL",
        providers=("codex_cli", "local", "openai", "gemini"),
        default_provider="codex_cli",
        default_model="builder",
    ),
    "genre_feature_enrichment": ModelRole(
        "장르·의존 기능 보강",
        "장르 필수 기능과 요청 기능의 선행 기능을 보강합니다.",
        "MAINFLOW_GENRE_FEATURE_PROVIDER",
        "LLM_GENRE_FEATURE_ENRICHMENT_MODEL",
        providers=("codex_cli", "local", "openai", "gemini"),
        default_provider="codex_cli",
        default_model="builder",
    ),
    "design_v2": ModelRole(
        "게임 설계 문서",
        "게임 설계 문서를 단계별로 생성합니다.",
        "MAINFLOW_DESIGN_V2_PROVIDER",
        "LLM_DESIGN_V2_MODEL",
        providers=("local", "openai", "gemini", "vastai"),
    ),
    "blueprint": ModelRole(
        "Unity Blueprint",
        "씬과 오브젝트 배치 계획을 보강합니다.",
        "MAINFLOW_BLUEPRINT_PROVIDER",
        "LLM_BLUEPRINT_MODEL",
        providers=("local", "openai", "gemini", "vastai"),
    ),
    "feature_code_generation": ModelRole(
        "Feature 코드 생성",
        "기존 모듈에 없는 Unity C# 기능을 생성합니다.",
        "MAINFLOW_FEATURE_PROVIDER",
        "LLM_FEATURE_CODE_GENERATION_MODEL",
        providers=("local", "openai", "gemini", "vastai"),
        default_model="qwen2.5-coder-7b-q5-k-m",
    ),
    "feature_checklist_generation": ModelRole(
        "Feature Checklist",
        "각 Feature의 세부 조건에 따라 10~30개 검증 항목을 생성합니다.",
        "LLM_FEATURE_CHECKLIST_GENERATION_PROVIDER",
        "LLM_FEATURE_CHECKLIST_GENERATION_MODEL",
    ),
    "unity_checklist_test_generation": ModelRole(
        "Unity Test Code",
        "Checklist를 Unity Test Framework 코드로 변환합니다.",
        "LLM_UNITY_CHECKLIST_TEST_GENERATION_PROVIDER",
        "LLM_UNITY_CHECKLIST_TEST_GENERATION_MODEL",
        default_model="qwen2.5-coder-7b-q5-k-m",
    ),
    "project_context_review": ModelRole(
        "프로젝트 통합 검수",
        "조합된 Unity 프로젝트 전체 문맥을 검수합니다.",
        "LLM_PROJECT_CONTEXT_REVIEW_PROVIDER",
        "LLM_PROJECT_CONTEXT_REVIEW_MODEL",
        providers=("local", "openai", "vastai"),
        default_model="qwen2.5-coder-7b-q5-k-m",
    ),
    "feature_checklist_repair": ModelRole(
        "기능 실패 수정",
        "실패한 기능 테스트의 원인을 분석하고 코드를 수정합니다.",
        "LLM_FEATURE_CHECKLIST_REPAIR_PROVIDER",
        "LLM_FEATURE_CHECKLIST_REPAIR_MODEL",
        providers=("local", "openai", "vastai"),
        default_model="qwen2.5-coder-7b-q5-k-m",
    ),
    "game_quality_validator": ModelRole(
        "최종 게임 품질 검수",
        "하드 검증 이후 독립적인 품질 검수를 수행합니다.",
        "LLM_GAME_QUALITY_VALIDATOR_PROVIDER",
        "LLM_GAME_QUALITY_VALIDATOR_MODEL",
        providers=("local", "openai", "vastai"),
        default_model="qwen2.5-coder-7b-q5-k-m",
    ),
    "visual_validation": ModelRole(
        "플레이 화면 평가(VLM)",
        "Unity 캡처를 시각 체크리스트와 사용자 요청에 따라 평가합니다.",
        "LLM_VISUAL_VALIDATION_PROVIDER",
        "LLM_VISUAL_VALIDATION_MODEL",
        providers=("codex_cli", "local", "openai", "vastai"),
        local_models=LOCAL_VISION_MODELS,
        default_provider="codex_cli",
        default_model="builder",
    ),
    "visual_target_image": ModelRole(
        "Legacy 검증용 목표 이미지",
        "Legacy 비교 모드에서만 목표 이미지를 생성합니다.",
        "LLM_VISUAL_TARGET_IMAGE_PROVIDER",
        "LLM_VISUAL_TARGET_IMAGE_MODEL",
        providers=("openai", "local", "vastai"),
        local_models=LOCAL_IMAGE_MODELS,
        default_model="sd-turbo",
    ),
}

HIDDEN_MODEL_ROLES = frozenset({"visual_target_image"})

SECRET_ENVIRONMENTS = {
    "openai": "OPENAI_API_KEY",
    "gemini": "GEMINI_API_KEY",
    "vastai": "VASTAI_INFERENCE_API_KEY",
    "elevenlabs": "ELEVENLABS_API_KEY",
}


class RoleSelection(BaseModel):
    provider: str
    model: str = Field(min_length=1, max_length=200)

    @field_validator("provider")
    @classmethod
    def normalize_provider(cls, value: str) -> str:
        return value.strip().lower()

    @field_validator("model")
    @classmethod
    def validate_model(cls, value: str) -> str:
        normalized = value.strip()
        if not MODEL_PATTERN.fullmatch(normalized):
            raise ValueError("model contains unsupported characters")
        return normalized


class ModelSettingsUpdate(BaseModel):
    roles: dict[str, RoleSelection]
    api_keys: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_roles(self) -> ModelSettingsUpdate:
        required_roles = set(MODEL_ROLES) - HIDDEN_MODEL_ROLES
        missing = sorted(required_roles - set(self.roles))
        extra = sorted(set(self.roles) - set(MODEL_ROLES))
        if missing or extra:
            raise ValueError(f"roles mismatch; missing={missing}, extra={extra}")
        for role_name, selection in self.roles.items():
            definition = MODEL_ROLES[role_name]
            if selection.provider not in definition.providers:
                raise ValueError(f"{role_name} does not support provider {selection.provider!r}")
            if selection.provider == "local" and selection.model not in definition.local_models:
                raise ValueError(f"{role_name} does not support local model {selection.model!r}")
        for provider, key in self.api_keys.items():
            if provider not in SECRET_ENVIRONMENTS:
                raise ValueError(f"unsupported API key provider: {provider}")
            if "\n" in key or "\r" in key:
                raise ValueError("API keys cannot contain line breaks")
        return self


class UploadedImage(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    media_type: Literal["image/png", "image/jpeg"]
    data_base64: str = Field(min_length=4)


class GenerationOptions(BaseModel):
    """Independent switches for one Generate run."""

    image: bool = True
    sound: bool = True
    feature_validation: bool = True
    feature_validation_retries: int = Field(default=10, ge=0, le=10)
    visual_validation: bool = True
    visual_repair_rounds: int = Field(default=3, ge=1, le=3)


class GenerationRequest(BaseModel):
    mobile_request_id: str | None = Field(
        default=None,
        pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$",
    )
    mode: Literal["generate", "test-generate", "fast-track"]
    game_builder: Literal["pipeline", "codex_cli", "claude_code"] = "pipeline"
    agent_model: str | None = Field(
        default=None,
        min_length=1,
        max_length=100,
        pattern=r"^[A-Za-z0-9._:-]+$",
    )
    agent_reasoning_effort: Literal["low", "medium", "high", "xhigh", "max"] | None = None
    agent_fast_mode: bool = False
    feature_checklist_count: Literal[10, 20, 30, 40, 50] = 10
    options: GenerationOptions | None = None
    image_style: str
    mood_style: str
    genre: str
    viewpoint: str
    condition: str = Field(min_length=1, max_length=4000)
    custom_image: UploadedImage | None = None
    output_directory: str | None = Field(default=None, max_length=1024)

    @model_validator(mode="after")
    def validate_contract_values(self) -> GenerationRequest:
        allowed_values = {
            "image_style": set(get_args(ImageStyle)),
            "mood_style": set(get_args(MoodStyle)),
            "genre": set(get_args(GameGenre)),
            "viewpoint": set(get_args(Viewpoint)),
        }
        for field_name, allowed in allowed_values.items():
            value = cast(str, getattr(self, field_name))
            if value not in allowed:
                raise ValueError(f"unsupported {field_name}: {value}")
        self.condition = self.condition.strip()
        if not self.condition:
            raise ValueError("condition must not be empty")
        validate_genre_condition_compatibility(self.genre, self.condition)
        if self.image_style == "Custom" and self.custom_image is None:
            raise ValueError("Custom image style requires a PNG/JPG reference")
        if self.options is not None and self.game_builder == "pipeline":
            raise ValueError("Checklist 기반 Generate에는 Codex CLI 또는 Claude Code가 필요합니다")
        if self.game_builder == "pipeline":
            self.agent_model = None
            self.agent_reasoning_effort = None
            self.agent_fast_mode = False
        else:
            default_models = {"codex_cli": "gpt-5.6-luna", "claude_code": "sonnet"}
            self.agent_model = self.agent_model or default_models[self.game_builder]
            self.agent_reasoning_effort = self.agent_reasoning_effort or "medium"
            if self.game_builder == "claude_code" and self.agent_fast_mode:
                raise ValueError("Fast mode is only supported by the Codex CLI harness")
        return self


class FeatureRejectRequest(BaseModel):
    """One short user instruction applied only to the next Feature analysis."""

    feedback: str = Field(min_length=1, max_length=300)

    @field_validator("feedback")
    @classmethod
    def normalize_feedback(cls, value: str) -> str:
        normalized = " ".join(value.split())
        if not normalized:
            raise ValueError("Feature 재분석 요청을 한마디로 입력하세요.")
        return normalized


class ProjectRevisionRequest(BaseModel):
    message: str = Field(default="", max_length=8000)
    image: UploadedImage | None = None

    @model_validator(mode="after")
    def require_content(self) -> ProjectRevisionRequest:
        if not self.message.strip() and self.image is None:
            raise ValueError("추가 요청 내용이나 이미지를 선택하세요.")
        return self


class ProjectConversationUpdate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    draft: dict[str, Any] = Field(default_factory=dict)


@dataclass
class WorkflowJob:
    job_id: str
    mode: str
    request_file: Path
    job_root: Path
    game_builder: str = "pipeline"
    agent_model: str | None = None
    agent_reasoning_effort: str | None = None
    agent_fast_mode: bool = False
    feature_checklist_count: int = 10
    generation_options: dict[str, Any] | None = None
    output_directory: str | None = None
    revision_status: str = "idle"
    active_revision_id: str | None = None
    revision_lock: threading.Lock = field(default_factory=threading.Lock)
    project_source_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    revision_messages: list[dict[str, Any]] = field(default_factory=list)
    log_offset: int = 0
    suggested_project_name: str = ""
    status: str = "analyzing_features"
    stage: str = "condition_feature_analysis"
    logs: list[str] = field(default_factory=list)
    features: list[dict[str, Any]] = field(default_factory=list)
    feature_revision: int = 0
    feature_revision_feedback: list[str] = field(default_factory=list)
    preview_project_id: str | None = None
    project_id: str | None = None
    error: str | None = None
    cancel_requested: bool = False
    preview_status: str = "unavailable"
    preview_url: str | None = None
    preview_error: str | None = None
    validation_warning: str | None = None
    preview_cancel_requested: bool = False
    preview_progress_percent: int = 0
    preview_progress_label: str = "Preview 대기"
    preview_started_at: float | None = field(default=None, repr=False)
    process: subprocess.Popen[str] | None = None
    progress_percent: int = 2
    progress_label: str = "Feature 분석 준비"
    progress_started_at: float = field(default_factory=time.monotonic, repr=False)
    approval_wait_started_at: float | None = field(default=None, repr=False)
    approval_wait_seconds: float = 0
    processing_finished_seconds: float | None = None
    lock: threading.RLock = field(default_factory=threading.RLock, repr=False)

    def processing_seconds(self) -> float:
        if self.processing_finished_seconds is not None:
            return self.processing_finished_seconds
        now = time.monotonic()
        waiting = (
            now - self.approval_wait_started_at if self.approval_wait_started_at is not None else 0
        )
        elapsed = max(0, now - self.progress_started_at - self.approval_wait_seconds - waiting)
        if self.status in {"completed", "failed", "cancelled"}:
            self.processing_finished_seconds = elapsed
        return elapsed

    def resume_after_approval(self) -> None:
        if self.approval_wait_started_at is not None:
            self.approval_wait_seconds += time.monotonic() - self.approval_wait_started_at
            self.approval_wait_started_at = None

    def append_log(self, value: str) -> None:
        line = value.rstrip("\r\n")
        if not line:
            return
        with self.lock:
            self.logs.append(line)
            self._update_progress(line)
            self._update_preview_progress(line)
            if len(self.logs) > MAX_LOG_LINES:
                dropped = len(self.logs) - MAX_LOG_LINES
                self.log_offset += dropped
                del self.logs[:dropped]
            with (self.job_root / "workflow.log").open("a", encoding="utf-8") as file:
                file.write(line + "\n")
            if self.project_id and PROJECT_ID_PATTERN.fullmatch(self.project_id):
                project = WORKSPACE_ROOT / self.project_id / "game" / "unity_project"
                if (project / "ProjectSettings" / "ProjectVersion.txt").is_file():
                    history = project / ".mainflow" / "workflow.log"
                    history.parent.mkdir(parents=True, exist_ok=True)
                    if history.is_file():
                        with history.open("a", encoding="utf-8") as file:
                            file.write(line + "\n")
                    else:
                        shutil.copyfile(self.job_root / "workflow.log", history)
            self.persist_state()

    def persist_state(self) -> None:
        """Keep enough metadata to reopen terminal jobs after a server restart."""
        with self.lock:
            payload = {
                name: getattr(self, name)
                for name in (
                    "mode",
                    "game_builder",
                    "agent_model",
                    "agent_reasoning_effort",
                    "agent_fast_mode",
                    "feature_checklist_count",
                    "generation_options",
                    "output_directory",
                    "status",
                    "stage",
                    "project_id",
                    "preview_project_id",
                    "error",
                    "preview_status",
                    "preview_url",
                    "preview_error",
                    "revision_status",
                    "revision_messages",
                    "features",
                    "feature_revision",
                    "suggested_project_name",
                    "progress_percent",
                    "progress_label",
                )
            }
            payload["elapsed_seconds"] = self.processing_seconds()
            _atomic_write_json(self.job_root / "job_state.json", payload)
            if self.project_id and PROJECT_ID_PATTERN.fullmatch(self.project_id):
                project = WORKSPACE_ROOT / self.project_id / "game" / "unity_project"
                if (project / "ProjectSettings" / "ProjectVersion.txt").is_file():
                    metadata_file = project / ".mainflow" / "conversation.json"
                    history = metadata_file.parent / "workflow.log"
                    if not history.is_file() and (self.job_root / "workflow.log").is_file():
                        history.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copyfile(self.job_root / "workflow.log", history)
                    try:
                        previous = json.loads(metadata_file.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        previous = {}
                    try:
                        original_request = json.loads(self.request_file.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        original_request = {}
                    custom_image = original_request.get("custom_image_path")
                    if isinstance(custom_image, str):
                        source = Path(custom_image).resolve()
                        if source.is_file() and source.is_relative_to(self.job_root.resolve()):
                            attachment = metadata_file.parent / "attachments" / source.name
                            attachment.parent.mkdir(parents=True, exist_ok=True)
                            if not attachment.is_file():
                                shutil.copyfile(source, attachment)
                            original_request["custom_image_path"] = (
                                f".mainflow/attachments/{source.name}"
                            )
                    _atomic_write_json(
                        metadata_file,
                        {
                            **previous,
                            "schema_version": 1,
                            "job_id": self.job_id,
                            "request": original_request,
                            "state": payload,
                            "feature_revision_feedback": self.feature_revision_feedback,
                        },
                    )

    def _update_progress(self, line: str) -> None:
        milestones = (
            ("게임 생성 파이프라인이 완료", 100, "게임 생성 완료"),
            ("독립 Validator AI", 98, "최종 품질 평가"),
            ("최종 에셋과 Unity 실행 증거", 96, "최종 요구사항 검증"),
            ("목표 화면과 Unity 캡처", 92, "시각 품질 검증"),
            ("Unity 화면을 캡처해 시각 체크리스트", 92, "시각 품질 검증"),
            ("실제 이미지 백엔드가 없어 목표 이미지", 92, "시각 검증 정리"),
            ("검증을 통과한 이미지/사운드", 88, "에셋 적용"),
            ("사운드 에셋을 검증", 84, "사운드 검증"),
            ("이미지 에셋을 검증", 82, "이미지 검증"),
            ("에셋 검증서를 생성", 78, "에셋 검증 기준 생성"),
            ("사운드 에셋", 74, "사운드 생성"),
            ("임시 에셋을 사용해", 72, "게임 구조 검증"),
            ("이미지 에셋을 생성", 68, "이미지 생성"),
            ("Unity 컴파일·Play Mode", 58, "Unity 컴파일·실행 검증"),
            ("[AGENT][finalize]", 55, "Agent 구현 결과 정리"),
            ("[AGENT][validate]", 52, "Agent 자체 검토"),
            ("[AGENT][edit]", 47, "Unity 코드 작성·수정"),
            ("[AGENT][plan]", 42, "구현 계획 수립"),
            ("[AGENT][context]", 36, "Unity 프로젝트 문맥 분석"),
            ("설치된 Codex CLI", 30, "Codex CLI 구현"),
            ("설치된 Claude Code", 30, "Claude Code 구현"),
            ("콘텐츠 변형 시드", 27, "게임 구성 구체화"),
            ("게임 로직을 설계", 24, "게임 로직 설계"),
            ("Feature 구성을 승인", 18, "게임 생성 준비"),
            ("Feature 분석이 끝났", 15, "Feature 승인 대기"),
            ("Feature 분석을 시작", 3, "Feature 분석"),
        )
        for marker, percent, label in milestones:
            if marker in line:
                if percent >= self.progress_percent:
                    self.progress_percent = percent
                    self.progress_label = label
                return

    def _update_preview_progress(self, line: str) -> None:
        if self.preview_status != "building":
            return
        milestones = (
            ("Preview 플레이 준비가 끝났", 100, "Preview 준비 완료"),
            ("Preview 빌드가 완료", 98, "WebGL 게시"),
            ("UNITY_WEBGL_PREVIEW_OK", 96, "WebGL 게시"),
            ("Postprocess built player", 92, "WebGL 게시"),
            ("Build Finished, Result", 90, "WebGL 게시"),
            ("emcc", 78, "WebAssembly 링크"),
            ("Link_WebGL_wasm", 78, "WebAssembly 링크"),
            ("C_WebGL_wasm", 52, "WebAssembly 컴파일"),
            ("il2cppOutput", 45, "WebAssembly 컴파일"),
            ("UnityLinker", 32, "스크립트 변환"),
            ("WEBGL_PREVIEW_STAGE:script_conversion", 20, "스크립트 변환"),
            ("Unity ", 8, "Unity WebGL 빌드 준비"),
        )
        for marker, percent, label in milestones:
            if marker in line and percent >= self.preview_progress_percent:
                self.preview_progress_percent = percent
                self.preview_progress_label = label
                return

    def snapshot(self, detail_feature_ids: set[str] | None = None) -> dict[str, Any]:
        with self.lock:
            if self.project_id is None:
                checklist_report = self.job_root / "checklist_project_id.txt"
                if checklist_report.is_file():
                    candidate = checklist_report.read_text(encoding="utf-8").strip()
                    if PROJECT_ID_PATTERN.fullmatch(candidate):
                        self.project_id = candidate
            if self.project_id is None:
                discovered_project_id = _project_id_from_unity_report(
                    self.job_root / "unity_project_path.txt"
                )
                if discovered_project_id is not None:
                    self.project_id = discovered_project_id
            feature_cards = _feature_dashboard(self, detail_feature_ids=detail_feature_ids)
            feature_validation_complete = bool(feature_cards) and all(
                card["status"] in {"passed", "skipped"} for card in feature_cards
            )
            elapsed = int(self.processing_seconds())
            if self.status in {"completed", "failed", "cancelled"}:
                estimated_total = elapsed
            elif self.status == "awaiting_confirmation":
                estimated_total = None
            elif self.status == "analyzing_features":
                estimated_total = max(60, int(elapsed / max(self.progress_percent / 15, 0.05)))
            else:
                projected = int(elapsed / max(self.progress_percent / 100, 0.05))
                estimated_total = max(1200, elapsed + 60, projected)
            source_sync_status = "none"
            source_sync_error = None
            if self.project_id and self.revision_status == "completed":
                imported_marker = (
                    LOCAL_WEB_STATE_ROOT / "imported_sources" / f"{self.project_id}.json"
                )
                if imported_marker.is_file():
                    # The shared workspace cannot attest that host publication finished.
                    source_sync_status = "unverified"
            return {
                "job_id": self.job_id,
                "suggested_project_name": self.suggested_project_name,
                "project_available": bool(self.project_id)
                and (
                    WORKSPACE_ROOT
                    / str(self.project_id)
                    / "game/unity_project/ProjectSettings/ProjectVersion.txt"
                ).is_file(),
                "output_directory": self.output_directory,
                "revision_status": self.revision_status,
                "source_sync_status": source_sync_status,
                "source_sync_error": source_sync_error,
                "revision_messages": list(self.revision_messages),
                "mode": self.mode,
                "game_builder": self.game_builder,
                "agent_model": self.agent_model,
                "agent_reasoning_effort": self.agent_reasoning_effort,
                "agent_fast_mode": self.agent_fast_mode,
                "feature_checklist_count": self.feature_checklist_count,
                "generation_options": self.generation_options,
                "status": self.status,
                "stage": self.stage,
                "features": list(self.features),
                "feature_cards": feature_cards,
                "feature_validation_complete": feature_validation_complete,
                "feature_revision": self.feature_revision,
                "feature_revision_feedback": list(self.feature_revision_feedback),
                "preview_project_id": self.preview_project_id,
                "project_id": self.project_id,
                "error": self.error,
                "cancel_requested": self.cancel_requested,
                "preview_status": self.preview_status,
                "preview_stale": bool(self.project_id)
                and self.preview_status == "ready"
                and _preview_is_stale(str(self.project_id)),
                "preview_url": self.preview_url,
                "preview_error": self.preview_error,
                "validation_warning": self.validation_warning,
                "preview_progress_percent": self.preview_progress_percent,
                "preview_progress_label": self.preview_progress_label,
                "preview_elapsed_seconds": (
                    max(0, int(time.monotonic() - self.preview_started_at))
                    if self.preview_started_at is not None
                    else 0
                ),
                "preview_estimated_total_seconds": (
                    max(
                        360,
                        int(
                            max(0, time.monotonic() - self.preview_started_at)
                            / max(self.preview_progress_percent / 100, 0.05)
                        ),
                    )
                    if self.preview_started_at is not None and self.preview_status == "building"
                    else None
                ),
                "logs": list(self.logs),
                "log_offset": self.log_offset,
                "progress_percent": self.progress_percent,
                "progress_label": self.progress_label,
                "elapsed_seconds": elapsed,
                "estimated_total_seconds": estimated_total,
            }


class LocalWebSettingsStore:
    """Persist non-secret choices separately from ignored environment secrets."""

    def __init__(self) -> None:
        LOCAL_WEB_STATE_ROOT.mkdir(parents=True, exist_ok=True)

    def load_roles(self) -> dict[str, RoleSelection]:
        defaults = {
            name: RoleSelection(
                provider=definition.default_provider,
                model=definition.default_model,
            )
            for name, definition in MODEL_ROLES.items()
        }
        if not SETTINGS_PATH.is_file():
            return defaults
        try:
            payload = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
            raw_roles = payload.get("roles", {})
            for name, raw in raw_roles.items():
                if name in MODEL_ROLES:
                    selection = RoleSelection.model_validate(raw)
                    definition = MODEL_ROLES[name]
                    if selection.provider in definition.providers:
                        defaults[name] = selection
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            return defaults
        return defaults

    def save(self, update: ModelSettingsUpdate) -> None:
        existing_secrets = self.load_secrets()
        supplied_secrets = {
            SECRET_ENVIRONMENTS[provider]: value.strip()
            for provider, value in update.api_keys.items()
            if value.strip()
        }
        available_secrets = {
            **{name: value for name, value in os.environ.items() if value},
            **existing_secrets,
            **supplied_secrets,
        }
        for role_name, selection in update.roles.items():
            required_key = SECRET_ENVIRONMENTS.get(selection.provider)
            if required_key is not None and required_key not in available_secrets:
                raise ValueError(
                    f"{MODEL_ROLES[role_name].label}에 {selection.provider}를 사용하려면 "
                    f"{required_key}를 먼저 등록해야 합니다."
                )
        roles = self.load_roles()
        roles.update(update.roles)
        payload = {"roles": {name: value.model_dump() for name, value in roles.items()}}
        _atomic_write_json(SETTINGS_PATH, payload)
        existing_secrets.update(supplied_secrets)
        _write_secrets(existing_secrets)

    def load_secrets(self) -> dict[str, str]:
        if not SECRETS_PATH.is_file():
            return {}
        secrets: dict[str, str] = {}
        for raw_line in SECRETS_PATH.read_text(encoding="utf-8").splitlines():
            if not raw_line or raw_line.lstrip().startswith("#") or "=" not in raw_line:
                continue
            name, encoded = raw_line.split("=", 1)
            if name not in SECRET_ENVIRONMENTS.values():
                continue
            try:
                value = json.loads(encoded)
            except json.JSONDecodeError:
                continue
            if isinstance(value, str) and value:
                secrets[name] = value
        return secrets

    def public_catalog(self) -> dict[str, Any]:
        selections = self.load_roles()
        secrets = self.load_secrets()
        return {
            "roles": [
                {
                    "id": name,
                    "label": definition.label,
                    "description": definition.description,
                    "providers": list(definition.providers),
                    "local_models": list(definition.local_models),
                    "selection": selections[name].model_dump(),
                }
                for name, definition in MODEL_ROLES.items()
            ],
            "api_keys": {
                provider: {
                    "configured": environment_name in secrets
                    or bool(os.environ.get(environment_name, "").strip())
                }
                for provider, environment_name in SECRET_ENVIRONMENTS.items()
            },
        }

    def process_environment(self) -> dict[str, str]:
        environment = os.environ.copy()
        environment.update(self.load_secrets())
        for name, selection in self.load_roles().items():
            definition = MODEL_ROLES[name]
            environment[definition.provider_environment] = selection.provider
            environment[definition.model_environment] = selection.model
            if name == "image_asset_generation":
                image_model_environment = (
                    "MAINFLOW_LOCAL_IMAGE_MODEL"
                    if selection.provider == "local"
                    else "MAINFLOW_OPENAI_IMAGE_MODEL"
                )
                environment[image_model_environment] = selection.model
            elif name == "sound_asset_generation":
                environment["ELEVENLABS_SFX_MODEL"] = (
                    "" if selection.model in {"auto", "procedural"} else selection.model
                )
        target = self.load_roles()["visual_target_image"]
        environment["MAINFLOW_VISUAL_TARGET_AI"] = (
            "sd_turbo" if target.provider == "local" and target.model == "sd-turbo" else ""
        )
        environment["LLM_VISUAL_TARGET_IMAGE_PROVIDER"] = target.provider
        environment["LLM_VISUAL_TARGET_IMAGE_MODEL"] = target.model
        environment["MAINFLOW_WORKSPACE"] = str(WORKSPACE_ROOT)
        environment["PYTHONUNBUFFERED"] = "1"
        return environment


class WorkflowJobManager:
    """Run feature approval and generation as observable child processes."""

    def __init__(self, settings: LocalWebSettingsStore) -> None:
        self.settings = settings
        self.jobs: dict[str, WorkflowJob] = {}
        self.lock = threading.RLock()
        JOB_ROOT.mkdir(parents=True, exist_ok=True)

    def create(self, request: GenerationRequest) -> WorkflowJob:
        if request.output_directory:
            destination = Path(request.output_directory).expanduser()
            if not destination.is_absolute():
                raise ValueError("생성 경로는 서버에서 접근 가능한 절대 경로여야 합니다.")
            destination = destination.resolve()
            if destination.exists() and (not destination.is_dir() or any(destination.iterdir())):
                raise ValueError("생성 경로는 비어 있는 폴더 또는 새 폴더를 지정하세요.")
            request.output_directory = str(destination)
        job_id = uuid.uuid4().hex
        job_root = JOB_ROOT / job_id
        job_root.mkdir(parents=True, exist_ok=False)
        request_payload: dict[str, Any] = {
            "image_style": request.image_style,
            "mood_style": request.mood_style,
            "genre": request.genre,
            "viewpoint": request.viewpoint,
            "condition": request.condition,
        }
        if request.custom_image is not None:
            custom_path = _save_custom_image(job_root, request.custom_image)
            request_payload["custom_image_path"] = str(custom_path)
        request_file = job_root / "request.json"
        _atomic_write_json(request_file, request_payload)
        job = WorkflowJob(
            job_id=job_id,
            mode=request.mode,
            request_file=request_file,
            job_root=job_root,
            game_builder=request.game_builder,
            agent_model=request.agent_model,
            agent_reasoning_effort=request.agent_reasoning_effort,
            agent_fast_mode=request.agent_fast_mode,
            feature_checklist_count=request.feature_checklist_count,
            generation_options=request.options.model_dump()
            if request.options is not None
            else None,
            output_directory=request.output_directory,
        )
        with self.lock:
            self.jobs[job_id] = job
        job.append_log(f"[WEB] 작업 {job_id}의 Feature 분석을 시작합니다.")
        if request.game_builder in {"codex_cli", "claude_code"}:
            builder_label = "Codex CLI" if request.game_builder == "codex_cli" else "Claude Code"
            fast_label = " · Fast" if request.agent_fast_mode else ""
            job.append_log(
                f"[WEB] Agent Harness 설정: {builder_label} · model={request.agent_model} · "
                f"reasoning={request.agent_reasoning_effort}{fast_label}"
            )
        self._start_preview(job)
        return job

    def update_conversation(self, job_id: str, update: ProjectConversationUpdate) -> None:
        job = self.get(job_id)
        with job.lock:
            if not job.project_id:
                return
            project = WORKSPACE_ROOT / job.project_id / "game" / "unity_project"
            if not (project / "ProjectSettings" / "ProjectVersion.txt").is_file():
                return
            metadata_file = project / ".mainflow" / "conversation.json"
            try:
                metadata = json.loads(metadata_file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                metadata = {}
            metadata["name"] = update.name.strip()
            metadata["draft"] = {
                key: value for key, value in update.draft.items() if key != "custom_image"
            }
            _atomic_write_json(metadata_file, metadata)

    def import_project(self, project_id: str) -> dict[str, Any]:
        if not PROJECT_ID_PATTERN.fullmatch(project_id):
            raise ValueError("잘못된 프로젝트 ID입니다.")
        project = WORKSPACE_ROOT / project_id / "game" / "unity_project"
        if not (project / "ProjectSettings" / "ProjectVersion.txt").is_file():
            raise FileNotFoundError("Unity 프로젝트를 찾지 못했습니다.")
        metadata_file = project / ".mainflow" / "conversation.json"
        try:
            metadata = json.loads(metadata_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            metadata = {}
        existing_id = metadata.get("job_id")
        if isinstance(existing_id, str) and re.fullmatch(r"[a-f0-9]{32}", existing_id):
            try:
                existing = self.get(existing_id)
                if existing.project_id == project_id:
                    return {
                        "job": existing.snapshot(),
                        "name": metadata.get("name") or project_id,
                        "draft": metadata.get("draft") or metadata.get("request") or {},
                    }
            except KeyError:
                pass
        # Recover older generated projects whose metadata predates project import.
        for state_file in JOB_ROOT.glob("*/job_state.json"):
            try:
                state = json.loads(state_file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if state.get("project_id") == project_id:
                existing = self.get(state_file.parent.name)
                existing.persist_state()
                return {
                    "job": existing.snapshot(),
                    "name": metadata.get("name") or existing.suggested_project_name or project_id,
                    "draft": metadata.get("draft")
                    or metadata.get("request")
                    or json.loads(existing.request_file.read_text(encoding="utf-8")),
                }
        job_id = uuid.uuid4().hex
        root = JOB_ROOT / job_id
        root.mkdir(parents=True)
        request_file = root / "request.json"
        _atomic_write_json(request_file, metadata.get("request") or {})
        saved = metadata.get("state") or {}
        job = WorkflowJob(job_id, saved.get("mode", "generate"), request_file, root)
        job.project_id = project_id
        job.game_builder = saved.get("game_builder", "codex_cli")
        job.generation_options = saved.get("generation_options")
        job.status = (
            saved.get("status") if saved.get("status") in {"completed", "failed"} else "completed"
        )
        job.stage = saved.get("stage") or "imported_project"
        job.error = saved.get("error")
        job.revision_messages = saved.get("revision_messages") or []
        job.features = saved.get("features") or []
        job.feature_revision = saved.get("feature_revision") or 0
        job.feature_revision_feedback = metadata.get("feature_revision_feedback") or []
        history = project / ".mainflow" / "workflow.log"
        if history.is_file():
            lines = history.read_text(encoding="utf-8", errors="replace").splitlines()
            job.logs = lines[-MAX_LOG_LINES:]
            job.log_offset = max(0, len(lines) - len(job.logs))
            shutil.copyfile(history, root / "workflow.log")
        preview = WORKSPACE_ROOT / project_id / "game" / "webgl" / "index.html"
        if preview.is_file():
            job.preview_status = "ready"
            job.preview_url = f"/preview/{project_id}/"
        with self.lock:
            self.jobs[job_id] = job
        job.append_log("[WEB] 기존 Unity 프로젝트를 불러왔습니다.")
        return {
            "job": job.snapshot(),
            "name": metadata.get("name") or project_id,
            "draft": metadata.get("draft") or metadata.get("request") or {},
        }

    def get(self, job_id: str) -> WorkflowJob:
        with self.lock:
            if job_id in self.jobs:
                return self.jobs[job_id]
            if not re.fullmatch(r"[a-f0-9]{32}", job_id):
                raise KeyError(f"unknown workflow job: {job_id}")
            root = (JOB_ROOT / job_id).resolve()
            if not root.is_relative_to(JOB_ROOT.resolve()) or not (root / "request.json").is_file():
                raise KeyError(f"unknown workflow job: {job_id}")
            state_file = root / "job_state.json"
            try:
                saved = (
                    json.loads(state_file.read_text(encoding="utf-8"))
                    if state_file.is_file()
                    else {}
                )
            except (OSError, ValueError):
                saved = {}
            job = WorkflowJob(job_id, saved.get("mode", "generate"), root / "request.json", root)
            for name in (
                "game_builder",
                "agent_model",
                "agent_reasoning_effort",
                "agent_fast_mode",
                "feature_checklist_count",
                "generation_options",
                "output_directory",
                "status",
                "stage",
                "project_id",
                "preview_project_id",
                "error",
                "preview_status",
                "preview_url",
                "preview_error",
                "revision_status",
                "revision_messages",
                "features",
                "feature_revision",
                "suggested_project_name",
                "progress_percent",
                "progress_label",
            ):
                if name in saved:
                    setattr(job, name, saved[name])
            feedback_file = root / "feature_revision_feedback.json"
            if feedback_file.is_file():
                try:
                    job.feature_revision_feedback = json.loads(
                        feedback_file.read_text(encoding="utf-8")
                    ).get("feedback", [])
                except (OSError, ValueError):
                    pass
            log_file = root / "workflow.log"
            if log_file.is_file():
                all_logs = log_file.read_text(encoding="utf-8", errors="replace").splitlines()
                job.logs = all_logs[-MAX_LOG_LINES:]
                job.log_offset = max(0, len(all_logs) - len(job.logs))
            job.progress_started_at = time.monotonic() - float(saved.get("elapsed_seconds", 0))
            job.processing_finished_seconds = float(saved.get("elapsed_seconds", 0))
            if not saved or job.status not in {"completed", "failed", "cancelled"}:
                job.status = "failed"
                job.stage = "interrupted"
                job.error = "서버 재시작으로 이전 작업이 종료되었습니다. 남아 있는 로그를 확인하고 다시 생성할 수 있습니다."
            if job.preview_status == "building":
                job.preview_status = "failed"
                job.preview_error = "서버 재시작으로 Preview 빌드가 중단되었습니다."
            if job.revision_status == "running":
                job.revision_status = "failed"
                job.revision_messages.append(
                    {"role": "assistant", "content": "서버 재시작으로 수정이 중단되었습니다."}
                )
            self.jobs[job_id] = job
            job.persist_state()
            return job

    def confirm(self, job_id: str) -> WorkflowJob:
        job = self.get(job_id)
        with job.lock:
            if job.status != "awaiting_confirmation":
                raise ValueError("Feature 확인 대기 상태에서만 Confirm할 수 있습니다.")
            job.resume_after_approval()
            job.status = "running"
            job.stage = "workflow"
            job.progress_percent = 18
            job.progress_label = "게임 생성 준비"
        job.append_log("[WEB] Feature 구성을 승인했습니다. 게임 생성 단계를 계속합니다.")
        thread = threading.Thread(target=self._run_generation, args=(job,), daemon=True)
        thread.start()
        return job

    def reject(self, job_id: str, feedback: str) -> WorkflowJob:
        job = self.get(job_id)
        with job.lock:
            if job.status != "awaiting_confirmation":
                raise ValueError("Feature 확인 대기 상태에서만 Reject할 수 있습니다.")
            job.resume_after_approval()
            job.status = "analyzing_features"
            job.stage = "condition_feature_analysis"
            job.feature_revision += 1
            job.feature_revision_feedback.append(feedback)
            job.error = None
            job.cancel_requested = False
            job.progress_percent = 3
            job.progress_label = "Feature 재분석"
            feedback_history = list(job.feature_revision_feedback)
        _atomic_write_json(
            job.job_root / "feature_revision_feedback.json",
            {
                "revision": job.feature_revision,
                "feedback": feedback_history,
            },
        )
        job.append_log(
            "[WEB] Feature 구성을 거절했습니다. 사용자 재분석 요청을 반영해 "
            f"Condition 분석을 다시 실행합니다: {feedback}"
        )
        self._start_preview(job)
        return job

    def cancel(self, job_id: str) -> WorkflowJob:
        job = self.get(job_id)
        with job.lock:
            if job.revision_status == "running":
                job.cancel_requested = True
                process = job.process
                if process is not None:
                    _terminate_process_tree(process)
                job.revision_status = "cancelled"
                job.revision_messages.append(
                    {
                        "role": "assistant",
                        "content": "사용자가 수정을 중단했습니다. 일부 변경은 남아 있을 수 있습니다.",
                    }
                )
                job.append_log("[CHAT] 사용자가 추가 요청 수정을 중단했습니다.")
                return job
            if job.preview_status == "building":
                job.preview_cancel_requested = True
                process = job.process
                cancel_preview = True
            elif job.status in {"completed", "failed"}:
                raise ValueError("이미 종료된 작업은 중단할 수 없습니다.")
            elif job.status == "cancelled":
                return job
            else:
                cancel_preview = False
                job.cancel_requested = True
                job.status = "cancelling"
                job.stage = "cancelling"
                process = job.process
        if cancel_preview:
            job.append_log("[WEBGL] 사용자가 Preview 빌드 중단을 요청했습니다.")
            if process is not None:
                _terminate_process_tree(process)
            with job.lock:
                job.preview_status = "cancelled"
                job.preview_error = None
            return job
        job.append_log("[WEB] 사용자가 작업 중단을 요청했습니다. 자식 프로세스를 정리합니다.")
        if process is not None:
            _terminate_process_tree(process)
        with job.lock:
            job.status = "cancelled"
            job.stage = "cancelled"
            job.error = None
        job.append_log("[WEB] 작업이 중단되었습니다.")
        return job

    def build_webgl(self, job_id: str) -> WorkflowJob:
        """Start or retry the post-generation WebGL Preview build."""

        job = self.get(job_id)
        self._start_webgl_build(job)
        return job

    def _start_webgl_build(self, job: WorkflowJob) -> None:
        with job.lock:
            if job.revision_status == "running":
                raise ValueError("추가 요청 수정이 끝난 뒤 Preview를 빌드하세요.")
            if job.status not in {"completed", "failed"}:
                raise ValueError("게임 생성이 종료된 작업만 WebGL Preview를 빌드할 수 있습니다.")
            if not job.project_id:
                raise ValueError("WebGL Preview를 만들 프로젝트 ID가 없습니다.")
            if job.preview_status == "building":
                raise ValueError("WebGL Preview 빌드가 이미 진행 중입니다.")
            job.preview_status = "building"
            job.preview_url = None
            job.preview_error = None
            job.preview_cancel_requested = False
            job.preview_progress_percent = 3
            job.preview_progress_label = "Preview 빌드 준비"
            job.preview_started_at = time.monotonic()
        if job.status == "failed":
            job.append_log("[WEBGL] 검증에 실패한 진단용 프로젝트의 Preview 빌드를 시작합니다.")
        else:
            job.append_log("[WEBGL] 로컬 플레이용 WebGL Preview 빌드를 시작합니다.")
        thread = threading.Thread(target=self._run_webgl_build, args=(job,), daemon=True)
        thread.start()

    def _run_webgl_build(self, job: WorkflowJob) -> None:
        with job.lock:
            project_id = job.project_id
        assert project_id is not None
        output_root = (WORKSPACE_ROOT / project_id / "game" / "webgl").resolve()
        validation_path = (
            WORKSPACE_ROOT / project_id / "validation" / "webgl_preview_build.json"
        ).resolve()

        def remember_process(process: subprocess.Popen[str] | None) -> None:
            with job.lock:
                job.process = process

        def preview_cancelled() -> bool:
            with job.lock:
                return job.preview_cancel_requested

        try:
            project_root = self._unity_project_root(job.job_id)
            if not job.output_directory:
                _require_within_workspace(project_root)
            _require_within_workspace(output_root)
            result = build_webgl_preview(
                project_root,
                output_root,
                on_log=job.append_log,
                on_process=remember_process,
                is_cancelled=preview_cancelled,
            )
            with job.lock:
                if job.preview_cancel_requested:
                    return
                job.preview_status = "ready"
                job.preview_url = f"/preview/{project_id}/"
                job.preview_error = None
                job.preview_progress_percent = 100
                job.preview_progress_label = "Preview 준비 완료"
            _atomic_write_json(
                validation_path,
                {
                    "status": "passed",
                    "project_id": project_id,
                    "output_root": str(result.output_root),
                    "unity_editor": str(result.editor),
                    "elapsed_seconds": round(result.elapsed_seconds, 3),
                },
            )
            job.append_log("[WEBGL] Preview 플레이 준비가 끝났습니다.")
        except (OSError, ValueError, WebGLPreviewBuildError) as error:
            with job.lock:
                if job.preview_cancel_requested:
                    return
                job.preview_status = "failed"
                job.preview_error = str(error)
                job.preview_progress_label = "Preview 빌드 실패"
            _atomic_write_json(
                validation_path,
                {
                    "status": "failed",
                    "project_id": project_id,
                    "error": str(error),
                },
            )
            job.append_log(f"[WEBGL][ERROR] {error}")

    def open_unity_editor(self, job_id: str) -> dict[str, str]:
        project_root = self._unity_project_root(job_id)
        if _docker_localweb_enabled():
            host_project = _docker_host_project_path(project_root)
            return {
                "status": "host_bridge_required",
                "project_root": str(host_project),
            }
        opened = open_unity_project(project_root)
        if opened is None:
            raise RuntimeError("Unity Editor 경로를 찾지 못했거나 실행에 실패했습니다.")
        self.get(job_id).append_log(f"[WEB] Unity Editor로 프로젝트를 엽니다: {opened}")
        return {"status": "opened", "project_root": str(opened)}

    def open_project_folder(self, job_id: str) -> dict[str, str]:
        project_root = self._unity_project_root(job_id)
        if _docker_localweb_enabled():
            return {
                "status": "host_bridge_required",
                "project_root": str(_docker_host_project_path(project_root)),
            }
        if os.name != "nt":
            raise RuntimeError(
                "파일 위치 열기는 Windows 호스트 또는 Docker LocalWeb에서 지원합니다."
            )
        os.startfile(project_root)  # type: ignore[attr-defined]
        return {"status": "opened", "project_root": str(project_root)}

    def _unity_project_root(self, job_id: str) -> Path:
        job = self.get(job_id)
        with job.lock:
            if job.status not in {"completed", "failed"}:
                raise ValueError("게임 생성이 끝난 뒤 Unity Editor를 열 수 있습니다.")
            project_id = job.project_id
        if project_id is None:
            raise FileNotFoundError("생성된 Unity 프로젝트 ID를 확인할 수 없습니다.")
        project_root = (WORKSPACE_ROOT / project_id / "game" / "unity_project").resolve()
        if (
            job.output_directory
            and (Path(job.output_directory) / "ProjectSettings/ProjectVersion.txt").is_file()
        ):
            return Path(job.output_directory).resolve()
        try:
            project_root.relative_to(WORKSPACE_ROOT.resolve())
        except ValueError as error:
            raise ValueError("Unity 프로젝트 경로가 Workspace 밖을 가리킵니다.") from error
        if not (project_root / "ProjectSettings/ProjectVersion.txt").is_file():
            raise FileNotFoundError("생성된 Unity 프로젝트를 찾을 수 없습니다.")
        return project_root

    def revise(self, job_id: str, message: str, image: UploadedImage | None = None) -> WorkflowJob:
        job = self.get(job_id)
        message = message.strip()
        if not message and image is None:
            raise ValueError("추가 요청 내용이나 이미지를 선택하세요.")
        with job.lock:
            if job.status not in {"completed", "failed"} or job.preview_status == "building":
                raise ValueError("게임 생성과 Preview 빌드가 끝난 뒤 수정할 수 있습니다.")
            if job.game_builder not in {"codex_cli", "claude_code"}:
                raise ValueError(
                    "추가 요청은 Codex 또는 Claude Code로 생성한 프로젝트에서 지원합니다."
                )
            if job.revision_status == "running":
                raise ValueError("이전 추가 요청을 처리하고 있습니다.")
            if (
                job.project_id
                and (
                    LOCAL_WEB_STATE_ROOT / "imported_sources" / f"{job.project_id}.publish.json"
                ).is_file()
            ):
                raise ValueError("이전 수정 결과를 원본 프로젝트에 반영한 뒤 다시 요청해 주세요.")
            root = self._unity_project_root(job_id)
            attachment = _save_revision_image(root, image) if image is not None else None
            job.revision_status = "running"
            revision_id = uuid.uuid4().hex
            job.active_revision_id = revision_id
            job.cancel_requested = False
            user_message: dict[str, Any] = {
                "role": "user",
                "content": message,
                "log_start": job.log_offset + len(job.logs),
            }
            if attachment is not None:
                user_message["attachment"] = attachment
            job.revision_messages.append(user_message)
            job.preview_status = "unavailable"
            job.preview_url = None
            job.persist_state()
        threading.Thread(
            target=self._run_revision, args=(job, root, revision_id), daemon=True
        ).start()
        return job

    def revision_image(self, job_id: str, attachment_id: str) -> tuple[Path, str]:
        if not re.fullmatch(r"[a-f0-9]{32}", attachment_id):
            raise ValueError("잘못된 이미지 ID입니다.")
        job = self.get(job_id)
        with job.lock:
            attachment = next(
                (
                    message["attachment"]
                    for message in job.revision_messages
                    if isinstance(message.get("attachment"), dict)
                    and message["attachment"].get("id") == attachment_id
                ),
                None,
            )
            if attachment is None:
                raise FileNotFoundError("첨부 이미지를 찾을 수 없습니다.")
            media_type = attachment.get("media_type")
            if media_type not in {"image/png", "image/jpeg"}:
                raise ValueError("지원하지 않는 이미지 형식입니다.")
            suffix = ".png" if media_type == "image/png" else ".jpg"
            path = (
                self._unity_project_root(job_id)
                / ".mainflow"
                / "attachments"
                / "revisions"
                / f"{attachment_id}{suffix}"
            )
            if not path.is_file():
                raise FileNotFoundError("첨부 이미지를 찾을 수 없습니다.")
            return path, media_type

    def project_export_file(self, job_id: str, path: str, snapshot: str | None = None) -> Path:
        job = self.get(job_id)
        if snapshot is None and job.revision_status == "running":
            raise ValueError("프로젝트 수정이 끝난 뒤 저장할 수 있습니다.")
        if snapshot is not None:
            if not re.fullmatch(r"[a-f0-9]{32}", snapshot):
                raise ValueError("잘못된 내보내기 ID입니다.")
            root = (job.job_root / "export_snapshots" / snapshot).resolve()
            if (
                not root.is_relative_to((job.job_root / "export_snapshots").resolve())
                or not root.is_dir()
            ):
                raise ValueError("내보내기용 프로젝트를 찾을 수 없습니다.")
        else:
            root = self._unity_project_root(job_id)
        relative = PurePosixPath(path)
        if not relative.parts or relative.parts[0] not in {
            "Assets",
            "Packages",
            "ProjectSettings",
            ".mainflow",
        }:
            raise ValueError("내보낼 수 없는 프로젝트 파일입니다.")
        if relative.is_absolute() or ".." in relative.parts or "\\" in path:
            raise ValueError("잘못된 파일 경로입니다.")
        target = (root / path).resolve()
        if not target.is_relative_to(root) or not target.is_file():
            raise ValueError("프로젝트 파일을 찾을 수 없습니다.")
        return target

    def project_export_manifest(self, job_id: str) -> dict[str, Any]:
        job = self.get(job_id)
        # Keep the source stable while copying, without blocking status polling.
        with job.project_source_lock:
            with job.lock:
                if job.revision_status == "running":
                    raise ValueError("프로젝트 수정이 끝난 뒤 저장할 수 있습니다.")
                root = self._unity_project_root(job_id)
            snapshot = uuid.uuid4().hex
            snapshot_base = (job.job_root / "export_snapshots").resolve()
            snapshot_base.mkdir(parents=True, exist_ok=True)
            for old in snapshot_base.iterdir():
                if (
                    re.fullmatch(r"[a-f0-9]{32}", old.name)
                    and old.is_dir()
                    and old.resolve().is_relative_to(snapshot_base)
                    and time.time() - old.stat().st_mtime > 24 * 3600
                ):
                    shutil.rmtree(old)
            snapshot_root = (snapshot_base / snapshot).resolve()
            snapshot_root.mkdir(parents=True)
            files = []
            try:
                for directory in ("Assets", "Packages", "ProjectSettings", ".mainflow"):
                    if not (root / directory).is_dir():
                        continue
                    for file in (root / directory).rglob("*"):
                        if not file.is_file() or not file.resolve().is_relative_to(root):
                            continue
                        relative = file.relative_to(root)
                        target = snapshot_root / relative
                        target.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copyfile(file, target)
                        files.append(relative.as_posix())
            except Exception:
                shutil.rmtree(snapshot_root)
                raise
            return {"files": sorted(files), "snapshot": snapshot}

    def release_project_export(self, job_id: str, snapshot: str) -> None:
        job = self.get(job_id)
        if not re.fullmatch(r"[a-f0-9]{32}", snapshot):
            raise ValueError("잘못된 내보내기 ID입니다.")
        base = (job.job_root / "export_snapshots").resolve()
        target = (base / snapshot).resolve()
        if not target.is_relative_to(base):
            raise ValueError("잘못된 내보내기 경로입니다.")
        if target.is_dir():
            shutil.rmtree(target)

    def _run_revision(self, job: WorkflowJob, root: Path, revision_id: str | None = None) -> None:
        # A cancelled process must exit before another agent edits the same project.
        with job.revision_lock:
            with job.project_source_lock:
                with job.lock:
                    if revision_id is not None and not self._revision_is_active(job, revision_id):
                        return
                self._run_revision_guarded(job, root, revision_id)

    @staticmethod
    def _revision_is_active(job: WorkflowJob, revision_id: str | None) -> bool:
        return not job.cancel_requested and (
            revision_id is None
            or (job.active_revision_id == revision_id and job.revision_status == "running")
        )

    def _run_revision_guarded(self, job: WorkflowJob, root: Path, revision_id: str | None) -> None:
        try:
            self._run_revision_body(job, root, revision_id)
        except Exception as error:
            with job.lock:
                if not self._revision_is_active(job, revision_id):
                    return
                job.revision_status = "failed"
                job.revision_messages.append({"role": "assistant", "content": str(error)})
                job.append_log(f"[CHAT][ERROR] {error}")

    def _run_revision_body(
        self, job: WorkflowJob, root: Path, revision_id: str | None = None
    ) -> None:
        audit = job.job_root / "revisions" / uuid.uuid4().hex
        audit.mkdir(parents=True)
        request = audit / "request.json"
        _atomic_write_json(
            request,
            {
                "project_root": str(root),
                "builder": job.game_builder,
                "original_request": json.loads(job.request_file.read_text(encoding="utf-8")),
                "failure_evidence": {"error": job.error, "recent_logs": job.logs[-60:]},
                "messages": list(job.revision_messages),
            },
        )
        environment = self.settings.process_environment()
        _configure_game_builder_environment(
            environment,
            job.game_builder,
            model=job.agent_model,
            reasoning_effort=job.agent_reasoning_effort,
            fast_mode=job.agent_fast_mode,
        )
        try:
            with job.lock:
                if not self._revision_is_active(job, revision_id):
                    return
                job.append_log("[CHAT] 기존 Unity 프로젝트 추가 요청을 처리합니다.")
            code = self._stream_process(
                job,
                [sys.executable, "-m", "mainflow.revise_project", str(request)],
                environment,
                revision_id=revision_id,
            )
            if code != 0:
                if not self._revision_is_active(job, revision_id):
                    return
                raise RuntimeError("에이전트 수정에 실패했습니다. 개발 로그를 확인하세요.")
            response = json.loads((audit / "revision_result.json").read_text(encoding="utf-8"))
            if (
                response.get("status") != "completed"
                or response.get("validation_status") != "passed"
            ):
                raise RuntimeError(str(response.get("summary", "수정이 완료되지 않았습니다.")))
            with job.lock:
                if not self._revision_is_active(job, revision_id):
                    return
                job.revision_status = "completed"
                job.revision_messages.append({"role": "assistant", "content": response["summary"]})
                job.append_log(
                    "[CHAT] 추가 요청의 Unity 검증이 완료되었습니다. 원본 프로젝트에 반영합니다."
                )
                if job.project_id:
                    imported_marker = (
                        LOCAL_WEB_STATE_ROOT / "imported_sources" / f"{job.project_id}.json"
                    )
                    if imported_marker.is_file():
                        try:
                            _atomic_write_json(
                                imported_marker.with_name(f"{job.project_id}.publish.json"),
                                {"version": f"{job.job_id}:{len(job.revision_messages)}"},
                            )
                        except OSError as error:
                            job.revision_status = "failed"
                            job.revision_messages.append(
                                {"role": "assistant", "content": f"원본 반영 예약 실패: {error}"}
                            )
                            job.append_log(f"[CHAT][ERROR] 원본 반영 예약 실패: {error}")
        except Exception as error:
            with job.lock:
                if not self._revision_is_active(job, revision_id):
                    return
                job.revision_status = "failed"
                job.revision_messages.append({"role": "assistant", "content": str(error)})
                job.append_log(f"[CHAT][ERROR] {error}")

    def _start_preview(self, job: WorkflowJob) -> None:
        thread = threading.Thread(target=self._run_preview, args=(job,), daemon=True)
        thread.start()

    def _run_preview(self, job: WorkflowJob) -> None:
        preview_path = job.job_root / "feature_preview.json"
        preview_path.unlink(missing_ok=True)
        try:
            request_file = self._feature_preview_request(job)
        except ValueError as error:
            self._fail(job, str(error))
            return
        command = [
            sys.executable,
            "-m",
            "mainflow.preview_features",
            "--request-file",
            str(request_file),
            "--workspace",
            str(WORKSPACE_ROOT),
            "--output-file",
            str(preview_path),
        ]
        environment = self.settings.process_environment()
        _configure_game_builder_environment(
            environment,
            job.game_builder,
            model=job.agent_model,
            reasoning_effort=job.agent_reasoning_effort,
            fast_mode=job.agent_fast_mode,
        )
        return_code = self._stream_process(job, command, environment)
        if _is_cancelled(job):
            return
        if return_code != 0 or not preview_path.is_file():
            self._fail(job, "Condition → Feature 분석 프로세스가 실패했습니다.")
            return
        try:
            payload = json.loads(preview_path.read_text(encoding="utf-8"))
            features = payload["features"]
            if not isinstance(features, list) or not features:
                raise ValueError("feature preview is empty")
            with job.lock:
                job.features = features
                suggested = payload.get("suggested_project_name")
                if isinstance(suggested, str) and suggested.strip():
                    job.suggested_project_name = " ".join(suggested.split())[:50]
                job.preview_project_id = str(payload["project_id"])
                job.status = "awaiting_confirmation"
                job.approval_wait_started_at = time.monotonic()
                job.stage = "feature_confirmation"
            job.append_log(
                f"[WEB] {len(features)}개 Feature 분석이 끝났습니다. Confirm 또는 Reject를 선택하세요."
            )
        except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError) as error:
            self._fail(job, f"Feature 분석 결과를 읽지 못했습니다: {error}")

    @staticmethod
    def _feature_preview_request(job: WorkflowJob) -> Path:
        with job.lock:
            revision = job.feature_revision
            feedback = list(job.feature_revision_feedback)
        if not feedback:
            return job.request_file
        try:
            payload = json.loads(job.request_file.read_text(encoding="utf-8"))
            condition = str(payload["condition"]).strip()
        except (OSError, TypeError, KeyError, json.JSONDecodeError) as error:
            raise ValueError(f"원본 Feature 요청을 읽지 못했습니다: {error}") from error
        payload["condition"] = (
            "Feature 재구성 요청: "
            + " / ".join(reversed(feedback))
            + "\n최신 수정 요청은 원본 Condition보다 우선합니다. "
            "충돌하는 원본 수치와 기능은 적용하지 않습니다." + "\n\n원본 Condition:\n" + condition
        )
        preview_request = job.job_root / f"feature_request_{revision:02d}.json"
        _atomic_write_json(preview_request, payload)
        return preview_request

    def _run_generation(self, job: WorkflowJob) -> None:
        preview_path = job.job_root / "feature_preview.json"
        result_path = job.job_root / "workflow_result.json"
        unity_project_report = job.job_root / "unity_project_path.txt"
        result_path.unlink(missing_ok=True)
        unity_project_report.unlink(missing_ok=True)
        try:
            preview = json.loads(preview_path.read_text(encoding="utf-8"))
            approved_logic_path = Path(preview["logic_analysis_path"]).resolve()
            generation_request_file = self._feature_preview_request(job)
        except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError) as error:
            self._fail(job, f"승인된 Feature 파일을 읽지 못했습니다: {error}")
            return
        environment = self.settings.process_environment()
        environment["MAINFLOW_APPROVED_LOGIC_ANALYSIS"] = str(approved_logic_path)
        environment["MAINFLOW_EARLY_FEATURE_CHECKLISTS"] = "1"
        environment["MAINFLOW_FEATURE_CHECKLIST_TOTAL_ITEMS"] = str(job.feature_checklist_count)
        environment["MAINFLOW_FEATURE_CHECKLIST_PROJECT_REPORT"] = str(
            job.job_root / "checklist_project_id.txt"
        )
        environment["MAINFLOW_UNITY_PROJECT_REPORT_FILE"] = str(unity_project_report)
        environment["MAINFLOW_OPEN_UNITY_EDITOR"] = "0"
        _configure_game_builder_environment(
            environment,
            job.game_builder,
            model=job.agent_model,
            reasoning_effort=job.agent_reasoning_effort,
            fast_mode=job.agent_fast_mode,
        )
        command = [
            sys.executable,
            "-m",
            "mainflow.run_flow",
            "--request-file",
            str(generation_request_file),
            "--workspace",
            str(WORKSPACE_ROOT),
            "--result-file",
            str(result_path),
            "--quiet-result",
        ]
        if job.generation_options is not None:
            options = GenerationOptions.model_validate(job.generation_options)
            command.append("--configurable-generate")
            if not options.image:
                command.append("--skip-image-assets")
            if not options.sound:
                command.append("--skip-sound-assets")
            if not options.feature_validation:
                command.append("--skip-feature-validation")
            command.extend(
                ("--feature-validation-retries", str(options.feature_validation_retries))
            )
            command.extend(("--visual-repair-rounds", str(options.visual_repair_rounds)))
            command.append(
                "--visual-validation" if options.visual_validation else "--skip-visual-validation"
            )
        elif job.mode == "fast-track":
            command.append("--fast-track")
        elif job.mode == "test-generate":
            command.append("--game-test")
        elif environment.get("MAINFLOW_VISUAL_VALIDATION", "0").strip().lower() in {
            "1",
            "true",
            "yes",
            "on",
            "enabled",
        }:
            command.append("--visual-validation")
        else:
            command.append("--skip-visual-validation")
        return_code = self._stream_process(job, command, environment)
        summary = _summarize_workflow_result(result_path, return_code)
        if return_code != 0 and not result_path.is_file():
            checklist_failure = next(
                (
                    line
                    for line in reversed(job.logs)
                    if "FEATURE_CHECKLIST_PREPARATION_FAILED" in line
                ),
                None,
            )
            if checklist_failure:
                summary["failure_stage"] = "feature_checklist_generation"
                summary["error_summary"] = checklist_failure[:900]
        if summary["project_id"] is None:
            summary["project_id"] = _project_id_from_unity_report(unity_project_report)
        with job.lock:
            job.project_id = summary["project_id"]
        if _is_cancelled(job):
            return
        build_verified = summary.get("unity_build_verified", False)
        if return_code != 0 and not build_verified:
            _append_workflow_summary(job, summary)
            self._fail(job, "게임 생성에 실패했습니다. 위의 결과 요약을 확인하세요.")
            return
        if job.output_directory:
            try:
                source = WORKSPACE_ROOT / str(job.project_id) / "game" / "unity_project"
                destination = Path(job.output_directory)
                if destination.exists() and any(destination.iterdir()):
                    raise ValueError("지정 폴더가 더 이상 비어 있지 않습니다.")
                shutil.copytree(
                    source,
                    destination,
                    dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("Library", "Temp", "obj", "Logs"),
                )
                job.append_log(f"[WEB] Unity 프로젝트 저장: {destination}")
            except Exception as error:
                self._fail(job, f"지정 경로에 프로젝트 저장 실패: {error}")
                return
        if _is_cancelled(job):
            return
        if return_code != 0:
            warning = summary.get("error_summary") or "일부 자동 검증을 통과하지 못했습니다."
            job.append_log(f"[RESULT] 검증 참고: {warning}")
            with job.lock:
                job.validation_warning = warning
        _append_workflow_summary(job, {**summary, "status": "passed"})
        with job.lock:
            if job.cancel_requested or job.status in {"cancelling", "cancelled"}:
                return
            job.status = "completed"
            job.stage = "completed"
            job.project_id = summary["project_id"]
        job.append_log("[WEB] 게임 생성 파이프라인이 완료되었습니다.")

    def _stream_process(
        self,
        job: WorkflowJob,
        command: list[str],
        environment: dict[str, str] | None = None,
        *,
        revision_id: str | None = None,
    ) -> int:
        runtime_environment = environment or self.settings.process_environment()
        with job.lock:
            if not self._revision_is_active(job, revision_id):
                return CANCELLED_RETURN_CODE
        process_options: dict[str, Any] = {}
        if os.name == "nt":
            process_options["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            process_options["start_new_session"] = True
        process = subprocess.Popen(
            command,
            cwd=REPOSITORY_ROOT,
            env=runtime_environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            **process_options,
        )
        with job.lock:
            cancel_immediately = not self._revision_is_active(job, revision_id)
            if not cancel_immediately:
                job.process = process
        if cancel_immediately:
            _terminate_process_tree(process)
        assert process.stdout is not None
        for line in process.stdout:
            with job.lock:
                if self._revision_is_active(job, revision_id):
                    job.append_log(line)
        return_code = process.wait()
        with job.lock:
            if job.process is process:
                job.process = None
        return return_code

    @staticmethod
    def _fail(job: WorkflowJob, message: str) -> None:
        with job.lock:
            if job.cancel_requested or job.status == "cancelled":
                return
            job.status = "failed"
            job.stage = "failed"
            job.error = message
        job.append_log(f"[WEB][ERROR] {message}")


def _is_cancelled(job: WorkflowJob) -> bool:
    with job.lock:
        return job.cancel_requested or job.status in {"cancelling", "cancelled"}


def _preview_is_stale(project_id: str) -> bool:
    if not PROJECT_ID_PATTERN.fullmatch(project_id):
        return False
    project_root = WORKSPACE_ROOT / project_id / "game"
    preview = project_root / "webgl" / "index.html"
    unity_generated = project_root / "unity_project" / "Assets" / "GameTemplate" / "Generated"
    request = unity_generated / "GenerationRequest.json"
    scene = project_root / "unity_project" / "Assets" / "Scenes" / "Bootstrap.unity"
    manifest = unity_generated / "AssetBindingManifest.json"
    try:
        if not preview.is_file():
            return False
        if request.is_file():
            return True
        preview_mtime = preview.stat().st_mtime_ns
        return any(
            path.is_file() and path.stat().st_mtime_ns > preview_mtime for path in (scene, manifest)
        )
    except OSError:
        return False


def resolve_webgl_preview_file(project_id: str, asset_path: str = "index.html") -> Path:
    """Resolve one published Preview asset without exposing the rest of Workspace."""

    if not PROJECT_ID_PATTERN.fullmatch(project_id):
        raise ValueError("올바르지 않은 프로젝트 ID입니다.")
    preview_root = (WORKSPACE_ROOT / project_id / "game" / "webgl").resolve()
    _require_within_workspace(preview_root)
    relative = asset_path.strip("/") or "index.html"
    candidate = (preview_root / relative).resolve()
    try:
        candidate.relative_to(preview_root)
    except ValueError as error:
        raise ValueError("Preview 경로가 WebGL 출력 폴더 밖을 가리킵니다.") from error
    if candidate.is_dir():
        candidate = candidate / "index.html"
    if not candidate.is_file():
        raise FileNotFoundError(f"WebGL Preview 파일을 찾을 수 없습니다: {relative}")
    return candidate


def _require_within_workspace(path: Path) -> None:
    try:
        path.resolve().relative_to(WORKSPACE_ROOT.resolve())
    except ValueError as error:
        raise ValueError("경로가 Workspace 밖을 가리킵니다.") from error


def _terminate_process_tree(process: subprocess.Popen[str]) -> None:
    if process.poll() is not None:
        return
    try:
        if os.name == "nt":
            result = subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            if result.returncode != 0 and process.poll() is None:
                process.kill()
        else:
            os.killpg(process.pid, 15)
    except (OSError, subprocess.TimeoutExpired):
        process.kill()


def _save_custom_image(job_root: Path, upload: UploadedImage) -> Path:
    content, suffix = _decode_uploaded_image(upload)
    stem = SAFE_FILENAME_PATTERN.sub("_", Path(upload.name).stem).strip("._") or "custom_style"
    destination = job_root / f"{stem}{suffix}"
    destination.write_bytes(content)
    return destination


def _decode_uploaded_image(upload: UploadedImage) -> tuple[bytes, str]:
    try:
        content = base64.b64decode(upload.data_base64, validate=True)
    except ValueError as error:
        raise ValueError("custom image is not valid base64") from error
    if not content or len(content) > MAX_UPLOAD_BYTES:
        raise ValueError("custom image must be between 1 byte and 10 MiB")
    is_png = content.startswith(b"\x89PNG\r\n\x1a\n")
    is_jpeg = content.startswith(b"\xff\xd8") and content.endswith(b"\xff\xd9")
    if upload.media_type == "image/png" and not is_png:
        raise ValueError("custom image content is not PNG")
    if upload.media_type == "image/jpeg" and not is_jpeg:
        raise ValueError("custom image content is not JPEG")
    return content, ".png" if is_png else ".jpg"


def _save_revision_image(project_root: Path, upload: UploadedImage) -> dict[str, str]:
    content, suffix = _decode_uploaded_image(upload)
    attachment_id = uuid.uuid4().hex
    directory = project_root / ".mainflow" / "attachments" / "revisions"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{attachment_id}{suffix}").write_bytes(content)
    return {"id": attachment_id, "name": upload.name, "media_type": upload.media_type}


def _configure_game_builder_environment(
    environment: dict[str, str],
    game_builder: str,
    *,
    model: str | None = None,
    reasoning_effort: str | None = None,
    fast_mode: bool = False,
) -> None:
    environment["MAINFLOW_GAME_BUILDER"] = game_builder
    if game_builder not in {"codex_cli", "claude_code"}:
        return
    environment["MAINFLOW_DESIGN_V2_PROVIDER"] = "deterministic"
    environment["MAINFLOW_BLUEPRINT_PROVIDER"] = "deterministic"
    environment["MAINFLOW_CODEX_STATIC_CHECKLISTS"] = "1"
    if game_builder == "codex_cli":
        if model:
            environment["MAINFLOW_CODEX_MODEL"] = "" if model == "default" else model
        if reasoning_effort:
            environment["MAINFLOW_CODEX_REASONING_EFFORT"] = reasoning_effort
        if fast_mode:
            environment["MAINFLOW_CODEX_SERVICE_TIER"] = "fast"
        else:
            environment.pop("MAINFLOW_CODEX_SERVICE_TIER", None)
    elif game_builder == "claude_code":
        if model:
            environment["MAINFLOW_CLAUDE_MODEL"] = model
        if reasoning_effort:
            environment["MAINFLOW_CLAUDE_REASONING_EFFORT"] = reasoning_effort


def _atomic_write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def _write_secrets(secrets: dict[str, str]) -> None:
    SECRETS_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary = SECRETS_PATH.with_suffix(".tmp")
    lines = [
        "# LocalWeb server-only secrets. Never sent to workflow State or model prompts.",
        *(f"{name}={json.dumps(value)}" for name, value in sorted(secrets.items())),
        "",
    ]
    temporary.write_text("\n".join(lines), encoding="utf-8")
    os.replace(temporary, SECRETS_PATH)
    try:
        SECRETS_PATH.chmod(0o600)
    except OSError:
        pass


def _summarize_workflow_result(result_path: Path, return_code: int) -> dict[str, Any]:
    """Extract a small user-facing summary from the full machine result and artifacts."""

    summary: dict[str, Any] = {
        "project_id": None,
        "status": "passed" if return_code == 0 else "failed",
        "failure_stage": None,
        "failed_features": [],
        "error_summary": "",
    }
    if not result_path.is_file():
        summary["failure_stage"] = "workflow_process"
        summary["error_summary"] = (
            f"결과 파일이 생성되지 않았습니다. 프로세스 종료 코드: {return_code}"
        )
        return summary
    try:
        payload = json.loads(result_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError, json.JSONDecodeError) as error:
        summary["failure_stage"] = "workflow_result"
        summary["error_summary"] = f"결과 JSON을 읽지 못했습니다: {type(error).__name__}: {error}"
        return summary
    if not isinstance(payload, dict):
        summary["failure_stage"] = "workflow_result"
        summary["error_summary"] = "결과 JSON이 객체 형식이 아닙니다."
        return summary
    summary["mode"] = payload.get("mode")

    project_id = payload.get("project_id")
    if isinstance(project_id, str) and re.fullmatch(r"\d{8}_\d{2,}", project_id):
        summary["project_id"] = project_id

    failure_messages: list[str] = []
    if summary["project_id"] is not None:
        project_root = (WORKSPACE_ROOT / summary["project_id"]).resolve()
        try:
            project_root.relative_to(WORKSPACE_ROOT)
        except ValueError:
            project_root = WORKSPACE_ROOT
        generation_failure = project_root / "validation" / "game_generation_failure.json"
        if generation_failure.is_file():
            try:
                failure_payload = json.loads(generation_failure.read_text(encoding="utf-8"))
                summary["failure_stage"] = str(failure_payload.get("stage") or "design_game_logic")
                message = str(failure_payload.get("message") or "").strip()
                if message:
                    failure_messages.append(message)
            except (OSError, ValueError, TypeError, json.JSONDecodeError, AttributeError):
                pass
        checklist_results = (
            project_root / "validation" / "feature_checklists" / "checked" / "results.json"
        )
        if checklist_results.is_file():
            try:
                checklist_payload = json.loads(checklist_results.read_text(encoding="utf-8"))
                attempts = checklist_payload.get("attempts", [])
                if isinstance(attempts, list) and attempts:
                    failed = attempts[-1].get("failed_features", [])
                    if isinstance(failed, list):
                        summary["failed_features"].extend(str(value) for value in failed)
            except (OSError, ValueError, TypeError, json.JSONDecodeError, AttributeError):
                pass

    game_validation = payload.get("game_validation")
    if (
        not failure_messages
        and isinstance(game_validation, dict)
        and game_validation.get("status") == "failed"
    ):
        summary["failure_stage"] = summary["failure_stage"] or "game_validation"
        failure_messages.extend(_error_messages(game_validation))

    if not failure_messages and (
        summary.get("mode") == "fast-track" or isinstance(payload.get("options"), dict)
    ):
        for target in ("image", "sound"):
            asset_validation = payload.get(f"{target}_validation")
            if isinstance(asset_validation, dict) and asset_validation.get("status") != "passed":
                summary["failure_stage"] = f"{target}_validation"
                failure_messages.extend(_error_messages(asset_validation))
                if not failure_messages:
                    failure_messages.append(f"{target} 에셋 검증을 통과하지 못했습니다.")
                break

    integrated = payload.get("integrated_game")
    if (
        not failure_messages
        and isinstance(integrated, dict)
        and integrated.get("status") == "failed"
    ):
        summary["failure_stage"] = "apply_assets_to_game"
        failure_messages.append("Unity 프로젝트에 선택한 에셋을 적용하지 못했습니다.")

    visual_validation = payload.get("visual_validation")
    if (
        not failure_messages
        and isinstance(visual_validation, dict)
        and visual_validation.get("status") == "failed"
    ):
        summary["failure_stage"] = "visual_validation"
        visual_summary = str(visual_validation.get("summary") or "").strip()
        if visual_summary:
            failure_messages.append(visual_summary)

    final_validation = payload.get("final_validation")
    if summary["project_id"] and isinstance(final_validation, dict):
        project = WORKSPACE_ROOT / summary["project_id"] / "game" / "unity_project"
        checks = final_validation.get("checks", [])
        build_results = (
            [
                check.get("passed")
                for check in checks
                if isinstance(check, dict) and check.get("criterion_id") == "unity.batchmode"
            ]
            if isinstance(checks, list)
            else []
        )
        summary["unity_build_verified"] = bool(
            build_results
            and build_results[-1] is True
            and (project / "ProjectSettings" / "ProjectVersion.txt").is_file()
            and (project / "Assets" / "Scenes" / "Bootstrap.unity").is_file()
        )
    if (
        not failure_messages
        and isinstance(final_validation, dict)
        and final_validation.get("status") != "passed"
    ):
        summary["failure_stage"] = "final_validation"
        failure_messages.extend(_error_messages(final_validation))

    game_validator = payload.get("game_validator_ai")
    if (
        not failure_messages
        and isinstance(game_validator, dict)
        and game_validator.get("status") != "passed"
    ):
        summary["failure_stage"] = "game_quality_validator"
        validator_summary = str(game_validator.get("summary") or "").strip()
        if validator_summary:
            failure_messages.append(validator_summary)

    combined = " | ".join(dict.fromkeys(failure_messages))
    generated_ids = re.findall(r"\bgenerated_feature_\d+\b", combined)
    summary["failed_features"].extend(generated_ids)
    summary["failed_features"] = list(dict.fromkeys(summary["failed_features"]))
    if return_code != 0 and not combined:
        combined = f"파이프라인이 종료 코드 {return_code}로 실패했습니다."
    summary["error_summary"] = _compact_log_text(combined, max_length=900)
    return summary


def _project_id_from_unity_report(report_path: Path) -> str | None:
    if not report_path.is_file():
        return None
    try:
        project_root = Path(report_path.read_text(encoding="utf-8").strip()).resolve()
        relative = project_root.relative_to(WORKSPACE_ROOT.resolve())
    except (OSError, ValueError):
        return None
    if len(relative.parts) != 3 or relative.parts[1:] != ("game", "unity_project"):
        return None
    project_id = relative.parts[0]
    if not re.fullmatch(r"\d{8}_\d{2,}", project_id):
        return None
    if not (project_root / "ProjectSettings/ProjectVersion.txt").is_file():
        return None
    return project_id


def _feature_dashboard(
    job: WorkflowJob, *, detail_feature_ids: set[str] | None = None
) -> list[dict[str, Any]]:
    """Combine approved Features with generated Checklist and Unity test evidence."""

    features = [dict(feature) for feature in job.features]
    if not features:
        return []

    project_id = job.project_id
    generated_by_feature: dict[str, dict[str, Any]] = {}
    attempts: list[dict[str, Any]] = []
    if project_id and PROJECT_ID_PATTERN.fullmatch(project_id):
        project_root = (WORKSPACE_ROOT / project_id).resolve()
        try:
            project_root.relative_to(WORKSPACE_ROOT.resolve())
        except ValueError:
            project_root = WORKSPACE_ROOT / "__invalid_project__"
        generated_payload = _read_json_mapping(
            project_root / "validation" / "feature_checklists" / "generated" / "checklist.json"
        )
        raw_checklists = generated_payload.get("feature_checklists", [])
        if isinstance(raw_checklists, list):
            for item in raw_checklists:
                if isinstance(item, dict) and item.get("feature_id"):
                    generated_by_feature[str(item["feature_id"])] = item
        results_payload = _read_json_mapping(
            project_root / "validation" / "feature_checklists" / "checked" / "results.json"
        )
        raw_attempts = results_payload.get("attempts", [])
        if isinstance(raw_attempts, list):
            attempts = [item for item in raw_attempts if isinstance(item, dict)]

    cards: list[dict[str, Any]] = []
    for feature in features:
        feature_id = str(feature.get("feature_id", ""))
        checklist = generated_by_feature.get(feature_id)
        criteria = (
            checklist.get("criteria", []) if checklist else _fallback_feature_criteria(feature)
        )
        if not isinstance(criteria, list):
            criteria = []
        criterion_ids = {
            str(item.get("criterion_id"))
            for item in criteria
            if isinstance(item, dict) and item.get("criterion_id")
        }
        latest_attempt: dict[str, Any] | None = None
        latest_results: list[dict[str, Any]] = []
        for attempt in reversed(attempts):
            raw_results = attempt.get("results", [])
            if not isinstance(raw_results, list):
                continue
            matching = [
                item
                for item in raw_results
                if isinstance(item, dict) and str(item.get("feature_id")) in criterion_ids
            ]
            if matching:
                latest_attempt = attempt
                latest_results = matching
                break
        result_by_criterion = {str(item.get("feature_id")): item for item in latest_results}
        rendered_criteria: list[dict[str, Any]] = []
        if detail_feature_ids is None or feature_id in detail_feature_ids:
            for criterion in criteria:
                if not isinstance(criterion, dict):
                    continue
                criterion_id = str(criterion.get("criterion_id", ""))
                result = result_by_criterion.get(criterion_id, {})
                rendered_criteria.append(
                    {
                        "criterion_id": criterion_id,
                        "title": str(criterion.get("title", "")),
                        "category": str(criterion.get("category", "")),
                        "setup": str(criterion.get("setup", "")),
                        "action": str(criterion.get("action", "")),
                        "expected": str(criterion.get("expected", "")),
                        "evidence": str(criterion.get("evidence", "")),
                        "status": (
                            "skipped"
                            if job.status == "completed"
                            and job.generation_options is not None
                            and not job.generation_options.get("feature_validation", True)
                            else str(result.get("status", "pending"))
                        ),
                        "message": str(result.get("message", "")),
                    }
                )

        status, activity, checklist_status = _feature_card_state(
            job,
            checklist_exists=bool(criteria),
            criteria_count=len(criteria),
            results=latest_results,
        )
        attempt_number = None
        if latest_attempt is not None:
            try:
                attempt_number = int(latest_attempt.get("attempt", 0)) + 1
            except (TypeError, ValueError):
                attempt_number = 1
        cards.append(
            {
                **feature,
                "status": status,
                "activity": activity,
                "checklist_status": checklist_status,
                "checklist_count": len(criteria),
                "checklist": rendered_criteria,
                "validation_attempt": attempt_number,
            }
        )
    return cards


def _feature_card_state(
    job: WorkflowJob,
    *,
    checklist_exists: bool,
    criteria_count: int,
    results: list[dict[str, Any]],
) -> tuple[str, str, str]:
    if (
        job.status == "completed"
        and job.generation_options is not None
        and not job.generation_options.get("feature_validation", True)
    ):
        return "skipped", "Unity 기능 검증 생략 · 컴파일 확인", "skipped"
    if results:
        statuses = {str(item.get("status", "error")) for item in results}
        all_passed = len(results) == criteria_count and statuses <= {"passed", "skipped"}
        if all_passed:
            return "passed", "Unity 기능 검증 통과", "passed"
        if job.status in {"failed", "cancelled"}:
            return "failed", "Unity 기능 검증 실패", "failed"
        return "retrying", "실패 항목을 수정하고 다시 검증 중", "retrying"
    if job.status == "analyzing_features":
        label = (
            "사용자 피드백을 반영해 Feature 재분석 중"
            if job.feature_revision
            else "Feature 분석 중"
        )
        return "working", label, "pending"
    if job.status == "awaiting_confirmation":
        return "pending", "사용자 승인 대기", "pending"
    if job.status in {"failed", "cancelled"}:
        return "failed", "작업이 완료되기 전에 중단됨", "failed"
    if job.status == "completed":
        return (
            "pending",
            "Unity Feature 검증 결과 없음",
            "ready" if checklist_exists else "not_generated",
        )
    if checklist_exists:
        return "working", "Checklist 작성 완료 · Unity 검증 준비", "ready"
    if job.progress_percent < 24:
        return "working", "승인된 Feature의 Checklist 작성 중", "writing"
    if job.progress_percent >= 58:
        return "working", "Feature Checklist 작성 및 테스트 준비", "writing"
    if job.progress_percent >= 24:
        return "working", "Feature 구현 및 Unity 코드 구성", "pending"
    return "working", "승인된 Feature를 게임 설계에 반영", "pending"


def _fallback_feature_criteria(feature: dict[str, Any]) -> list[dict[str, Any]]:
    checklist = feature.get("checklist")
    if not isinstance(checklist, dict):
        return []
    rendered: list[dict[str, Any]] = []
    sections = (
        ("preconditions", "사전 조건", "structure"),
        ("steps", "검증 절차", "interaction"),
        ("expected_results", "기대 결과", "runtime"),
        ("failure_signals", "실패 신호", "regression"),
    )
    sequence = 0
    for key, title, category in sections:
        values = checklist.get(key, [])
        if not isinstance(values, list):
            continue
        for value in values:
            sequence += 1
            text = str(value)
            rendered.append(
                {
                    "criterion_id": f"SPEC{sequence:02d}",
                    "title": f"{title} · {text}",
                    "category": category,
                    "setup": text if key == "preconditions" else "Feature 실행 환경을 준비한다.",
                    "action": text if key == "steps" else "해당 Feature를 실행한다.",
                    "expected": text if key == "expected_results" else "정의된 결과를 만족한다.",
                    "evidence": text if key == "failure_signals" else "Unity 실행 및 Test 결과",
                }
            )
    return rendered


def _read_json_mapping(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _docker_localweb_enabled() -> bool:
    return os.environ.get("MAINFLOW_DOCKER_LOCALWEB", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _docker_host_project_path(project_root: Path) -> PureWindowsPath:
    relative = project_root.resolve().relative_to(WORKSPACE_ROOT.resolve())
    configured = os.environ.get("MAINFLOW_HOST_WORKSPACE", "").strip()
    if configured:
        host_workspace = PureWindowsPath(configured)
    elif os.name == "nt":
        host_workspace = PureWindowsPath(str(WORKSPACE_ROOT))
    else:
        try:
            mountinfo = Path("/proc/self/mountinfo").read_text(encoding="utf-8")
        except OSError as error:
            raise RuntimeError(
                "Docker 호스트 Workspace 경로를 확인하지 못했습니다. "
                "MAINFLOW_HOST_WORKSPACE를 Windows 경로로 설정하세요."
            ) from error
        host_workspace = _host_workspace_from_mountinfo(mountinfo, WORKSPACE_ROOT)
        if host_workspace is None:
            raise RuntimeError(
                "Docker bind mount의 Windows 경로를 확인하지 못했습니다. "
                "MAINFLOW_HOST_WORKSPACE를 Windows 경로로 설정하세요."
            )
    return host_workspace.joinpath(*relative.parts)


def _host_workspace_from_mountinfo(
    mountinfo: str,
    mount_point: Path,
) -> PureWindowsPath | None:
    expected_mount = mount_point.as_posix()
    for line in mountinfo.splitlines():
        try:
            mount_fields, filesystem_fields = line.split(" - ", 1)
        except ValueError:
            continue
        fields = mount_fields.split()
        if len(fields) < 5 or _unescape_mountinfo(fields[4]) != expected_mount:
            continue
        root = PurePosixPath(_unescape_mountinfo(fields[3]))
        match = re.search(r"(?:^|[,;])path=([^,;]+)", filesystem_fields)
        if match is None:
            continue
        windows_root = PureWindowsPath(match.group(1))
        relative_parts = root.parts[1:] if root.is_absolute() else root.parts
        return windows_root.joinpath(*relative_parts)
    return None


def _unescape_mountinfo(value: str) -> str:
    return (
        value.replace(r"\040", " ")
        .replace(r"\011", "\t")
        .replace(r"\012", "\n")
        .replace(r"\134", "\\")
    )


def _error_messages(validation: dict[str, Any]) -> list[str]:
    messages: list[str] = []
    issues = validation.get("issues", [])
    if not isinstance(issues, list):
        return messages
    for issue in issues:
        if not isinstance(issue, dict) or issue.get("severity") != "error":
            continue
        code = str(issue.get("code") or "UNKNOWN")
        message = str(issue.get("message") or "").strip()
        messages.append(f"{code}: {message}" if message else code)
    return messages


def _compact_log_text(value: str, *, max_length: int) -> str:
    compact = re.sub(r"\s+", " ", value).strip()
    if len(compact) <= max_length:
        return compact
    return compact[: max_length - 1].rstrip() + "…"


def _append_workflow_summary(job: WorkflowJob, summary: dict[str, Any]) -> None:
    project_id = summary.get("project_id") or "확인되지 않음"
    job.append_log("[RESULT] ----------------------------------------")
    job.append_log(f"[RESULT] 프로젝트 ID: {project_id}")
    if summary.get("status") == "passed":
        result = (
            "Fast Track 초안 생성 (Unity 게임 검증 생략)"
            if summary.get("mode") == "fast-track"
            else "성공"
        )
        job.append_log(f"[RESULT] 결과: {result}")
        return
    stage = summary.get("failure_stage") or "확인되지 않음"
    failed_features = summary.get("failed_features") or []
    feature_text = ", ".join(failed_features) if failed_features else "식별되지 않음"
    error_summary = (
        summary.get("error_summary") or "상세 오류를 workflow_result.json에서 확인하세요."
    )
    job.append_log(f"[RESULT] 실패 단계: {stage}")
    job.append_log(f"[RESULT] 실패 Feature: {feature_text}")
    job.append_log(f"[RESULT] 오류 요약: {error_summary}")
