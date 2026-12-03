"""Generate bounded acceptance checklists and Unity test fixtures per feature."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import shutil
import textwrap
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from game_pipeline.gemini_feature_generator import (
    GeminiApiClient,
    LocalAIJsonClient,
    OpenAIJsonClient,
    StructuredJsonClient,
    resolve_feature_provider_from_environment,
)
from game_pipeline.feature_language import repair_generated_feature_language, text_fingerprint
from game_pipeline.project_context_index import (
    build_project_context_index,
    retrieve_prompt_api_contract,
)
from mainflow.contracts import FeatureRequirement, LogicAnalysis

CHECKLIST_ITEM_COUNT = 30
CHECKLIST_BATCH_SIZE = 10
CONFIGURED_CHECKLIST_ITEM_COUNTS = (10, 20, 30, 40, 50)
CHECKLIST_BATCH_COUNT = CHECKLIST_ITEM_COUNT // CHECKLIST_BATCH_SIZE
TEST_METHOD_BATCH_SIZE = 10
TEST_METHOD_BATCH_COUNT = CHECKLIST_ITEM_COUNT // TEST_METHOD_BATCH_SIZE
DEFAULT_CHECKLIST_MODEL = "gemma4-12b-it-qat-q4-0"
DEFAULT_TEST_CODE_MODEL = "qwen2.5-coder-7b-q5-k-m"
GENERATED_TEST_DIRECTORY = Path("Assets/Tests/PlayMode")

CHECKLIST_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["criteria"],
    "properties": {
        "criteria": {
            "type": "array",
            "minItems": CHECKLIST_BATCH_SIZE,
            "maxItems": CHECKLIST_BATCH_SIZE,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "feature_ids",
                    "title",
                    "category",
                    "setup",
                    "action",
                    "expected",
                    "evidence",
                ],
                "properties": {
                    "feature_ids": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 6,
                        "items": {"type": "string"},
                    },
                    "title": {"type": "string", "maxLength": 100},
                    "category": {
                        "type": "string",
                        "enum": [
                            "structure",
                            "binding",
                            "runtime",
                            "state",
                            "interaction",
                            "edge_case",
                            "integration",
                            "feedback",
                            "recovery",
                            "regression",
                        ],
                    },
                    "setup": {"type": "string", "maxLength": 240},
                    "action": {"type": "string", "maxLength": 240},
                    "expected": {"type": "string", "maxLength": 320},
                    "evidence": {"type": "string", "maxLength": 320},
                },
            },
        }
    },
}

TEST_METHOD_BATCH_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["methods"],
    "properties": {
        "methods": {
            "type": "array",
            "minItems": TEST_METHOD_BATCH_SIZE,
            "maxItems": TEST_METHOD_BATCH_SIZE,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["criterion_id", "source_code"],
                "properties": {
                    "criterion_id": {"type": "string"},
                    "source_code": {"type": "string"},
                },
            },
        }
    },
}


@dataclass(frozen=True)
class ChecklistCriterion:
    criterion_id: str
    feature_ids: tuple[str, ...]
    title: str
    category: str
    setup: str
    action: str
    expected: str
    evidence: str


@dataclass(frozen=True)
class FeatureChecklist:
    checklist_version: str
    checklist_id: str
    project_id: str
    feature_id: str
    feature_name: str
    feature_description: str
    feature_origin: str
    model_role: str
    criteria: tuple[ChecklistCriterion, ...]
    source_fingerprint: str = ""

    @property
    def criterion_prefix(self) -> str:
        return self.criteria[0].criterion_id.rsplit("_", 1)[0]

    @property
    def test_class_name(self) -> str:
        return f"GeneratedFeatureChecklist_{self.criterion_prefix}"

    @property
    def test_filename(self) -> str:
        return self.test_class_name + ".cs"

    def to_dict(self) -> dict[str, Any]:
        return {
            "checklist_version": self.checklist_version,
            "checklist_id": self.checklist_id,
            "project_id": self.project_id,
            "feature_id": self.feature_id,
            "feature_name": self.feature_name,
            "feature_description": self.feature_description,
            "feature_origin": self.feature_origin,
            "model_role": self.model_role,
            "source_fingerprint": self.source_fingerprint,
            "item_count": len(self.criteria),
            "criteria": [
                {**asdict(item), "feature_ids": list(item.feature_ids)} for item in self.criteria
            ],
        }


@dataclass(frozen=True)
class ProjectFeatureChecklist:
    checklist_version: str
    project_id: str
    model_role: str
    feature_checklists: tuple[FeatureChecklist, ...]

    @property
    def criteria(self) -> tuple[ChecklistCriterion, ...]:
        return tuple(
            criterion for checklist in self.feature_checklists for criterion in checklist.criteria
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "checklist_version": self.checklist_version,
            "project_id": self.project_id,
            "model_role": self.model_role,
            "checklist_count": len(self.feature_checklists),
            "item_count_per_checklist": (
                len(self.feature_checklists[0].criteria)
                if len({len(item.criteria) for item in self.feature_checklists}) == 1
                else None
            ),
            "total_item_count": len(self.criteria),
            "feature_checklists": [checklist.to_dict() for checklist in self.feature_checklists],
        }


class DynamicFeatureChecklistGenerator:
    """Create each feature checklist through bounded ten-item structured requests."""

    def __init__(self, client: StructuredJsonClient, provider: str) -> None:
        self.client = client
        self.provider = provider

    def generate(
        self,
        *,
        project_id: str,
        logic_analysis: LogicAnalysis,
        source_root: Path,
        on_feature_ready: Callable[[ProjectFeatureChecklist], None] | None = None,
        max_workers: int = 1,
        existing: ProjectFeatureChecklist | None = None,
    ) -> ProjectFeatureChecklist:
        plan = _checklist_generation_plan(logic_analysis)
        features = [feature for _, feature, _ in plan]
        if not features:
            raise ValueError("At least one feature is required to generate checklists")
        if not 1 <= max_workers <= 4:
            raise ValueError("Checklist worker count must be between 1 and 4")
        known_feature_ids = {feature["feature_id"] for feature in logic_analysis["features"]}
        completed: dict[int, FeatureChecklist] = {}
        failures: list[str] = []
        if existing is not None:
            stored = {item.feature_id: item for item in existing.feature_checklists}
            for feature_index, feature, item_count in plan:
                candidate = stored.get(feature["feature_id"])
                if candidate is not None and _checklist_matches_feature(
                    candidate, feature, feature_index, project_id, item_count
                ):
                    completed[feature_index] = candidate

        def publish(feature_index: int, checklist: FeatureChecklist) -> None:
            completed[feature_index] = checklist
            if on_feature_ready is not None:
                on_feature_ready(
                    ProjectFeatureChecklist(
                        checklist_version="1.2.0",
                        project_id=project_id,
                        model_role=f"feature_checklist_generation:{self.provider}",
                        feature_checklists=tuple(completed[index] for index in sorted(completed)),
                    )
                )

        if max_workers == 1:
            for feature_index, feature, item_count in plan:
                if feature_index in completed:
                    continue
                try:
                    checklist = self._generate_feature(
                        project_id,
                        logic_analysis,
                        source_root,
                        known_feature_ids,
                        feature_index,
                        feature,
                        item_count,
                    )
                except (RuntimeError, TimeoutError, TypeError, ValueError) as error:
                    failures.append(
                        f"{feature['feature_id']}: {type(error).__name__}: {str(error)[:1500]}"
                    )
                    continue
                publish(feature_index, checklist)
        else:
            with ThreadPoolExecutor(max_workers=max_workers) as executor:
                futures = {
                    executor.submit(
                        self._generate_feature,
                        project_id,
                        logic_analysis,
                        source_root,
                        known_feature_ids,
                        feature_index,
                        feature,
                        item_count,
                    ): feature_index
                    for feature_index, feature, item_count in plan
                    if feature_index not in completed
                }
                for future in as_completed(futures):
                    feature_index = futures[future]
                    try:
                        checklist = future.result()
                    except (RuntimeError, TimeoutError, TypeError, ValueError) as error:
                        failures.append(
                            f"{logic_analysis['features'][feature_index - 1]['feature_id']}: {type(error).__name__}: {str(error)[:1500]}"
                        )
                        continue
                    publish(feature_index, checklist)
        if failures:
            raise RuntimeError(
                "CHECKLIST_GENERATION_FAILED; completed checklists preserved; "
                + " | ".join(failures)
            )
        return ProjectFeatureChecklist(
            checklist_version="1.2.0",
            project_id=project_id,
            model_role=f"feature_checklist_generation:{self.provider}",
            feature_checklists=tuple(completed[index] for index in sorted(completed)),
        )

    def _generate_feature(
        self,
        project_id: str,
        logic_analysis: LogicAnalysis,
        source_root: Path,
        known_feature_ids: set[str],
        feature_index: int,
        feature: FeatureRequirement,
        item_count: int,
    ) -> FeatureChecklist:
        batch_count = (item_count + CHECKLIST_BATCH_SIZE - 1) // CHECKLIST_BATCH_SIZE
        criteria: list[ChecklistCriterion] = []
        criterion_fingerprints: set[str] = set()
        for batch_index in range(batch_count):
            batch_size = min(CHECKLIST_BATCH_SIZE, item_count - batch_index * CHECKLIST_BATCH_SIZE)
            retry_feedback = ""
            attempts = 2 if self.provider in {"codex_cli", "claude_code"} else 3
            for attempt in range(attempts):
                prompt = self._prompt(
                    logic_analysis,
                    feature,
                    source_root,
                    batch_index=batch_index,
                    batch_count=batch_count,
                    item_count=item_count,
                    batch_size=batch_size,
                    previous_criteria=criteria,
                )
                if retry_feedback:
                    prompt = (
                        "The previous batch was rejected: "
                        + retry_feedback
                        + f". Regenerate all {batch_size} checks with distinct title, action, and expected result.\n"
                        + prompt
                    )
                try:
                    batch_schema = _schema_with_item_count(CHECKLIST_SCHEMA, "criteria", batch_size)
                    response = self.client.generate_json(
                        "Keep every field concise. Return complete valid JSON; do not include full test scripts.\n"
                        + prompt,
                        batch_schema,
                    )
                    response = repair_generated_feature_language(
                        self.client,
                        response,
                        batch_schema,
                        fields=frozenset({"title", "setup", "action", "expected", "evidence"}),
                    )
                    raw_criteria = response.get("criteria")
                    if not isinstance(raw_criteria, list) or len(raw_criteria) != batch_size:
                        raise ValueError(
                            f"Feature {feature['feature_id']} checklist batch {batch_index + 1} "
                            f"must contain exactly {batch_size} items"
                        )
                    batch_criteria: list[ChecklistCriterion] = []
                    batch_fingerprints: set[str] = set()
                    for local_index, item in enumerate(raw_criteria, start=1):
                        if not isinstance(item, Mapping):
                            raise TypeError("Generated checklist items must be objects")
                        criterion_index = batch_index * CHECKLIST_BATCH_SIZE + local_index
                        criterion = _validate_criterion(
                            feature_index,
                            criterion_index,
                            item,
                            known_feature_ids,
                            feature["feature_id"],
                        )
                        fingerprint = _criterion_fingerprint(criterion)
                        if (
                            fingerprint in criterion_fingerprints
                            or fingerprint in batch_fingerprints
                        ):
                            raise ValueError(
                                f"Feature {feature['feature_id']} checklist contains a duplicate "
                                f"criterion in batch {batch_index + 1}"
                            )
                        batch_fingerprints.add(fingerprint)
                        batch_criteria.append(criterion)
                except (RuntimeError, TimeoutError, TypeError, ValueError) as error:
                    if attempt == attempts - 1:
                        raise
                    retry_feedback = str(error)[:1500]
                    continue
                criteria.extend(batch_criteria)
                criterion_fingerprints.update(batch_fingerprints)
                break
        if len(criteria) != item_count:
            raise ValueError(
                f"Feature {feature['feature_id']} checklist must contain exactly "
                f"{item_count} items after batching"
            )
        return FeatureChecklist(
            checklist_version="1.2.0",
            checklist_id=f"checklist-{feature['feature_id']}",
            project_id=project_id,
            feature_id=feature["feature_id"],
            feature_name=feature["name"],
            feature_description=feature["description"],
            feature_origin=feature.get("origin", "user"),
            model_role=f"feature_checklist_generation:{self.provider}",
            criteria=tuple(criteria),
            source_fingerprint=_feature_source_fingerprint(feature),
        )

    @staticmethod
    def _prompt(
        logic_analysis: LogicAnalysis,
        target_feature: FeatureRequirement,
        source_root: Path,
        *,
        batch_index: int,
        batch_count: int,
        item_count: int,
        batch_size: int,
        previous_criteria: list[ChecklistCriterion],
    ) -> str:
        features = [
            {
                "feature_id": feature["feature_id"],
                "name": feature["name"],
                "description": feature["description"],
                "origin": feature.get("origin", "user"),
                "acceptance_criteria": feature.get("acceptance_criteria", ""),
                "supports_feature_ids": feature.get("supports_feature_ids", []),
                "dependency_role": feature.get("dependency_role", ""),
            }
            for feature in logic_analysis["features"]
        ]
        target_id = target_feature["feature_id"]
        related_ids = {target_id, *target_feature.get("supports_feature_ids", [])}
        related_ids.update(
            feature["feature_id"]
            for feature in logic_analysis["features"]
            if target_id in feature.get("supports_feature_ids", [])
        )
        payload = {
            "genre": logic_analysis["genre"],
            "viewpoint": logic_analysis["viewpoint"],
            "core_loop": logic_analysis["core_loop"],
            "target_feature": {
                **next(
                    item for item in features if item["feature_id"] == target_feature["feature_id"]
                ),
                "acceptance_items": target_feature.get("acceptance_items", []),
            },
            "related_features": [
                feature for feature in features if feature["feature_id"] in related_ids
            ],
            "existing_checklist_catalog": _existing_checklist_catalog(source_root),
            "batch": {
                "index": batch_index + 1,
                "count": batch_count,
                "item_count": batch_size,
                "focus": _checklist_batch_focus(batch_index),
                "assigned_acceptance_items": target_feature.get("acceptance_items", [])[
                    batch_index * CHECKLIST_BATCH_SIZE : batch_index * CHECKLIST_BATCH_SIZE
                    + batch_size
                ],
            },
            "previous_criteria": [
                {
                    "title": criterion.title,
                    "category": criterion.category,
                    "expected": criterion.expected,
                }
                for criterion in previous_criteria
            ],
        }
        return (
            f"You are a Unity QA lead. Create batch {batch_index + 1} of "
            f"{batch_count} containing EXACTLY {batch_size} concise, "
            "non-overlapping automated PlayMode acceptance checks for target_feature only. "
            "Write title, setup, action, expected, and evidence in natural Korean. "
            "Keep English only for technical terms and exact identifiers; never switch "
            "to any other language. The "
            f"host will combine all batches into one {item_count}-item checklist. "
            "Prioritize the core observable behavior and explicit numeric/exclusion rules. "
            "For each batch.assigned_acceptance_items, create one check in the same order before "
            "adding integration or regression checks. Every "
            "criterion must include target_feature.feature_id in feature_ids. Related feature ids "
            "may additionally appear only when checking a real dependency or integration. Cover "
            "the target feature's initialization, required objects/data, runtime binding, trigger, "
            "state transitions, observable consequence, player feedback, boundary values, repeated "
            "execution, pause/restart/recovery, dependency integration, and regression behavior. "
            "For an upgrade feature, check both the declared live stat change and an observable "
            "gameplay consequence of that change (such as a shot, hit, range, or movement), "
            "using the requested weapon rather than assuming a sword or projectile. "
            "Adapt relevant patterns from existing_checklist_catalog. Every check must be "
            "executable by Unity Test Framework without a human, screenshot judgment, network "
            "request, external service, or arbitrary delay. State exact setup, action, expected "
            "result, and machine-readable evidence. Do not test unrelated features merely to fill "
            "the count. Do not repeat any previous_criteria title, expected behavior, or equivalent "
            "scenario. Follow batch.focus and use only supplied feature ids. Return strict JSON "
            "only.\n\n"
            f"INPUT={json.dumps(payload, ensure_ascii=False, separators=(',', ':'))}"
        )


class UnityChecklistTestGenerator:
    """Generate bounded method batches and assemble one guarded PlayMode fixture."""

    def __init__(self, client: StructuredJsonClient, provider: str) -> None:
        self.client = client
        self.provider = provider
        self.last_response: Mapping[str, Any] | None = None
        self.last_expected_ids: list[str] = []

    def generate(
        self,
        *,
        checklist: FeatureChecklist,
        project_root: Path,
        feedback: str = "",
    ) -> str:
        assets_root = project_root / "Assets"
        index = build_project_context_index(assets_root) if assets_root.is_dir() else None
        api_contract = _runtime_api_context(project_root, checklist, feedback=feedback, index=index)
        generated_methods: list[str] = []
        batch_count = (
            len(checklist.criteria) + TEST_METHOD_BATCH_SIZE - 1
        ) // TEST_METHOD_BATCH_SIZE
        for batch_index in range(batch_count):
            start = batch_index * TEST_METHOD_BATCH_SIZE
            batch_criteria = checklist.criteria[start : start + TEST_METHOD_BATCH_SIZE]
            expected_ids = [criterion.criterion_id for criterion in batch_criteria]
            self.last_response = None
            self.last_expected_ids = expected_ids
            response = self.client.generate_json(
                self._prompt(
                    checklist,
                    batch_criteria,
                    api_contract,
                    feedback,
                    batch_index=batch_index,
                ),
                _schema_with_item_count(TEST_METHOD_BATCH_SCHEMA, "methods", len(batch_criteria)),
            )
            self.last_response = response
            raw_methods = response.get("methods")
            if not isinstance(raw_methods, list) or len(raw_methods) != len(batch_criteria):
                raise ValueError(
                    f"Unity checklist test batch {batch_index + 1} must contain exactly "
                    f"{len(batch_criteria)} methods"
                )
            for expected_id, item in zip(expected_ids, raw_methods, strict=True):
                if not isinstance(item, Mapping):
                    raise TypeError("Unity checklist test methods must be objects")
                criterion_id = str(item.get("criterion_id", "")).strip()
                source = item.get("source_code")
                if criterion_id != expected_id:
                    raise ValueError(
                        f"Unity checklist test batch returned {criterion_id!r}; "
                        f"expected {expected_id!r}"
                    )
                if not isinstance(source, str):
                    raise TypeError("Unity checklist test method has no source_code")
                method_source = _validate_test_method_source(source, expected_id)
                _validate_known_component_calls(method_source, api_contract)
                if index is not None:
                    _validate_unity_object_lookups(method_source, index)
                    _validate_project_member_access(method_source, index)
                generated_methods.append(method_source)

        source = _assemble_test_source(checklist, generated_methods)
        return _validate_test_source(source, checklist)

    @staticmethod
    def _prompt(
        checklist: FeatureChecklist,
        batch_criteria: tuple[ChecklistCriterion, ...],
        api_contract: Mapping[str, Any],
        feedback: str,
        *,
        batch_index: int,
    ) -> str:
        payload = {
            "feature": {
                "feature_id": checklist.feature_id,
                "name": checklist.feature_name,
                "description": checklist.feature_description,
                "origin": checklist.feature_origin,
            },
            "criteria": [
                {**asdict(criterion), "feature_ids": list(criterion.feature_ids)}
                for criterion in batch_criteria
            ],
            "required_class_name": checklist.test_class_name,
            "runtime_api_contract": api_contract,
            "previous_generation_error": feedback[-3000:],
            "batch": {
                "index": batch_index + 1,
                "count": (len(checklist.criteria) + TEST_METHOD_BATCH_SIZE - 1)
                // TEST_METHOD_BATCH_SIZE,
                "item_count": len(batch_criteria),
            },
        }
        expected_ids = [criterion.criterion_id for criterion in batch_criteria]
        return (
            f"You are a senior Unity Test Framework engineer. Create batch {batch_index + 1} of "
            f"{(len(checklist.criteria) + TEST_METHOD_BATCH_SIZE - 1) // TEST_METHOD_BATCH_SIZE} with EXACTLY "
            f"{len(batch_criteria)} self-contained "
            "PlayMode test bodies. Return a methods array in the required structured "
            "format. Each source_code value contains only the executable statements inside "
            "one IEnumerator test method, including a real assertion. Do not emit method "
            "signatures, attributes, using directives, namespace, class, fields, properties, "
            "or helper methods. The host owns [UnityTest], the IEnumerator signature, method "
            f"names, scene loading, and fixture class {checklist.test_class_name}. Return every expected id "
            "exactly once in criterion_id. "
            "Use only public APIs listed in runtime_api_contract; a missing member is nonexistent. "
            "FindObjectOfType, FindFirstObjectByType, GetComponent, and AddComponent "
            "require UnityEngine.Object or Component types; ordinary C# context/data classes "
            "must be obtained from their owning component instead. "
            "Match every required argument in the listed method signature. When previous_generation_error "
            "contains a compiler diagnostic, correct that exact call before changing any other test. "
            "Use NUnit Assert.That(value, Is.LessThanOrEqualTo(limit)) instead of "
            "Assert.LessOrEqual. Renderer has enabled and gameObject.activeInHierarchy, "
            "not isActiveAndEnabled. Convert Vector2 and Vector3 explicitly before adding them. "
            "Exercise real scene components and their production transitions rather than creating "
            "unconnected stand-in buttons, objects, or state flags to make assertions pass. "
            "Create the minimum deterministic objects inside each method and clean them up. Tests must "
            "assert runtime behavior, not source text. "
            "Never emit an assertion that always fails to represent an untestable requirement. "
            "For upgrade checks, exercise the actual action after selection; a changed UI label "
            "or acquired-upgrade count alone is insufficient. Do not assume a weapon type. "
            "Do not use UnityEditor, file/network/process "
            "APIs, Camera.Render, RenderTexture, ReadPixels, ScreenCapture, Graphics.Blit, "
            "or other GPU readback/render APIs: tests run with -nographics. "
            "Do not use reflection to private fields, ignored tests, Assert.Pass-only tests, or waits "
            "longer than one frame. If a test changes Time.timeScale, restore its original "
            "value in a finally block; never yield WaitForFixedUpdate while timeScale is zero. "
            "Keep setup and assertions concise to remain within the output "
            "budget. Return only the structured JSON object and no markdown.\n\n"
            f"EXPECTED_IDS={json.dumps(expected_ids, ensure_ascii=False)}\n"
            f"INPUT={json.dumps(payload, ensure_ascii=False, separators=(',', ':'))}"
        )


def create_checklist_generator_from_environment(
    project_root: Path | None = None,
) -> DynamicFeatureChecklistGenerator:
    provider = _role_provider("feature_checklist_generation")
    client = _structured_client(
        provider,
        node_name="feature_checklist_generation",
        default_model=DEFAULT_CHECKLIST_MODEL,
        project_root=project_root,
    )
    return DynamicFeatureChecklistGenerator(client, provider)


def create_unity_test_generator_from_environment(
    project_root: Path | None = None,
) -> UnityChecklistTestGenerator:
    provider = _role_provider("unity_checklist_test_generation")
    client = _structured_client(
        provider,
        node_name="unity_checklist_test_generation",
        default_model=DEFAULT_TEST_CODE_MODEL,
        project_root=project_root,
    )
    return UnityChecklistTestGenerator(client, provider)


def persist_generated_checklist(
    checklist: ProjectFeatureChecklist,
    *,
    workspace_root: Path,
    project_root: Path | None = None,
) -> None:
    generated_root = workspace_root / "validation" / "feature_checklists" / "generated"
    generated_root.mkdir(parents=True, exist_ok=True)
    (generated_root / "checklist.json").write_text(
        json.dumps(checklist.to_dict(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (generated_root / "Checklist.md").write_text(
        _project_checklist_markdown(checklist), encoding="utf-8"
    )
    for feature_checklist in checklist.feature_checklists:
        feature_root = generated_root / _safe_path_segment(feature_checklist.feature_id)
        feature_root.mkdir(parents=True, exist_ok=True)
        (feature_root / "checklist.json").write_text(
            json.dumps(feature_checklist.to_dict(), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        (feature_root / "Checklist.md").write_text(
            _feature_checklist_markdown(feature_checklist), encoding="utf-8"
        )

    if project_root is None:
        return
    test_root = project_root / GENERATED_TEST_DIRECTORY
    test_root.mkdir(parents=True, exist_ok=True)
    for stale in test_root.glob("GeneratedFeatureChecklist_DFC*.cs"):
        stale.unlink()
    legacy = test_root / "GeneratedFeatureChecklistTests.cs"
    if legacy.is_file():
        legacy.unlink()


def persist_generated_feature_test(
    checklist: FeatureChecklist,
    *,
    workspace_root: Path,
    project_root: Path,
    source_code: str,
) -> None:
    generated_root = workspace_root / "validation" / "feature_checklists" / "generated"
    feature_root = generated_root / _safe_path_segment(checklist.feature_id)
    feature_root.mkdir(parents=True, exist_ok=True)
    source_path = feature_root / checklist.test_filename
    source_path.write_text(source_code, encoding="utf-8")
    test_path = project_root / GENERATED_TEST_DIRECTORY / checklist.test_filename
    test_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source_path, test_path)


def load_generated_checklist(workspace_root: Path) -> ProjectFeatureChecklist | None:
    path = workspace_root / "validation" / "feature_checklists" / "generated" / "checklist.json"
    if not path.is_file():
        return None
    payload = json.loads(path.read_text(encoding="utf-8"))
    raw_checklists = payload.get("feature_checklists")
    if not isinstance(raw_checklists, list):
        raise TypeError("Stored generated checklist has no feature_checklists")
    feature_checklists = tuple(
        _feature_checklist_from_dict(item, workspace_root.name) for item in raw_checklists
    )
    if not feature_checklists:
        raise ValueError("Stored generated checklist contains no feature checklists")
    return ProjectFeatureChecklist(
        checklist_version=str(payload.get("checklist_version", "1.2.0")),
        project_id=str(payload.get("project_id", workspace_root.name)),
        model_role=str(payload.get("model_role", "stored")),
        feature_checklists=feature_checklists,
    )


def _feature_checklist_from_dict(payload: object, default_project_id: str) -> FeatureChecklist:
    if not isinstance(payload, Mapping):
        raise TypeError("Stored feature checklist must be an object")
    raw_criteria = payload.get("criteria")
    if not isinstance(raw_criteria, list) or not 1 <= len(raw_criteria) <= max(
        CONFIGURED_CHECKLIST_ITEM_COUNTS
    ):
        raise ValueError("Stored feature checklist must contain 1 to 50 criteria")
    criteria = tuple(
        ChecklistCriterion(
            criterion_id=str(item["criterion_id"]),
            feature_ids=tuple(str(value) for value in item["feature_ids"]),
            title=str(item["title"]),
            category=str(item["category"]),
            setup=str(item["setup"]),
            action=str(item["action"]),
            expected=str(item["expected"]),
            evidence=str(item["evidence"]),
        )
        for item in raw_criteria
        if isinstance(item, Mapping)
    )
    if len(criteria) != len(raw_criteria):
        raise ValueError("Stored feature checklist contains invalid criteria")
    return FeatureChecklist(
        checklist_version=str(payload.get("checklist_version", "1.2.0")),
        checklist_id=str(payload["checklist_id"]),
        project_id=str(payload.get("project_id", default_project_id)),
        feature_id=str(payload["feature_id"]),
        feature_name=str(payload["feature_name"]),
        feature_description=str(payload["feature_description"]),
        feature_origin=str(payload.get("feature_origin", "user")),
        model_role=str(payload.get("model_role", "stored")),
        criteria=criteria,
        source_fingerprint=str(payload.get("source_fingerprint", "")),
    )


def _role_provider(node_name: str) -> str:
    env_name = "LLM_" + node_name.upper() + "_PROVIDER"
    configured = os.environ.get(env_name, "").strip().lower()
    if os.environ.get("MAINFLOW_GAME_BUILDER") == "codex_cli":
        return "codex_cli"
    if os.environ.get("MAINFLOW_GAME_BUILDER") == "claude_code":
        return "claude_code"
    return configured or resolve_feature_provider_from_environment()


def _structured_client(
    provider: str, *, node_name: str, default_model: str, project_root: Path | None = None
) -> StructuredJsonClient:
    if provider == "codex_cli":
        from game_pipeline.codex_cli.structured_json_client import CodexStructuredJsonClient

        if project_root is None:
            raise ValueError("Codex Checklist generation requires a project root")
        return CodexStructuredJsonClient(project_root, node_name, "MAINFLOW_CODEX_MODEL")
    if provider == "claude_code":
        from game_pipeline.claude_code.structured_json_client import ClaudeStructuredJsonClient

        if project_root is None:
            raise ValueError("Claude Checklist generation requires a project root")
        return ClaudeStructuredJsonClient(project_root, node_name)
    if provider == "local":
        return LocalAIJsonClient.from_environment(node_name=node_name, default_model=default_model)
    if provider == "openai":
        return OpenAIJsonClient.from_environment(node_name=node_name)
    if provider == "gemini":
        return GeminiApiClient.from_environment(node_name=node_name)
    raise ValueError(f"Unsupported structured checklist provider: {provider}")


def _checklist_batch_focus(batch_index: int) -> list[str]:
    focuses = (
        ["structure", "binding", "initialization", "runtime trigger", "state transition"],
        ["interaction", "edge cases", "integration", "feedback", "boundary values"],
        ["recovery", "restart", "repetition", "regression", "end-to-end consequence"],
        ["alternate triggers", "action ordering", "state consistency", "dependency handoff"],
        ["sustained use", "interruption", "combined behavior", "final observable outcome"],
    )
    if not 0 <= batch_index < len(focuses):
        raise ValueError("Checklist batch index is out of range")
    return focuses[batch_index]


def _feature_source_fingerprint(feature: FeatureRequirement) -> str:
    fields = (
        "feature_id",
        "name",
        "description",
        "source_text",
        "origin",
        "acceptance_criteria",
        "acceptance_items",
        "supports_feature_ids",
        "dependency_role",
        "checklist",
    )
    payload = {field: feature.get(field) for field in fields}
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _checklist_matches_feature(
    checklist: FeatureChecklist,
    feature: FeatureRequirement,
    feature_index: int,
    project_id: str,
    expected_count: int | None = None,
) -> bool:
    expected_count = expected_count or _feature_checklist_item_count(feature)
    return (
        checklist.project_id == project_id
        and checklist.feature_id == feature["feature_id"]
        and checklist.source_fingerprint == _feature_source_fingerprint(feature)
        and len(checklist.criteria) == expected_count
        and all(
            criterion.criterion_id == f"DFC{feature_index:03d}_{index:02d}"
            and feature["feature_id"] in criterion.feature_ids
            for index, criterion in enumerate(checklist.criteria, start=1)
        )
    )


def checklist_matches_approved_features(
    checklist: ProjectFeatureChecklist | None,
    logic_analysis: LogicAnalysis,
    project_id: str,
) -> bool:
    plan = _checklist_generation_plan(logic_analysis)
    return (
        checklist is not None
        and len(checklist.feature_checklists) == len(plan)
        and all(
            _checklist_matches_feature(candidate, feature, index, project_id, count)
            for candidate, (index, feature, count) in zip(
                checklist.feature_checklists, plan, strict=True
            )
        )
    )


def _schema_with_item_count(schema: dict[str, Any], key: str, count: int) -> dict[str, Any]:
    result = copy.deepcopy(schema)
    result["properties"][key]["minItems"] = count
    result["properties"][key]["maxItems"] = count
    return result


def _checklist_generation_plan(
    logic_analysis: LogicAnalysis,
) -> list[tuple[int, FeatureRequirement, int]]:
    indexed = list(enumerate(logic_analysis["features"], start=1))
    configured = os.environ.get("MAINFLOW_FEATURE_CHECKLIST_TOTAL_ITEMS")
    if configured is None:
        return [
            (index, feature, _feature_checklist_item_count(feature)) for index, feature in indexed
        ]
    budget = int(configured)
    if budget not in CONFIGURED_CHECKLIST_ITEM_COUNTS:
        raise ValueError("Total feature checklist item count must be 10, 20, 30, 40, or 50")
    priority = sorted(
        indexed,
        key=lambda pair: (
            pair[1].get("origin") not in {"user", "user_explicit"},
            not pair[1].get("required", True),
            pair[0],
        ),
    )[:budget]
    counts = {index: 1 for index, _ in priority}
    remaining = budget - len(priority)
    while remaining:
        for index, _ in priority:
            if remaining == 0:
                break
            counts[index] += 1
            remaining -= 1
    return [(index, feature, counts[index]) for index, feature in sorted(priority)]


def _feature_checklist_item_count(feature: FeatureRequirement) -> int:
    configured = os.environ.get("MAINFLOW_FEATURE_CHECKLIST_ITEMS_PER_FEATURE")
    if configured is not None:
        try:
            count = int(configured)
        except ValueError as error:
            raise ValueError(
                "Feature checklist item count must be 10, 20, 30, 40, or 50"
            ) from error
        if count not in CONFIGURED_CHECKLIST_ITEM_COUNTS:
            raise ValueError("Feature checklist item count must be 10, 20, 30, 40, or 50")
        return count
    items = feature.get("acceptance_items")
    if not items:
        return CHECKLIST_BATCH_SIZE
    return min(CHECKLIST_ITEM_COUNT, max(CHECKLIST_BATCH_SIZE, ((len(items) + 9) // 10) * 10))


def _criterion_fingerprint(criterion: ChecklistCriterion) -> str:
    value = f"{criterion.title} {criterion.action} {criterion.expected}".casefold()
    return text_fingerprint(value)


def _validate_criterion(
    feature_index: int,
    criterion_index: int,
    item: Mapping[str, object],
    known_feature_ids: set[str],
    target_feature_id: str,
) -> ChecklistCriterion:
    raw_ids = item.get("feature_ids")
    if not isinstance(raw_ids, list) or not raw_ids:
        raise ValueError("Checklist criterion requires feature_ids")
    feature_ids = tuple(
        dict.fromkeys(str(value).strip() for value in raw_ids if str(value).strip())
    )
    if not feature_ids or set(feature_ids) - known_feature_ids:
        raise ValueError("Checklist criterion references unknown feature ids")
    if target_feature_id not in feature_ids:
        raise ValueError(
            f"Every criterion in {target_feature_id} checklist must reference that feature"
        )
    values: dict[str, str] = {}
    for key in ("title", "category", "setup", "action", "expected", "evidence"):
        value = str(item.get(key, "")).strip()
        if not value:
            raise ValueError(f"Checklist criterion {key} must not be empty")
        values[key] = value[:600]
    if values["category"] not in {
        "structure",
        "binding",
        "runtime",
        "state",
        "interaction",
        "edge_case",
        "integration",
        "feedback",
        "recovery",
        "regression",
    }:
        raise ValueError("Checklist criterion category is invalid")
    return ChecklistCriterion(
        criterion_id=f"DFC{feature_index:03d}_{criterion_index:02d}",
        feature_ids=feature_ids,
        **values,
    )


def _reject_headless_graphics(source: str) -> None:
    """Reject generated screenshot code before it reaches a -nographics Unity process."""
    unsafe_calls = (
        r"\bRenderTexture\b",
        r"\bReadPixels\s*\(",
        r"\bScreenCapture\b",
        r"\bAsyncGPUReadback\b",
        r"\bGraphics\s*\.\s*Blit\s*\(",
        r"\.\s*Render\s*\(",
    )
    if any(re.search(pattern, source) for pattern in unsafe_calls):
        raise ValueError("Generated Unity test uses graphics rendering unavailable in -nographics")


def _validate_test_source(source: str, checklist: FeatureChecklist) -> str:
    normalized = source.strip().replace("UnityEngine.Assertions.Assert.", "NUnit.Framework.Assert.")
    if normalized.startswith("```"):
        raise ValueError("Generated Unity test source must not contain markdown fences")
    required_tokens = (
        "namespace TeamIdle.GameTemplate.DynamicFeatureTests",
        f"class {checklist.test_class_name}",
        '[Category("DynamicFeatureChecklist")]',
        "[UnityTest]",
    )
    if any(token not in normalized for token in required_tokens):
        raise ValueError("Generated Unity test source is missing its required fixture contract")
    forbidden = (
        "UnityEditor",
        "System.IO",
        "System.Net",
        "System.Diagnostics",
        "[Ignore",
        "Assert.Pass",
        "BindingFlags.NonPublic",
    )
    if any(token in normalized for token in forbidden):
        raise ValueError("Generated Unity test source uses a forbidden API or bypass")
    _reject_headless_graphics(normalized)
    method_ids = re.findall(
        r"\[UnityTest\]\s*public\s+IEnumerator\s+(DFC\d{3}_\d{2})[_A-Za-z0-9]*\s*\(",
        normalized,
    )
    expected_ids = [criterion.criterion_id for criterion in checklist.criteria]
    if method_ids != expected_ids:
        raise ValueError(
            "Generated Unity test methods must implement the feature checklist ids in order"
        )
    return normalized + "\n"


def _validate_test_method_source(source: str, criterion_id: str) -> str:
    normalized = source.strip().replace("UnityEngine.Assertions.Assert.", "NUnit.Framework.Assert.")
    normalized = re.sub(
        r"\b(?:NUnit\.Framework\.)?Assert\.LessOrEqual\(\s*([^,()]+?)\s*,\s*([^,()]+?)\s*\)",
        r"NUnit.Framework.Assert.That(\1, NUnit.Framework.Is.LessThanOrEqualTo(\2))",
        normalized,
    )
    normalized = re.sub(
        r"\b([A-Za-z_]\w*)\.isActiveAndEnabled\b",
        r"(\1.enabled && \1.gameObject.activeInHierarchy)",
        normalized,
    )
    if not normalized or chr(96) * 3 in normalized:
        raise ValueError("Generated Unity test body must be nonempty plain C#")
    _reject_headless_graphics(normalized)
    forbidden = (
        "UnityEditor",
        "System.IO",
        "System.Net",
        "System.Diagnostics",
        "[Ignore",
        "Assert.Pass",
        "BindingFlags.NonPublic",
        "namespace ",
        " class ",
        "using ",
    )
    if any(token in f" {normalized} " for token in forbidden):
        raise ValueError("Generated Unity test body uses a forbidden API or declaration")
    if re.search(r"\[(?:Test|TestCase)(?:\s*\(|\s*\])", normalized):
        raise ValueError("Generated Unity test method must use [UnityTest], not [Test]")
    if re.search(r"\b(?:NUnit\.Framework\.)?Assert\.LessOrEqual\s*\(", normalized):
        raise ValueError(
            "NUnit Assert.LessOrEqual is unavailable; use Assert.That(value, Is.LessThanOrEqualTo(limit))"
        )

    # Older providers may still return a complete method. Extract its body, but
    # never trust AI-authored fixture names or method declarations.
    method = re.search(
        r"\bpublic\s+(?:(?:global::)?System\.Collections\.)?IEnumerator\s+"
        r"(?P<name>[A-Za-z_]\w*)\s*\(\s*\)\s*\{",
        normalized,
    )
    timeout = ""
    if method:
        if method.group("name") != criterion_id and not method.group("name").startswith(
            criterion_id + "_"
        ):
            raise ValueError(f"Generated Unity test method must implement only {criterion_id}")
        if (
            len(
                re.findall(
                    r"\bpublic\s+(?:(?:global::)?System\.Collections\.)?IEnumerator\s+"
                    r"\w+\s*\(",
                    normalized,
                )
            )
            != 1
        ):
            raise ValueError("Generated Unity test source must contain one method")
        prefix = normalized[: method.start()]
        if re.sub(r"\[UnityTest\]|\[Timeout\(\d+\)\]|\s", "", prefix):
            raise ValueError("Generated Unity test source contains extra declarations")
        timeout_match = re.search(r"\[Timeout\(\d+\)\]", prefix)
        timeout = timeout_match.group() + "\n" if timeout_match else ""
        if not normalized.endswith("}"):
            raise ValueError("Generated Unity test method has trailing source")
        body = normalized[method.end() : -1].strip()
    else:
        if re.search(r"\b(?:public|private|protected|internal)\s+\w+\s+\w+\s*\(", normalized):
            raise ValueError(f"Generated Unity test method must implement only {criterion_id}")
        body = normalized

    if not body or not re.search(r"\bAssert\.|\bCollectionAssert\.", body):
        raise ValueError("Generated Unity test body requires an executable assertion")
    if re.search(
        r"\bAssert\.That\s*\(\s*(?:false\s*,\s*(?:NUnit\.Framework\.)?Is\.True|true\s*,\s*(?:NUnit\.Framework\.)?Is\.False)\b",
        body,
    ):
        raise ValueError("Generated Unity test must not contain an unconditional failure")
    if re.search(r"\b(?:UnityEngine\.)?Time\.timeScale\s*=", body) and not re.search(
        r"\bfinally\s*\{", body
    ):
        raise ValueError("Generated Unity test must restore Time.timeScale in a finally block")
    if not re.search(r"\byield\s+(?:return|break)\b", body):
        body += "\nyield return null;"
    return (
        f"{timeout}[UnityTest]\npublic IEnumerator {criterion_id}_Check()\n"
        "{\n" + textwrap.indent(body, "    ") + "\n}"
    )


def _assemble_test_source(checklist: FeatureChecklist, methods: list[str]) -> str:
    if len(methods) != len(checklist.criteria):
        raise ValueError(
            f"Unity checklist fixture requires {len(checklist.criteria)} generated methods"
        )
    members = "\n\n".join(textwrap.indent(method, "        ") for method in methods)
    return (
        "using NUnit.Framework;\n"
        "using System.Collections;\n"
        "using System.Linq;\n"
        "using UnityEngine;\n"
        "using UnityEngine.SceneManagement;\n"
        "using UnityEngine.TestTools;\n\n"
        "namespace TeamIdle.GameTemplate.DynamicFeatureTests\n"
        "{\n"
        '    [Category("DynamicFeatureChecklist")]\n'
        f"    public class {checklist.test_class_name}\n"
        "    {\n"
        "        [UnitySetUp]\n"
        "        public IEnumerator LoadGameScene()\n"
        "        {\n"
        "            var previous = TeamIdle.GameTemplate.Core.GameBootstrap.Instance;\n"
        "            if (previous != null)\n"
        "            {\n"
        "                previous.gameObject.SetActive(false);\n"
        "                UnityEngine.Object.Destroy(previous.gameObject);\n"
        "                yield return null;\n"
        "                yield return null;\n"
        "            }\n"
        "            Time.timeScale = 1f;\n"
        '            yield return SceneManager.LoadSceneAsync("Assets/Scenes/Bootstrap.unity", LoadSceneMode.Single);\n'
        "            for (var frame = 0; frame < 10; frame++)\n"
        "                yield return null;\n"
        "        }\n\n"
        "        [UnityTearDown]\n"
        "        public IEnumerator CleanGameScene()\n"
        "        {\n"
        "            Time.timeScale = 1f;\n"
        "            var bootstrap = TeamIdle.GameTemplate.Core.GameBootstrap.Instance;\n"
        "            if (bootstrap != null)\n"
        "            {\n"
        "                bootstrap.gameObject.SetActive(false);\n"
        "                UnityEngine.Object.Destroy(bootstrap.gameObject);\n"
        "                yield return null;\n"
        "                yield return null;\n"
        "            }\n"
        "        }\n\n"
        f"{members}\n"
        "    }\n"
        "}\n"
    )


def _existing_checklist_catalog(source_root: Path) -> list[dict[str, object]]:
    catalog: list[dict[str, object]] = []
    if not source_root.is_dir():
        return catalog
    for path in sorted(source_root.glob("*Validator Checklist*.md")):
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        items = [line.strip()[6:].strip() for line in lines if line.strip().startswith("- [ ]")]
        catalog.append({"name": path.stem, "sample_items": items[:6]})
    return catalog


def _runtime_api_context(
    project_root: Path,
    checklist: FeatureChecklist,
    *,
    feedback: str = "",
    index: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Retrieve exact public signatures instead of serializing tens of thousands of source chars."""

    assets_root = project_root / "Assets"
    if not assets_root.is_dir():
        return {
            "index_version": "unavailable",
            "available_modules": {},
            "retrieved_module_ids": [],
            "project_types": {},
            "rules": ["Use only standard Unity 2D and NUnit public APIs."],
        }
    if index is None:
        index = build_project_context_index(assets_root)
    module_types = index.get("module_types", {})
    selected_module_ids = (
        [str(module_id) for module_id in module_types] if isinstance(module_types, Mapping) else []
    )
    requirement_text = " ".join(
        [
            checklist.feature_name,
            checklist.feature_description,
            *(
                f"{criterion.title} {criterion.action} {criterion.expected}"
                for criterion in checklist.criteria
            ),
        ]
    )
    contract = retrieve_prompt_api_contract(
        index,
        selected_module_ids=selected_module_ids,
        requirement_text=requirement_text,
        max_module_types=8,
        max_dependency_types=8,
    )
    # A compile diagnostic names the exact production type that the generated
    # test called incorrectly. Always expose that type's signatures on repair,
    # even when semantic retrieval omitted it from the first prompt.
    type_items = {
        str(item.get("name")): item
        for item in index.get("types", [])
        if isinstance(item, Mapping) and isinstance(item.get("name"), str)
    }
    project_types = contract.get("project_types", {})
    for type_contract in project_types.values():
        type_contract["api"] = [
            signature for signature in type_contract["api"] if signature.startswith("public ")
        ]
    missing_member_owner = re.findall(
        r"'([A-Za-z_]\w*)' does not contain a definition for '[A-Za-z_]\w*'",
        feedback,
    )
    referenced_methods = re.findall(r"\b([A-Za-z_]\w*)\.([A-Za-z_]\w*)\s*\(", feedback)
    for type_name in set(referenced_methods + [(owner, "") for owner in missing_member_owner]):
        owner, member = type_name
        item = type_items.get(owner)
        if item is None or owner in project_types:
            continue
        signatures = [
            str(api.get("signature"))
            for api in item.get("members", [])
            if isinstance(api, Mapping)
            and api.get("access") == "public"
            and (not member or api.get("name") == member)
        ]
        if signatures:
            project_types[owner] = {
                "namespace": item.get("namespace", ""),
                "bases": item.get("bases", []),
                "module_id": item.get("module_id"),
                "api": signatures,
            }
    return contract


