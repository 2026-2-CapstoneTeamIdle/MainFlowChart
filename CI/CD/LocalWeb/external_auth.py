"""Docker-local Claude Code and Gemini CLI login coordination."""

from __future__ import annotations

import codecs
import json
import os
import re
import signal
import shutil
import subprocess
import threading
from collections import deque
from pathlib import Path
from typing import Any

_ANSI_ESCAPE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\))")
_URL_PATTERN = re.compile(r"https://[^\s<>\"']+")
_EMAIL_PATTERN = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE)
_LONG_SECRET_PATTERN = re.compile(r"(?<![A-Za-z0-9_-])[A-Za-z0-9_-]{80,}(?![A-Za-z0-9_-])")
_GOOGLE_AUTH_CODE_PATTERN = re.compile(r"(?<!\w)4/[A-Za-z0-9_-]{10,}")


class ClaudeAuthManager:
    """Manage the official Claude Code browser login in a dedicated volume."""

    def __init__(self, executable: str | Path | None = None) -> None:
        self._executable = (
            str(executable)
            if executable
            else _find_executable("MAINFLOW_CLAUDE_CLI_PATH", "claude")
        )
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
            return _unavailable_snapshot(
                "Docker 이미지에 Claude Code CLI가 설치되어 있지 않습니다."
            )

        version = _run(self._executable, ["--version"], _claude_environment())
        if version.returncode != 0:
            return _unavailable_snapshot(
                _command_message(version, "Claude Code CLI를 실행하지 못했습니다.")
            )

        status = _run(self._executable, ["auth", "status"], _claude_environment())
        payload = _extract_json(status.stdout)
        authenticated = bool(payload.get("loggedIn")) if payload else status.returncode == 0
        if authenticated:
            with self._lock:
                self._last_error = None
            phase = "authenticated"
            message = "Claude Code 로그인이 확인되었습니다."
        elif last_error:
            phase = "failed"
            message = last_error
        else:
            phase = "signed_out"
            message = "Claude Code를 사용하려면 브라우저 로그인이 필요합니다."
        return {
            "installed": True,
            "authenticated": authenticated,
            "phase": phase,
            "version": _command_message(version, "Claude Code CLI"),
            "message": message,
            "auth_url": None,
            "needs_code": False,
            "output": "",
        }

    def start_login(self) -> dict[str, Any]:
        current = self.snapshot()
        if current["authenticated"] or current["phase"] == "pending":
            return current
        if not self._executable:
            raise FileNotFoundError("Claude Code CLI가 설치되어 있지 않습니다.")

        with self._lock:
            self._output.clear()
            self._auth_url = None
            self._last_error = None
            try:
                process = subprocess.Popen(
                    [self._executable, "auth", "login"],
                    env=_claude_environment(),
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                )
            except OSError as error:
                raise RuntimeError(f"Claude Code 로그인을 시작하지 못했습니다: {error}") from error
            self._process = process

        threading.Thread(
            target=self._collect_output,
            args=(process,),
            daemon=True,
            name="claude-browser-login",
        ).start()
        return self.snapshot()

    def submit_code(self, code: str) -> dict[str, Any]:
        value = _validate_code(code)
        with self._lock:
            process = self._process
            if process is None or process.poll() is not None or process.stdin is None:
                raise RuntimeError("진행 중인 Claude Code 로그인이 없습니다.")
            process.stdin.write(f"{value}\n")
            process.stdin.flush()
        return self.snapshot()

    def logout(self) -> dict[str, Any]:
        if not self._executable:
            raise FileNotFoundError("Claude Code CLI가 설치되어 있지 않습니다.")
        result = _run(self._executable, ["auth", "logout"], _claude_environment())
        if result.returncode != 0:
            raise RuntimeError(_command_message(result, "Claude Code 로그아웃에 실패했습니다."))
        with self._lock:
            self._last_error = None
            self._output.clear()
            self._auth_url = None
        return self.snapshot()

    def _collect_output(self, process: subprocess.Popen[str]) -> None:
        if process.stdout is not None:
            for raw_line in process.stdout:
                line = _safe_output(raw_line)
                if not line:
                    continue
                with self._lock:
                    self._output.append(line)
                    self._auth_url = self._auth_url or _first_url(raw_line)
        return_code = process.wait()
        with self._lock:
            if self._process is process:
                self._process = None
            if return_code == 0:
                self._last_error = None
                self._output.clear()
                self._auth_url = None
            else:
                detail = self._output[-1] if self._output else f"종료 코드 {return_code}"
                self._last_error = f"Claude Code 로그인이 완료되지 않았습니다: {detail}"

    def _pending_snapshot(self) -> dict[str, Any]:
        output = "\n".join(self._output)
        return {
            "installed": True,
            "authenticated": False,
            "phase": "pending",
            "version": None,
            "message": "브라우저에서 Claude Code 로그인을 완료하세요.",
            "auth_url": self._auth_url,
            "needs_code": "code" in output.lower() or "코드" in output,
            "output": output,
        }


