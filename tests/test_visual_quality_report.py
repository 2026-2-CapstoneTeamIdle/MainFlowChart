from __future__ import annotations

import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from game_pipeline.codex_cli.config import CodexHarnessSettings
from game_pipeline.codex_cli.runner import CodexCliResult
from game_pipeline.visual_quality_report import (
    VISUAL_QUALITY_CRITERIA,
    VisualQualityCaptureFrame,
    VisualQualityReviewer,
    build_visual_quality_report,
    compare_source_snapshots,
    render_visual_quality_html,
    snapshot_project_source,
    visual_quality_enabled,
)
from mainflow.contracts import CONTRACT_VERSION
from mainflow.run_flow import build_parser
from mainflow.run_visual_quality_report import build_parser as build_report_parser


def _request():
    return {
        "contract_version": CONTRACT_VERSION,
        "image_style": "Pixel Art",
        "mood_style": "Fantasy",
        "genre": "뱀서류",
        "viewpoint": "탑다운",
        "condition": "플레이어가 몰려오는 적을 피하며 성장한다.",
        "custom_image": None,
    }


def _evaluation() -> dict:
    ratings = {
        "UQ01": 3,
        "UQ02": 3,
        "UQ03": 3,
        "UQ04": 4,
        "UQ05": 3,
        "UQ06": 4,
        "UQ07": 3,
        "UQ08": 3,
        "SQ01": 3,
        "SQ02": 3,
        "SQ03": 3,
        "SQ04": 3,
        "AQ01": 4,
    }
    return {
        "summary": "핵심 HUD는 읽히지만 일부 안내와 지형 경계를 개선할 수 있다.",
        "criteria": [
            {
                "id": criterion.criterion_id,
                "rating": ratings[criterion.criterion_id],
                "reason": "visible evidence",
                "evidence": ["game_3s"],
            }
            for criterion in VISUAL_QUALITY_CRITERIA
        ],
        "mood": {
            "rating": 3,
            "reason": "판타지 요소가 보인다.",
            "uncertainty": "한 장면만 확인했다.",
            "evidence": ["game_3s"],
        },
        "findings": [
            {
                "id": "UI-01",
                "criterion_id": "UQ01",
                "severity": "medium",
                "message": "안내문 대비가 약하다.",
                "recommendation": "불투명 배경을 추가한다.",
                "evidence": ["game_3s"],
                "box": {
                    "capture_id": "game_3s",
                    "x": 0.7,
                    "y": 0.7,
                    "width": 0.2,
                    "height": 0.1,
                },
            }
        ],
    }


def _png() -> bytes:
    output = BytesIO()
    Image.new("RGB", (64, 36), "navy").save(output, format="PNG")
    return output.getvalue()


