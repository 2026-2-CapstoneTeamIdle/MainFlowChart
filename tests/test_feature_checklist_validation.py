import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from game_pipeline.dynamic_feature_checklist import (
    ChecklistCriterion,
    FeatureChecklist,
    ProjectFeatureChecklist,
    persist_generated_checklist,
    _feature_source_fingerprint,
)
from game_pipeline.feature_checklist_validation import (
    ChecklistResult,
    FeatureChecklistRepairAI,
    FeatureChecklistWorkflow,
    _test_environment_preflight,
    prioritize_game_failures,
)


class FeatureChecklistValidationTest(unittest.TestCase):
    def test_repair_receives_only_first_three_failing_systems(self) -> None:
        failures = [
            ChecklistResult(
                f"DFC{group:03d}_{case:02d}",
                f"system {group}",
                "failed",
                "expected a scene object",
                "test",
            )
            for group in range(1, 6)
            for case in range(1, 11)
        ]
        selected = prioritize_game_failures(failures)
        self.assertEqual(len(selected), 6)
        self.assertEqual({item.feature_id[:6] for item in selected}, {"DFC001", "DFC002", "DFC003"})

    def test_environment_preflight_reports_missing_framework_files(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            issues = _test_environment_preflight(Path(directory))
        self.assertEqual(len(issues), 2)

    def test_compile_repair_targets_failed_test_and_preserves_source(self) -> None:
        generated: list[tuple[str, str]] = []

        class TestGenerator:
            def generate(self, *, checklist, project_root, feedback):
                generated.append((checklist.feature_id, feedback))
                return (
                    "public class Fixture\n{\n"
                    + ("    broken source\n" if not feedback else "    repaired source\n")
                    + "}\n"
                )

        class CompileOutcome:
            def __init__(self, passed: bool) -> None:
                self.status = "passed" if passed else "failed"
                self.issues = (
                    []
                    if passed
                    else [
                        {
                            "severity": "error",
                            "message": "GeneratedFeatureChecklist_DFC001.cs(3,12): error CS1003",
                        }
                    ]
                )
                self.unity_log = "Unity compilation finished"

        features = [
            {
                "feature_id": f"feature-{index:02d}",
                "name": f"Feature {index}",
                "description": "Move",
            }
            for index in (1, 2)
        ]
        checklists = tuple(
            FeatureChecklist(
                checklist_version="1.2.0",
                checklist_id=f"checklist-{index}",
                project_id="test-project",
                feature_id=feature["feature_id"],
                feature_name=feature["name"],
                feature_description=feature["description"],
                feature_origin="user",
                model_role="test",
                criteria=tuple(
                    ChecklistCriterion(
                        criterion_id=f"DFC{index:03d}_{criterion:02d}",
                        feature_ids=(feature["feature_id"],),
                        title="Rule",
                        category="runtime",
                        setup="Setup",
                        action="Action",
                        expected="Expected",
                        evidence="Evidence",
                    )
                    for criterion in range(1, 11)
                ),
                source_fingerprint=_feature_source_fingerprint(feature),
            )
            for index, feature in enumerate(features, start=1)
        )
        with tempfile.TemporaryDirectory() as temporary_directory:
            workspace = Path(temporary_directory) / "workspace"
            project = workspace / "game" / "unity_project"
            project.mkdir(parents=True)
            persist_generated_checklist(
                ProjectFeatureChecklist("1.2.0", "test-project", "test", checklists),
                workspace_root=workspace,
            )
            workflow = FeatureChecklistWorkflow(
                unity_editor="Unity.exe",
                timeout_seconds=30,
                test_generator_factory=TestGenerator,
            )
            outcomes = iter((CompileOutcome(False), CompileOutcome(True)))
            with (
                patch.dict("os.environ", {"MAINFLOW_DYNAMIC_TEST_GENERATION_ATTEMPTS": "2"}),
                patch("builtins.print") as progress,
            ):
                workflow._generate_dynamic_tests(
                    project_id="test-project",
                    logic_analysis={"features": features},  # type: ignore[arg-type]
                    project_root=project,
                    workspace_root=workspace,
                    source_root=workspace,
                    compile_validation=lambda _root: next(outcomes),
                )
            messages = [call.args[0] for call in progress.call_args_list]
            self.assertIn("[FLOW] 동적 Checklist 테스트 1/2: Feature 1 생성 중", messages)
            self.assertIn("[FLOW] 동적 Checklist 테스트 2/2: Feature 2 생성 완료", messages)
            self.assertIn(
                "[FLOW] 동적 Checklist 테스트 1/2: Feature 1 생성 중 (소스 시도 1/2)",
                messages,
            )
            self.assertIn("[FLOW] 동적 Checklist 테스트 전체 컴파일 2/2 · 2개 Feature", messages)
            self.assertEqual(
                [feature_id for feature_id, _ in generated],
                ["feature-01", "feature-02", "feature-01"],
            )
            self.assertIn("3:     broken source", generated[-1][1])
            attempt = workspace / "validation/dynamic_test_generation/compile_attempt_1"
            self.assertIn(
                "broken source",
                (attempt / "GeneratedFeatureChecklist_DFC001.cs").read_text(encoding="utf-8"),
            )
            self.assertTrue((attempt / "diagnostics.json").is_file())

    def test_terminal_compile_failure_keeps_diagnostic_source(self) -> None:
        class TestGenerator:
            def generate(self, *, checklist, project_root, feedback):
                return "public class Fixture\n{\n    broken source\n}\n"

        class CompileOutcome:
            status = "failed"
            issues = [
                {
                    "severity": "error",
                    "message": "GeneratedFeatureChecklist_DFC001.cs(3,12): error CS1003",
                }
            ]
            unity_log = "Unity compilation failed"

        feature = {"feature_id": "feature-01", "name": "Feature 1", "description": "Move"}
        checklist = FeatureChecklist(
            checklist_version="1.2.0",
            checklist_id="checklist-1",
            project_id="test-project",
            feature_id="feature-01",
            feature_name="Feature 1",
            feature_description="Move",
            feature_origin="user",
            model_role="test",
            criteria=tuple(
                ChecklistCriterion(
                    criterion_id=f"DFC001_{index:02d}",
                    feature_ids=("feature-01",),
                    title="Rule",
                    category="runtime",
                    setup="Setup",
                    action="Action",
                    expected="Expected",
                    evidence="Evidence",
                )
                for index in range(1, 11)
            ),
            source_fingerprint=_feature_source_fingerprint(feature),
        )
        with tempfile.TemporaryDirectory() as temporary_directory:
            workspace = Path(temporary_directory) / "workspace"
            project = workspace / "game" / "unity_project"
            project.mkdir(parents=True)
            persist_generated_checklist(
                ProjectFeatureChecklist("1.2.0", "test-project", "test", (checklist,)),
                workspace_root=workspace,
            )
            workflow = FeatureChecklistWorkflow(
                unity_editor="Unity.exe",
                timeout_seconds=30,
                test_generator_factory=TestGenerator,
            )
            with (
                patch.dict("os.environ", {"MAINFLOW_DYNAMIC_TEST_GENERATION_ATTEMPTS": "2"}),
                self.assertRaisesRegex(RuntimeError, "saved sources:.*compile_attempt_2"),
            ):
                workflow._generate_dynamic_tests(
                    project_id="test-project",
                    logic_analysis={"features": [feature]},  # type: ignore[arg-type]
                    project_root=project,
                    workspace_root=workspace,
                    source_root=workspace,
                    compile_validation=lambda _root: CompileOutcome(),
                )
            self.assertTrue(
                (
                    workspace
                    / "validation/dynamic_test_generation/compile_attempt_2/GeneratedFeatureChecklist_DFC001.cs"
                ).is_file()
            )

    def test_rejected_unity_test_response_is_saved_for_diagnosis(self) -> None:
        feedbacks: list[str] = []

        class BadTestGenerator:
            def __init__(self) -> None:
                self.last_response = {
                    "methods": [
                        {
                            "criterion_id": "DFC001_01",
                            "source_code": "public void WrongMethod() {}",
                        }
                    ]
                }
                self.last_expected_ids = ["DFC001_01"]

            def generate(self, **_kwargs):
                feedbacks.append(_kwargs["feedback"])
                raise ValueError(
                    "Generated Unity test method must implement only DFC001_01; got []"
                )

        with tempfile.TemporaryDirectory() as temporary_directory:
            workspace = Path(temporary_directory) / "workspace"
            project = workspace / "game" / "unity_project"
            project.mkdir(parents=True)
            criteria = tuple(
                ChecklistCriterion(
                    criterion_id=f"DFC001_{index:02d}",
                    feature_ids=("feature-01",),
                    title=f"Test {index}",
                    category="runtime",
                    setup="Setup",
                    action="Action",
                    expected="Expected",
                    evidence="Evidence",
                )
                for index in range(1, 11)
            )
            checklist = ProjectFeatureChecklist(
                checklist_version="1.2.0",
                project_id="test-project",
                model_role="test",
                feature_checklists=(
                    FeatureChecklist(
                        checklist_version="1.2.0",
                        checklist_id="checklist-1",
                        project_id="test-project",
                        feature_id="feature-01",
                        feature_name="Movement",
                        feature_description="Move left and right",
                        feature_origin="user",
                        model_role="test",
                        criteria=criteria,
                        source_fingerprint=_feature_source_fingerprint(
                            {
                                "feature_id": "feature-01",
                                "name": "Movement",
                                "description": "Move left and right",
                            }
                        ),
                    ),
                ),
            )
            persist_generated_checklist(checklist, workspace_root=workspace)
            workflow = FeatureChecklistWorkflow(
                unity_editor="Unity.exe",
                timeout_seconds=30,
                test_generator_factory=BadTestGenerator,
            )
            logic_analysis = {
                "features": [
                    {
                        "feature_id": "feature-01",
                        "name": "Movement",
                        "description": "Move left and right",
                    }
                ]
            }

            with (
                patch.dict("os.environ", {"MAINFLOW_DYNAMIC_TEST_GENERATION_ATTEMPTS": "2"}),
                self.assertRaisesRegex(
                    RuntimeError, "response: validation/dynamic_test_generation"
                ),
            ):
                workflow._generate_dynamic_tests(
                    project_id="test-project",
                    logic_analysis=logic_analysis,  # type: ignore[arg-type]
                    project_root=project,
                    workspace_root=workspace,
                    source_root=workspace,
                    compile_validation=lambda _root: None,
                )

            diagnostic = workspace / "validation/dynamic_test_generation/feature-01/attempt_1.json"
            payload = json.loads(diagnostic.read_text(encoding="utf-8"))
            self.assertEqual(payload["expected_ids"], ["DFC001_01"])
            self.assertEqual(
                payload["response"]["methods"][0]["source_code"],
                "public void WrongMethod() {}",
            )
            self.assertIn("public void WrongMethod() {}", feedbacks[1])
            self.assertTrue(diagnostic.with_name("attempt_2.json").is_file())

    def test_nunit_setup_and_missing_tests_are_not_gameplay_failures(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            report = Path(temporary_directory) / "results.xml"
            report.write_text(
                '<test-run><test-case fullname="Tests.DFC001_01_Check" result="Failed">'
                "<failure><message>SetUp : Unhandled log message</message></failure>"
                "</test-case>"
                '<test-case fullname="Tests.DFC001_02_Check" result="Inconclusive" />'
                "</test-run>",
                encoding="utf-8",
            )
            criteria = tuple(
                ChecklistCriterion(
                    criterion_id=f"DFC001_{index:02d}",
                    feature_ids=("feature-01",),
                    title=f"Rule {index}",
                    category="runtime",
                    setup="setup",
                    action="action",
                    expected="expected",
                    evidence="evidence",
                )
                for index in range(1, 3)
            )
            checklist = ProjectFeatureChecklist(
                checklist_version="1.2.0",
                project_id="project",
                model_role="test",
                feature_checklists=(
                    FeatureChecklist(
                        checklist_version="1.2.0",
                        checklist_id="checklist-1",
                        project_id="project",
                        feature_id="feature-01",
                        feature_name="Movement",
                        feature_description="Move",
                        feature_origin="user",
                        model_role="test",
                        criteria=criteria,
                    ),
                ),
            )
            results = FeatureChecklistWorkflow._parse_nunit(report, checklist)
        self.assertEqual([item.failure_kind for item in results], ["test_source", "test_source"])

    def test_shared_one_time_setup_failure_is_one_infrastructure_issue(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            report = Path(temporary_directory) / "results.xml"
            report.write_text(
                '<test-run><test-case fullname="Tests.FC02_Movement" result="Failed">'
                "<failure><message>OneTimeSetUp: Expected greater than 0.0f; But was 0.0f</message>"
                "<stack-trace>Unity Test Runner</stack-trace></failure></test-case>"
                '<test-case fullname="Tests.FC05_Jump" result="Failed">'
                "<failure><message>OneTimeSetUp: Expected greater than 0.0f; But was 0.0f</message>"
                "<stack-trace>Unity Test Runner</stack-trace></failure></test-case></test-run>",
                encoding="utf-8",
            )
            results = FeatureChecklistWorkflow._parse_nunit(report)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].failure_kind, "infrastructure")
        self.assertIn("2 checklist cases", results[0].message)

    def test_nunit_report_and_log_are_saved_before_temporary_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            evidence_root = root / "evidence"

            def run_unity(command, **_kwargs):
                Path(command[command.index("-testResults") + 1]).write_text(
                    '<test-run><test-case fullname="Tests.FC05_Jump" result="Passed" /></test-run>',
                    encoding="utf-8",
                )
                Path(command[command.index("-logFile") + 1]).write_text(
                    "Unity log with setup details", encoding="utf-8"
                )
                return type("Completed", (), {"stdout": "", "stderr": "", "returncode": 0})()

            workflow = FeatureChecklistWorkflow(unity_editor="Unity.exe", timeout_seconds=30)
            with patch("game_pipeline.feature_checklist_validation.subprocess.run", run_unity):
                results, _ = workflow._run_tests(root, evidence_root=evidence_root, attempt_index=2)
            self.assertEqual(results[0].status, "passed")
            self.assertTrue((evidence_root / "attempt_2.xml").is_file())
            self.assertIn(
                "setup details", (evidence_root / "attempt_2.log").read_text(encoding="utf-8")
            )

    def test_only_invalid_feature_test_is_regenerated(self) -> None:
        criteria = [
            ChecklistCriterion(
                criterion_id=f"DFC{index:03d}_01",
                feature_ids=(f"feature-{index:02d}",),
                title=f"Rule {index}",
                category="runtime",
                setup="setup",
                action="action",
                expected="expected",
                evidence="evidence",
            )
            for index in (1, 2)
        ]
        checklist = ProjectFeatureChecklist(
            checklist_version="1.2.0",
            project_id="project",
            model_role="test",
            feature_checklists=tuple(
                FeatureChecklist(
                    checklist_version="1.2.0",
                    checklist_id=f"checklist-{index}",
                    project_id="project",
                    feature_id=f"feature-{index:02d}",
                    feature_name=f"Feature {index}",
                    feature_description="description",
                    feature_origin="user",
                    model_role="test",
                    criteria=(criterion,),
                )
                for index, criterion in enumerate(criteria, start=1)
            ),
        )
        generated: list[str] = []

        class TestGenerator:
            def generate(self, *, checklist, project_root, feedback):
                generated.append(checklist.feature_id)
                return "generated source"

        class CompileOutcome:
            status = "passed"
            issues = []
            unity_log = "compiled"

        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            workflow = FeatureChecklistWorkflow(
                unity_editor="Unity.exe",
                timeout_seconds=30,
                test_generator_factory=TestGenerator,
            )
            workflow._regenerate_invalid_tests(
                checklist=checklist,
                invalid_tests=[
                    ChecklistResult(
                        "DFC002_01",
                        "Rule 2",
                        "error",
                        "SetUp : bad fixture",
                        "DFC002_01_Check",
                        "test_source",
                    )
                ],
                project_root=root / "unity",
                workspace_root=root / "workspace",
                compile_validation=lambda _root: CompileOutcome(),
            )
            self.assertTrue(
                (
                    root
                    / "workspace/validation/feature_checklists/generated/feature-02"
                    / "GeneratedFeatureChecklist_DFC002.cs"
                ).is_file()
            )
        self.assertEqual(generated, ["feature-02"])

    def test_framework_failure_never_calls_game_repair(self) -> None:
        class InfrastructureFailure(FeatureChecklistWorkflow):
            def _run_tests(self, *_args, **_kwargs):
                return (
                    [
                        ChecklistResult(
                            "FRAMEWORK",
                            "Unity Test Framework",
                            "error",
                            "Unity produced no NUnit result",
                            "FeatureChecklist",
                            "infrastructure",
                        )
                    ],
                    "Unity failed",
                )

        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            workflow = InfrastructureFailure(
                unity_editor="Unity.exe",
                timeout_seconds=30,
                repair_ai_factory=lambda: self.fail("game repair must not run"),
            )
            outcome = workflow.run(
                project_root=root / "unity",
                workspace_root=root / "workspace",
                source_root=root / "docs",
                compile_validation=lambda _root: self.fail("compile must not run"),
            )
        self.assertEqual(outcome.status, "skipped")
        self.assertEqual(outcome.issues[0]["code"], "DYNAMIC_TEST_INFRASTRUCTURE_UNAVAILABLE")
        self.assertEqual(outcome.attempts, 1)

    def test_retry_limit_is_capped_at_ten(self) -> None:
        with self.assertRaises(ValueError):
            FeatureChecklistWorkflow(
                unity_editor="Unity.exe",
                timeout_seconds=30,
                max_retries=11,
            )

    def test_nunit_report_maps_each_feature_result(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            report = Path(temporary_directory) / "results.xml"
            report.write_text(
                """<?xml version="1.0" encoding="utf-8"?>
<test-run>
  <test-suite>
    <test-case fullname="Tests.FC02_EightDirectionMovement" result="Passed" />
    <test-case fullname="Tests.FC05_Jump" result="Failed">
      <failure><message>jump velocity was zero</message></failure>
    </test-case>
    <test-case fullname="Tests.FC09_TowerPlacement" result="Skipped" label="Ignored">
      <reason><message>not requested</message></reason>
    </test-case>
    <test-case fullname="Tests.FC13_TowerUpgrade" result="Passed" />
  </test-suite>
</test-run>
""",
                encoding="utf-8",
            )

            results = FeatureChecklistWorkflow._parse_nunit(report)

        self.assertEqual([item.feature_id for item in results], ["FC02", "FC05", "FC09", "FC13"])
        self.assertEqual(
            [item.status for item in results], ["passed", "failed", "skipped", "passed"]
        )
        self.assertEqual(results[1].message, "jump velocity was zero")

    def test_incompatible_static_projectile_test_is_not_sent_for_repair(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            report = Path(temporary_directory) / "results.xml"
            report.write_text(
                '<test-run><test-case fullname="Tests.FC03_AutoAttack" result="Failed" />'
                '<test-case fullname="Tests.FC02_Movement" result="Passed" /></test-run>',
                encoding="utf-8",
            )
            results = FeatureChecklistWorkflow._parse_nunit(
                report, excluded_static_feature_ids={"FC03"}
            )
        self.assertEqual([item.feature_id for item in results], ["FC02"])

    def test_original_docx_is_preserved_and_checked_copy_is_annotated(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source_root = root / "sources"
            source_root.mkdir()
            source = source_root / "[Validator Checklist] 05_점프.docx"
            original_document = (
                '<?xml version="1.0" encoding="utf-8"?>'
                '<w:document xmlns:w="http://schemas.openxmlformats.org/'
                'wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>원본</w:t>'
                "</w:r></w:p><w:sectPr /></w:body></w:document>"
            ).encode()
            with zipfile.ZipFile(source, "w") as archive:
                archive.writestr("word/document.xml", original_document)
            before = source.read_bytes()
            workspace = root / "workspace"
            workspace.mkdir()
            history = [
                {
                    "attempt": 0,
                    "results": [
                        ChecklistResult(
                            "FC05",
                            "점프",
                            "failed",
                            "upward velocity missing",
                            "Tests.FC05_Jump",
                        ).__dict__
                    ],
                }
            ]

            FeatureChecklistWorkflow._copy_checklist_sources(source_root, workspace)
            FeatureChecklistWorkflow._write_records(workspace, history, source_root)

            self.assertEqual(source.read_bytes(), before)
            copied = workspace / "validation/feature_checklists/original" / source.name
            checked = (
                workspace
                / "validation/feature_checklists/checked"
                / "[Validator Checklist] 05_점프_체크본.docx"
            )
            self.assertEqual(copied.read_bytes(), before)
            self.assertTrue(checked.is_file())
            with zipfile.ZipFile(checked) as archive:
                checked_xml = archive.read("word/document.xml").decode("utf-8")
            self.assertIn("upward velocity missing", checked_xml)
            self.assertTrue((workspace / "Feature검증기록.md").is_file())

    def test_ai_plan_rejects_host_owned_test_file(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            protected = root / "Assets/Tests/PlayMode/FeatureChecklistTests.cs"
            protected.parent.mkdir(parents=True)
            protected.write_text("host test", encoding="utf-8")
            ai = object.__new__(FeatureChecklistRepairAI)
            ai.max_files = 8
            payload = json.dumps(
                {
                    "target_files": ["Assets/Tests/PlayMode/FeatureChecklistTests.cs"],
                    "rationale": "cheat",
                    "required_changes": ["weaken test"],
                }
            )

            with self.assertRaises(ValueError):
                ai._parse_plan(payload, root)

    def test_inferred_feature_checklist_is_preserved_as_original_and_checked_copy(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source_root = root / "docs"
            source_root.mkdir()
            workspace = root / "workspace"
            workspace.mkdir()
            feature = {
                "feature_id": "requirement-dependency-01",
                "name": "접촉 피해 연결",
                "description": "적 접촉이 플레이어 체력을 감소시킨다.",
                "source_text": "사용자 요구 의존 기능 추론",
                "origin": "requirement_dependency",
                "rationale": "생존 게임의 접촉 결과가 필요하다.",
                "acceptance_criteria": "접촉 전후 플레이어 체력이 감소한다.",
                "supports_feature_ids": ["feature-01"],
                "checklist": {
                    "preconditions": ["플레이어와 적의 Collider2D가 활성화된다."],
                    "steps": ["적을 플레이어와 접촉시킨다."],
                    "expected_results": ["플레이어 체력이 감소한다."],
                    "failure_signals": ["접촉 후 체력이 변하지 않는다."],
                },
            }

            FeatureChecklistWorkflow._copy_checklist_sources(
                source_root,
                workspace,
                feature_requirements=[feature],  # type: ignore[list-item]
            )
            FeatureChecklistWorkflow._write_records(workspace, [], source_root)

            originals = workspace / "validation/feature_checklists/original"
            generated = next(originals.glob("[[]Generated Validator Checklist[]]*.md"))
            checked = (
                workspace / "validation/feature_checklists/checked" / f"{generated.stem}_체크본.md"
            )
            self.assertIn("플레이어 체력이 감소", generated.read_text(encoding="utf-8"))
            self.assertTrue(checked.is_file())
            self.assertIn("상태: pending", checked.read_text(encoding="utf-8"))

    def test_dynamic_generation_failure_fails_validation(self) -> None:
        class FailingGenerator:
            def generate(self, **_kwargs):
                raise RuntimeError("simulated local checklist truncation")

        logic_analysis = {
            "contract_version": "1.0.0",
            "logic_analysis_id": "logic-test",
            "genre": "플랫포머",
            "viewpoint": "사이드뷰",
            "mood_style": "Fantasy",
            "core_loop": "목표에 도달한다.",
            "features": [
                {
                    "feature_id": "feature-01",
                    "name": "점프",
                    "description": "플레이어가 점프한다.",
                    "source_text": "점프 게임",
                }
            ],
            "criteria": [],
        }
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            workspace = root / "workspace"
            project = workspace / "game/unity_project"
            project.mkdir(parents=True)
            (project / "Assets/Scenes").mkdir(parents=True)
            (project / "Assets/Scenes/Bootstrap.unity").write_text("scene")
            (project / "Assets/Tests/PlayMode").mkdir(parents=True)
            (project / "Packages").mkdir()
            (project / "Packages/manifest.json").write_text(
                '{"dependencies":{"com.unity.test-framework":"1.3.9"}}'
            )
            workflow = FeatureChecklistWorkflow(
                unity_editor="Unity.exe",
                timeout_seconds=30,
                max_retries=0,
                checklist_generator_factory=FailingGenerator,
            )
            with patch.object(workflow, "_run_tests") as run_tests:
                outcome = workflow.run(
                    project_root=project,
                    workspace_root=workspace,
                    source_root=root / "docs",
                    compile_validation=lambda _root: None,
                    project_id="test-project",
                    logic_analysis=logic_analysis,  # type: ignore[arg-type]
                )

            self.assertEqual(outcome.status, "skipped")
            self.assertEqual(outcome.results[0].feature_id, "DYNAMIC_CHECKLIST")
            self.assertEqual(outcome.results[0].status, "skipped")
            self.assertEqual(outcome.issues[0]["code"], "DYNAMIC_TEST_SOURCE_UNAVAILABLE")
            self.assertIn("static fallback is disabled", outcome.log.lower())
            run_tests.assert_not_called()
            records = json.loads(
                (workspace / "validation/feature_checklists/checked/results.json").read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(records["attempts"][0]["checklist_source"], "dynamic_required")
            self.assertEqual(records["attempts"][0]["phase"], "dynamic_generation")


if __name__ == "__main__":
    unittest.main()
