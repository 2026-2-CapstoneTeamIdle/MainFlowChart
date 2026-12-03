"""Unity Test Framework checklist validation and bounded AI repair loop."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, cast

from game_pipeline.dynamic_feature_checklist import (
    GENERATED_TEST_DIRECTORY,
    FeatureChecklist,
    ProjectFeatureChecklist,
    checklist_matches_approved_features,
    create_checklist_generator_from_environment,
    create_unity_test_generator_from_environment,
    load_generated_checklist,
    persist_generated_checklist,
    persist_generated_feature_test,
)
from game_pipeline.gemini_feature_generator import resolve_feature_provider_from_environment
from game_pipeline.pipeline_error_log import append_pipeline_error
from mainflow.contracts import FeatureRequirement, LogicAnalysis
from MCP.llm_config import LLMSettings
from MCP.llm_providers import create_llm_provider
from MCP.llm_types import LLMConversationMessage, LLMProvider

ChecklistStatus = Literal["passed", "failed", "skipped", "error"]


@dataclass(frozen=True)
class ChecklistResult:
    feature_id: str
    feature_name: str
    status: ChecklistStatus
    message: str
    test_name: str
    failure_kind: Literal["game", "test_source", "infrastructure"] = "game"


@dataclass
class FeatureChecklistOutcome:
    status: Literal["passed", "failed", "skipped"]
    attempts: int
    results: list[ChecklistResult] = field(default_factory=list)
    issues: list[dict[str, str]] = field(default_factory=list)
    log: str = ""


@dataclass(frozen=True)
class RepairPlan:
    target_files: tuple[str, ...]
    rationale: str
    required_changes: tuple[str, ...]


FEATURES = {
    "FC01": "8방향 공격",
    "FC02": "8방향 이동",
    "FC03": "자동 공격",
    "FC04": "공격",
    "FC05": "점프",
    "FC06": "성장",
    "FC07": "카드 덱 구성",
    "FC08": "대화 선택",
    "FC09": "타워 배치",
    "FC10": "체력 및 피해",
    "FC11": "옵션",
    "FC12": "아이템 수집",
    "FC13": "타워 업그레이드",
    "FC14": "플레이어 스탯",
    "FC15": "점수 기록",
    "FC16": "게임 타이머",
    "FC17": "저장 및 불러오기",
}


class FeatureChecklistRepairAI:
    """Two-stage, provider-swappable checklist diagnosis and source repair."""

    ALLOWED_SUFFIXES = frozenset({".cs", ".json", ".asset", ".unity"})
    PROTECTED_PREFIXES = (
        "Assets/Tests/",
        "Packages/",
        "ProjectSettings/",
        "Assets/GameTemplate/Editor/RuntimeSmokeValidator.cs",
    )

    def __init__(self, provider: LLMProvider, *, max_files: int = 8) -> None:
        if not 1 <= max_files <= 12:
            raise ValueError("Checklist repair max files must be between 1 and 12")
        self.provider = provider
        self.max_files = max_files

    @classmethod
    def from_environment(cls) -> FeatureChecklistRepairAI:
        configured = os.environ.get("LLM_FEATURE_CHECKLIST_REPAIR_PROVIDER")
        fallback = resolve_feature_provider_from_environment()
        settings = LLMSettings.from_environment(
            node_name="feature_checklist_repair",
            provider=configured or fallback,
        )
        return cls(
            create_llm_provider(settings),
            max_files=int(os.environ.get("MAINFLOW_FEATURE_CHECKLIST_MAX_FILES", "8")),
        )

    def repair(
        self,
        project_root: Path,
        failures: list[ChecklistResult],
        compile_log: str,
    ) -> RepairPlan:
        return asyncio.run(self._repair(project_root, failures, compile_log))

    async def _repair(
        self,
        project_root: Path,
        failures: list[ChecklistResult],
        compile_log: str,
    ) -> RepairPlan:
        try:
            inventory = self._inventory(project_root)
            plan_response = await self.provider.complete(
                [
                    LLMConversationMessage(
                        role="user",
                        content=self._plan_prompt(failures, compile_log, inventory),
                    )
                ],
                [],
                system_prompt=(
                    "You are a Unity 2D debugging lead. Select the smallest source-file set "
                    "that can fix the failed acceptance checks. Never select host tests, package "
                    "manifests, or ProjectSettings. Return strict JSON only."
                ),
                temperature=0.0,
                require_tool=False,
            )
            plan = self._parse_plan(plan_response.text, project_root)
            sources = {
                path: (project_root / path).read_text(encoding="utf-8")
                for path in plan.target_files
            }
            repair_response = await self.provider.complete(
                [
                    LLMConversationMessage(
                        role="user",
                        content=self._repair_prompt(failures, plan, sources),
                    )
                ],
                [],
                system_prompt=(
                    "You repair Unity 2D project source. Preserve public contracts and make only "
                    "the changes required by the failed checklist. Return full replacement files "
                    "as strict JSON; do not use markdown."
                ),
                temperature=0.0,
                require_tool=False,
            )
            replacements = self._parse_replacements(
                repair_response.text,
                allowed_paths=set(plan.target_files),
            )
            for relative_path, content in replacements.items():
                (project_root / relative_path).write_text(content, encoding="utf-8")
            return plan
        finally:
            await self.provider.aclose()

    def _inventory(self, root: Path) -> list[str]:
        paths: list[str] = []
        for path in sorted((root / "Assets").rglob("*")):
            if not path.is_file() or path.suffix.lower() not in self.ALLOWED_SUFFIXES:
                continue
            relative = path.relative_to(root).as_posix()
            if any(relative.startswith(prefix) for prefix in self.PROTECTED_PREFIXES):
                continue
            paths.append(relative)
        return paths[:600]

    @staticmethod
    def _plan_prompt(
        failures: list[ChecklistResult], compile_log: str, inventory: list[str]
    ) -> str:
        failure_payload = [result.__dict__ for result in failures]
        diagnostics = "\n".join(
            line
            for line in compile_log.splitlines()
            if "error CS" in line or "Exception" in line or "FAILED" in line
        )[-5000:]
        return f"""Choose files to fix these Unity feature-checklist failures.