_UNITY_COMPONENT_MEMBERS = {
    "gameObject",
    "transform",
    "enabled",
    "isActiveAndEnabled",
    "name",
    "tag",
    "hideFlags",
    "GetComponent",
    "GetComponents",
    "GetComponentInChildren",
    "GetComponentsInChildren",
    "GetComponentInParent",
    "GetComponentsInParent",
    "TryGetComponent",
    "CompareTag",
    "SendMessage",
    "BroadcastMessage",
}


def _validate_unity_object_lookups(source: str, index: Mapping[str, Any]) -> None:
    """Reject scene/component lookups for indexed plain C# types before Unity compilation."""

    types = {
        str(item.get("name")): item
        for item in index.get("types", [])
        if isinstance(item, Mapping) and isinstance(item.get("name"), str)
    }
    unity_objects = {"Object", "Component", "Behaviour", "MonoBehaviour", "ScriptableObject"}
    unity_components = {"Component", "Behaviour", "MonoBehaviour"}
    for match in re.finditer(
        r"\b(FindObjectOfType|FindFirstObjectByType|FindAnyObjectByType|"
        r"FindObjectsOfType|FindObjectsByType|GetComponent|GetComponents|"
        r"GetComponentInChildren|GetComponentsInChildren|GetComponentInParent|"
        r"GetComponentsInParent|AddComponent)<([\w.]+)>",
        source,
    ):
        method, qualified_type = match.groups()
        type_name = qualified_type.rsplit(".", 1)[-1]
        if type_name not in types:
            continue
        # Unity's component retrieval APIs accept interfaces implemented by
        # components. AddComponent and Object.Find* still require concrete
        # Unity object types.
        if (
            method.startswith(("GetComponent", "TryGetComponent"))
            and types[type_name].get("kind") == "interface"
        ):
            continue
        accepted_bases = unity_components if method.startswith(("Get", "Add")) else unity_objects
        pending = [type_name]
        visited: set[str] = set()
        unknown_base = False
        valid = False
        while pending:
            current = pending.pop()
            if current in accepted_bases:
                valid = True
                break
            if current in visited:
                continue
            visited.add(current)
            definition = types.get(current)
            if definition is None:
                unknown_base = True
                continue
            pending.extend(str(base).rsplit(".", 1)[-1] for base in definition.get("bases", []))
        if not valid and not unknown_base:
            required = (
                "UnityEngine.Component"
                if method.startswith(("Get", "Add"))
                else "UnityEngine.Object"
            )
            raise ValueError(
                f"{method}<{type_name}> requires {required}; "
                f"{type_name} is a plain C# type, so access it through its owning component"
            )