class GeminiAuthManager:
    """Manage Gemini's official NO_BROWSER OAuth flow through a Linux pseudo terminal."""

    def __init__(
        self,
        executable: str | Path | None = None,
        config_directory: str | Path | None = None,
    ) -> None:
        self._executable = (
            str(executable)
            if executable
            else _find_executable("MAINFLOW_GEMINI_CLI_PATH", "gemini")
        )
        # Gemini CLI treats GEMINI_CLI_HOME as the home directory and then
        # appends ".gemini". An explicit config_directory already points there.
        cli_home = Path(os.environ.get("GEMINI_CLI_HOME") or Path.home())
        self._config_directory = (
            Path(config_directory) if config_directory else cli_home / ".gemini"
        )
        self._lock = threading.Lock()
        self._process: subprocess.Popen[bytes] | None = None
        self._master_fd: int | None = None
        self._output: deque[str] = deque(maxlen=30)
        self._auth_url: str | None = None
        self._last_error: str | None = None

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            if self._process is not None and self._process.poll() is None:
                return self._pending_snapshot()
            last_error = self._last_error

        if not self._executable:
            return _unavailable_snapshot("Docker 이미지에 Gemini CLI가 설치되어 있지 않습니다.")
        version = _run(self._executable, ["--version"], _gemini_environment())
        if version.returncode != 0:
            return _unavailable_snapshot(
                _command_message(version, "Gemini CLI를 실행하지 못했습니다.")
            )

        cached = self._credentials_exist()
        invalid_cache = (self._config_directory / "oauth_creds.json").is_file() and not cached
        if cached:
            phase = "cached"
            message = "Gemini 로그인 캐시가 있습니다. 실제 인증은 Gemini 실행 시 확인됩니다."
        elif invalid_cache:
            phase = "invalid_cache"
            message = "Gemini 로그인 캐시가 손상되었습니다. 로그아웃으로 캐시를 지운 뒤 다시 로그인하세요."
        elif last_error:
            phase = "failed"
            message = last_error
        else:
            phase = "signed_out"
            message = "Gemini를 사용하려면 Google 로그인이 필요합니다."
        return {
            "installed": True,
            "authenticated": False,
            "phase": phase,
            "version": _command_message(version, "Gemini CLI"),
            "message": message,
            "auth_url": None,
            "needs_code": False,
            "output": "",
        }

    def start_login(self) -> dict[str, Any]:
        current = self.snapshot()
        if current["phase"] in {"cached", "invalid_cache", "pending"}:
            return current
        if not self._executable:
            raise FileNotFoundError("Gemini CLI가 설치되어 있지 않습니다.")
        if os.name != "posix":
            raise RuntimeError("Gemini 웹 로그인은 Linux Docker 컨테이너에서만 시작할 수 있습니다.")

        self._prepare_oauth_settings()
        import pty

        master_fd, slave_fd = pty.openpty()
        try:
            process = subprocess.Popen(
                [self._executable],
                env=_gemini_environment(),
                stdin=slave_fd,
                stdout=slave_fd,
                stderr=slave_fd,
                close_fds=True,
                start_new_session=True,
            )
        except OSError as error:
            os.close(master_fd)
            os.close(slave_fd)
            raise RuntimeError(f"Gemini 로그인을 시작하지 못했습니다: {error}") from error
        os.close(slave_fd)
        with self._lock:
            self._process = process
            self._master_fd = master_fd
            self._output.clear()
            self._auth_url = None
            self._last_error = None

        threading.Thread(
            target=self._collect_pty_output,
            args=(process, master_fd),
            daemon=True,
            name="gemini-browser-login",
        ).start()
        return self.snapshot()

    def submit_code(self, code: str) -> dict[str, Any]:
        value = _validate_code(code)
        if not value.startswith("4/") or any(character.isspace() for character in value):
            raise ValueError("Google 페이지에서 복사한 4/로 시작하는 인증 코드만 입력하세요.")
        with self._lock:
            process = self._process
            master_fd = self._master_fd
            if process is None or process.poll() is not None or master_fd is None:
                raise RuntimeError("진행 중인 Gemini 로그인이 없습니다.")
            if not self._auth_url:
                raise RuntimeError("새 Google 로그인 주소가 준비될 때까지 기다려 주세요.")
            os.write(master_fd, f"{value}\n".encode("utf-8"))
        return self.snapshot()

    def logout(self) -> dict[str, Any]:
        """Remove only Gemini OAuth/account files from its dedicated Docker volume."""

        for name in ("oauth_creds.json", "google_accounts.json", "google_account_id"):
            path = self._config_directory / name
            try:
                path.unlink(missing_ok=True)
            except OSError as error:
                raise RuntimeError(f"Gemini 로그인 캐시를 삭제하지 못했습니다: {error}") from error
        with self._lock:
            self._last_error = None
            self._output.clear()
            self._auth_url = None
        return self.snapshot()

    def _credentials_exist(self) -> bool:
        credentials = self._config_directory / "oauth_creds.json"
        try:
            payload = json.loads(credentials.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            return False
        token = payload.get("access_token") if isinstance(payload, dict) else None
        return isinstance(token, str) and bool(token.strip())

    def _prepare_oauth_settings(self) -> None:
        self._config_directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        settings_path = self._config_directory / "settings.json"
        payload: dict[str, Any] = {}
        if settings_path.is_file():
            try:
                loaded = json.loads(settings_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    payload = loaded
            except (OSError, json.JSONDecodeError):
                payload = {}
        security = payload.setdefault("security", {})
        if not isinstance(security, dict):
            security = payload["security"] = {}
        auth = security.setdefault("auth", {})
        if not isinstance(auth, dict):
            auth = security["auth"] = {}
        auth["selectedType"] = "oauth-personal"
        general = payload.setdefault("general", {})
        if not isinstance(general, dict):
            general = payload["general"] = {}
        # The Docker image pins Gemini CLI. Its self-update cannot replace the
        # root-owned installation and otherwise loops before showing OAuth.
        general["enableAutoUpdate"] = False
        general["enableAutoUpdateNotification"] = False
        settings_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        settings_path.chmod(0o600)

    def _collect_pty_output(self, process: subprocess.Popen[bytes], master_fd: int) -> None:
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        buffer = ""
        try:
            while process.poll() is None:
                try:
                    chunk = os.read(master_fd, 4096)
                except OSError:
                    break
                if not chunk:
                    break
                buffer += decoder.decode(chunk)
                lines = buffer.splitlines(keepends=True)
                buffer = lines.pop() if lines and not lines[-1].endswith(("\n", "\r")) else ""
                for line in lines:
                    self._record_gemini_output(line)
                if self._credentials_exist():
                    os.write(master_fd, b"/quit\n")
            if buffer:
                self._record_gemini_output(buffer)
        finally:
            return_code = process.wait()
            try:
                os.close(master_fd)
            except OSError:
                pass
            with self._lock:
                if self._process is process:
                    self._process = None
                    self._master_fd = None
                if self._credentials_exist():
                    self._last_error = None
                    self._output.clear()
                    self._auth_url = None
                elif return_code != 0 and not self._last_error:
                    detail = self._output[-1] if self._output else f"종료 코드 {return_code}"
                    self._last_error = f"Gemini 로그인이 완료되지 않았습니다: {detail}"

    def _record_gemini_output(self, raw_line: str) -> None:
        # A long code echoed by readline can precede the error in one terminal
        # chunk. Inspect the untruncated text before shortening it for display.
        raw_text = _ANSI_ESCAPE.sub("", raw_line)
        raw_lower = raw_text.lower()
        line = _safe_output(raw_line)
        if not line:
            return
        failed_process: subprocess.Popen[bytes] | None = None
        show_line = False
        with self._lock:
            failure_markers = (
                "failed to authenticate with authorization code:",
                "failed to authenticate with user code",
                "authorization code is required",
                "authorization timed out",
            )
            failure = next((marker for marker in failure_markers if marker in raw_lower), None)
            if failure:
                self._auth_url = None
                error_text = _safe_output(raw_text[raw_lower.index(failure) :])
                if "invalid_grant" in raw_lower:
                    self._last_error = (
                        "Google이 인증 코드를 거부했습니다 (invalid_grant). "
                        "이전 로그인 탭과 코드를 폐기하고 새 주소에서 다시 시도하세요."
                    )
                else:
                    self._last_error = (
                        "Google 인증 코드 교환에 실패했습니다"
                        f" ({error_text}). 로그인 버튼을 눌러 다시 시도하세요."
                    )
                failed_process = self._process
                line = error_text
                show_line = True
            else:
                auth_url = _first_url(raw_line)
                if auth_url and auth_url.startswith("https://accounts.google.com/"):
                    self._auth_url = auth_url
                    line = "Google 로그인 주소가 준비되었습니다. 위 버튼으로 여세요."
                    show_line = True
                elif any(
                    marker in line.lower()
                    for marker in (
                        "authorization code",
                        "authentication succeeded",
                        "failed to authenticate",
                        "error authenticating",
                        "timed out",
                    )
                ):
                    show_line = True
            if show_line:
                self._output.append(line)
        if failed_process is not None and failed_process.poll() is None:
            # Gemini CLI retries rejected one-use codes internally. Stop that
            # session so the UI can start a fresh PKCE flow on the next click.
            try:
                os.killpg(failed_process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass

    def _pending_snapshot(self) -> dict[str, Any]:
        output = "\n".join(self._output)
        return {
            "installed": True,
            "authenticated": False,
            "phase": "pending",
            "version": None,
            "message": "Google 로그인 페이지를 열고, 표시된 인증 코드를 아래에 입력하세요.",
            "auth_url": self._auth_url,
            "needs_code": bool(self._auth_url),
            "output": output,
        }


def _find_executable(environment_name: str, command: str) -> str | None:
    configured = os.environ.get(environment_name, "").strip()
    if configured and Path(configured).is_file():
        return configured
    return shutil.which(command)


def _run(
    executable: str, arguments: list[str], environment: dict[str, str]
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            [executable, *arguments],
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return subprocess.CompletedProcess(
            [executable, *arguments], 1, "", f"{type(error).__name__}: {error}"
        )


def _claude_environment() -> dict[str, str]:
    environment = os.environ.copy()
    for name in ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN"):
        environment.pop(name, None)
    environment["NO_COLOR"] = "1"
    return environment


def _gemini_environment() -> dict[str, str]:
    environment = os.environ.copy()
    for name in (
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "GOOGLE_APPLICATION_CREDENTIALS",
        "GOOGLE_GENAI_USE_VERTEXAI",
    ):
        environment.pop(name, None)
    environment["NO_BROWSER"] = "true"
    environment["NO_COLOR"] = "1"
    return environment


def _extract_json(value: str) -> dict[str, Any]:
    cleaned = _ANSI_ESCAPE.sub("", value).strip()
    for start in (index for index, character in enumerate(cleaned) if character == "{"):
        try:
            payload = json.loads(cleaned[start:])
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict):
            return payload
    return {}


def _first_url(value: str) -> str | None:
    match = _URL_PATTERN.search(_ANSI_ESCAPE.sub("", value))
    return match.group(0).rstrip(".,);]") if match else None


def _safe_output(value: str) -> str:
    cleaned = _ANSI_ESCAPE.sub("", value).replace("\x00", "").strip()
    cleaned = _EMAIL_PATTERN.sub("[account]", cleaned)
    cleaned = _LONG_SECRET_PATTERN.sub("[sensitive-value]", cleaned)
    cleaned = _GOOGLE_AUTH_CODE_PATTERN.sub("[auth-code]", cleaned)
    return cleaned[:1000]


def _validate_code(value: str) -> str:
    code = value.strip()
    if not code or len(code) > 4096 or any(character in code for character in "\r\n\x00"):
        raise ValueError("인증 코드가 올바르지 않습니다.")
    return code


def _command_message(result: subprocess.CompletedProcess[str], fallback: str) -> str:
    output = _safe_output(f"{result.stdout}\n{result.stderr}")
    return output[:500] or fallback


def _unavailable_snapshot(message: str) -> dict[str, Any]:
    return {
        "installed": False,
        "authenticated": False,
        "phase": "unavailable",
        "version": None,
        "message": message,
        "auth_url": None,
        "needs_code": False,
        "output": "",
    }
