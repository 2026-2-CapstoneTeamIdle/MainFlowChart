from __future__ import annotations

import json
import os
import tempfile
import unittest
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from game_pipeline.dynamic_feature_checklist import (
    CHECKLIST_BATCH_COUNT,
    CHECKLIST_BATCH_SIZE,
    CHECKLIST_ITEM_COUNT,
    TEST_METHOD_BATCH_COUNT,
    TEST_METHOD_BATCH_SIZE,
    DynamicFeatureChecklistGenerator,
    checklist_matches_approved_features,
    UnityChecklistTestGenerator,
    _assemble_test_source,
    _validate_test_method_source,
    _runtime_api_context,
    _validate_known_component_calls,
    _validate_project_member_access,
    _validate_unity_object_lookups,
    _criterion_fingerprint,
    load_generated_checklist,
    persist_generated_checklist,
    persist_generated_feature_test,
)
from game_pipeline.feature_checklist_validation import FeatureChecklistWorkflow
from game_pipeline.project_context_index import build_project_context_index
from mainflow.contracts import LogicAnalysis


def test_generated_unity_fixture_loads_game_scene_for_each_test() -> None:
    checklist = SimpleNamespace(
        criteria=[object()], test_class_name="GeneratedFeatureChecklist_DFC001"
    )
    source = _assemble_test_source(
        checklist, ["[UnityTest]\npublic IEnumerator DFC001_01_Check() { yield return null; }"]
    )
    assert "using System.Linq;" in source
    assert "[UnitySetUp]" in source
    assert (
        'SceneManager.LoadSceneAsync("Assets/Scenes/Bootstrap.unity", LoadSceneMode.Single)'
        in source
    )
    assert "[UnityTearDown]" in source
    assert "GameBootstrap.Instance" in source


class FakeStructuredClient:
    def __init__(self, response: Mapping[str, Any]) -> None:
        self.response = response
        self.prompts: list[str] = []

    def generate_json(self, prompt: str, _schema: Mapping[str, Any]) -> Mapping[str, Any]:
        self.prompts.append(prompt)
        criteria = self.response.get("criteria")
        if isinstance(criteria, list) and len(criteria) == CHECKLIST_ITEM_COUNT:
            batch_index = (len(self.prompts) - 1) % CHECKLIST_BATCH_COUNT
            start = batch_index * CHECKLIST_BATCH_SIZE
            return {**self.response, "criteria": criteria[start : start + CHECKLIST_BATCH_SIZE]}
        methods = self.response.get("methods")
        if isinstance(methods, list) and len(methods) == CHECKLIST_ITEM_COUNT:
            batch_index = (len(self.prompts) - 1) % TEST_METHOD_BATCH_COUNT
            start = batch_index * TEST_METHOD_BATCH_SIZE
            return {
                **self.response,
                "methods": methods[start : start + TEST_METHOD_BATCH_SIZE],
            }
        return self.response


def _logic_analysis() -> LogicAnalysis:
    return {
        "contract_version": "1.0.0",
        "logic_analysis_id": "logic-test",
        "genre": "플랫포머",
        "viewpoint": "사이드뷰",
        "mood_style": "Fantasy",
        "core_loop": "이동과 점프로 목표에 도달한다.",
        "features": [
            {
                "feature_id": "feature-01",
                "name": "점프",
                "description": "플레이어가 점프한다.",
                "source_text": "점프 게임",
                "origin": "user",
            },
            {
                "feature_id": "requirement-dependency-01",
                "name": "지면 판정",
                "description": "지면에서만 점프를 시작한다.",
                "source_text": "점프 의존 기능",
                "origin": "requirement_dependency",
            },
        ],
        "criteria": [],
    }


def _logic_analysis_with_thirty_items() -> LogicAnalysis:
    logic = _logic_analysis()
    logic["features"] = [
        {**feature, "acceptance_items": [f"규칙 {index}" for index in range(21)]}
        for feature in logic["features"]
    ]
    return logic


