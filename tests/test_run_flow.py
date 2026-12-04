from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from mainflow.run_flow import (
    REPOSITORY_ROOT,
    configure_console_encoding,
    emit_result,
    load_repository_environment,
    main,
)


class ReconfigurableTextStream(io.TextIOWrapper):
    def close_without_closing_buffer(self):
        self.flush()
        self.detach()


class RunFlowExitTest(unittest.TestCase):
    def test_configurable_generate_keeps_disabled_stages_explicit(self):
        state = {
            "project_id": "20261204_01",
            "game_logic_draft": "draft",
            "game_validation_result": "game",
            "image_draft": "image",
            "sound_draft": "sound",
            "image_validation_result": "image-check",
            "sound_validation_result": "sound-check",
            "integrated_game": "integrated",
            "visual_validation_result": "visual",
        }
        values = {
            "draft": {"status": "generated"},
            "game": {"status": "passed"},
            "image": {"status": "generated", "assets": []},
            "sound": {"status": "generated", "assets": []},
            "image-check": {"status": "passed"},
            "sound-check": {"status": "passed"},
            "integrated": {"status": "integrated"},
            "visual": {"status": "skipped"},
        }
        manager = MagicMock()
        manager.read_json.side_effect = values.__getitem__
        manager.ensure_project.return_value = "workspace/test"
        with (
            patch("mainflow.run_flow.load_request", return_value={}),
            patch("mainflow.run_flow.build_configurable_graph") as graph,
            patch("mainflow.run_flow.ArtifactManager", return_value=manager),
            patch("mainflow.run_flow.emit_result") as emit,
            patch(
                "sys.argv",
                [
                    "mainflow",
                    "--configurable-generate",
                    "--skip-image-assets",
                    "--skip-sound-assets",
                    "--skip-feature-validation",
                    "--skip-visual-validation",
                ],
            ),
            patch.dict("os.environ", {}, clear=True),
        ):
            graph.return_value.invoke.return_value = state
            result = main()
        self.assertEqual(result, 0)
        graph.assert_called_once_with(image=False, sound=False, feature_validation=False)
        self.assertEqual(emit.call_args.args[0]["status"], "generated_with_selected_checks")
        self.assertEqual(emit.call_args.args[0]["options"]["visual_validation"], False)

    def test_repository_env_is_loaded_without_overriding_shell_values(self):
        with patch("mainflow.run_flow.load_dotenv") as load_dotenv:
            load_repository_environment()

        load_dotenv.assert_called_once_with(REPOSITORY_ROOT / ".env", override=False)

    def run_cli(self, status, ai_status="passed"):
        state = {
            key: key
            for key in (
                "project_id",
                "game_validation_result",
                "image_draft",
                "sound_draft",
                "final_validation_result",
                "game_validator_ai_result",
            )
        }
        manager = MagicMock()
        manager.read_json.side_effect = [
            {"status": "passed"},
            {},
            {},
            {"status": status},
            {"status": ai_status},
        ]
        with (
            patch("mainflow.run_flow.load_request", return_value={}),
            patch("mainflow.run_flow.build_graph") as graph,
            patch("mainflow.run_flow.ArtifactManager", return_value=manager),
            patch("sys.argv", ["mainflow"]),
            patch("sys.stdout", new_callable=io.StringIO),
            patch("sys.stderr", new_callable=io.StringIO),
        ):
            graph.return_value.invoke.return_value = state
            manager.ensure_project.return_value = "workspace/test"
            return main()

    def test_final_failure_sets_nonzero_exit_even_if_game_passed(self):
        self.assertEqual(self.run_cli("failed"), 1)

    def test_final_success_sets_zero_exit(self):
        self.assertEqual(self.run_cli("passed"), 0)

    def test_validator_ai_revision_sets_nonzero_exit(self):
        self.assertEqual(self.run_cli("passed", "needs_revision"), 1)

    def test_game_test_uses_asset_free_graph_and_both_validation_results(self):
        state = {
            "project_id": "20261031_01",
            "game_validation_result": "game-validation",
            "visual_validation_result": "visual-validation",
        }
        manager = MagicMock()
        manager.read_json.side_effect = [
            {"status": "passed"},
            {"status": "passed"},
        ]
        with (
            patch("mainflow.run_flow.load_request", return_value={}),
            patch("mainflow.run_flow.build_graph") as production_graph,
            patch("mainflow.run_flow.build_game_test_graph") as game_test_graph,
            patch("mainflow.run_flow.ArtifactManager", return_value=manager),
            patch("sys.argv", ["mainflow", "--game-test"]),
            patch("sys.stdout", new_callable=io.StringIO),
            patch("sys.stderr", new_callable=io.StringIO),
            patch.dict("os.environ", {}, clear=True),
        ):
            game_test_graph.return_value.invoke.return_value = state
            manager.ensure_project.return_value = "workspace/test"
            result = main()

        self.assertEqual(result, 0)
        game_test_graph.assert_called_once_with()
        production_graph.assert_not_called()

    def test_fast_track_reports_unverified_generation_without_gameplay_validation(self):
        state = {
            "project_id": "20261203_01",
            "game_logic_draft": "draft",
            "integrated_game": "integrated",
            "image_draft": "image",
            "sound_draft": "sound",
            "image_validation_result": "image_validation",
            "sound_validation_result": "sound_validation",
        }
        manager = MagicMock()
        manager.read_json.side_effect = {
            "draft": {"status": "generated"},
            "integrated": {"status": "integrated"},
            "image_validation": {"status": "passed"},
            "sound_validation": {"status": "passed"},
            "image": {},
            "sound": {},
        }.get
        with (
            patch("mainflow.run_flow.load_request", return_value={}),
            patch("mainflow.run_flow.build_graph") as production_graph,
            patch("mainflow.run_flow.build_fast_track_graph") as fast_track_graph,
            patch("mainflow.run_flow.ArtifactManager", return_value=manager),
            patch("sys.argv", ["mainflow", "--fast-track"]),
            patch("sys.stdout", new_callable=io.StringIO) as stdout,
            patch("sys.stderr", new_callable=io.StringIO),
            patch.dict("os.environ", {}, clear=True),
        ):
            fast_track_graph.return_value.invoke.return_value = state
            manager.ensure_project.return_value = "workspace/test"
            result = main()

        self.assertEqual(result, 0)
        self.assertEqual(
            json.JSONDecoder().raw_decode(stdout.getvalue())[0]["status"],
            "generated_unverified",
        )
        self.assertEqual(manager.read_json.call_count, 6)
        fast_track_graph.assert_called_once_with()
        production_graph.assert_not_called()

    def test_fast_track_fails_when_required_asset_validation_fails(self):
        state = {
            "project_id": "20261203_01",
            "game_logic_draft": "draft",
            "integrated_game": "integrated",
            "image_draft": "image",
            "sound_draft": "sound",
            "image_validation_result": "image_validation",
            "sound_validation_result": "sound_validation",
        }
        manager = MagicMock()
        manager.read_json.side_effect = {
            "draft": {"status": "generated"},
            "integrated": {"status": "integrated"},
            "image_validation": {
                "status": "failed",
                "issues": [
                    {
                        "code": "image-plan-complete",
                        "severity": "error",
                        "message": "missing sprite",
                    }
                ],
            },
            "sound_validation": {"status": "passed"},
            "image": {},
            "sound": {},
        }.get
        with (
            patch("mainflow.run_flow.load_request", return_value={}),
            patch("mainflow.run_flow.build_fast_track_graph") as graph,
            patch("mainflow.run_flow.ArtifactManager", return_value=manager),
            patch("sys.argv", ["mainflow", "--fast-track"]),
            patch("sys.stdout", new_callable=io.StringIO) as stdout,
            patch("sys.stderr", new_callable=io.StringIO),
            patch.dict("os.environ", {}, clear=True),
        ):
            graph.return_value.invoke.return_value = state
            manager.ensure_project.return_value = "workspace/test"
            result = main()

        self.assertEqual(result, 1)
        self.assertEqual(json.JSONDecoder().raw_decode(stdout.getvalue())[0]["status"], "failed")

    def test_console_encoding_is_reconfigured_for_unicode_output(self):
        buffer = io.BytesIO()
        stream = ReconfigurableTextStream(buffer, encoding="cp949")
        try:
            with patch("sys.stdout", stream), patch("sys.stderr", io.StringIO()):
                configure_console_encoding()
                print("한글 — Unicode")
                stream.flush()

            self.assertEqual(buffer.getvalue().decode("utf-8").splitlines(), ["한글 — Unicode"])
        finally:
            stream.close_without_closing_buffer()

    def test_game_builder_cli_option_sets_codex_harness_environment(self):
        state = {
            key: key
            for key in (
                "project_id",
                "game_validation_result",
                "image_draft",
                "sound_draft",
                "final_validation_result",
                "game_validator_ai_result",
            )
        }
        manager = MagicMock()
        manager.read_json.side_effect = [
            {"status": "passed"},
            {},
            {},
            {"status": "passed"},
            {"status": "passed"},
        ]
        with (
            patch("mainflow.run_flow.load_request", return_value={}),
            patch("mainflow.run_flow.build_graph") as graph,
            patch("mainflow.run_flow.ArtifactManager", return_value=manager),
            patch("sys.argv", ["mainflow", "--game-builder", "codex-cli"]),
            patch("sys.stdout", new_callable=io.StringIO),
            patch.dict("os.environ", {}, clear=True),
        ):
            graph.return_value.invoke.return_value = state
            manager.ensure_project.return_value = "workspace/test"
            self.assertEqual(main(), 0)
            self.assertEqual(os.environ["MAINFLOW_GAME_BUILDER"], "codex_cli")

    def test_quiet_result_writes_full_json_without_printing_it(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            result_file = Path(temporary_directory) / "workflow_result.json"
            output = {"project_id": "20261103_02", "final_state": {"large": "value"}}
            with patch("sys.stdout", new_callable=io.StringIO) as stdout:
                emit_result(output, result_file, quiet=True)

            self.assertEqual(stdout.getvalue(), "")
            self.assertEqual(json.loads(result_file.read_text(encoding="utf-8")), output)


if __name__ == "__main__":
    unittest.main()