FAILURES:
{json.dumps(failure_payload, ensure_ascii=False, indent=2)}

RECENT_DIAGNOSTICS:
{diagnostics}

EDITABLE_FILE_INVENTORY:
{json.dumps(inventory, ensure_ascii=False)}

Return exactly:
{{
  "target_files": ["Assets/..."],
  "rationale": "why these files own the behavior",
  "required_changes": ["specific behavior change"]
}}
"""

    @staticmethod
    def _repair_prompt(
        failures: list[ChecklistResult], plan: RepairPlan, sources: dict[str, str]
    ) -> str:
        return f"""Repair the selected Unity files so every failed checklist passes.

FAILURES:
{json.dumps([item.__dict__ for item in failures], ensure_ascii=False, indent=2)}

PLAN:
{json.dumps({"target_files": plan.target_files, "rationale": plan.rationale, "required_changes": plan.required_changes}, ensure_ascii=False, indent=2)}

CURRENT_FILES:
{json.dumps(sources, ensure_ascii=False)}

Return exactly one JSON object. Include a full UTF-8 replacement for every changed file:
{{"files": [{{"relative_path": "Assets/...", "content": "complete file text"}}]}}
"""

    def _parse_plan(self, text: str, root: Path) -> RepairPlan:
        payload = self._json_object(text)
        raw_paths = payload.get("target_files")
        rationale = payload.get("rationale")
        raw_changes = payload.get("required_changes")
        if not isinstance(raw_paths, list) or not 1 <= len(raw_paths) <= self.max_files:
            raise ValueError("Repair plan must select a bounded, non-empty target_files list")
        if not isinstance(rationale, str) or not rationale.strip():
            raise ValueError("Repair plan requires a rationale")
        if not isinstance(raw_changes, list) or not raw_changes:
            raise ValueError("Repair plan requires concrete required_changes")
        paths: list[str] = []
        for value in raw_paths:
            if not isinstance(value, str):
                raise TypeError("Repair target paths must be strings")
            relative = Path(value).as_posix().lstrip("/")
            if (
                relative.startswith("../")
                or Path(relative).suffix.lower() not in self.ALLOWED_SUFFIXES
                or any(relative.startswith(prefix) for prefix in self.PROTECTED_PREFIXES)
                or not (root / relative).is_file()
            ):
                raise ValueError(f"Unsafe or missing repair target: {value}")
            if relative not in paths:
                paths.append(relative)
        changes = tuple(str(item).strip() for item in raw_changes if str(item).strip())
        if not changes:
            raise ValueError("Repair plan required_changes are empty")
        return RepairPlan(tuple(paths), rationale.strip(), changes)

    @classmethod
    def _parse_replacements(cls, text: str, *, allowed_paths: set[str]) -> dict[str, str]:
        payload = cls._json_object(text)
        raw_files = payload.get("files")
        if not isinstance(raw_files, list) or not raw_files:
            raise ValueError("Repair response must contain at least one replacement file")
        replacements: dict[str, str] = {}
        for item in raw_files:
            if not isinstance(item, dict):
                raise TypeError("Repair file entries must be objects")
            path = item.get("relative_path")
            content = item.get("content")
            if path not in allowed_paths:
                raise ValueError(f"Repair attempted an unapproved file: {path}")
            if not isinstance(content, str) or not content.strip():
                raise ValueError(f"Repair returned empty content for {path}")
            replacements[cast(str, path)] = content
        return replacements

    @staticmethod
    def _json_object(text: str) -> dict[str, Any]:
        normalized = text.strip()
        if normalized.startswith("```"):
            lines = normalized.splitlines()
            normalized = "\n".join(lines[1:-1])
            if normalized.lstrip().startswith("json"):
                normalized = normalized.lstrip()[4:].lstrip()
        payload = json.loads(normalized)
        if not isinstance(payload, dict):
            raise TypeError("AI response must be a JSON object")
        return payload


def _test_environment_preflight(project_root: Path) -> list[str]:
    """Check the host-owned Unity test fixture before generating dynamic tests."""

    issues: list[str] = []
    manifest = project_root / "Packages" / "manifest.json"
    try:
        dependencies = json.loads(manifest.read_text(encoding="utf-8"))["dependencies"]
        if "com.unity.test-framework" not in dependencies:
            issues.append("Unity Test Framework package is missing")
    except (OSError, ValueError, KeyError, TypeError):
        issues.append("Unity package manifest is invalid")
    if not (project_root / GENERATED_TEST_DIRECTORY).is_dir():
        issues.append("PlayMode test directory is missing")
    return issues


def prioritize_game_failures(
    failures: list[ChecklistResult], max_groups: int = 3
) -> list[ChecklistResult]:
    """Give repair agents a few distinct failing systems, not every cascading assertion."""

    selected: list[ChecklistResult] = []
    groups: dict[str, int] = {}
    for item in failures:
        if item.failure_kind != "game":
            continue
        group = item.feature_id.split("_", 1)[0]
        if group not in groups and len(groups) >= max_groups:
            continue
        if groups.get(group, 0) >= 2:
            continue
        groups[group] = groups.get(group, 0) + 1
        selected.append(item)
    return selected


class FeatureChecklistWorkflow:
    """Run feature PlayMode checks after compile and repair failures at most ten times."""

    TEST_CATEGORY = "FeatureChecklist"
    DYNAMIC_TEST_CATEGORY = "DynamicFeatureChecklist"

    def __init__(
        self,
        *,
        unity_editor: str | Path,
        timeout_seconds: int,
        max_retries: int = 10,
        repair_ai_factory: Any = FeatureChecklistRepairAI.from_environment,
        checklist_generator_factory: Any = create_checklist_generator_from_environment,
        test_generator_factory: Any = create_unity_test_generator_from_environment,
    ) -> None:
        if not 0 <= max_retries <= 10:
            raise ValueError("Feature checklist retries must be between 0 and 10")
        self.editor = Path(unity_editor).resolve()
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries
        self.repair_ai_factory = repair_ai_factory
        self.checklist_generator_factory = checklist_generator_factory
        self.test_generator_factory = test_generator_factory

    def run(
        self,
        *,
        project_root: Path,
        workspace_root: Path,
        source_root: Path,
        compile_validation: Callable[[Path], Any],
        project_id: str | None = None,
        logic_analysis: LogicAnalysis | None = None,
        feature_requirements: list[FeatureRequirement] | None = None,
        excluded_static_feature_ids: set[str] | None = None,
    ) -> FeatureChecklistOutcome:
        self._copy_checklist_sources(
            source_root,
            workspace_root,
            feature_requirements=feature_requirements,
        )
        history: list[dict[str, Any]] = []
        combined_log = ""
        final_results: list[ChecklistResult] = []
        checklist = load_generated_checklist(workspace_root)
        if logic_analysis is not None:
            preflight_issues = _test_environment_preflight(project_root)
            preflight_path = (
                workspace_root / "validation" / "feature_checklists" / "environment_preflight.json"
            )
            preflight_path.parent.mkdir(parents=True, exist_ok=True)
            preflight_path.write_text(
                json.dumps(
                    {"passed": not preflight_issues, "issues": preflight_issues},
                    ensure_ascii=False,
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
            if preflight_issues:
                message = "; ".join(preflight_issues)
                return FeatureChecklistOutcome(
                    "skipped",
                    0,
                    [
                        ChecklistResult(
                            "FRAMEWORK",
                            "Unity Test Framework",
                            "skipped",
                            message,
                            "environment_preflight",
                            "infrastructure",
                        )
                    ],
                    [
                        {
                            "code": "DYNAMIC_TEST_INFRASTRUCTURE_UNAVAILABLE",
                            "severity": "warning",
                            "message": message,
                        }
                    ],
                    message,
                )
            try:
                checklist, generation_log = self._generate_dynamic_tests(
                    project_id=project_id or workspace_root.name,
                    logic_analysis=logic_analysis,
                    project_root=project_root,
                    workspace_root=workspace_root,
                    source_root=source_root,
                    compile_validation=compile_validation,
                )
                combined_log += generation_log
            except Exception as error:  # noqa: BLE001 - persisted workflow boundary
                dynamic_generation_error = f"{type(error).__name__}: {error}"
                generated_test_root = project_root / GENERATED_TEST_DIRECTORY
                if generated_test_root.is_dir():
                    for generated_test in generated_test_root.glob(
                        "GeneratedFeatureChecklist_*.cs*"
                    ):
                        generated_test.unlink(missing_ok=True)
                combined_log += (
                    "\n--- DYNAMIC CHECKLIST FAILURE ---\n"
                    f"{dynamic_generation_error}\n"
                    "Dynamic checklist validation is required; static fallback is disabled.\n"
                )
                append_pipeline_error(
                    "dynamic_feature_checklist",
                    "DYNAMIC_CHECKLIST_FAILED",
                    dynamic_generation_error,
                    project_id=project_id or workspace_root.name,
                )
                print(f"[FLOW] 동적 테스트 코드 검증을 건너뛰고 진단을 보존합니다: {error}")
                failure = ChecklistResult(
                    "DYNAMIC_CHECKLIST",
                    "동적 Feature 체크리스트",
                    "skipped",
                    "동적 테스트 코드 오류로 실행하지 못함: " + dynamic_generation_error,
                    "feature_checklist.dynamic_generation",
                    "test_source",
                )
                history.append(
                    {
                        "attempt": 0,
                        "timestamp": datetime.now(UTC).isoformat(),
                        "phase": "dynamic_generation",
                        "results": [failure.__dict__],
                        "failed_features": [failure.feature_name],
                        "dynamic_generation_error": dynamic_generation_error,
                        "checklist_source": "dynamic_required",
                    }
                )
                self._write_records(workspace_root, history, source_root)
                return FeatureChecklistOutcome(
                    "skipped",
                    1,
                    [failure],
                    [
                        {
                            "code": "DYNAMIC_TEST_SOURCE_UNAVAILABLE",
                            "severity": "warning",
                            "message": dynamic_generation_error,
                        }
                    ],
                    combined_log,
                )
        game_repairs = 0
        test_regenerations = 0
        for attempt in range(self.max_retries + 3):
            results, run_log = self._run_tests(
                project_root,
                checklist,
                excluded_static_feature_ids=excluded_static_feature_ids,
                evidence_root=workspace_root / "validation" / "feature_checklists" / "nunit",
                attempt_index=attempt + 1,
            )
            combined_log += f"\n--- FEATURE CHECKLIST ATTEMPT {attempt} ---\n{run_log}"
            final_results = results
            failures = [item for item in results if item.status in {"failed", "error"}]
            history.append(
                {
                    "attempt": attempt,
                    "timestamp": datetime.now(UTC).isoformat(),
                    "results": [item.__dict__ for item in results],
                    "failed_features": sorted({item.feature_name for item in failures}),
                    "dynamic_generation_error": "",
                    "checklist_source": "static" if checklist is None else "dynamic",
                }
            )
            self._write_records(workspace_root, history, source_root)
            if not failures:
                return FeatureChecklistOutcome("passed", attempt + 1, results, log=combined_log)
            invalid_tests = [item for item in failures if item.failure_kind == "test_source"]
            infrastructure = [item for item in failures if item.failure_kind == "infrastructure"]
            if infrastructure:
                return FeatureChecklistOutcome(
                    "skipped",
                    len(history),
                    [
                        ChecklistResult(
                            item.feature_id,
                            item.feature_name,
                            "skipped",
                            item.message,
                            item.test_name,
                            "infrastructure",
                        )
                        for item in infrastructure
                    ],
                    [
                        {
                            "code": "DYNAMIC_TEST_INFRASTRUCTURE_UNAVAILABLE",
                            "severity": "warning",
                            "message": item.message,
                        }
                        for item in infrastructure
                    ],
                    combined_log,
                )
            if invalid_tests:
                if checklist is None or test_regenerations >= 2:
                    final_results = failures
                    break
                test_regenerations += 1
                try:
                    regeneration_log = self._regenerate_invalid_tests(
                        checklist=checklist,
                        invalid_tests=invalid_tests,
                        project_root=project_root,
                        workspace_root=workspace_root,
                        compile_validation=compile_validation,
                    )
                    combined_log += regeneration_log
                    history[-1]["phase"] = "test_source_regeneration"
                    history[-1]["regenerated_features"] = sorted(
                        {item.feature_id for item in invalid_tests}
                    )
                    self._write_records(workspace_root, history, source_root)
                    continue
                except Exception as error:  # noqa: BLE001 - keep failed test evidence
                    final_results = [
                        *failures,
                        ChecklistResult(
                            "TEST_SOURCE",
                            "동적 테스트 코드",
                            "error",
                            f"{type(error).__name__}: {error}",
                            "feature_checklist.test_regeneration",
                            "test_source",
                        ),
                    ]
                    break
            if game_repairs >= self.max_retries:
                break
            game_repairs += 1

            try:
                repair_ai = self.repair_ai_factory()
                plan = repair_ai.repair(
                    project_root, prioritize_game_failures(failures), combined_log[-12000:]
                )
            except Exception as error:  # noqa: BLE001 - persisted workflow boundary
                history[-1]["repair_error"] = f"{type(error).__name__}: {error}"
                self._write_records(workspace_root, history, source_root)
                final_results = [
                    *failures,
                    ChecklistResult(
                        "AI_REPAIR",
                        "AI 체크리스트 수정",
                        "error",
                        f"{type(error).__name__}: {error}",
                        "feature_checklist_repair",
                    ),
                ]
                break
            history[-1]["repair_plan"] = {
                "target_files": list(plan.target_files),
                "rationale": plan.rationale,
                "required_changes": list(plan.required_changes),
            }
            self._write_records(workspace_root, history, source_root)

            compile_outcome = compile_validation(project_root)
            combined_log += "\n--- POST-REPAIR COMPILE ---\n" + compile_outcome.unity_log
            if compile_outcome.status != "passed":
                compile_failures = [
                    ChecklistResult(
                        "COMPILE",
                        "Unity 컴파일",
                        "error",
                        issue["message"],
                        "unity.batchmode",
                    )
                    for issue in compile_outcome.issues
                    if issue["severity"] == "error"
                ]
                final_results = compile_failures or [
                    ChecklistResult(
                        "COMPILE",
                        "Unity 컴파일",
                        "error",
                        "AI repair introduced a compilation failure.",
                        "unity.batchmode",
                    )
                ]
                history.append(
                    {
                        "attempt": attempt,
                        "phase": "post_repair_compile",
                        "results": [item.__dict__ for item in final_results],
                    }
                )
                self._write_records(workspace_root, history, source_root)

        issues = [
            {
                "code": (
                    "DYNAMIC_TEST_SOURCE_FAILED"
                    if item.failure_kind == "test_source"
                    else "DYNAMIC_TEST_INFRASTRUCTURE_FAILED"
                    if item.failure_kind == "infrastructure"
                    else "FEATURE_CHECKLIST_FAILED"
                ),
                "severity": (
                    "warning" if item.failure_kind in {"test_source", "infrastructure"} else "error"
                ),
                "message": f"{item.feature_id} {item.feature_name}: {item.message}",
            }
            for item in final_results
            if item.status in {"failed", "error"}
        ]
        return FeatureChecklistOutcome(
            "skipped"
            if final_results and all(item.failure_kind == "test_source" for item in final_results)
            else "failed",
            len(history),
            [
                ChecklistResult(
                    item.feature_id,
                    item.feature_name,
                    "skipped" if item.failure_kind == "test_source" else item.status,
                    item.message,
                    item.test_name,
                    item.failure_kind,
                )
                for item in final_results
            ],
            issues,
            combined_log,
        )

    def _regenerate_invalid_tests(
        self,
        *,
        checklist: ProjectFeatureChecklist,
        invalid_tests: list[ChecklistResult],
        project_root: Path,
        workspace_root: Path,
        compile_validation: Callable[[Path], Any],
    ) -> str:
        affected_ids = {item.feature_id for item in invalid_tests}
        affected = [
            feature
            for feature in checklist.feature_checklists
            if any(criterion.criterion_id in affected_ids for criterion in feature.criteria)
        ]
        if not affected:
            raise ValueError("No Feature owns the invalid dynamic test")
        feedback = "\n".join(f"{item.feature_id}: {item.message}" for item in invalid_tests)[-3000:]
        for feature in affected:
            generator = (
                self.test_generator_factory(project_root)
                if self.test_generator_factory is create_unity_test_generator_from_environment
                else self.test_generator_factory()
            )
            source = generator.generate(
                checklist=feature,
                project_root=project_root,
                feedback=feedback,
            )
            persist_generated_feature_test(
                feature,
                workspace_root=workspace_root,
                project_root=project_root,
                source_code=source,
            )
        outcome = compile_validation(project_root)
        if outcome.status != "passed":
            raise RuntimeError(
                "Regenerated Unity tests did not compile: "
                + "; ".join(
                    issue["message"] for issue in outcome.issues if issue["severity"] == "error"
                )
            )
        return (
            "\n--- DYNAMIC TEST SOURCE REGENERATION ---\n"
            + ", ".join(feature.feature_id for feature in affected)
            + "\n"
            + outcome.unity_log
        )

    def _generate_dynamic_tests(
        self,
        *,
        project_id: str,
        logic_analysis: LogicAnalysis,
        project_root: Path,
        workspace_root: Path,
        source_root: Path,
        compile_validation: Callable[[Path], Any],
    ) -> tuple[ProjectFeatureChecklist, str]:
        checklist = load_generated_checklist(workspace_root)
        if not checklist_matches_approved_features(checklist, logic_analysis, project_id):
            generator = (
                self.checklist_generator_factory(project_root)
                if self.checklist_generator_factory is create_checklist_generator_from_environment
                else self.checklist_generator_factory()
            )
            kwargs = {
                "project_id": project_id,
                "logic_analysis": logic_analysis,
                "source_root": source_root,
            }
            if checklist is not None:
                kwargs["existing"] = checklist
            kwargs["on_feature_ready"] = lambda partial: persist_generated_checklist(
                partial, workspace_root=workspace_root
            )
            checklist = generator.generate(**kwargs)
        if not checklist_matches_approved_features(checklist, logic_analysis, project_id):
            raise ValueError("Regenerated Checklist does not cover the approved Features")
        persist_generated_checklist(
            checklist,
            workspace_root=workspace_root,
            project_root=project_root,
        )
        attempts = int(os.environ.get("MAINFLOW_DYNAMIC_TEST_GENERATION_ATTEMPTS", "3"))
        if not 1 <= attempts <= 3:
            raise ValueError("Dynamic Unity test generation attempts must be between 1 and 3")
        log = ""
        diagnostic_root = workspace_root / "validation" / "dynamic_test_generation"

        def save_compile_diagnostics(compile_attempt: int, outcome: Any) -> str:
            attempt_root = diagnostic_root / f"compile_attempt_{compile_attempt}"
            attempt_root.mkdir(parents=True, exist_ok=True)
            for source_path in sorted(
                (project_root / GENERATED_TEST_DIRECTORY).glob("GeneratedFeatureChecklist_*.cs")
            ):
                shutil.copy2(source_path, attempt_root / source_path.name)
            diagnostic_path = attempt_root / "diagnostics.json"
            diagnostic_path.write_text(
                json.dumps(
                    {"issues": outcome.issues, "unity_log": outcome.unity_log},
                    ensure_ascii=False,
                    indent=2,
                    default=str,
                )
                + "\n",
                encoding="utf-8",
            )
            return diagnostic_path.relative_to(workspace_root).as_posix()

        def source_repair_feedback(feature_checklist: FeatureChecklist, diagnostics: str) -> str:
            source_path = project_root / GENERATED_TEST_DIRECTORY / feature_checklist.test_filename
            source_lines = source_path.read_text(encoding="utf-8").splitlines()
            locations = re.findall(
                rf"{re.escape(feature_checklist.test_filename)}\((\d+),(\d+)\)",
                diagnostics,
            )
            if locations:
                line_number = int(locations[0][0])
                first = max(1, line_number - 8)
                last = min(len(source_lines), line_number + 8)
                excerpt = "\n".join(
                    f"{index}: {source_lines[index - 1]}" for index in range(first, last + 1)
                )
            else:
                excerpt = "\n".join(
                    f"{index}: {line}" for index, line in enumerate(source_lines[:20], start=1)
                )
            compiler_lines = [
                line.strip()
                for line in diagnostics.splitlines()
                if re.search(r"\berror CS\d+:", line)
            ]
            compiler_diagnostics = "\n".join(compiler_lines[:8]) or diagnostics[:1200]
            return (
                "Repair the existing generated test, preserving its checklist criteria. "
                "The previous source failed Unity compilation. Correct the compiler error "
                "in the affected test methods.\n"
                f"Compiler diagnostics:\n{compiler_diagnostics}\n"
                f"Existing source near the error:\n{excerpt}"
            )

        feature_count = len(checklist.feature_checklists)
        feature_positions = {
            feature.feature_id: index
            for index, feature in enumerate(checklist.feature_checklists, start=1)
        }

        def generate_feature_test(feature_checklist: FeatureChecklist, feedback: str = "") -> None:
            nonlocal log
            last_error = feedback
            last_feedback = feedback
            last_diagnostic_path = ""
            position = feature_positions[feature_checklist.feature_id]
            label = (
                f"동적 Checklist 테스트 {position}/{feature_count}: "
                f"{feature_checklist.feature_name}"
            )
            for source_attempt in range(1, attempts + 1):
                suffix = (
                    f" (소스 시도 {source_attempt}/{attempts})"
                    if source_attempt > 1 or feedback
                    else ""
                )
                print(f"[FLOW] {label} 생성 중{suffix}", flush=True)
                test_generator = None
                try:
                    test_generator = (
                        self.test_generator_factory(project_root)
                        if self.test_generator_factory
                        is create_unity_test_generator_from_environment
                        else self.test_generator_factory()
                    )
                    source_code = test_generator.generate(
                        checklist=feature_checklist,
                        project_root=project_root,
                        feedback=last_feedback,
                    )
                    persist_generated_feature_test(
                        feature_checklist,
                        workspace_root=workspace_root,
                        project_root=project_root,
                        source_code=source_code,
                    )
                    log += (
                        f"\nGenerated {feature_checklist.feature_id} Unity checklist test "
                        f"on source attempt {source_attempt}.\n"
                    )
                    if source_attempt > 1:
                        append_pipeline_error(
                            f"dynamic_test_generation:{feature_checklist.feature_id}",
                            "DYNAMIC_TEST_GENERATION_RECOVERED",
                            f"recovered on attempt {source_attempt}/{attempts}; "
                            f"previous_error={last_error}",
                            project_id=project_id,
                        )
                    print(f"[FLOW] {label} 생성 완료", flush=True)
                    return
                except Exception as error:  # noqa: BLE001 - bounded regeneration boundary
                    last_error = f"{type(error).__name__}: {error}"
                    last_feedback = last_error
                    print(
                        f"[FLOW] {label} 생성 오류 · 시도 {source_attempt}/{attempts}: {last_error}",
                        flush=True,
                    )
                    response = getattr(test_generator, "last_response", None)
                    if response is not None:
                        diagnostic_dir = (
                            workspace_root
                            / "validation"
                            / "dynamic_test_generation"
                            / re.sub(r"[^A-Za-z0-9_-]+", "_", feature_checklist.feature_id)
                        )
                        try:
                            diagnostic_dir.mkdir(parents=True, exist_ok=True)
                            diagnostic_path = diagnostic_dir / f"attempt_{source_attempt}.json"
                            diagnostic_path.write_text(
                                json.dumps(
                                    {
                                        "error": last_error,
                                        "expected_ids": getattr(
                                            test_generator, "last_expected_ids", []
                                        ),
                                        "response": response,
                                    },
                                    ensure_ascii=False,
                                    indent=2,
                                    default=str,
                                )
                                + "\n",
                                encoding="utf-8",
                            )
                            last_diagnostic_path = diagnostic_path.relative_to(
                                workspace_root
                            ).as_posix()
                            log += f"\nRejected Unity test response: {diagnostic_path}\n"
                        except OSError:
                            log += "\nUnable to save rejected Unity test response.\n"
                        last_feedback += (
                            "\nRejected response excerpt: "
                            + json.dumps(response, ensure_ascii=False, default=str)[:1800]
                        )
                    append_pipeline_error(
                        f"dynamic_test_generation:{feature_checklist.feature_id}",
                        "DYNAMIC_TEST_GENERATION_FAILED",
                        f"attempt={source_attempt}/{attempts}; error={last_error}",
                        project_id=project_id,
                    )
                    log += (
                        f"\n{feature_checklist.feature_id} test source attempt "
                        f"{source_attempt} failed: {last_error}\n"
                    )
            raise RuntimeError(
                f"Unity test generation failed for {feature_checklist.feature_id} after "
                f"{attempts} attempts: {last_error}"
                + (f"; response: {last_diagnostic_path}" if last_diagnostic_path else "")
            )

        for feature_checklist in checklist.feature_checklists:
            generate_feature_test(feature_checklist)

        last_error = ""
        for compile_attempt in range(1, attempts + 1):
            print(
                f"[FLOW] 동적 Checklist 테스트 전체 컴파일 "
                f"{compile_attempt}/{attempts} · {feature_count}개 Feature",
                flush=True,
            )
            compile_outcome = compile_validation(project_root)
            log += f"\n--- DYNAMIC TEST COMPILE {compile_attempt} ---\n" + compile_outcome.unity_log
            if compile_outcome.status == "passed":
                print(
                    f"[FLOW] 동적 Checklist 테스트 전체 컴파일 통과 · "
                    f"{feature_count}/{feature_count}개 Feature",
                    flush=True,
                )
                if compile_attempt > 1:
                    append_pipeline_error(
                        "dynamic_test_compile",
                        "DYNAMIC_TEST_COMPILE_RECOVERED",
                        f"recovered on attempt {compile_attempt}/{attempts}; "
                        f"previous_error={last_error}",
                        project_id=project_id,
                    )
                return checklist, log
            last_error = (
                "; ".join(
                    issue["message"]
                    for issue in compile_outcome.issues
                    if issue["severity"] == "error"
                )
                or "generated Unity tests did not compile"
            )
            append_pipeline_error(
                "dynamic_test_compile",
                "DYNAMIC_TEST_COMPILE_FAILED",
                f"attempt={compile_attempt}/{attempts}; error={last_error}",
                project_id=project_id,
            )
            diagnostic_path = save_compile_diagnostics(compile_attempt, compile_outcome)
            log += f"\nSaved failed Unity test sources and diagnostics: {diagnostic_path}\n"
            if compile_attempt == attempts:
                break
            diagnostics = last_error + "\n" + compile_outcome.unity_log[-8000:]
            affected = [
                item
                for item in checklist.feature_checklists
                if item.test_filename in diagnostics or item.test_class_name in diagnostics
            ]
            if not affected:
                raise RuntimeError(
                    "Cannot attribute Unity test compile failure to a generated Feature test: "
                    + diagnostics[:1000]
                )
            for feature_checklist in affected:
                generate_feature_test(
                    feature_checklist,
                    source_repair_feedback(feature_checklist, diagnostics),
                )

        append_pipeline_error(
            "dynamic_test_compile",
            "DYNAMIC_TEST_COMPILE_UNRECOVERED",
            f"attempts={attempts}; final_error={last_error}",
            project_id=project_id,
        )
        raise RuntimeError(
            f"Dynamic Unity checklist tests failed to compile after {attempts} attempts: "
            f"{last_error}; saved sources: {diagnostic_path}"
        )

    def _run_tests(
        self,
        root: Path,
        checklist: ProjectFeatureChecklist | None = None,
        *,
        excluded_static_feature_ids: set[str] | None = None,
        evidence_root: Path | None = None,
        attempt_index: int = 1,
    ) -> tuple[list[ChecklistResult], str]:
        temporary = Path(tempfile.mkdtemp(prefix="mainflow-feature-tests-"))
        results_path = temporary / "feature-checklists.xml"
        log_path = temporary / "feature-checklists.log"
        try:
            command = [
                str(self.editor),
                "-batchmode",
                "-nographics",
                "-projectPath",
                str(root),
                "-runTests",
                "-testPlatform",
                "PlayMode",
                "-testCategory",
                self.DYNAMIC_TEST_CATEGORY if checklist is not None else self.TEST_CATEGORY,
                "-testResults",
                str(results_path),
                "-logFile",
                str(log_path),
            ]
            completed = subprocess.run(
                command,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.timeout_seconds,
                check=False,
            )
            log = (completed.stdout or "") + (completed.stderr or "")
            if log_path.is_file():
                log += log_path.read_text(encoding="utf-8", errors="replace")
            if not results_path.is_file():
                return (
                    [
                        ChecklistResult(
                            "FRAMEWORK",
                            "Unity Test Framework",
                            "error",
                            f"Unity produced no NUnit result (exit={completed.returncode}).",
                            self.TEST_CATEGORY,
                            "infrastructure",
                        )
                    ],
                    log,
                )
            return self._parse_nunit(results_path, checklist, excluded_static_feature_ids), log
        except (OSError, subprocess.TimeoutExpired) as error:
            return (
                [
                    ChecklistResult(
                        "FRAMEWORK",
                        "Unity Test Framework",
                        "error",
                        str(error),
                        self.TEST_CATEGORY,
                        "infrastructure",
                    )
                ],
                str(error),
            )
        finally:
            if evidence_root is not None:
                evidence_root.mkdir(parents=True, exist_ok=True)
                if results_path.is_file():
                    shutil.copy2(results_path, evidence_root / f"attempt_{attempt_index}.xml")
                if log_path.is_file():
                    shutil.copy2(log_path, evidence_root / f"attempt_{attempt_index}.log")
            shutil.rmtree(temporary, ignore_errors=True)

    @staticmethod
    def _parse_nunit(
        path: Path,
        checklist: ProjectFeatureChecklist | None = None,
        excluded_static_feature_ids: set[str] | None = None,
    ) -> list[ChecklistResult]:
        root = ET.parse(path).getroot()
        results: list[ChecklistResult] = []
        dynamic = (
            {item.criterion_id: item for item in checklist.criteria}
            if checklist is not None
            else {}
        )
        seen_dynamic: set[str] = set()
        for case in root.iter("test-case"):
            full_name = case.attrib.get("fullname") or case.attrib.get("name", "")
            feature_id = next((key for key in [*dynamic, *FEATURES] if key in full_name), None)
            if feature_id is None:
                continue
            if feature_id not in dynamic and feature_id in (excluded_static_feature_ids or set()):
                continue
            result = case.attrib.get("result", "Failed")
            label = case.attrib.get("label", "")
            if result == "Passed":
                status: ChecklistStatus = "passed"
            elif result == "Skipped" or label in {"Ignored", "Explicit"}:
                status = "failed" if feature_id in dynamic else "skipped"
            else:
                status = "failed"
            message_node = case.find("./failure/message")
            if message_node is None:
                message_node = case.find("./reason/message")
            message = (
                message_node.text.strip()
                if message_node is not None and message_node.text
                else result
            )
            failure_kind: Literal["game", "test_source", "infrastructure"] = "game"
            if feature_id in dynamic:
                seen_dynamic.add(feature_id)
                feature_name = dynamic[feature_id].title
                if status == "failed" and result in {"Skipped", "Inconclusive"}:
                    message = "Dynamic checklist test was not executed: " + message
                    failure_kind = "test_source"
            else:
                feature_name = FEATURES[feature_id]
                if result == "Inconclusive":
                    failure_kind = "infrastructure"
            if status == "failed" and re.search(
                r"\b(?:(?:OneTime)?SetUp|(?:OneTime)?TearDown)\s*:", message
            ):
                stack_node = case.find("./failure/stack-trace")
                stack = stack_node.text or "" if stack_node is not None else ""
                if "Assets/GameTemplate/Runtime/" in stack.replace("\\", "/"):
                    failure_kind = "game"
                else:
                    failure_kind = "test_source" if feature_id in dynamic else "infrastructure"
            results.append(
                ChecklistResult(feature_id, feature_name, status, message, full_name, failure_kind)
            )
        for feature_id, criterion in dynamic.items():
            if feature_id not in seen_dynamic:
                results.append(
                    ChecklistResult(
                        feature_id,
                        criterion.title,
                        "error",
                        "Unity NUnit report did not contain this required dynamic checklist test.",
                        feature_id,
                        "test_source",
                    )
                )
        setup_failures = [
            item
            for item in results
            if item.status == "failed" and item.message.startswith("OneTimeSetUp:")
        ]
        if (
            len(setup_failures) > 1
            and len(setup_failures) == len(results)
            and len({item.message for item in setup_failures}) == 1
            and all(item.failure_kind != "game" for item in setup_failures)
        ):
            return [
                ChecklistResult(
                    "FRAMEWORK",
                    "Unity Test Framework",
                    "error",
                    f"Shared OneTimeSetUp failed for {len(setup_failures)} checklist cases: "
                    + setup_failures[0].message
                    + ". Inspect the saved NUnit XML and log for the first setup stack trace.",
                    "FeatureChecklist.OneTimeSetUp",
                    "infrastructure",
                )
            ]
        if not results:
            return [
                ChecklistResult(
                    "FRAMEWORK",
                    "Unity Test Framework",
                    "error",
                    "NUnit report contained no feature checklist tests.",
                    FeatureChecklistWorkflow.TEST_CATEGORY,
                    "infrastructure",
                )
            ]
        return results

    @staticmethod
    def _copy_checklist_sources(
        source_root: Path,
        workspace_root: Path,
        *,
        feature_requirements: list[FeatureRequirement] | None = None,
    ) -> None:
        originals = workspace_root / "validation" / "feature_checklists" / "original"
        originals.mkdir(parents=True, exist_ok=True)
        if source_root.is_dir():
            sources = [*source_root.glob("*Validator Checklist*.docx")]
            sources.extend(source_root.glob("*Validator Checklist*.md"))
            for source in sorted(sources):
                target = originals / source.name
                if not target.exists():
                    shutil.copy2(source, target)
        for feature in feature_requirements or []:
            if feature.get("origin") not in {"genre_inferred", "requirement_dependency"}:
                continue
            checklist = feature.get("checklist")
            if not checklist:
                continue
            safe_name = "".join(
                character if character.isalnum() or character in {"-", "_"} else "_"
                for character in feature["name"]
            ).strip("_")
            target = originals / (
                f"[Generated Validator Checklist] {feature['feature_id']}_{safe_name}.md"
            )
            if not target.exists():
                target.write_text(
                    FeatureChecklistWorkflow._render_generated_checklist(feature),
                    encoding="utf-8",
                )

    @staticmethod
    def _write_records(
        workspace_root: Path,
        history: list[dict[str, Any]],
        source_root: Path,
    ) -> None:
        validation_root = workspace_root / "validation" / "feature_checklists"
        checked_root = validation_root / "checked"
        checked_root.mkdir(parents=True, exist_ok=True)
        (checked_root / "results.json").write_text(
            json.dumps({"attempts": history}, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        originals = validation_root / "original"
        if originals.is_dir():
            latest = history[-1].get("results", []) if history else []
            for source in sorted(originals.glob("*Validator Checklist*.docx")):
                FeatureChecklistWorkflow._write_checked_docx(source, checked_root, latest)
            for source in sorted(originals.glob("*Validator Checklist*.md")):
                FeatureChecklistWorkflow._write_checked_markdown(source, checked_root, latest)
        lines = ["# Feature 검증 기록", ""]
        has_sources = originals.is_dir() and (
            bool(list(originals.glob("*Validator Checklist*.docx")))
            or bool(list(originals.glob("*Validator Checklist*.md")))
        )
        if not has_sources:
            lines.extend(
                [
                    "> 원본 DOCX를 찾지 못했습니다. 원본을 다시 첨부한 뒤 체크리스트 원본 경로를 설정해야 합니다.",
                    "",
                ]
            )
        for attempt in history:
            lines.extend([f"## Retry {attempt.get('attempt', 0)}", ""])
            for item in attempt.get("results", []):
                mark = "x" if item["status"] == "passed" else " "
                lines.append(
                    f"- [{mark}] {item['feature_id']} {item['feature_name']} — "
                    f"{item['status']}: {item['message']}"
                )
            plan = attempt.get("repair_plan")
            if plan:
                lines.extend(["", "수정 대상 파일:"])
                lines.extend(f"- `{path}`" for path in plan["target_files"])
            lines.append("")
        content = "\n".join(lines).rstrip() + "\n"
        (workspace_root / "Feature검증기록.md").write_text(content, encoding="utf-8")
        (checked_root / "체크리스트_체크본.md").write_text(content, encoding="utf-8")

    @staticmethod
    def _write_checked_docx(
        source: Path, checked_root: Path, results: list[dict[str, Any]]
    ) -> None:
        """Append machine results to a copied DOCX without touching the original."""

        feature_id = None
        for candidate in FEATURES:
            numeric = candidate.removeprefix("FC")
            if numeric in source.stem:
                feature_id = candidate
                break
        relevant = [item for item in results if item.get("feature_id") == feature_id]
        target = checked_root / f"{source.stem}_체크본.docx"
        temporary = target.with_suffix(".tmp")
        namespace = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
        ET.register_namespace("w", namespace)
        with (
            zipfile.ZipFile(source, "r") as input_archive,
            zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED) as output_archive,
        ):
            for info in input_archive.infolist():
                content = input_archive.read(info.filename)
                if info.filename == "word/document.xml":
                    document = ET.fromstring(content)
                    body = document.find(f"{{{namespace}}}body")
                    if body is not None:
                        section = body.find(f"{{{namespace}}}sectPr")
                        insert_at = list(body).index(section) if section is not None else len(body)
                        lines = ["자동 Feature 검증 결과"]
                        if relevant:
                            lines.extend(
                                (
                                    f"{'☒' if item['status'] == 'passed' else '☐'} "
                                    f"{item['feature_id']} {item['feature_name']} — "
                                    f"{item['status']}: {item['message']}"
                                )
                                for item in relevant
                            )
                        else:
                            lines.append("☐ 해당 Feature는 이번 게임 요청에 포함되지 않았습니다.")
                        for offset, line in enumerate(lines):
                            paragraph = ET.Element(f"{{{namespace}}}p")
                            run = ET.SubElement(paragraph, f"{{{namespace}}}r")
                            text = ET.SubElement(run, f"{{{namespace}}}t")
                            text.text = line
                            body.insert(insert_at + offset, paragraph)
                    content = ET.tostring(document, encoding="utf-8", xml_declaration=True)
                output_archive.writestr(info, content)
        temporary.replace(target)

    @staticmethod
    def _write_checked_markdown(
        source: Path, checked_root: Path, results: list[dict[str, Any]]
    ) -> None:
        feature_id = None
        for candidate in FEATURES:
            if candidate.removeprefix("FC") in source.stem:
                feature_id = candidate
                break
        if feature_id is None and source.name.startswith("[Generated Validator Checklist]"):
            metadata = source.read_text(encoding="utf-8")
            match = re.search(r"^- Feature ID: `([^`]+)`", metadata, re.MULTILINE)
            feature_id = match.group(1) if match else None
        relevant = [item for item in results if item.get("feature_id") == feature_id]
        status = relevant[0]["status"] if relevant else "pending"
        content = source.read_text(encoding="utf-8")
        detail = (
            relevant[0]["message"]
            if relevant
            else "체크리스트는 작성되었으며 동적 기능 검증 결과를 기다리는 중"
        )
        content += f"\n\n## 자동 검증 결과\n\n- 상태: {status}\n- 근거: {detail}\n"
        (checked_root / f"{source.stem}_체크본.md").write_text(content, encoding="utf-8")

    @staticmethod
    def _render_generated_checklist(feature: FeatureRequirement) -> str:
        checklist = feature["checklist"]
        lines = [
            f"# [Generated Validator Checklist] {feature['name']}",
            "",
            f"- Feature ID: `{feature['feature_id']}`",
            f"- 출처: `{feature.get('origin', 'genre_inferred')}`",
            f"- 설명: {feature['description']}",
            f"- 생성 근거: {feature.get('rationale', '')}",
            f"- 최종 통과 기준: {feature.get('acceptance_criteria', '')}",
        ]
        if feature.get("supports_feature_ids"):
            lines.append(
                "- 지원하는 사용자 기능: "
                + ", ".join(f"`{value}`" for value in feature["supports_feature_ids"])
            )
        for title, key in (
            ("사전 조건", "preconditions"),
            ("검증 절차", "steps"),
            ("기대 결과", "expected_results"),
            ("실패 신호", "failure_signals"),
        ):
            lines.extend(["", f"## {title}", ""])
            lines.extend(f"- [ ] {value}" for value in checklist[key])
        return "\n".join(lines).rstrip() + "\n"