class DynamicFeatureChecklistTest(unittest.TestCase):
    def test_total_budget_selects_core_features_and_limits_generated_cases(self) -> None:
        class CountAwareClient:
            def generate_json(self, prompt, schema):
                payload = json.loads(prompt.split("INPUT=", 1)[1])
                feature_id = payload["target_feature"]["feature_id"]
                count = schema["properties"]["criteria"]["maxItems"]
                return {
                    "criteria": [
                        {
                            "feature_ids": [feature_id],
                            "title": f"{feature_id} rule {index}",
                            "category": "runtime",
                            "setup": "Start the scene",
                            "action": f"Perform action {index}",
                            "expected": f"Observe state {index}",
                            "evidence": "Runtime state",
                        }
                        for index in range(count)
                    ]
                }

        logic = _logic_analysis()
        logic["features"] = [
            {
                **logic["features"][0],
                "feature_id": f"feature-{index:02d}",
                "name": f"기능 {index}",
                "origin": "user" if index <= 6 else "requirement_dependency",
            }
            for index in range(1, 17)
        ]
        with patch.dict(os.environ, {"MAINFLOW_FEATURE_CHECKLIST_TOTAL_ITEMS": "10"}):
            checklist = DynamicFeatureChecklistGenerator(CountAwareClient(), "test").generate(
                project_id="limited", logic_analysis=logic, source_root=Path("missing")
            )
            self.assertEqual(len(checklist.criteria), 10)
            self.assertEqual(len(checklist.feature_checklists), 10)
            self.assertTrue(checklist_matches_approved_features(checklist, logic, "limited"))

            class OneMethodClient:
                def generate_json(self, prompt, schema):
                    self_count = schema["properties"]["methods"]["maxItems"]
                    expected = json.loads(prompt.split("EXPECTED_IDS=", 1)[1].split("\n", 1)[0])
                    if self_count != len(expected):
                        raise AssertionError("method schema does not match selected criteria")
                    return {
                        "methods": [
                            {
                                "criterion_id": identifier,
                                "source_code": "Assert.That(true); yield return null;",
                            }
                            for identifier in expected
                        ]
                    }

            source = UnityChecklistTestGenerator(OneMethodClient(), "test").generate(
                checklist=checklist.feature_checklists[0], project_root=Path("missing")
            )
            self.assertIn('[Category("DynamicFeatureChecklist")]', source)

    def test_foreign_text_does_not_collapse_to_empty_duplicate_fingerprint(self) -> None:
        first = SimpleNamespace(title="敵人受擊", action="攻擊敵人", expected="生命下降")
        second = SimpleNamespace(title="敵人死亡", action="擊敗敵人", expected="敵人消失")
        self.assertNotEqual(_criterion_fingerprint(first), _criterion_fingerprint(second))

    def test_unity_assertions_use_nunit_in_generated_fixture(self) -> None:
        method = _validate_test_method_source(
            "UnityEngine.Assertions.Assert.LessOrEqual(1, 2); yield return null;",
            "DFC008_06",
        )
        self.assertIn(
            "NUnit.Framework.Assert.That(1, NUnit.Framework.Is.LessThanOrEqualTo(2))",
            method,
        )
        self.assertNotIn("UnityEngine.Assertions.Assert", method)

    def test_generated_renderer_visibility_uses_available_unity_members(self) -> None:
        method = _validate_test_method_source(
            "Assert.IsTrue(renderer.isActiveAndEnabled); yield return null;",
            "DFC013_01",
        )
        self.assertIn("renderer.enabled && renderer.gameObject.activeInHierarchy", method)

    def test_compile_feedback_exposes_exact_missing_method_signature(self) -> None:
        checklist = SimpleNamespace(
            feature_name="Restart",
            feature_description="Reset collected gems",
            criteria=(),
        )
        contract = _runtime_api_context(
            Path("unity_template"),
            checklist,
            feedback=(
                "error CS7036: required formal parameter 'amount' of "
                "ItemCollectionSystemModule.TrySpend(string, int)"
            ),
        )
        signatures = contract["project_types"]["ItemCollectionSystemModule"]["api"]
        self.assertIn("public bool TrySpend(string itemId, int amount)", signatures)
        with self.assertRaisesRegex(ValueError, "requires 2 arguments"):
            _validate_known_component_calls(
                'var items = new UnityEngine.GameObject("Items").AddComponent<'
                "TeamIdle.GameTemplate.Common.ItemCollectionSystemModule>(); "
                'items.TrySpend("gem");',
                contract,
            )
        with self.assertRaisesRegex(ValueError, "requires 2 arguments"):
            _validate_known_component_calls(
                "var items = UnityEngine.Object.FindFirstObjectByType<"
                "TeamIdle.GameTemplate.Common.ItemCollectionSystemModule>(); "
                'items.TrySpend("gem");',
                contract,
            )

        router_contract = _runtime_api_context(
            Path("unity_template"),
            checklist,
            feedback="'UiRouterModule' does not contain a definition for 'panel'",
        )
        router_api = router_contract["project_types"]["UiRouterModule"]["api"]
        self.assertTrue(any("Show(string routeId)" in item for item in router_api))
        self.assertFalse(any(" panel" in item for item in router_api))

        index = build_project_context_index(Path("unity_template/Assets"))
        source = (
            "var router = UnityEngine.Object.FindObjectOfType<"
            "TeamIdle.GameTemplate.Common.UiRouterModule>(); "
            "Assert.IsNotNull(router.panel);"
        )
        with self.assertRaisesRegex(ValueError, "UiRouterModule.panel is not a public member"):
            _validate_project_member_access(source, index)

    def test_plain_context_cannot_be_looked_up_as_a_unity_object(self) -> None:
        index = build_project_context_index(Path("unity_template/Assets"))
        with self.assertRaisesRegex(
            ValueError,
            "FindObjectOfType<GeneratedFeatureBindingContext> requires UnityEngine.Object",
        ):
            _validate_unity_object_lookups(
                "var context = UnityEngine.Object.FindObjectOfType<"
                "TeamIdle.GameTemplate.Core.GeneratedFeatureBindingContext>();",
                index,
            )
        _validate_unity_object_lookups(
            "var binder = UnityEngine.Object.FindObjectOfType<"
            "TeamIdle.GameTemplate.Core.GeneratedFeatureBinder>();",
            index,
        )

    def test_component_interface_lookup_is_allowed_but_add_is_rejected(self) -> None:
        index = {"types": [{"name": "IHealth", "kind": "interface", "bases": []}]}
        _validate_unity_object_lookups("var health = player.GetComponent<IHealth>();", index)
        _validate_unity_object_lookups("player.TryGetComponent<IHealth>(out var health);", index)
        with self.assertRaisesRegex(ValueError, "AddComponent<IHealth>"):
            _validate_unity_object_lookups("player.AddComponent<IHealth>();", index)

    def test_generic_parameter_commas_do_not_inflate_required_arity(self) -> None:
        contract = {
            "project_types": {
                "Inventory": {"api": ["public bool TrySpend(Dictionary<string, float> prices)"]}
            }
        }
        source = "var inventory = player.AddComponent<Inventory>(); "
        _validate_known_component_calls(source + "inventory.TrySpend(prices);", contract)
        with self.assertRaisesRegex(ValueError, "requires 1 arguments"):
            _validate_known_component_calls(source + "inventory.TrySpend();", contract)

    def test_configured_fifty_checks_generate_and_reload(self) -> None:
        class CriterionClient:
            def __init__(self) -> None:
                self.calls = 0

            def generate_json(self, prompt, _schema):
                payload = json.loads(prompt.split("INPUT=", 1)[1])
                feature_id = payload["target_feature"]["feature_id"]
                batch = payload["batch"]["index"]
                self.calls += 1
                return {
                    "criteria": [
                        {
                            "feature_ids": [feature_id],
                            "title": f"{feature_id} batch {batch} rule {index}",
                            "category": "runtime",
                            "setup": f"Setup {batch}-{index}",
                            "action": f"Action {batch}-{index}",
                            "expected": f"Expected {batch}-{index}",
                            "evidence": f"Evidence {batch}-{index}",
                        }
                        for index in range(10)
                    ]
                }

        client = CriterionClient()
        logic = _logic_analysis()
        with patch.dict(os.environ, {"MAINFLOW_FEATURE_CHECKLIST_ITEMS_PER_FEATURE": "50"}):
            checklist = DynamicFeatureChecklistGenerator(client, "test").generate(
                project_id="configured-50",
                logic_analysis=logic,
                source_root=Path("missing"),
            )
            self.assertEqual(client.calls, 10)
            self.assertEqual(
                [len(item.criteria) for item in checklist.feature_checklists], [50, 50]
            )
            with tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                persist_generated_checklist(checklist, workspace_root=root)
                restored = load_generated_checklist(root)
                self.assertTrue(
                    checklist_matches_approved_features(restored, logic, "configured-50")
                )

    def test_unity_method_accepts_equivalent_enumerator_and_attribute_layout(self) -> None:
        source = (
            "[Timeout(1000)]\n"
            "[UnityTest]\n"
            "public System.Collections.IEnumerator DFC001_01_Check() "
            "{ yield return null; Assert.That(true); }"
        )

        normalized = _validate_test_method_source(source, "DFC001_01")

        self.assertIn("[UnityTest]\npublic IEnumerator DFC001_01_Check()", normalized)
        self.assertIn("[Timeout(1000)]", normalized)

    def test_unity_method_adds_missing_attribute_only_for_expected_method(self) -> None:
        source = "public IEnumerator DFC001_01_Check() { yield return null; Assert.That(true); }"
        self.assertTrue(
            _validate_test_method_source(source, "DFC001_01").startswith("[UnityTest]\n")
        )
        with self.assertRaisesRegex(ValueError, "must implement only"):
            _validate_test_method_source(source, "DFC001_02")

    def test_unity_method_rejects_regular_nunit_test_attribute(self) -> None:
        with self.assertRaisesRegex(ValueError, "must use \\[UnityTest\\]"):
            _validate_test_method_source(
                "[Test] public IEnumerator DFC001_01_Check() { yield return null; }",
                "DFC001_01",
            )

    def test_test_body_receives_host_owned_unity_method(self) -> None:
        source = _validate_test_method_source("yield return null; Assert.That(true);", "DFC001_01")
        self.assertIn("[UnityTest]\npublic IEnumerator DFC001_01_Check()", source)
        self.assertIn("Assert.That(true)", source)
        with self.assertRaisesRegex(ValueError, "requires an executable assertion"):
            _validate_test_method_source("yield return null;", "DFC001_01")

    def test_test_body_rejects_unconditional_failure(self) -> None:
        with self.assertRaisesRegex(ValueError, "unconditional failure"):
            _validate_test_method_source(
                'Assert.That(false, Is.True, "not testable"); yield return null;',
                "DFC001_01",
            )

    def test_test_body_rejects_headless_graphics(self) -> None:
        for source in (
            "var camera = Camera.main; camera.Render(); Assert.That(camera, Is.Not.Null);",
            "var texture = new RenderTexture(640, 360, 24); Assert.That(texture, Is.Not.Null);",
            "image.ReadPixels(new Rect(0, 0, 640, 360), 0, 0); Assert.That(true);",
        ):
            with self.subTest(source=source):
                with self.assertRaisesRegex(ValueError, "unavailable in -nographics"):
                    _validate_test_method_source(source, "DFC001_01")

    def test_test_body_cannot_leave_global_time_paused(self) -> None:
        with self.assertRaisesRegex(ValueError, "restore Time.timeScale"):
            _validate_test_method_source(
                "Time.timeScale = 0f; Assert.That(Time.timeScale, Is.Zero); yield return null;",
                "DFC001_01",
            )
        source = _validate_test_method_source(
            "var previous = Time.timeScale; try { Time.timeScale = 0f; "
            "Assert.That(Time.timeScale, Is.Zero); yield return null; } "
            "finally { Time.timeScale = previous; }",
            "DFC001_01",
        )
        self.assertIn("finally { Time.timeScale = previous; }", source)

    def test_partial_and_stale_checklists_regenerate_only_affected_feature(self) -> None:
        class CriterionClient:
            def __init__(self) -> None:
                self.calls: list[str] = []

            def generate_json(self, prompt, _schema):
                target = json.loads(prompt.split("INPUT=", 1)[1])["target_feature"]["feature_id"]
                self.calls.append(target)
                return {
                    "criteria": [
                        {
                            "feature_ids": [target],
                            "title": f"{target} rule {index}",
                            "category": "runtime",
                            "setup": f"Setup {index}",
                            "action": f"Action {index}",
                            "expected": f"Expected {index}",
                            "evidence": f"Evidence {index}",
                        }
                        for index in range(10)
                    ]
                }

        logic = _logic_analysis()
        first_only = {**logic, "features": logic["features"][:1]}
        client = CriterionClient()
        generator = DynamicFeatureChecklistGenerator(client, "test")
        partial = generator.generate(
            project_id="project", logic_analysis=first_only, source_root=Path("missing")
        )
        assert len(client.calls) == 1
        completed = generator.generate(
            project_id="project",
            logic_analysis=logic,
            source_root=Path("missing"),
            existing=partial,
        )
        self.assertEqual(client.calls, ["feature-01", "requirement-dependency-01"])
        self.assertTrue(checklist_matches_approved_features(completed, logic, "project"))
        changed = {
            **logic,
            "features": [
                {**logic["features"][0], "description": "Changed jump behavior"},
                logic["features"][1],
            ],
        }
        regenerated = generator.generate(
            project_id="project",
            logic_analysis=changed,
            source_root=Path("missing"),
            existing=completed,
        )
        self.assertEqual(client.calls[-1], "feature-01")
        self.assertTrue(checklist_matches_approved_features(regenerated, changed, "project"))

    def test_missing_acceptance_items_uses_ten_checks_per_feature(self) -> None:
        criteria = [
            {
                "feature_ids": ["feature-01", "requirement-dependency-01"],
                "title": f"기본 점프 검증 {index}",
                "category": "runtime",
                "setup": "플레이어와 지면을 생성한다.",
                "action": "점프 입력을 보낸다.",
                "expected": "플레이어가 상승한다.",
                "evidence": "위치 전후 비교",
            }
            for index in range(1, 11)
        ]
        client = FakeStructuredClient({"criteria": criteria})
        checklist = DynamicFeatureChecklistGenerator(client, "test").generate(
            project_id="20261122_01",
            logic_analysis=_logic_analysis(),
            source_root=Path("missing"),
        )
        self.assertEqual(len(client.prompts), 2)
        self.assertEqual(len(checklist.feature_checklists), 2)
        self.assertEqual(len(checklist.criteria), 20)
        self.assertTrue(all(len(item.criteria) == 10 for item in checklist.feature_checklists))

    def test_duplicate_batch_is_regenerated_without_losing_valid_items(self) -> None:
        logic = _logic_analysis()
        logic["features"] = [{**logic["features"][0], "acceptance_items": ["점프가 동작한다."]}]
        valid = [
            {
                "feature_ids": ["feature-01"],
                "title": f"점프 검증 {index}",
                "category": "runtime",
                "setup": "플레이어와 지면을 생성한다.",
                "action": "점프 입력을 보낸다.",
                "expected": "플레이어가 상승한다.",
                "evidence": "위치 전후 비교",
            }
            for index in range(1, 11)
        ]

        class RetryClient:
            prompts: list[str] = []

            def generate_json(self, prompt, _schema):
                self.prompts.append(prompt)
                return {"criteria": [valid[0]] * 10 if len(self.prompts) == 1 else valid}

        client = RetryClient()
        checklist = DynamicFeatureChecklistGenerator(client, "test").generate(
            project_id="20261120_03", logic_analysis=logic, source_root=Path("missing")
        )
        self.assertEqual(len(client.prompts), 2)
        self.assertIn("previous batch was rejected", client.prompts[1])
        self.assertEqual(len(checklist.criteria), 10)
        self.assertEqual(len({item.title for item in checklist.criteria}), 10)

    def test_grouped_feature_generates_one_batch_for_eight_rules(self) -> None:
        logic = _logic_analysis()
        logic["features"] = [
            {
                **logic["features"][0],
                "acceptance_items": [f"점프 규칙 {index}" for index in range(8)],
            }
        ]
        criteria = [
            {
                "feature_ids": ["feature-01"],
                "title": f"점프 검증 {index}",
                "category": "runtime",
                "setup": "플레이어와 지면을 생성한다.",
                "action": "점프 입력을 보낸다.",
                "expected": "플레이어가 상승한다.",
                "evidence": "위치 전후 비교",
            }
            for index in range(1, 11)
        ]
        client = FakeStructuredClient({"criteria": criteria})
        checklist = DynamicFeatureChecklistGenerator(client, "test").generate(
            project_id="20261102_02",
            logic_analysis=logic,
            source_root=Path("missing"),
        )
        self.assertEqual(len(client.prompts), 1)
        self.assertEqual(len(checklist.criteria), 10)
        self.assertIn("점프 규칙 7", client.prompts[0])

        methods = [
            {
                "criterion_id": criterion.criterion_id,
                "source_code": (
                    "[UnityTest]\n"
                    f"public IEnumerator {criterion.criterion_id}_Check() "
                    "{ yield return null; Assert.That(true); }"
                ),
            }
            for criterion in checklist.criteria
        ]
        test_client = FakeStructuredClient({"methods": methods})
        UnityChecklistTestGenerator(test_client, "test").generate(
            checklist=checklist.feature_checklists[0],
            project_root=Path("missing"),
        )
        self.assertEqual(len(test_client.prompts), 1)
        with tempfile.TemporaryDirectory() as temporary_directory:
            workspace = Path(temporary_directory)
            persist_generated_checklist(
                checklist,
                workspace_root=workspace,
                project_root=workspace / "game" / "unity_project",
            )
            restored = load_generated_checklist(workspace)
            self.assertIsNotNone(restored)
            self.assertEqual(len(restored.criteria), 10)

    def test_repository_checklists_each_have_thirty_items(self) -> None:
        docs = Path(__file__).resolve().parents[1] / "docs"
        paths = sorted(docs.glob("*Validator Checklist*.md"))
        self.assertEqual(len(paths), 17)
        for path in paths:
            item_count = sum(
                line.strip().startswith("- [ ]")
                for line in path.read_text(encoding="utf-8").splitlines()
            )
            self.assertEqual(item_count, 30, path.name)

    def test_generates_one_thirty_item_checklist_and_test_file_per_feature(self) -> None:
        criteria = [
            {
                "feature_ids": [
                    "feature-01",
                    "requirement-dependency-01",
                ],
                "title": f"점프 검증 {index}",
                "category": "runtime",
                "setup": "플레이어와 지면을 생성한다.",
                "action": "점프 입력을 한 번 보낸다.",
                "expected": "플레이어의 수직 위치가 증가한다.",
                "evidence": "Rigidbody2D 위치 전후 비교",
            }
            for index in range(1, CHECKLIST_ITEM_COUNT + 1)
        ]
        checklist_client = FakeStructuredClient({"criteria": criteria})
        checklist = DynamicFeatureChecklistGenerator(checklist_client, "test").generate(
            project_id="20261102_01",
            logic_analysis=_logic_analysis_with_thirty_items(),
            source_root=Path("missing"),
        )
        self.assertEqual(len(checklist_client.prompts), 2 * CHECKLIST_BATCH_COUNT)
        self.assertTrue(all("EXACTLY 10" in prompt for prompt in checklist_client.prompts))
        self.assertIn('"index":1', checklist_client.prompts[0])
        self.assertIn('"index":3', checklist_client.prompts[2])
        self.assertEqual(len(checklist.feature_checklists), 2)
        self.assertEqual(len(checklist.criteria), 60)
        self.assertTrue(all(len(item.criteria) == 30 for item in checklist.feature_checklists))
        self.assertEqual(
            [item.feature_id for item in checklist.feature_checklists],
            ["feature-01", "requirement-dependency-01"],
        )

        generated_sources: dict[str, str] = {}
        for feature_checklist in checklist.feature_checklists:
            methods = [
                {
                    "criterion_id": criterion.criterion_id,
                    "source_code": (
                        "[UnityTest]\n"
                        f"public IEnumerator {criterion.criterion_id}_Check() "
                        "{ yield return null; Assert.That(true); }"
                    ),
                }
                for criterion in feature_checklist.criteria
            ]
            test_client = FakeStructuredClient({"methods": methods})
            generated_sources[feature_checklist.feature_id] = UnityChecklistTestGenerator(
                test_client, "test"
            ).generate(
                checklist=feature_checklist,
                project_root=Path("missing"),
                feedback="previous compiler diagnostic",
            )
            self.assertEqual(len(test_client.prompts), TEST_METHOD_BATCH_COUNT)
            self.assertTrue(all("EXACTLY 10" in prompt for prompt in test_client.prompts))
            self.assertTrue(all("runtime_api_contract" in prompt for prompt in test_client.prompts))
            self.assertTrue(
                all("available_runtime_sources" not in prompt for prompt in test_client.prompts)
            )

        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            workspace = root / "workspace" / "20261102_01"
            project = workspace / "game" / "unity_project"
            persist_generated_checklist(
                checklist,
                workspace_root=workspace,
                project_root=project,
            )
            for feature_checklist in checklist.feature_checklists:
                persist_generated_feature_test(
                    feature_checklist,
                    workspace_root=workspace,
                    project_root=project,
                    source_code=generated_sources[feature_checklist.feature_id],
                )
            restored = load_generated_checklist(workspace)
            self.assertIsNotNone(restored)
            self.assertEqual(len(restored.feature_checklists), 2)  # type: ignore[union-attr]
            self.assertEqual(len(restored.criteria), 60)  # type: ignore[union-attr]
            for feature_checklist in checklist.feature_checklists:
                self.assertTrue(
                    (
                        workspace
                        / "validation/feature_checklists/generated"
                        / feature_checklist.feature_id
                        / "checklist.json"
                    ).is_file()
                )
                self.assertTrue(
                    (project / "Assets/Tests/PlayMode" / feature_checklist.test_filename).is_file()
                )

    def test_dynamic_skips_and_missing_tests_are_failures(self) -> None:
        criteria = [
            {
                "feature_ids": ["feature-01", "requirement-dependency-01"],
                "title": f"점프 검증 {index}",
                "category": "runtime",
                "setup": "플레이어와 지면을 생성한다.",
                "action": "점프 입력을 보낸다.",
                "expected": "플레이어가 상승한다.",
                "evidence": "위치 전후 비교",
            }
            for index in range(1, CHECKLIST_ITEM_COUNT + 1)
        ]
        checklist = DynamicFeatureChecklistGenerator(
            FakeStructuredClient({"criteria": criteria}), "test"
        ).generate(
            project_id="20261102_01",
            logic_analysis=_logic_analysis_with_thirty_items(),
            source_root=Path("missing"),
        )
        with tempfile.TemporaryDirectory() as temporary_directory:
            report = Path(temporary_directory) / "results.xml"
            root = ET.Element("test-run")
            suite = ET.SubElement(root, "test-suite")
            ET.SubElement(
                suite,
                "test-case",
                {
                    "fullname": "GeneratedFeatureChecklist_DFC001.DFC001_01_Check",
                    "result": "Skipped",
                    "label": "Ignored",
                },
            )
            ET.ElementTree(root).write(report, encoding="utf-8", xml_declaration=True)
            results = FeatureChecklistWorkflow._parse_nunit(report, checklist)

        self.assertEqual(results[0].feature_id, "DFC001_01")
        self.assertEqual(results[0].status, "failed")
        self.assertEqual(len(results), 60)
        self.assertTrue(all(item.status == "error" for item in results[1:]))

    def test_unity_test_prompt_uses_compact_public_api_contract(self) -> None:
        criteria = [
            {
                "feature_ids": ["feature-01", "requirement-dependency-01"],
                "title": f"점프 API 검증 {index}",
                "category": "runtime",
                "setup": "플레이어를 생성한다.",
                "action": "점프를 호출한다.",
                "expected": "수직 속도가 증가한다.",
                "evidence": "공개 속성을 읽는다.",
            }
            for index in range(1, CHECKLIST_ITEM_COUNT + 1)
        ]
        checklist = (
            DynamicFeatureChecklistGenerator(FakeStructuredClient({"criteria": criteria}), "test")
            .generate(
                project_id="20261103_01",
                logic_analysis=_logic_analysis_with_thirty_items(),
                source_root=Path("missing"),
            )
            .feature_checklists[0]
        )
        methods = [
            {
                "criterion_id": criterion.criterion_id,
                "source_code": (
                    "[UnityTest]\n"
                    f"public IEnumerator {criterion.criterion_id}_Check() "
                    "{ yield return null; Assert.That(true); }"
                ),
            }
            for criterion in checklist.criteria
        ]

        with tempfile.TemporaryDirectory() as temporary_directory:
            project = Path(temporary_directory)
            runtime = project / "Assets/GameTemplate/Runtime/Platformer"
            runtime.mkdir(parents=True)
            (runtime / "PlatformerMovementModule.cs").write_text(
                """namespace TeamIdle.GameTemplate.Runtime
{
    public class PlatformerMovementModule
    {
        public override string ModuleId => \"platformer_movement\";
        public float VerticalSpeed { get; set; }
        public void Jump() { }
        private string SecretImplementation() => \"PRIVATE_SENTINEL\";
    }
}
""",
                encoding="utf-8",
            )
            client = FakeStructuredClient({"methods": methods})
            UnityChecklistTestGenerator(client, "test").generate(
                checklist=checklist,
                project_root=project,
            )

        combined_prompt = "\n".join(client.prompts)
        self.assertIn("Jump", combined_prompt)
        self.assertIn("VerticalSpeed", combined_prompt)
        self.assertNotIn("PRIVATE_SENTINEL", combined_prompt)
        self.assertLess(len(combined_prompt), 45_000)


if __name__ == "__main__":
    unittest.main()
