"""Validate generated Unity projects without depending on generated assets."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar, Literal, cast

from game_pipeline.design_v2 import validate_design_v2
from game_pipeline.module_init_order import module_dependency_issues
from game_pipeline.requirement_constraints import forbids_player_projectiles
from mainflow.contracts import (
    CONTRACT_VERSION,
    DesignV2Bundle,
    GameLogicDraft,
    ParsedRequest,
    ValidationCheckResult,
    ValidationIssue,
    ValidationStatus,
)

UnityValidationMode = Literal["auto", "required", "static"]


@dataclass
class UnityValidationOutcome:
    """Machine-readable checks and issues produced by one validation run."""

    checks: list[ValidationCheckResult] = field(default_factory=list)
    issues: list[ValidationIssue] = field(default_factory=list)
    unity_log: str = ""

    @property
    def status(self) -> ValidationStatus:
        has_error = any(issue["severity"] == "error" for issue in self.issues)
        has_failed_check = any(not check["passed"] for check in self.checks)
        return "failed" if has_error or has_failed_check else "passed"


def _attachable_component_filename_mismatches(project_root: Path) -> list[str]:
    """Find components whose source filename prevents Unity prefab serialization."""

    assets = project_root / "Assets"
    if not assets.is_dir():
        return []
    attached: set[str] = set()
    declarations: dict[str, set[str]] = {}
    for source in assets.rglob("*.cs"):
        try:
            content = source.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError):
            continue
        attached.update(re.findall(r"\bAddComponent\s*<\s*(\w+)\s*>", content))
        for name in re.findall(r"\bclass\s+(\w+)\s*:\s*[\w.,<>\s]+", content):
            declarations.setdefault(name, set()).add(source.relative_to(project_root).as_posix())
    mismatches = []
    template_assets = Path(__file__).resolve().parents[1] / "unity_template" / "Assets"
    for name in sorted(attached & declarations.keys()):
        paths = declarations[name]
        if any(Path(path).stem == name for path in paths):
            continue
        for path in sorted(paths):
            if "/Editor/" in path or "/Tests/" in path:
                continue
            template_file = template_assets / Path(path).relative_to("Assets")
            if template_file.is_file() and re.search(
                rf"\bclass\s+{re.escape(name)}\s*:",
                template_file.read_text(encoding="utf-8-sig"),
            ):
                continue
            mismatches.append(
                f"{name} is attached with AddComponent but declared in {path}; "
                f"move the component to {name}.cs before prefab assembly."
            )
    return mismatches


class UnityProjectValidator:
    """Run deterministic structure checks and optional Unity batch validation."""

    REQUIRED_JSON_PATHS: ClassVar[dict[str, Path]] = {
        "design": Path("Assets/GameTemplate/Generated/GameLogicDesign.json"),
        "implementation_plan": Path("Assets/GameTemplate/Generated/GameImplementationPlan.json"),
        "implementation_tasks": Path("Assets/GameTemplate/Generated/ImplementationTasks.json"),
        "game_blueprint": Path("Assets/GameTemplate/Generated/GameBlueprint.json"),
        "game_design": Path("Assets/GameTemplate/Generated/Design/game_design.json"),
        "system_design": Path("Assets/GameTemplate/Generated/Design/system_design.json"),
        "content_plan": Path("Assets/GameTemplate/Generated/Design/content_plan.json"),
        "level_plan": Path("Assets/GameTemplate/Generated/Design/level_plan.json"),
        "balance_plan": Path("Assets/GameTemplate/Generated/Design/balance_plan.json"),
        "presentation_plan": Path("Assets/GameTemplate/Generated/Design/presentation_plan.json"),
        "validation_plan": Path("Assets/GameTemplate/Generated/Design/validation_plan.json"),
        "manifest": Path("GenerationManifest.json"),
        "image_request": Path(
            "Assets/GameTemplate/Generated/AssetRequests/image_asset_request.json"
        ),
        "sound_request": Path(
            "Assets/GameTemplate/Generated/AssetRequests/sound_asset_request.json"
        ),
        "packages": Path("Packages/manifest.json"),
    }
    REQUIRED_FILE_PATHS: ClassVar[dict[str, Path]] = {
        "project_version": Path("ProjectSettings/ProjectVersion.txt"),
        "config": Path("Assets/GameTemplate/Generated/GameTemplateConfig.asset"),
        "config_script_meta": Path("Assets/GameTemplate/Runtime/Core/GameTemplateConfig.cs.meta"),
        "builder": Path("Assets/GameTemplate/Editor/TemplateProjectBuilder.cs"),
        "module_catalog": Path("Assets/GameTemplate/Editor/ModuleComponentCatalog.cs"),
        "scene_assembler": Path("Assets/GameTemplate/Editor/PrefabSceneAssembler.cs"),
        "blueprint_loader": Path("Assets/GameTemplate/Editor/GameBlueprint.cs"),
        "level_plan_loader": Path("Assets/GameTemplate/Editor/LevelPlan.cs"),
        "gameplay_plan_loaders": Path("Assets/GameTemplate/Editor/GameplayPlans.cs"),
        "presentation_assembler": Path("Assets/GameTemplate/Editor/PresentationSceneAssembler.cs"),
        "asset_binder": Path("Assets/GameTemplate/Editor/GeneratedAssetBinder.cs"),
        "generated_feature_contract": Path(
            "Assets/GameTemplate/Runtime/Core/IGeneratedFeatureModule.cs"
        ),
    }
    SUCCESS_MARKERS: ClassVar[tuple[str, ...]] = (
        "UNITY_MODULE_CATALOG_OK",
        "UNITY_GENERATED_FEATURE_BINDINGS_OK",
        "UNITY_IMPLEMENTATION_PLAN_OK",
        "UNITY_SCENE_ASSEMBLY_OK",
        "UNITY_GAME_BLUEPRINT_OK",
        "UNITY_LEVEL_PLAN_OK",
        "UNITY_GAMEPLAY_TUNING_OK",
        "UNITY_PRESENTATION_PLAN_OK",
        "UNITY_VALIDATION_PLAN_STATIC_OK",
        "UNITY_TEMPLATE_BUILD_OK",
    )

    def __init__(
        self,
        *,
        mode: UnityValidationMode = "auto",
        unity_editor: str | Path | None = None,
        timeout_seconds: int = 300,
    ) -> None:
        if mode not in ("auto", "required", "static"):
            raise ValueError(f"Unsupported Unity validation mode: {mode}")
        if timeout_seconds < 1:
            raise ValueError("Unity validation timeout must be positive")
        self.mode = mode
        self.unity_editor = Path(unity_editor).resolve() if unity_editor else None
        self.timeout_seconds = timeout_seconds

    def validate(
        self,
        project_root: str | Path,
        draft: GameLogicDraft,
        request: ParsedRequest,
        *,
        allow_failed_diagnostic: bool = False,
        time_budget_seconds: float | None = None,
    ) -> UnityValidationOutcome:
        deadline = (
            time.monotonic() + time_budget_seconds if time_budget_seconds is not None else None
        )
        root = Path(project_root).resolve()
        outcome = self.validate_preflight(
            project_root, draft, request, allow_failed_diagnostic=allow_failed_diagnostic
        )
        if outcome.status == "failed":
            return outcome
        mismatches = _attachable_component_filename_mismatches(root)
        if mismatches:
            detail = "\n".join(mismatches[:20])
            outcome.checks.append(
                {
                    "criterion_id": "unity.component_filename",
                    "passed": False,
                    "message": "Unity component class/file names must match before prefab assembly",
                }
            )
            outcome.issues.append(
                {
                    "code": "UNITY_COMPONENT_FILENAME_MISMATCH",
                    "severity": "error",
                    "message": detail,
                }
            )
            outcome.unity_log = f"UNITY_COMPONENT_FILENAME_MISMATCH:\n{detail}"
            return outcome
        try:
            cache_key = self._validation_cache_key(root, draft, request, allow_failed_diagnostic)
        except OSError:
            cache_key = None
        cached = self._read_validation_cache(root, cache_key)
        if cached is not None:
            return cached
        self._run_unity_validation(outcome, root, deadline=deadline)
        if outcome.status == "passed" and any(
            check["criterion_id"] == "unity.batchmode" and check["passed"]
            for check in outcome.checks
        ):
            # Batch assembly can write scene assets, so fingerprint the resulting tree.
            try:
                cache_key = self._validation_cache_key(
                    root, draft, request, allow_failed_diagnostic
                )
                self._write_validation_cache(root, cache_key, outcome)
            except OSError:
                pass
        return outcome

    def _validation_cache_key(
        self,
        root: Path,
        draft: GameLogicDraft,
        request: ParsedRequest,
        allow_failed_diagnostic: bool,
    ) -> str | None:
        if self.mode == "static" or os.environ.get("MAINFLOW_UNITY_VALIDATION_CACHE", "1") == "0":
            return None
        digest = hashlib.sha256()
        editor = self.unity_editor or self.find_unity_editor(self._read_project_version(root))
        settings = {
            "mode": self.mode,
            "editor": str(editor),
            "editor_modified_ns": editor.stat().st_mtime_ns
            if editor and editor.is_file()
            else None,
            "runtime_tests": os.environ.get("MAINFLOW_UNITY_RUNTIME_TESTS", "1"),
            "allow_failed_diagnostic": allow_failed_diagnostic,
            "draft_status": draft.get("status"),
            "entry_scene": draft.get("entry_scene"),
            "required_image_asset_ids": draft.get("required_image_asset_ids"),
            "required_sound_asset_ids": draft.get("required_sound_asset_ids"),
            "request": request,
            "validator_version": Path(__file__).stat().st_mtime_ns,
        }
        digest.update(json.dumps(settings, sort_keys=True, ensure_ascii=False).encode("utf-8"))
        manifest = root / "GenerationManifest.json"
        if manifest.is_file():
            digest.update(manifest.read_bytes())
        for directory in ("Assets", "Packages", "ProjectSettings"):
            source = root / directory
            if not source.is_dir():
                continue
            for path in sorted(source.rglob("*")):
                if not path.is_file():
                    continue
                digest.update(path.relative_to(root).as_posix().encode("utf-8"))
                with path.open("rb") as source_file:
                    for chunk in iter(lambda: source_file.read(1024 * 1024), b""):
                        digest.update(chunk)
        return digest.hexdigest()

    def validate_revision(self, project_root: str | Path) -> UnityValidationOutcome:
        """Verify edited scenes as saved, without rebuilding them from the original design."""
        root = Path(project_root).resolve()
        outcome = self.compile_sources(root)
        if outcome.status == "failed":
            return outcome
        editor = self.unity_editor or self.find_unity_editor(self._read_project_version(root))
        # compile_sources already fails when no Editor is available.
        assert editor is not None
        self._run_runtime_tests(outcome, root, editor)
        return outcome

    def compile_sources(
        self, project_root: str | Path, *, timeout_seconds: float | None = None
    ) -> UnityValidationOutcome:
        """Compile a partially implemented Unity project without running scene or Play Mode gates."""
        root = Path(project_root).resolve()
        outcome = UnityValidationOutcome()
        editor = self.unity_editor or self.find_unity_editor(self._read_project_version(root))
        if editor is None or not editor.is_file():
            self._add_check(
                outcome,
                "unity.source_compile",
                False,
                "Unity Editor is unavailable for the intermediate source checkpoint",
                error_code="UNITY_EDITOR_NOT_FOUND",
            )
            return outcome
        temporary = Path(tempfile.mkdtemp(prefix="mainflow-source-compile-"))
        try:
            log_path = temporary / "source-compile.log"
            completed = subprocess.run(
                [
                    str(editor),
                    "-batchmode",
                    "-nographics",
                    "-quit",
                    "-projectPath",
                    str(root),
                    "-logFile",
                    str(log_path),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_seconds or self.timeout_seconds,
                check=False,
            )
            parts = [completed.stdout or "", completed.stderr or ""]
            if log_path.is_file():
                parts.append(log_path.read_text(encoding="utf-8", errors="replace"))
            outcome.unity_log = "\n".join(part for part in parts if part)
            compiler_errors = re.findall(
                r"(?m)^.*(?:error CS\d+|Scripts have compiler errors|Compilation failed).*$",
                outcome.unity_log,
            )
            passed = completed.returncode == 0 and not compiler_errors
            detail = (
                "Unity source compilation passed"
                if passed
                else f"exit={completed.returncode}; "
                + " | ".join(
                    compiler_errors[:8] or self._summarize_unity_failure(outcome.unity_log)
                )
            )
            self._add_check(
                outcome,
                "unity.source_compile",
                passed,
                detail,
                error_code=(
                    "UNITY_SOURCE_COMPILATION_FAILED"
                    if compiler_errors
                    else "UNITY_SOURCE_COMPILATION_UNAVAILABLE"
                ),
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            self._add_check(
                outcome,
                "unity.source_compile",
                False,
                f"Intermediate Unity compilation could not finish: {error}",
                error_code="UNITY_SOURCE_COMPILATION_UNAVAILABLE",
            )
        finally:
            shutil.rmtree(temporary, ignore_errors=True)
        return outcome

    @staticmethod
    def _read_validation_cache(root: Path, key: str | None) -> UnityValidationOutcome | None:
        if key is None:
            return None
        try:
            cached = json.loads(
                (root / "Library/MainFlowValidationCache.json").read_text(encoding="utf-8")
            )
            if cached.get("schema") != 1 or cached.get("key") != key:
                return None
            result = cached["outcome"]
            return UnityValidationOutcome(
                checks=result["checks"], issues=result["issues"], unity_log=result["unity_log"]
            )
        except (OSError, ValueError, KeyError, TypeError):
            return None

    @staticmethod
    def _write_validation_cache(
        root: Path, key: str | None, outcome: UnityValidationOutcome
    ) -> None:
        if key is None:
            return
        path = root / "Library/MainFlowValidationCache.json"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_suffix(".tmp")
            temporary.write_text(
                json.dumps(
                    {
                        "schema": 1,
                        "key": key,
                        "outcome": {
                            "checks": outcome.checks,
                            "issues": outcome.issues,
                            "unity_log": outcome.unity_log,
                        },
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            temporary.replace(path)
        except OSError:
            # A cache failure must never change the authoritative validation result.
            pass

    def validate_preflight(
        self,
        project_root: str | Path,
        draft: GameLogicDraft,
        request: ParsedRequest,
        *,
        allow_failed_diagnostic: bool = False,
    ) -> UnityValidationOutcome:
        """Run inexpensive structure and binding checks before either Unity process."""
        outcome = UnityValidationOutcome()
        root = Path(project_root).resolve()

        self._check_draft(
            outcome,
            draft,
            allow_failed_diagnostic=allow_failed_diagnostic,
        )
        payloads = self._check_project_structure(outcome, root, draft)
        self._check_contract_consistency(outcome, root, payloads, draft, request)
        self._check_batch_inputs(outcome, root, payloads)
        self._check_attack_delivery(outcome, root, request)
        self._check_generated_module_source_layout(outcome, root)
        self._check_generated_genre_runtime_safety(outcome, root)
        self._check_generated_unity_null_patterns(outcome, root)

        return outcome

    def _check_attack_delivery(
        self, outcome: UnityValidationOutcome, root: Path, request: ParsedRequest
    ) -> None:
        """Reject a player projectile module before a conflicting game reaches Unity."""
        if not forbids_player_projectiles(request.get("condition", "")):
            return
        config = root / self.REQUIRED_FILE_PATHS["config"]
        if not config.is_file():
            return
        text = config.read_text(encoding="utf-8", errors="replace")
        selected = re.search(r"(?m)^  selectedModules:\s*\n((?:  - [^\n]*\n?)*)", text)
        modules = re.findall(r"(?m)^  - ([^\n]+)$", selected.group(1)) if selected else []
        self._add_check(
            outcome,
            "unity.player_attack_delivery",
            "auto_target_system" not in {item.strip().strip("\"'") for item in modules},
            "Orbiting melee attack must not select the player projectile auto-target module",
            error_code="UNITY_PLAYER_ATTACK_DELIVERY_CONFLICT",
        )

    def _check_batch_inputs(
        self, outcome: UnityValidationOutcome, root: Path, payloads: dict[str, dict[str, Any]]
    ) -> None:
        """Catch broken serialized config and module wiring before launching Unity."""
        config_path = root / self.REQUIRED_FILE_PATHS["config"]
        meta_path = root / "Assets/GameTemplate/Runtime/Core/GameTemplateConfig.cs.meta"
        catalog_path = root / self.REQUIRED_FILE_PATHS["module_catalog"]
        if not config_path.is_file() or not meta_path.is_file() or not catalog_path.is_file():
            return  # The required-file check already reports missing inputs.
        errors: list[str] = []
        config_text = config_path.read_text(encoding="utf-8", errors="replace")
        meta_text = meta_path.read_text(encoding="utf-8", errors="replace")
        script_guid = re.search(r"m_Script:.*\bguid: ([0-9a-f]{32})", config_text)
        expected_guid = re.search(r"(?m)^guid: ([0-9a-f]{32})\s*$", meta_text)
        if not script_guid or not expected_guid or script_guid.group(1) != expected_guid.group(1):
            errors.append("GameTemplateConfig.asset has a missing or mismatched script GUID")
        modules_section = re.search(
            r"(?m)^  selectedModules:\s*\n((?:  - [^\n]*\n?)*)", config_text
        )
        selected_modules = (
            [
                item.strip().strip("\"'")
                for item in re.findall(r"(?m)^  - ([^\n]+)$", modules_section.group(1))
            ]
            if modules_section
            else []
        )
        if not selected_modules or len(selected_modules) != len(set(selected_modules)):
            errors.append("GameTemplateConfig.asset has empty or duplicate selectedModules")
        required_modules = payloads.get("design", {}).get("selected_modules")
        if isinstance(required_modules, list):
            missing = set(required_modules) - set(selected_modules)
            if missing:
                errors.append("Config omits design modules: " + ", ".join(sorted(missing)[:10]))
        catalog = catalog_path.read_text(encoding="utf-8", errors="replace")
        available = set(re.findall(r'\["([^"]+)"\]\s*=\s*typeof\(', catalog))
        runtime_root = root / "Assets/GameTemplate/Runtime"
        if runtime_root.is_dir():
            for source in runtime_root.rglob("*.cs"):
                available.update(
                    re.findall(
                        r'\[GeneratedGameModule\s*\(\s*"([^"]+)"',
                        source.read_text(encoding="utf-8", errors="replace"),
                    )
                )
        unknown = set(selected_modules) - available - {"game_bootstrap", "validation_probe"}
        if unknown:
            errors.append("Config references unknown modules: " + ", ".join(sorted(unknown)[:10]))
        dependency_errors = module_dependency_issues(selected_modules)
        self._add_check(
            outcome,
            "unity.module_dependencies",
            not dependency_errors,
            "Selected Unity modules initialize after their required services"
            if not dependency_errors
            else "; ".join(dependency_errors[:10]),
            error_code="UNITY_MODULE_DEPENDENCY_INVALID",
        )
        scene = re.search(r"(?m)^  entryScene: (.+)$", config_text)
        scene_path = scene.group(1).strip().strip('"') if scene else ""
        if not scene_path.startswith("Assets/") or not (root / scene_path).is_file():
            errors.append(f"Config entryScene is missing: {scene_path or '<empty>'}")
        self._add_check(
            outcome,
            "unity.batch_inputs",
            not errors,
            "Serialized config, module catalog and scene are ready for Unity Batch Mode"
            if not errors
            else "; ".join(errors),
            error_code="UNITY_BATCH_INPUTS_INVALID",
        )

    def _check_generated_module_source_layout(
        self, outcome: UnityValidationOutcome, root: Path
    ) -> None:
        runtime_root = root / "Assets/GameTemplate/Runtime"
        errors: list[str] = []
        declaration_pattern = re.compile(
            r'\[GeneratedGameModule\s*\(\s*"(?P<module_id>[^"]+)"[^\]]*\)\]\s*'
            r"(?P<access>public|internal|private|protected)?\s*"
            r"(?:sealed\s+)?class\s+(?P<name>[A-Za-z_][A-Za-z0-9_]*)\s*"
            r":\s*[^\{\r\n]*GameModuleBehaviour",
            re.MULTILINE,
        )
        if runtime_root.is_dir():
            for source_path in runtime_root.rglob("*.cs"):
                source = source_path.read_text(encoding="utf-8", errors="replace")
                declarations = [
                    declaration
                    for declaration in declaration_pattern.finditer(source)
                    if declaration.group("module_id").startswith("generated_feature")
                    or declaration.group("name").startswith("GeneratedFeature")
                ]
                if not declarations:
                    continue
                relative = source_path.relative_to(root).as_posix()
                if len(declarations) != 1:
                    errors.append(
                        f"{relative} contains {len(declarations)} generated MonoBehaviours; "
                        "put each generated module in its own source file"
                    )
                for declaration in declarations:
                    class_name = declaration.group("name")
                    if declaration.group("access") != "public":
                        errors.append(f"{relative}: {class_name} must be public")
                    if source_path.stem != class_name:
                        errors.append(
                            f"{relative}: filename must be {class_name}.cs for Unity serialization"
                        )
        self._add_check(
            outcome,
            "unity.generated_module_source_layout",
            not errors,
            "Generated modules use stable Unity source layout"
            if not errors
            else "; ".join(errors[:20]),
            error_code="UNITY_GENERATED_MODULE_SOURCE_LAYOUT_INVALID",
        )

    def _check_generated_genre_runtime_safety(
        self, outcome: UnityValidationOutcome, root: Path
    ) -> None:
        """Reject generated genre controllers that can crash before their HUD is usable.

        Editor assemblers call ``Configure`` while building a scene, but those private
        references are not guaranteed to survive a fresh Unity process.  A common failure
        mode was a generated tower controller indexing ``path[0]`` from ``Update`` with no
        runtime reacquisition or empty-path guard.  Surface that contract violation before
        launching Unity so the repair agent can fix it deterministically.
        """

        runtime_root = root / "Assets/GameTemplate/Runtime"
        if not runtime_root.is_dir():
            return
        errors: list[str] = []
        for source_path in runtime_root.rglob("*.cs"):
            source = source_path.read_text(encoding="utf-8", errors="replace")
            if "TowerDefenseGameController" not in source:
                continue
            if not re.search(r"\bpath\s*\[\s*0\s*\]", source):
                continue
            has_guard = re.search(
                r"path\s*==\s*null|path\.Length\s*==\s*0|path\.Count\s*==\s*0",
                source,
            )
            has_reacquisition = re.search(
                r"FindObjects(?:OfType|ByType)|FindFirstObjectByType|GetComponentsInChildren",
                source,
            )
            if not has_guard or not has_reacquisition:
                relative = source_path.relative_to(root).as_posix()
                errors.append(
                    f"{relative}: TowerDefenseGameController indexes path[0] without "
                    "runtime dependency reacquisition and an empty-path guard"
                )
        self._add_check(
            outcome,
            "unity.generated_genre_runtime_safety",
            not errors,
            "Generated genre controllers guard and reacquire runtime references"
            if not errors
            else "; ".join(errors[:10]),
            error_code="UNITY_GENERATED_RUNTIME_REFERENCE_UNSAFE",
        )

    def _check_generated_unity_null_patterns(
        self, outcome: UnityValidationOutcome, root: Path
    ) -> None:
        """Catch null-coalescing component lookups that bypass Unity fake-null checks."""

        runtime_root = root / "Assets/GameTemplate/Runtime"
        if not runtime_root.is_dir():
            return
        errors: list[str] = []
        unsafe = re.compile(r"GetComponent\s*<[^>]+>\s*\(\s*\)\s*\?\?")
        for source_path in runtime_root.rglob("*.cs"):
            source = source_path.read_text(encoding="utf-8", errors="replace")
            if not unsafe.search(source):
                continue
            relative = source_path.relative_to(root).as_posix()
            errors.append(
                f"{relative}: use an explicit Unity-aware == null check before AddComponent"
            )
        self._add_check(
            outcome,
            "unity.generated_unity_null_patterns",
            not errors,
            "Generated scripts use Unity-safe component null checks"
            if not errors
            else "; ".join(errors[:10]),
            error_code="UNITY_GENERATED_UNITY_NULL_PATTERN",
        )

    def _check_draft(
        self,
        outcome: UnityValidationOutcome,
        draft: GameLogicDraft,
        *,
        allow_failed_diagnostic: bool = False,
    ) -> None:
        status_valid = draft.get("status") == "generated" or (
            allow_failed_diagnostic
            and draft.get("status") == "failed"
            and bool(draft.get("entry_scene"))
        )
        valid = (
            draft.get("contract_version") == CONTRACT_VERSION
            and status_valid
            and draft.get("engine") == "Unity"
        )
        if valid and draft.get("status") == "failed":
            message = (
                "Failed game draft has a diagnostic Unity project eligible for compilation and "
                "Play Mode evidence collection"
            )
        elif valid:
            message = "Game draft is generated for Unity"
        else:
            message = "Game draft must use the current contract and generated Unity status"
        self._add_check(
            outcome,
            "game.draft",
            valid,
            message,
            error_code="INVALID_GAME_DRAFT",
        )

    def _check_project_structure(
        self,
        outcome: UnityValidationOutcome,
        root: Path,
        draft: GameLogicDraft,
    ) -> dict[str, dict[str, Any]]:
        root_exists = root.is_dir()
        self._add_check(
            outcome,
            "unity.project_root",
            root_exists,
            f"Unity project root: {root}" if root_exists else f"Missing Unity project: {root}",
            error_code="UNITY_PROJECT_MISSING",
        )
        if not root_exists:
            return {}

        files_missing = [
            relative.as_posix()
            for relative in self.REQUIRED_FILE_PATHS.values()
            if not (root / relative).is_file()
        ]
        self._add_check(
            outcome,
            "unity.required_files",
            not files_missing,
            "All required Unity project files exist"
            if not files_missing
            else "Missing files: " + ", ".join(files_missing),
            error_code="UNITY_REQUIRED_FILE_MISSING",
        )

        entry_valid, entry_message = self._validate_entry_scene(root, draft.get("entry_scene"))
        self._add_check(
            outcome,
            "unity.entry_scene",
            entry_valid,
            entry_message,
            error_code="UNITY_ENTRY_SCENE_INVALID",
        )

        payloads: dict[str, dict[str, Any]] = {}
        json_errors: list[str] = []
        for name, relative_path in self.REQUIRED_JSON_PATHS.items():
            path = root / relative_path
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(payload, dict):
                    raise TypeError("root value is not an object")
                payloads[name] = cast(dict[str, Any], payload)
            except (OSError, UnicodeError, json.JSONDecodeError, TypeError) as error:
                json_errors.append(f"{relative_path.as_posix()}: {error}")
        self._add_check(
            outcome,
            "unity.json_files",
            not json_errors,
            "All required Unity JSON files are readable"
            if not json_errors
            else "Invalid JSON files: " + "; ".join(json_errors),
            error_code="UNITY_JSON_INVALID",
        )
        return payloads

    def _check_contract_consistency(
        self,
        outcome: UnityValidationOutcome,
        root: Path,
        payloads: dict[str, dict[str, Any]],
        draft: GameLogicDraft,
        request: ParsedRequest,
    ) -> None:
        required_payloads = {
            "design",
            "implementation_plan",
            "implementation_tasks",
            "game_blueprint",
            "game_design",
            "system_design",
            "content_plan",
            "level_plan",
            "balance_plan",
            "presentation_plan",
            "validation_plan",
            "manifest",
            "image_request",
            "sound_request",
        }
        if not required_payloads.issubset(payloads):
            return

        design = payloads["design"]
        manifest = payloads["manifest"]
        image_request = payloads["image_request"]
        sound_request = payloads["sound_request"]
        implementation_plan = payloads["implementation_plan"]
        implementation_tasks = payloads["implementation_tasks"]
        game_blueprint = payloads["game_blueprint"]
        design_documents = {
            key: payloads[key]
            for key in (
                "game_design",
                "system_design",
                "content_plan",
                "level_plan",
                "balance_plan",
                "presentation_plan",
                "validation_plan",
            )
        }
        game_spec = design.get("game_spec")
        if not isinstance(game_spec, dict):
            self._add_check(
                outcome,
                "game.contract_consistency",
                False,
                "GameLogicDesign.game_spec must be an object",
                error_code="GAME_SPEC_INVALID",
            )
            return

        version_values = {
            design.get("contract_version"),
            manifest.get("contract_version"),
            image_request.get("contract_version"),
            sound_request.get("contract_version"),
        }
        version_valid = version_values == {CONTRACT_VERSION}

        genre_values = {
            game_spec.get("genre"),
            manifest.get("genre"),
            image_request.get("genre"),
            sound_request.get("genre"),
        }
        viewpoint_values = {
            game_spec.get("viewpoint"),
            manifest.get("viewpoint"),
            image_request.get("viewpoint"),
            sound_request.get("viewpoint"),
        }
        context_valid = (
            len(genre_values) == 1
            and viewpoint_values == {request["viewpoint"]}
            and image_request.get("image_style") == request["image_style"]
            and sound_request.get("image_style") == request["image_style"]
            and image_request.get("mood_style") == request["mood_style"]
            and sound_request.get("mood_style") == request["mood_style"]
        )

        design_modules = design.get("selected_modules")
        manifest_modules = manifest.get("selected_modules")
        modules_valid = (
            isinstance(design_modules, list)
            and bool(design_modules)
            and design_modules == manifest_modules
            and not design.get("unsupported_mechanics")
        )
        plan_valid, plan_message = self._validate_implementation_plan(
            design,
            implementation_plan,
            manifest,
        )
        tasks_valid, tasks_message = self._validate_implementation_tasks(
            implementation_tasks,
            manifest,
        )
        blueprint_valid = (
            design.get("game_blueprint") == game_blueprint
            and manifest.get("game_blueprint") == "Assets/GameTemplate/Generated/GameBlueprint.json"
            and game_blueprint.get("blueprint_version") == "1.0.0"
            and isinstance(game_blueprint.get("entities"), list)
            and len(game_blueprint["entities"]) >= 2
            and isinstance(game_blueprint.get("content"), list)
            and len(game_blueprint["content"]) >= 3
        )
        v2_valid, v2_message = self._validate_design_v2_documents(
            design,
            design_documents,
            manifest,
        )

        image_ids = self._asset_ids(image_request, "image")
        sound_ids = self._asset_ids(sound_request, "sound")
        assets_valid = (
            image_ids is not None
            and sound_ids is not None
            and image_ids == set(draft["required_image_asset_ids"])
            and sound_ids == set(draft["required_sound_asset_ids"])
        )

        self._add_check(
            outcome,
            "game.contract_version",
            version_valid,
            f"All generated payloads use contract {CONTRACT_VERSION}"
            if version_valid
            else f"Contract versions do not match {CONTRACT_VERSION}",
            error_code="CONTRACT_VERSION_MISMATCH",
        )
        self._add_check(
            outcome,
            "game.context_consistency",
            context_valid,
            "Genre, viewpoint, image style, and mood are consistent"
            if context_valid
            else "Generated project context differs from the parsed request",
            error_code="GAME_CONTEXT_MISMATCH",
        )
        self._add_check(
            outcome,
            "game.module_consistency",
            modules_valid,
            "Selected modules are consistent and fully supported"
            if modules_valid
            else "Selected modules are empty, inconsistent, or unsupported",
            error_code="GAME_MODULE_MISMATCH",
        )
        generated_valid, generated_message = self._validate_generated_modules(
            root,
            design,
            manifest,
        )
        self._add_check(
            outcome,
            "game.generated_modules",
            generated_valid,
            generated_message,
            error_code="GAME_GENERATED_MODULE_INVALID",
        )
        self._add_check(
            outcome,
            "game.implementation_plan",
            plan_valid,
            plan_message,
            error_code="GAME_IMPLEMENTATION_PLAN_INVALID",
        )
        self._add_check(
            outcome,
            "game.implementation_tasks",
            tasks_valid,
            tasks_message,
            error_code="GAME_IMPLEMENTATION_TASKS_INVALID",
        )
        self._add_check(
            outcome,
            "game.blueprint",
            blueprint_valid,
            "Game blueprint is complete and matches the generated design"
            if blueprint_valid
            else "Game blueprint is missing, incomplete, or inconsistent",
            error_code="GAME_BLUEPRINT_INVALID",
        )
        self._add_check(
            outcome,
            "game.design_v2",
            v2_valid,
            v2_message,
            error_code="GAME_DESIGN_V2_INVALID",
        )
        self._add_check(
            outcome,
            "game.asset_ids",
            assets_valid,
            "Required image and sound asset IDs match generation requests"
            if assets_valid
            else "Game draft and asset-request IDs do not match",
            error_code="GAME_ASSET_ID_MISMATCH",
        )

    @staticmethod
    def _validate_design_v2_documents(
        design: dict[str, Any],
        documents: dict[str, dict[str, Any]],
        manifest: dict[str, Any],
    ) -> tuple[bool, str]:
        expected_paths = {
            key: f"Assets/GameTemplate/Generated/Design/{key}.json" for key in documents
        }
        design_v2 = design.get("design_v2")
        # The canonical validator handles compact stages and ordinary multi-zone routes.
        # Duplicating its policy here previously rejected every valid single-stage design.
        contract_valid = True
        contract_error = ""
        try:
            validate_design_v2(cast(DesignV2Bundle, documents))
        except (KeyError, TypeError, ValueError) as error:
            contract_valid = False
            contract_error = f"{type(error).__name__}: {error}"
        valid = (
            isinstance(design_v2, dict)
            and all(design_v2.get(key) == value for key, value in documents.items())
            and manifest.get("design_documents") == expected_paths
            and documents["game_design"].get("design_version") == "2.0.0"
            and documents["system_design"].get("design_version") == "2.0.0"
            and all(
                documents[key].get("plan_version") == "2.0.0"
                for key in (
                    "content_plan",
                    "level_plan",
                    "balance_plan",
                    "presentation_plan",
                    "validation_plan",
                )
            )
            and contract_valid
        )
        problems = []
        if not isinstance(design_v2, dict):
            problems.append("GameLogicDesign.design_v2 is missing")
        elif any(design_v2.get(key) != value for key, value in documents.items()):
            problems.append(
                "design_v2 differs from serialized documents: "
                + ", ".join(key for key, value in documents.items() if design_v2.get(key) != value)
            )
        if manifest.get("design_documents") != expected_paths:
            problems.append("manifest.design_documents does not match the seven document paths")
        if contract_error:
            problems.append(contract_error)
        return (
            valid,
            "Seven design v2 documents are consistent and the level route is structurally safe"
            if valid
            else "Design v2 validation failed: "
            + ("; ".join(problems) or "invalid design/plan version"),
        )

    @staticmethod
    def _validate_implementation_plan(
        design: dict[str, Any],
        plan: dict[str, Any],
        manifest: dict[str, Any],
    ) -> tuple[bool, str]:
        systems = plan.get("systems")
        content = plan.get("content")
        screens = plan.get("ui_screens")
        scenarios = plan.get("playtest_scenarios")
        valid = (
            design.get("implementation_plan") == plan
            and manifest.get("implementation_plan")
            == "Assets/GameTemplate/Generated/GameImplementationPlan.json"
            and plan.get("plan_version") == "1.0.0"
            and plan.get("complexity_tier") == "advanced_prototype"
            and isinstance(systems, list)
            and len(systems) >= 5
            and isinstance(content, list)
            and len(content) >= 4
            and all(
                isinstance(item, dict) and isinstance(item.get("count"), int) and item["count"] > 0
                for item in content
            )
            and isinstance(screens, list)
            and len(screens) >= 4
            and isinstance(scenarios, list)
            and len(scenarios) >= 3
            and all(
                isinstance(item, dict) and bool(item.get("steps")) and bool(item.get("assertions"))
                for item in scenarios
            )
        )
        if valid:
            return True, "Advanced implementation plan has systems, content, UI, and scenarios"
        return False, "Implementation plan is missing complexity or validation detail"

    @staticmethod
    def _validate_implementation_tasks(
        plan: dict[str, Any],
        manifest: dict[str, Any],
    ) -> tuple[bool, str]:
        tasks = plan.get("tasks")
        if (
            plan.get("plan_version") != "1.0.0"
            or manifest.get("implementation_tasks")
            != "Assets/GameTemplate/Generated/ImplementationTasks.json"
            or not isinstance(plan.get("time_budget_seconds"), int)
            or not isinstance(tasks, list)
            or len(tasks) < 5
        ):
            return False, "Implementation task plan is missing or incomplete"
        task_ids = {task.get("task_id") for task in tasks if isinstance(task, dict)}
        valid_statuses = {"pending", "running", "passed", "failed"}
        valid = len(task_ids) == len(tasks) and all(
            isinstance(task, dict)
            and task.get("status") in valid_statuses
            and isinstance(task.get("attempts"), int)
            and isinstance(task.get("max_attempts"), int)
            and 0 <= task["attempts"] <= task["max_attempts"]
            and isinstance(task.get("dependencies"), list)
            and set(task["dependencies"]).issubset(task_ids)
            and bool(task.get("acceptance_criteria"))
            for task in tasks
        )
        return (
            (True, "Implementation task DAG is bounded and internally consistent")
            if valid
            else (False, "Implementation task DAG contains invalid state or dependencies")
        )

    def _run_unity_validation(
        self, outcome: UnityValidationOutcome, root: Path, *, deadline: float | None = None
    ) -> None:
        if self.mode == "static":
            self._add_check(
                outcome,
                "unity.batchmode",
                True,
                "Unity Batch Mode intentionally skipped in static mode",
            )
            outcome.issues.append(
                {
                    "code": "UNITY_BATCHMODE_SKIPPED",
                    "severity": "info",
                    "message": "MAINFLOW_UNITY_VALIDATION_MODE=static",
                }
            )
            return

        required_version = self._read_project_version(root)
        editor = self.unity_editor or self.find_unity_editor(required_version)
        if editor is None:
            required = self.mode == "required"
            self._add_check(
                outcome,
                "unity.batchmode",
                not required,
                "Unity Editor was not found; static validation completed"
                if not required
                else "Unity Editor is required but was not found",
                error_code="UNITY_EDITOR_NOT_FOUND" if required else None,
            )
            if not required:
                outcome.issues.append(
                    {
                        "code": "UNITY_EDITOR_NOT_FOUND",
                        "severity": "warning",
                        "message": (
                            "Static validation passed, but C# compilation and scene assembly "
                            "were not executed"
                        ),
                    }
                )
            return

        if not editor.is_file():
            self._add_check(
                outcome,
                "unity.batchmode",
                False,
                f"Configured Unity Editor does not exist: {editor}",
                error_code="UNITY_EDITOR_NOT_FOUND",
            )
            return

        remaining = self._remaining_timeout(deadline)
        if remaining <= 0:
            self._add_check(
                outcome,
                "unity.batchmode",
                False,
                "Unity validation time budget was exhausted before compilation",
                error_code="UNITY_VALIDATION_BUDGET_EXHAUSTED",
            )
            return
        temp_dir = Path(tempfile.mkdtemp(prefix="mainflow-unity-validation-"))
        try:
            log_path = temp_dir / "unity-validation.log"
            command = [
                str(editor),
                "-batchmode",
                "-nographics",
                "-quit",
                "-projectPath",
                str(root),
                "-executeMethod",
                "TeamIdle.GameTemplate.Editor.TemplateProjectBuilder.BuildForBatch",
                "-logFile",
                str(log_path),
            ]
            completed = subprocess.run(
                command,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=remaining,
                check=False,
            )
            log_parts = [completed.stdout or "", completed.stderr or ""]
            if log_path.is_file():
                log_parts.append(log_path.read_text(encoding="utf-8", errors="replace"))
            outcome.unity_log = "\n".join(part for part in log_parts if part)
        except subprocess.TimeoutExpired:
            self._add_check(
                outcome,
                "unity.batchmode",
                False,
                f"Unity validation timed out after {remaining:.1f} seconds",
                error_code="UNITY_VALIDATION_TIMEOUT",
            )
            return
        except OSError as error:
            self._add_check(
                outcome,
                "unity.batchmode",
                False,
                f"Failed to start Unity Editor: {error}",
                error_code="UNITY_EDITOR_START_FAILED",
            )
            return
        finally:
            # Unity can keep its log handle briefly after the process exits on Windows.
            # Cleanup failure must not turn a successful compilation into a validation error.
            shutil.rmtree(temp_dir, ignore_errors=True)

        missing_markers = [
            marker for marker in self.SUCCESS_MARKERS if marker not in outcome.unity_log
        ]
        passed = completed.returncode == 0 and not missing_markers
        detail = f"exit={completed.returncode}"
        if missing_markers:
            detail += ", missing=" + ",".join(missing_markers)
        if not passed:
            diagnostics = self._summarize_unity_failure(outcome.unity_log)
            if diagnostics:
                detail += "; diagnostics=" + " | ".join(diagnostics)
            stages = re.findall(r"UNITY_BATCH_BUILD_STAGE:([\w_]+)", outcome.unity_log)
            if stages:
                detail += f"; last_stage={stages[-1]}"
        self._add_check(
            outcome,
            "unity.batchmode",
            passed,
            "Unity compilation and scene assembly succeeded" if passed else detail,
            error_code="UNITY_BATCH_VALIDATION_FAILED",
        )
        if passed and os.environ.get("MAINFLOW_UNITY_RUNTIME_TESTS", "1") == "1":
            self._run_runtime_tests(outcome, root, editor, deadline=deadline)

    def _remaining_timeout(self, deadline: float | None) -> float:
        return (
            min(self.timeout_seconds, deadline - time.monotonic())
            if deadline
            else self.timeout_seconds
        )

    @staticmethod
    def _summarize_unity_failure(log: str) -> list[str]:
        """Expose actionable compiler/runtime failures instead of marker noise alone."""

        tokens = (
            "error CS",
            "another Unity instance is running",
            "project already open in another instance",
            "HandleProjectAlreadyOpenInAnotherInstance",
            "No valid Unity Editor license found",
            "ArgumentException:",
            "ArgumentNullException:",
            "InvalidOperationException:",
            "NullReferenceException:",
            "MissingReferenceException:",
            "Unhandled Exception",
            "Scripts have compiler errors",
            "Generated feature did not bind itself",
            "could not bind",
        )
        diagnostics: list[str] = []
        seen: set[str] = set()
        for line in log.splitlines():
            normalized = line.strip()
            if not normalized or not any(token in normalized for token in tokens):
                continue
            if normalized in seen:
                continue
            seen.add(normalized)
            diagnostics.append(normalized[:800])
            if len(diagnostics) == 3:
                break
        return diagnostics

    def _run_runtime_tests(
        self,
        outcome: UnityValidationOutcome,
        root: Path,
        editor: Path,
        *,
        deadline: float | None = None,
    ) -> None:
        """A separate Play Mode process; no -quit until the host-owned test exits."""
        remaining = self._remaining_timeout(deadline)
        if remaining <= 0:
            self._add_check(
                outcome,
                "unity.runtime_smoke",
                False,
                "Unity validation time budget was exhausted before Play Mode",
                error_code="UNITY_VALIDATION_BUDGET_EXHAUSTED",
            )
            return
        temporary = Path(tempfile.mkdtemp(prefix="mainflow-playtest-"))
        log_path = temporary / "playtest.log"
        try:
            try:
                completed = subprocess.run(
                    [
                        str(editor),
                        "-batchmode",
                        "-nographics",
                        "-projectPath",
                        str(root),
                        "-executeMethod",
                        "TeamIdle.GameTemplate.Editor.RuntimeSmokeValidator.RunForBatch",
                        "-logFile",
                        str(log_path),
                    ],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=remaining,
                    check=False,
                )
                log = (
                    log_path.read_text(encoding="utf-8", errors="replace")
                    if log_path.exists()
                    else ""
                )
                log += (completed.stdout or "") + (completed.stderr or "")
                outcome.unity_log += "\n--- PLAY MODE ---\n" + log
                passed = (
                    completed.returncode == 0
                    and "UNITY_RUNTIME_SMOKE_OK:" in log
                    and "UNITY_VALIDATION_PLAN_OK:" in log
                )
                self._add_check(
                    outcome,
                    "unity.runtime_smoke",
                    passed,
                    "Play Mode smoke tests passed"
                    if passed
                    else "Play Mode smoke tests failed; inspect log",
                    error_code="UNITY_RUNTIME_TEST_FAILED",
                )
            except (subprocess.TimeoutExpired, OSError) as error:
                if log_path.exists():
                    outcome.unity_log += "\n" + log_path.read_text(
                        encoding="utf-8", errors="replace"
                    )
                self._add_check(
                    outcome,
                    "unity.runtime_smoke",
                    False,
                    str(error),
                    error_code="UNITY_RUNTIME_EXECUTION_FAILED",
                )
        finally:
            # Unity may release its Windows log handle shortly after the process exits.
            # A best-effort cleanup must never overwrite the actual Play Mode result.
            shutil.rmtree(temporary, ignore_errors=True)

    @staticmethod
    def find_unity_editor(required_version: str | None = None) -> Path | None:
        configured = os.environ.get("UNITY_EDITOR_PATH")
        if configured:
            return Path(configured).expanduser().resolve()

        for executable in ("Unity", "Unity.exe"):
            found = shutil.which(executable)
            if found:
                return Path(found).resolve()

        candidates: list[Path] = []
        program_files = os.environ.get("ProgramFiles")
        if program_files:
            candidates.extend(Path(program_files).glob("Unity/Hub/Editor/*/Editor/Unity.exe"))
        candidates.extend(
            Path("/Applications/Unity/Hub/Editor").glob("*/Unity.app/Contents/MacOS/Unity")
        )
        candidates.extend(Path("/opt/unity/editors").glob("*/Editor/Unity"))
        if required_version:
            exact = [path for path in candidates if path.parent.parent.name == required_version]
            if exact:
                return exact[0]
        return max(candidates, key=lambda path: path.parent.parent.name) if candidates else None

    @staticmethod
    def _read_project_version(root: Path) -> str | None:
        version_path = root / "ProjectSettings/ProjectVersion.txt"
        try:
            for line in version_path.read_text(encoding="utf-8").splitlines():
                if line.startswith("m_EditorVersion:"):
                    return line.partition(":")[2].strip() or None
        except OSError:
            return None
        return None

    @staticmethod
    def _validate_entry_scene(root: Path, entry_scene: object) -> tuple[bool, str]:
        if not isinstance(entry_scene, str) or not entry_scene.strip():
            return False, "Game draft has no entry scene"
        scene = (root.parent.parent / entry_scene).resolve()
        try:
            scene.relative_to(root)
        except ValueError:
            return False, f"Entry scene escapes Unity project: {entry_scene}"
        if not scene.is_file():
            return False, f"Entry scene does not exist: {entry_scene}"
        return True, f"Entry scene exists: {scene.relative_to(root).as_posix()}"

    @staticmethod
    def _asset_ids(payload: dict[str, Any], asset_type: str) -> set[str] | None:
        assets = payload.get("assets")
        if not isinstance(assets, list):
            return None
        ids: list[str] = []
        for item in assets:
            if (
                not isinstance(item, dict)
                or item.get("asset_type") != asset_type
                or not isinstance(item.get("asset_id"), str)
            ):
                return None
            ids.append(cast(str, item["asset_id"]))
        return set(ids) if len(ids) == len(set(ids)) else None

    @staticmethod
    def _validate_generated_modules(
        root: Path,
        design: dict[str, Any],
        manifest: dict[str, Any],
    ) -> tuple[bool, str]:
        generated = design.get("generated_modules", [])
        manifest_generated = manifest.get("generated_modules", [])
        if not isinstance(generated, list) or not isinstance(manifest_generated, list):
            return False, "Generated module metadata must be arrays"
        if not generated:
            return (
                (not manifest_generated),
                "No generated modules were required"
                if not manifest_generated
                else "Manifest contains unexpected generated modules",
            )
        manifest_by_id = {
            item.get("module_id"): item for item in manifest_generated if isinstance(item, dict)
        }
        errors: list[str] = []
        for item in generated:
            if not isinstance(item, dict):
                errors.append("non-object generated module")
                continue
            module_id = item.get("module_id")
            metadata = manifest_by_id.get(module_id)
            if not isinstance(module_id, str) or not isinstance(metadata, dict):
                errors.append(f"missing manifest metadata for {module_id}")
                continue
            relative_path = metadata.get("relative_path")
            expected_hash = item.get("source_sha256")
            if not isinstance(relative_path, str) or not isinstance(expected_hash, str):
                errors.append(f"invalid metadata for {module_id}")
                continue
            source_path = (root / relative_path).resolve()
            try:
                source_path.relative_to(root)
                source = source_path.read_bytes()
            except (ValueError, OSError):
                errors.append(f"missing or unsafe source path for {module_id}")
                continue
            actual_hash = hashlib.sha256(source).hexdigest()
            if actual_hash != expected_hash or metadata.get("source_sha256") != expected_hash:
                errors.append(f"source hash mismatch for {module_id}")
        return (
            not errors,
            "Generated module sources and hashes are valid" if not errors else "; ".join(errors),
        )

    @staticmethod
    def _add_check(
        outcome: UnityValidationOutcome,
        criterion_id: str,
        passed: bool,
        message: str,
        *,
        error_code: str | None = None,
    ) -> None:
        outcome.checks.append(
            {
                "criterion_id": criterion_id,
                "passed": passed,
                "message": message,
            }
        )
        if not passed and error_code:
            outcome.issues.append(
                {
                    "code": error_code,
                    "severity": "error",
                    "message": message,
                }
            )