def _validate_project_member_access(source: str, index: Mapping[str, Any]) -> None:
    """Catch accesses to invented public fields on indexed Unity components."""

    types = {
        str(item.get("name")): item
        for item in index.get("types", [])
        if isinstance(item, Mapping) and isinstance(item.get("name"), str)
    }
    bindings = re.findall(
        r"\bvar\s+(\w+)\s*=\s*[^;]*?\b(?:FindObjectOfType|FindFirstObjectByType|"
        r"GetComponent|AddComponent)<([\w.]+)>\s*\(",
        source,
    )
    for variable, qualified_type in bindings:
        type_name = qualified_type.rsplit(".", 1)[-1]
        item = types.get(type_name)
        if item is None:
            continue
        public_members = set(_UNITY_COMPONENT_MEMBERS)
        pending = [type_name]
        visited: set[str] = set()
        while pending:
            current = pending.pop()
            if current in visited or current not in types:
                continue
            visited.add(current)
            definition = types[current]
            public_members.update(
                str(member["name"])
                for member in definition.get("members", [])
                if isinstance(member, Mapping) and member.get("access") == "public"
            )
            pending.extend(str(base).rsplit(".", 1)[-1] for base in definition.get("bases", []))
        for access in re.finditer(rf"\b{re.escape(variable)}\.([A-Za-z_]\w*)", source):
            member_name = access.group(1)
            if member_name[:1].islower() and member_name not in public_members:
                visible = ", ".join(sorted(public_members - _UNITY_COMPONENT_MEMBERS)[:12])
                raise ValueError(
                    f"{type_name}.{member_name} is not a public member; "
                    f"use the actual public API ({visible})"
                )


