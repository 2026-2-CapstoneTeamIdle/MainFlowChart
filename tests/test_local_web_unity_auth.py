from __future__ import annotations

import importlib.util
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = REPOSITORY_ROOT / "CI" / "CD" / "LocalWeb" / "unity_auth.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("mainflow_local_web_unity_auth", MODULE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


unity_auth = _load_module()


class UnityAuthManagerTests(unittest.TestCase):
    def test_status_reports_account_and_license_separately(self) -> None:
        manager = unity_auth.UnityAuthManager("unity")
        results = [
            subprocess.CompletedProcess(["unity", "--version"], 0, "1.0.0\n", ""),
            subprocess.CompletedProcess(
                ["unity", "auth", "status"], 0, '{"data":{"loggedIn":true}}', ""
            ),
            subprocess.CompletedProcess(
                ["unity", "license", "status"],
                0,
                '{"data":{"active":true,"licenses":[{"product":"Unity Personal"}]}}',
                "",
            ),
        ]

        with patch.object(unity_auth, "_run_unity", side_effect=results):
            snapshot = manager.snapshot()

        self.assertTrue(snapshot["authenticated"])
        self.assertTrue(snapshot["license_active"])
        self.assertEqual(snapshot["license_type"], "Unity Personal")
        self.assertEqual(snapshot["phase"], "licensed")

    def test_login_failure_is_visible_when_license_is_already_active(self) -> None:
        manager = unity_auth.UnityAuthManager("unity")
        manager._last_error = "Unity 로그인이 완료되지 않았습니다: 인증 저장 오류"
        results = [
            subprocess.CompletedProcess(["unity"], 0, "1.0.0", ""),
            subprocess.CompletedProcess(["unity"], 3, '{"data":{"loggedIn":false}}', ""),
            subprocess.CompletedProcess(["unity"], 0, '{"data":{"active":true}}', ""),
        ]
        with patch.object(unity_auth, "_run_unity", side_effect=results):
            snapshot = manager.snapshot()

        self.assertEqual(snapshot["phase"], "failed")
        self.assertTrue(snapshot["license_active"])
        self.assertIn("인증 저장 오류", snapshot["message"])

    def test_docker_auth_commands_keep_default_broker(self) -> None:
        with patch.dict("os.environ", {"MAINFLOW_DOCKER_LOCALWEB": "1"}, clear=True):
            environment = unity_auth._unity_environment()
        self.assertNotIn("UNITY_NO_AUTH_BROKER", environment)

    def test_personal_activation_requires_explicit_eula_acceptance(self) -> None:
        manager = unity_auth.UnityAuthManager("unity")

        with self.assertRaisesRegex(ValueError, "Personal"):
            manager.activate("personal", accept_eula=False)

    def test_personal_activation_uses_official_cli_flags(self) -> None:
        manager = unity_auth.UnityAuthManager("unity")
        activation = subprocess.CompletedProcess(["unity"], 0, "activated", "")
        status_results = [
            subprocess.CompletedProcess(["unity"], 0, "1.0.0", ""),
            subprocess.CompletedProcess(["unity"], 0, '{"authenticated":true}', ""),
            subprocess.CompletedProcess(["unity"], 0, '{"active":true}', ""),
        ]

        with patch.object(
            unity_auth, "_run_unity", side_effect=[activation, *status_results]
        ) as run:
            snapshot = manager.activate("personal", accept_eula=True)

        self.assertEqual(
            run.call_args_list[0].args[1],
            ["license", "activate", "--personal", "--accept-eula"],
        )
        self.assertTrue(snapshot["license_active"])

    def test_auth_url_can_be_read_from_json_output(self) -> None:
        url = "https://id.unity.com/oauth/authorize?state=test"
        self.assertEqual(unity_auth._find_auth_url(f'{{"auth_url":"{url}"}}'), url)

    def test_login_error_detail_reads_pretty_json_after_progress(self) -> None:
        output = (
            '{"type":"progress","message":"auth_url=https://example.com/login"}\n'
            '{\n  "success": false,\n  "errors": [\n'
            '    {"code": "CREDENTIAL_STORE_UNAVAILABLE", "message": "No store available"}\n'
            "  ]\n}\n"
        )
        self.assertEqual(
            unity_auth._login_error_detail(output, 3),
            "CREDENTIAL_STORE_UNAVAILABLE: No store available",
        )


if __name__ == "__main__":
    unittest.main()
