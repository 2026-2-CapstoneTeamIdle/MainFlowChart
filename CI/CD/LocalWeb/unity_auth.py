"""Unity CLI browser authentication and license activation for LocalWeb."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
from collections import deque
from pathlib import Path
from typing import Any

_ANSI_ESCAPE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_URL_PATTERN = re.compile(r"https://[^\s<>\"']+")


class UnityAuthManager:
    """Coordinate Unity account login and activation without exposing credentials."""

    def __init__(self, executable: str | Path | None = None) -> None:
        self._executable = str(executable) if executable else _find_unity_executable()
        self._lock = threading.Lock()
        self._process: subprocess.Popen[str] | None = None
        self._output: deque[str] = deque(maxlen=30)
        self._auth_url: str | None = None
        self._last_error: str | None = None

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            if self._process is not None and self._process.poll() is None:
                return self._pending_snapshot()
            last_error = self._last_error

        if not self._executable:
            return {
                "installed": False,
                "authenticated": False,
                "license_active": False,
                "license_type": None,
                "phase": "unavailable",
                "version": None,
                "message": "Docker 이미지에 Unity CLI가 설치되어 있지 않습니다.",
                "auth_url": None,
                "output": "",
            }

        version = _run_unity(self._executable, ["--version"], timeout=20)
        auth = _run_unity(self._executable, ["auth", "status", "--format", "json"], timeout=30)
        license_result = _run_unity(
            self._executable, ["license", "status", "--format", "json"], timeout=30
        )
        auth_payload = _extract_json(auth.stdout)
        license_payload = _extract_json(license_result.stdout)
        authenticated = auth.returncode == 0 and _auth_is_active(auth_payload)
        license_active = license_result.returncode == 0 and _license_is_active(license_payload)
        license_type = _license_type(license_payload) if license_active else None

        if last_error and not authenticated:
            phase = "failed"
            message = last_error
        elif license_active:
            phase = "licensed"
            message = (
                "Unity 로그인과 라이선스 활성화가 확인되었습니다."
                if authenticated
                else "Unity 라이선스는 활성 상태이며 계정 세션은 로그아웃 상태입니다."
            )
        elif authenticated:
            phase = "activation_required"
            message = "Unity 로그인은 완료되었지만 라이선스 활성화가 필요합니다."
        else:
            phase = "signed_out"
            message = "Unity Editor를 실행하기 전에 Unity 계정 로그인이 필요합니다."
        return {
            "installed": True,
            "authenticated": authenticated,
            "license_active": license_active,
            "license_type": license_type,
            "phase": phase,
            "version": _clean_output(version.stdout)[:200] or "Unity CLI",
            "message": message,
            "auth_url": None,
            "output": "",
        }

    def start_login(self) -> dict[str, Any]:
        current = self.snapshot()
        if current["authenticated"] or current["phase"] == "pending":
            return current
        if not self._executable:
            raise FileNotFoundError("Unity CLI가 설치되어 있지 않습니다.")

        with self._lock:
            self._output.clear()
            self._auth_url = None
            self._last_error = None
            try:
                process = subprocess.Popen(
                    [
                        self._executable,
                        "auth",
                        "login",
                        "--insecure-storage",
                        "--format",
                        "json",
                    ],
                    env=_unity_environment(),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                )
            except OSError as error:
                raise RuntimeError(f"Unity 로그인을 시작하지 못했습니다: {error}") from error
            self._process = process

        threading.Thread(
            target=self._collect_login_output,
            args=(process,),
            daemon=True,
            name="unity-browser-login",
        ).start()
        return self.snapshot()

    def activate(self, mode: str, *, accept_eula: bool = False) -> dict[str, Any]:
        if not self._executable:
            raise FileNotFoundError("Unity CLI가 설치되어 있지 않습니다.")
        if mode not in {"entitlement", "personal"}:
            raise ValueError("라이선스 방식은 entitlement 또는 personal이어야 합니다.")
        if mode == "personal" and not accept_eula:
            raise ValueError("Unity Personal 약관과 자격 조건에 동의해야 활성화할 수 있습니다.")

        arguments = ["license", "activate"]
        if mode == "personal":
            arguments.extend(["--personal", "--accept-eula"])
        result = _run_unity(self._executable, arguments, timeout=180)
        if result.returncode != 0:
            raise RuntimeError(_command_message(result, "Unity 라이선스 활성화에 실패했습니다."))
        with self._lock:
            self._last_error = None
        return self.snapshot()

    def logout(self) -> dict[str, Any]:
        if not self._executable:
            raise FileNotFoundError("Unity CLI가 설치되어 있지 않습니다.")
        result = _run_unity(self._executable, ["auth", "logout"], timeout=30)
        if result.returncode != 0:
            raise RuntimeError(_command_message(result, "Unity 로그아웃에 실패했습니다."))
        with self._lock:
            self._last_error = None
        return self.snapshot()

    def _collect_login_output(self, process: subprocess.Popen[str]) -> None:
        raw_output: list[str] = []
        if process.stdout is not None:
            for raw_line in process.stdout:
                raw_output.append(raw_line)
                line = _clean_output(raw_line)
                if not line:
                    continue
                auth_url = _find_auth_url(raw_line)
                with self._lock:
                    if self._auth_url is None:
                        self._auth_url = auth_url
                    if auth_url:
                        self._output.append("Unity 로그인 주소가 준비되었습니다.")
                    else:
                        self._output.append(_URL_PATTERN.sub("[인증 링크]", line)[:1000])
        return_code = process.wait()
        with self._lock:
            if self._process is process:
                self._process = None
            if return_code == 0:
                self._last_error = None
                self._output.clear()
                self._auth_url = None
            else:
                detail = _login_error_detail("".join(raw_output), return_code)
                self._last_error = f"Unity 로그인이 완료되지 않았습니다: {detail}"

    def _pending_snapshot(self) -> dict[str, Any]:
        return {
            "installed": True,
            "authenticated": False,
            "license_active": False,
            "license_type": None,
            "phase": "pending",
            "version": None,
            "message": "브라우저에서 Unity 계정 로그인을 완료하세요.",
            "auth_url": self._auth_url,
            "output": "\n".join(self._output),
        }


def _find_unity_executable() -> str | None:
    configured = os.environ.get("UNITY_CLI_PATH", "").strip()
    if configured and Path(configured).is_file():
        return configured
    configured_home = os.environ.get("UNITY_CLI_HOME", "").strip()
    if configured_home:
        candidate = Path(configured_home) / "bin" / ("unity.exe" if os.name == "nt" else "unity")
        if candidate.is_file():
            return str(candidate)
    return shutil.which("unity")


def _run_unity(
    executable: str, arguments: list[str], *, timeout: int
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            [executable, *arguments],
            env=_unity_environment(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return subprocess.CompletedProcess(
            [executable, *arguments], 1, "", f"{type(error).__name__}: {error}"
        )


def _unity_environment() -> dict[str, str]:
    environment = os.environ.copy()
    environment["NO_COLOR"] = "1"
    environment["UNITY_NO_CONSENT_PROMPT"] = "1"
    return environment


def _extract_json(value: str) -> dict[str, Any]:
    cleaned = _clean_output(value)
    for start in (index for index, character in enumerate(cleaned) if character == "{"):
        try:
            payload = json.loads(cleaned[start:])
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict):
            return payload
    return {}


def _auth_is_active(payload: dict[str, Any]) -> bool:
    payload = _response_data(payload)
    for key in ("authenticated", "loggedIn", "logged_in", "isAuthenticated"):
        if key in payload:
            return bool(payload[key])
    status = str(payload.get("status", "")).lower()
    return status in {"authenticated", "logged_in", "active", "ok"}


def _license_is_active(payload: dict[str, Any]) -> bool:
    payload = _response_data(payload)
    for key in ("active", "licensed", "isActive", "is_activated"):
        if key in payload:
            return bool(payload[key])
    status = str(payload.get("status", "")).lower()
    return status in {"active", "licensed", "activated", "ok"}


def _license_type(payload: dict[str, Any]) -> str | None:
    payload = _response_data(payload)
    for key in ("type", "licenseType", "license_type", "plan"):
        value = payload.get(key)
        if value:
            return str(value)[:100]
    licenses = payload.get("licenses")
    if isinstance(licenses, list) and licenses and isinstance(licenses[0], dict):
        product = licenses[0].get("product")
        if product:
            return str(product)[:100]
    return None


def _response_data(payload: dict[str, Any]) -> dict[str, Any]:
    data = payload.get("data")
    return data if isinstance(data, dict) else payload


def _find_auth_url(value: str) -> str | None:
    payload = _extract_json(value)
    for key in ("auth_url", "authUrl", "url", "authorization_url"):
        candidate = payload.get(key)
        if isinstance(candidate, str) and candidate.startswith("https://"):
            return candidate
    match = _URL_PATTERN.search(_clean_output(value))
    return match.group(0).rstrip(".,);]") if match else None


def _command_message(result: subprocess.CompletedProcess[str], fallback: str) -> str:
    output = _clean_output(f"{result.stdout}\n{result.stderr}")
    return output[:500] or fallback


def _login_error_detail(output: str, return_code: int) -> str:
    decoder = json.JSONDecoder()
    for index in range(len(output) - 1, -1, -1):
        if output[index] != "{":
            continue
        try:
            payload, _ = decoder.raw_decode(output[index:])
        except json.JSONDecodeError:
            continue
        if not isinstance(payload, dict):
            continue
        errors = payload.get("errors")
        if not isinstance(errors, list):
            continue
        for error in errors:
            if not isinstance(error, dict):
                continue
            code = str(error.get("code", "")).strip()
            message = _URL_PATTERN.sub("[인증 링크]", str(error.get("message", ""))).strip()
            if code or message:
                return f"{code}: {message}".strip(": ")[:300]
    for line in reversed(output.splitlines()):
        cleaned = _URL_PATTERN.sub("[인증 링크]", _clean_output(line))
        if cleaned and cleaned not in {"{", "}", "[", "]", ","}:
            return cleaned[:300]
    return f"종료 코드 {return_code}"


def _clean_output(value: str) -> str:
    return _ANSI_ESCAPE.sub("", value).strip()