def _validate_known_component_calls(source: str, contract: Mapping[str, Any]) -> None:
    """Reject obvious missing arguments before a costly Unity compilation pass."""

    project_types = contract.get("project_types", {})
    if not isinstance(project_types, Mapping):
        return
    components = re.findall(
        r"\bvar\s+(\w+)\s*=\s*[^;]*?\b(?:AddComponent|GetComponent|"
        r"GetComponentInChildren|GetComponentInParent|FindObjectOfType|"
        r"FindFirstObjectByType|FindAnyObjectByType)<([\w.]+)>\s*\(",
        source,
    )
    for variable, qualified_type in components:
        type_name = qualified_type.rsplit(".", 1)[-1]
        type_contract = project_types.get(type_name, {})
        if not isinstance(type_contract, Mapping):
            continue
        required_by_member: dict[str, tuple[int, str]] = {}
        for signature in type_contract.get("api", []):
            match = re.match(r"public\s+\S+\s+(\w+)\(([^()]*)\)$", str(signature))
            if not match:
                continue
            member, parameters = match.groups()
            required = sum(
                "=" not in parameter
                for parameter in _split_csharp_parameters(parameters)
                if parameter.strip()
            )
            if member not in required_by_member or required < required_by_member[member][0]:
                required_by_member[member] = (required, str(signature))
        for member, (required, signature) in required_by_member.items():
            calls = re.finditer(
                rf"\b{re.escape(variable)}\.{re.escape(member)}\s*\(([^)]*)\)", source
            )
            for call in calls:
                arguments = call.group(1)
                # Nested calls need a C# parser; let Unity compile those rather than
                # rejecting valid source from this conservative preflight.
                if "(" in arguments:
                    continue
                supplied = len(
                    [
                        argument
                        for argument in _split_csharp_parameters(arguments)
                        if argument.strip()
                    ]
                )
                if supplied < required:
                    raise ValueError(
                        f"{type_name}.{member} requires {required} arguments, "
                        f"but generated test supplied {supplied}: {signature}"
                    )