class VisualQualityReportTest(unittest.TestCase):
    def test_codex_provider_attaches_images_and_uses_structured_result(self) -> None:
        capture = VisualQualityCaptureFrame(
            capture_id="game_3s",
            label="game_3s",
            png=_png(),
            seconds=3.0,
            sequence_id=None,
            frame_index=None,
            direction=None,
        )
        settings = CodexHarnessSettings(
            executable=Path("codex.exe"),
            model="gpt-test",
            reasoning_effort="medium",
            invocation_timeout_seconds=1200,
            total_timeout_seconds=1200,
            max_repairs=0,
        )

        def run(**kwargs):
            self.assertEqual(kwargs["sandbox"], "read-only")
            self.assertEqual(len(kwargs["image_paths"]), 1)
            self.assertTrue(kwargs["image_paths"][0].is_file())
            return CodexCliResult(0, 1.0, _evaluation(), (), kwargs["audit_directory"])

        with (
            patch.dict(
                "os.environ",
                {
                    "LLM_VISUAL_QUALITY_PROVIDER": "codex_cli",
                    "LLM_VISUAL_QUALITY_TIMEOUT_SECONDS": "1200",
                },
                clear=True,
            ),
            patch(
                "game_pipeline.visual_quality_report.CodexHarnessSettings.from_environment",
                return_value=settings,
            ),
            patch("game_pipeline.visual_quality_report.CodexCliRunner.run", side_effect=run),
        ):
            evaluation, provider, model = VisualQualityReviewer().review(
                captures=[capture], request=_request()
            )

        self.assertEqual(evaluation["summary"], _evaluation()["summary"])
        self.assertEqual((provider, model), ("codex_cli", "gpt-test"))

    def test_reference_ratings_reproduce_report_score(self) -> None:
        capture = VisualQualityCaptureFrame(
            capture_id="game_3s",
            label="game_3s",
            png=b"png",
            seconds=3.0,
            sequence_id=None,
            frame_index=None,
            direction=None,
        )
        report = build_visual_quality_report(
            run_id="20261129T120000_12345678",
            project_id="20261129_01",
            request=_request(),
            captures=[capture],
            capture_artifacts={
                "game_3s": {
                    "contract_version": CONTRACT_VERSION,
                    "artifact_id": "capture",
                    "project_id": "20261129_01",
                    "category": "validation",
                    "relative_path": "validation/visual_quality/captures/game_3s.png",
                    "media_type": "image/png",
                    "size_bytes": 3,
                    "sha256": "0" * 64,
                    "created_at": "now",
                    "producer": "test",
                }
            },
            evaluation=_evaluation(),
            provider="openai",
            model="gpt-6",
            source_integrity={"changes": {}, "unchanged": True},
        )

        self.assertEqual(report["score"], 55.81)
        self.assertEqual(report["scope"], "validated_game")
        self.assertEqual(report["category_scores"]["UI"], 56.25)
        self.assertEqual(report["category_scores"]["UI Text"], 50.0)
        self.assertEqual(report["category_scores"]["Sprites & Tiles"], 50.0)
        self.assertEqual(report["category_scores"]["Sprite Animation Continuity"], 75.0)
        self.assertEqual(report["repair_directives"][0]["category"], "visual_presentation")
        self.assertEqual(report["repair_directives"][0]["evidence"], ["game_3s"])
        rendered = render_visual_quality_html(report)
        self.assertIn("게임 UI·스프라이트 시각 품질 평가", rendered)
        self.assertIn("captures/game_3s.png", rendered)
        self.assertIn("UI-01", rendered)

    def test_rubric_includes_tile_repetition_and_placement_scale(self) -> None:
        definitions = {item.criterion_id: item.description for item in VISUAL_QUALITY_CRITERIA}
        self.assertIn("반복 이미지", definitions["SQ03"])
        self.assertIn("상대 크기", definitions["SQ04"])
        prompt = VisualQualityReviewer._prompt(_request())
        self.assertIn("SpriteRenderer DrawMode.Tiled", prompt)
        self.assertIn("relative visual footprint", prompt)
        self.assertIn("visible text for clipping", prompt)

    def test_reviewer_requires_exact_rubric_and_known_capture_evidence(self) -> None:
        payload = _evaluation()
        validated = VisualQualityReviewer._validate(payload, {"game_3s"})
        self.assertIs(validated, payload)

        payload["criteria"][0]["evidence"] = ["missing_capture"]
        with self.assertRaisesRegex(ValueError, "supplied capture IDs"):
            VisualQualityReviewer._validate(payload, {"game_3s"})

        payload = _evaluation()
        payload["criteria"][0]["evidence"] = []
        with self.assertRaisesRegex(ValueError, "supplied capture IDs"):
            VisualQualityReviewer._validate(payload, {"game_3s"})

    def test_source_integrity_reports_added_modified_and_removed_files(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            assets = project / "Assets"
            packages = project / "Packages"
            assets.mkdir()
            packages.mkdir()
            source = assets / "Player.cs"
            removed = packages / "manifest.json"
            source.write_text("before", encoding="utf-8")
            removed.write_text("{}", encoding="utf-8")
            before = snapshot_project_source(project)

            source.write_text("after", encoding="utf-8")
            removed.unlink()
            (assets / "Added.cs").write_text("new", encoding="utf-8")
            result = compare_source_snapshots(before, snapshot_project_source(project), project)

        self.assertFalse(result["unchanged"])
        self.assertEqual(result["changes"]["added"], ["Assets/Added.cs"])
        self.assertEqual(result["changes"]["modified"], ["Assets/Player.cs"])
        self.assertEqual(result["changes"]["removed"], ["Packages/manifest.json"])

    def test_mode_and_cli_flags_are_independent_from_target_comparison(self) -> None:
        self.assertTrue(visual_quality_enabled("enabled"))
        self.assertFalse(visual_quality_enabled("off"))
        arguments = build_parser().parse_args(["--visual-quality-report"])
        self.assertTrue(arguments.visual_quality_report)
        self.assertIsNone(arguments.visual_validation)

        arguments = build_parser().parse_args(["--skip-visual-quality-report"])
        self.assertFalse(arguments.visual_quality_report)

        report_arguments = build_report_parser().parse_args(
            ["--project-id", "20261129_01", "--diagnostic"]
        )
        self.assertTrue(report_arguments.diagnostic)


if __name__ == "__main__":
    unittest.main()
