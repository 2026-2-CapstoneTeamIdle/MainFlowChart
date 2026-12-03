from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = REPOSITORY_ROOT / "CI" / "CD" / "LocalWeb" / "external_auth.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("mainflow_local_web_external_auth", MODULE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


external_auth = _load_module()


class ClaudeAuthManagerTests(unittest.TestCase):
    def test_json_status_reports_authenticated_without_exposing_account(self) -> None:
        version = subprocess.CompletedProcess(["claude", "--version"], 0, "2.1.0\n", "")
        status = subprocess.CompletedProcess(
            ["claude", "auth", "status"],
            0,
            '{"loggedIn":true,"email":"private@example.com"}\n',
            "",
        )
        manager = external_auth.ClaudeAuthManager("claude")

        with patch.object(external_auth, "_run", side_effect=[version, status]):
            snapshot = manager.snapshot()

        self.assertTrue(snapshot["authenticated"])
        self.assertNotIn("private@example.com", json.dumps(snapshot))

    def test_claude_environment_removes_ambient_credentials(self) -> None:
        with patch.dict(
            external_auth.os.environ,
            {"ANTHROPIC_API_KEY": "secret", "CLAUDE_CODE_OAUTH_TOKEN": "token"},
        ):
            environment = external_auth._claude_environment()

        self.assertNotIn("ANTHROPIC_API_KEY", environment)
        self.assertNotIn("CLAUDE_CODE_OAUTH_TOKEN", environment)