def _split_csharp_parameters(value: str) -> list[str]:
    """Split only top-level commas, preserving generic type arguments."""
    parts: list[str] = []
    depth = 0
    start = 0
    for index, character in enumerate(value):
        if character == "<":
            depth += 1
        elif character == ">":
            depth = max(0, depth - 1)
        elif character == "," and depth == 0:
            parts.append(value[start:index])
            start = index + 1
    parts.append(value[start:])
    return parts


def _safe_path_segment(value: str) -> str:
    normalized = re.sub(r"[^0-9A-Za-z._-]+", "_", value).strip("._")
    if not normalized:
        raise ValueError("Feature id cannot be converted to a safe path")
    return normalized


def _feature_checklist_markdown(checklist: FeatureChecklist) -> str:
    lines = [
        f"# {checklist.feature_name} | 동적 Feature Checklist",
        "",
        f"- 프로젝트 ID: `{checklist.project_id}`",
        f"- Feature ID: `{checklist.feature_id}`",
        f"- Feature 설명: {checklist.feature_description}",
        f"- 항목 수: {len(checklist.criteria)}",
        "",
    ]
    for item in checklist.criteria:
        lines.extend(
            [
                f"- [ ] **{item.criterion_id} {item.title}**",
                f"  - 관련 Feature: {', '.join(item.feature_ids)}",
                f"  - 준비: {item.setup}",
                f"  - 실행: {item.action}",
                f"  - 기대: {item.expected}",
                f"  - 증거: {item.evidence}",
            ]
        )
    return "\n".join(lines).rstrip() + "\n"


def _project_checklist_markdown(checklist: ProjectFeatureChecklist) -> str:
    lines = [
        "# 프로젝트 Feature Checklist 목록",
        "",
        f"- 프로젝트 ID: `{checklist.project_id}`",
        f"- Feature Checklist 수: {len(checklist.feature_checklists)}",
        "- Checklist당 항목 수: "
        + ", ".join(
            f"{item.feature_id}={len(item.criteria)}" for item in checklist.feature_checklists
        ),
        f"- 전체 검증 항목 수: {len(checklist.criteria)}",
        "",
    ]
    lines.extend(
        f"- `{item.feature_id}` {item.feature_name}: "
        f"`{_safe_path_segment(item.feature_id)}/Checklist.md`"
        for item in checklist.feature_checklists
    )
    return "\n".join(lines).rstrip() + "\n"