class GeminiAuthManagerTests(unittest.TestCase):
    def test_auth_url_is_rejected_instead_of_sent_as_code(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            manager = external_auth.GeminiAuthManager("gemini", directory)
            with self.assertRaisesRegex(ValueError, "인증 코드만"):
                manager.submit_code("https://codeassist.google.com/authcode?code=4/example")

    def test_rejected_code_replaces_stale_login_link(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            manager = external_auth.GeminiAuthManager("gemini", directory)
            first_url = "https://accounts.google.com/o/oauth2/v2/auth?state=first"
            retry_url = "https://accounts.google.com/o/oauth2/v2/auth?state=retry"

            manager._record_gemini_output(first_url)
            manager._record_gemini_output('Skill conflict detected: "optimize-audio"')
            self.assertEqual(manager._pending_snapshot()["auth_url"], first_url)
            self.assertNotIn(first_url, manager._pending_snapshot()["output"])
            self.assertNotIn("Skill conflict", manager._pending_snapshot()["output"])

            manager._record_gemini_output(
                "Failed to authenticate with authorization code: invalid_grant"
            )
            rejected = manager._pending_snapshot()
            self.assertIsNone(rejected["auth_url"])
            self.assertFalse(rejected["needs_code"])
            self.assertIn("invalid_grant", manager._last_error)

            manager._record_gemini_output(retry_url)
            refreshed = manager._pending_snapshot()
            self.assertEqual(refreshed["auth_url"], retry_url)
            self.assertTrue(refreshed["needs_code"])

    def test_rejected_code_stops_cli_retry_loop(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            manager = external_auth.GeminiAuthManager("gemini", directory)
            manager._process = Mock(pid=1234)
            manager._process.poll.return_value = None

            with patch.object(external_auth.os, "killpg", create=True) as killpg:
                manager._record_gemini_output(
                    "Failed to authenticate with authorization code: invalid_grant"
                )

            killpg.assert_called_once_with(1234, external_auth.signal.SIGTERM)
            self.assertIn("invalid_grant", manager._last_error)

    def test_long_terminal_echo_does_not_hide_code_failure(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            manager = external_auth.GeminiAuthManager("gemini", directory)
            manager._record_gemini_output(
                "Enter the authorization code: 4/"
                + "A" * 1200
                + "\r\nFailed to authenticate with authorization code:invalid_grant"
            )
            self.assertIn("invalid_grant", manager._last_error)
            self.assertIsNone(manager._pending_snapshot()["auth_url"])

    def test_generic_cli_retry_message_stops_login(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            manager = external_auth.GeminiAuthManager("gemini", directory)
            manager._process = Mock(pid=4321)
            manager._process.poll.return_value = None
            with patch.object(external_auth.os, "killpg", create=True) as killpg:
                manager._record_gemini_output("Failed to authenticate with user code. Retrying...")
            killpg.assert_called_once_with(4321, external_auth.signal.SIGTERM)
            self.assertIn("교환에 실패", manager._last_error)

    def test_gemini_home_points_to_parent_of_config_directory(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(external_auth.os.environ, {"GEMINI_CLI_HOME": directory}):
                manager = external_auth.GeminiAuthManager("gemini")

            self.assertEqual(manager._config_directory, Path(directory) / ".gemini")

    def test_oauth_cache_is_not_reported_as_verified_authentication(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory)
            (config / "oauth_creds.json").write_text(
                '{"access_token":"secret"}',
                encoding="utf-8",
            )
            version = subprocess.CompletedProcess(["gemini", "--version"], 0, "0.55.1\n", "")
            manager = external_auth.GeminiAuthManager("gemini", config)

            with patch.object(external_auth, "_run", return_value=version):
                snapshot = manager.snapshot()

        self.assertFalse(snapshot["authenticated"])
        self.assertEqual(snapshot["phase"], "cached")
        self.assertNotIn("secret", json.dumps(snapshot))

    def test_malformed_oauth_cache_is_not_reported_as_cached(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory)
            credentials = config / "oauth_creds.json"
            version = subprocess.CompletedProcess(["gemini", "--version"], 0, "0.55.1\n", "")
            manager = external_auth.GeminiAuthManager("gemini", config)

            with patch.object(external_auth, "_run", return_value=version):
                for invalid_cache in ('{"access_token":"secret"', '{"unrelated":"value"}'):
                    credentials.write_text(invalid_cache, encoding="utf-8")
                    snapshot = manager.snapshot()
                    self.assertFalse(snapshot["authenticated"])
                    self.assertEqual(snapshot["phase"], "invalid_cache")
                    self.assertEqual(manager.logout()["phase"], "signed_out")
                    self.assertFalse(credentials.exists())

    def test_oauth_settings_preserve_unrelated_configuration(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory)
            (config / "settings.json").write_text(
                '{"general":{"previewFeatures":true}}', encoding="utf-8"
            )
            manager = external_auth.GeminiAuthManager("gemini", config)

            manager._prepare_oauth_settings()
            payload = json.loads((config / "settings.json").read_text(encoding="utf-8"))

        self.assertTrue(payload["general"]["previewFeatures"])
        self.assertFalse(payload["general"]["enableAutoUpdate"])
        self.assertFalse(payload["general"]["enableAutoUpdateNotification"])
        self.assertEqual(payload["security"]["auth"]["selectedType"], "oauth-personal")

    def test_logout_removes_only_known_oauth_files(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory)
            (config / "oauth_creds.json").write_text("{}", encoding="utf-8")
            (config / "settings.json").write_text("{}", encoding="utf-8")
            manager = external_auth.GeminiAuthManager("gemini", config)
            version = subprocess.CompletedProcess(["gemini", "--version"], 0, "0.55.1\n", "")

            with patch.object(external_auth, "_run", return_value=version):
                snapshot = manager.logout()

            self.assertFalse((config / "oauth_creds.json").exists())
            self.assertTrue((config / "settings.json").exists())

        self.assertFalse(snapshot["authenticated"])

    def test_output_redacts_email_and_long_values(self) -> None:
        long_value = "a" * 100
        auth_code = "4/" + "B" * 25
        output = external_auth._safe_output(
            f"user@example.com {long_value} Enter the authorization code: {auth_code}"
        )

        self.assertNotIn("user@example.com", output)
        self.assertNotIn(long_value, output)
        self.assertNotIn(auth_code, output)


if __name__ == "__main__":
    unittest.main()
