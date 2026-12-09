"""Local web entry point for configuring and running MainFlowChart."""

from __future__ import annotations

import os
from pathlib import Path

from codex_auth import CodexAuthManager
from external_auth import ClaudeAuthManager, GeminiAuthManager
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from mobile_intake import router as mobile_intake_router
from mobile_intake import watch_mobile_job
from pydantic import BaseModel, Field
from service import (
    FeatureRejectRequest,
    GenerationRequest,
    ProjectRevisionRequest,
    ProjectConversationUpdate,
    LocalWebSettingsStore,
    ModelSettingsUpdate,
    WorkflowJobManager,
    resolve_webgl_preview_file,
    browse_project_directories,
)
from unity_auth import UnityAuthManager

LOCAL_WEB_ROOT = Path(__file__).resolve().parent
STATIC_ROOT = LOCAL_WEB_ROOT / "static"


class LocalWebStaticFiles(StaticFiles):
    """Always refresh the UI scripts when a local Docker image is rebuilt."""

    async def get_response(self, path: str, scope: dict) -> Response:
        response = await super().get_response(path, scope)
        if path.endswith((".js", ".css", ".html")):
            response.headers["Cache-Control"] = "no-store"
        return response


settings_store = LocalWebSettingsStore()
job_manager = WorkflowJobManager(settings_store)
codex_auth_manager = CodexAuthManager()
claude_auth_manager = ClaudeAuthManager()
gemini_auth_manager = GeminiAuthManager()
unity_auth_manager = UnityAuthManager()


class AuthCodeRequest(BaseModel):
    code: str = Field(min_length=1, max_length=4096)


class UnityLicenseActivationRequest(BaseModel):
    mode: str
    accept_eula: bool = False


app = FastAPI(
    title="MainFlowChart Local Web",
    description="Local-only web shell for the MainFlowChart workflow.",
    version="1.6.0",
)
app.include_router(mobile_intake_router)
app.mount("/static", LocalWebStaticFiles(directory=STATIC_ROOT), name="static")


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    """Return the local web application shell."""
    return FileResponse(
        STATIC_ROOT / "index.html",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/notification-sw.js", include_in_schema=False)
def notification_service_worker() -> FileResponse:
    """Serve the notification worker at the origin root so it can control the Web UI."""

    return FileResponse(
        STATIC_ROOT / "notification-sw.js",
        media_type="text/javascript",
        headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"},
    )


@app.get("/api/health")
def health() -> dict[str, str]:
    """Report whether the local web server is available."""
    return {
        "service": "main-flow-chart-local-web",
        "status": "ok",
        "workflow": "connected",
        "contract_version": "3.4.0",
    }


@app.get("/api/directories")
def list_project_directories(path: str | None = None) -> dict[str, object]:
    try:
        return browse_project_directories(path)
    except (OSError, ValueError) as error:
        raise HTTPException(
            status_code=400, detail="폴더를 열 수 없습니다. 접근 가능한 다른 폴더를 선택하세요."
        ) from error


@app.get("/api/codex/auth")
def codex_auth_status() -> dict[str, object]:
    """Return Docker-local Codex CLI installation and login state."""

    return codex_auth_manager.snapshot()


@app.post("/api/codex/auth/device", status_code=202)
def start_codex_device_login() -> dict[str, object]:
    """Start one official Codex device-code login process in memory."""

    try:
        return codex_auth_manager.start_device_login()
    except FileNotFoundError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except RuntimeError as error:
        raise HTTPException(status_code=500, detail=str(error)) from error


@app.post("/api/codex/auth/logout")
def logout_codex() -> dict[str, object]:
    """Remove Docker-local Codex credentials without deleting the auth volume."""

    try:
        return codex_auth_manager.logout()
    except FileNotFoundError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except RuntimeError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@app.get("/api/claude/auth")
def claude_auth_status() -> dict[str, object]:
    """Return Docker-local Claude Code installation and login state."""

    return claude_auth_manager.snapshot()


@app.post("/api/claude/auth/login", status_code=202)
def start_claude_login() -> dict[str, object]:
    try:
        return claude_auth_manager.start_login()
    except FileNotFoundError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except RuntimeError as error:
        raise HTTPException(status_code=500, detail=str(error)) from error


@app.post("/api/claude/auth/code", status_code=202)
def submit_claude_auth_code(request: AuthCodeRequest) -> dict[str, object]:
    try:
        return claude_auth_manager.submit_code(request.code)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except RuntimeError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@app.post("/api/claude/auth/logout")
def logout_claude() -> dict[str, object]:
    try:
        return claude_auth_manager.logout()
    except FileNotFoundError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except RuntimeError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@app.get("/api/gemini/auth")
def gemini_auth_status() -> dict[str, object]:
    """Return Docker-local Gemini CLI installation and cached OAuth state."""

    return gemini_auth_manager.snapshot()


@app.post("/api/gemini/auth/login", status_code=202)
def start_gemini_login() -> dict[str, object]:
    try:
        return gemini_auth_manager.start_login()
    except FileNotFoundError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except RuntimeError as error:
        raise HTTPException(status_code=500, detail=str(error)) from error


@app.post("/api/gemini/auth/code", status_code=202)
def submit_gemini_auth_code(request: AuthCodeRequest) -> dict[str, object]:
    try:
        return gemini_auth_manager.submit_code(request.code)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except RuntimeError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@app.post("/api/gemini/auth/logout")
def logout_gemini() -> dict[str, object]:
    try:
        return gemini_auth_manager.logout()
    except RuntimeError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@app.get("/api/unity/auth")
def unity_auth_status() -> dict[str, object]:
    """Return Docker-local Unity account and Editor license state."""

    return unity_auth_manager.snapshot()


@app.post("/api/unity/auth/login", status_code=202)
def start_unity_login() -> dict[str, object]:
    try:
        return unity_auth_manager.start_login()
    except FileNotFoundError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except RuntimeError as error:
        raise HTTPException(status_code=500, detail=str(error)) from error


@app.post("/api/unity/license/activate")
def activate_unity_license(request: UnityLicenseActivationRequest) -> dict[str, object]:
    try:
        return unity_auth_manager.activate(request.mode, accept_eula=request.accept_eula)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except FileNotFoundError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except RuntimeError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@app.post("/api/unity/auth/logout")
def logout_unity() -> dict[str, object]:
    try:
        return unity_auth_manager.logout()
    except FileNotFoundError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except RuntimeError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@app.get("/api/config/models")
def model_catalog() -> dict[str, object]:
    """Return role choices and only whether each server-side key is configured."""

    return settings_store.public_catalog()


@app.put("/api/config/models")
def update_model_settings(update: ModelSettingsUpdate) -> dict[str, object]:
    """Persist model choices and ignored server-only API-key environment values."""

    try:
        settings_store.save(update)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    return settings_store.public_catalog()


@app.post("/api/jobs", status_code=202)
def create_job(request: GenerationRequest) -> dict[str, object]:
    """Start the Condition-to-Feature approval phase for one generation request."""

    try:
        job = job_manager.create(request)
        if request.mobile_request_id:
            watch_mobile_job(request.mobile_request_id, job)
        return job.snapshot()
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@app.post("/api/projects/import")
def import_project(project_id: str) -> dict[str, object]:
    try:
        return job_manager.import_project(project_id)
    except (ValueError, FileNotFoundError) as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@app.put("/api/jobs/{job_id}/conversation", status_code=204)
def update_project_conversation(job_id: str, update: ProjectConversationUpdate) -> None:
    try:
        job_manager.update_conversation(job_id, update)
    except KeyError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


@app.get("/api/jobs/{job_id}")
def read_job(job_id: str, detail_features: str | None = None) -> dict[str, object]:
    """Return current status, approved-safe metadata, Feature candidates, and logs."""

    try:
        detailed = (
            None if detail_features is None else set(filter(None, detail_features.split(",")))
        )
        return job_manager.get(job_id).snapshot(detail_feature_ids=detailed)
    except KeyError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


@app.post("/api/jobs/{job_id}/messages", status_code=202)
def revise_project(job_id: str, request: ProjectRevisionRequest) -> dict[str, object]:
    _require_unity_license()
    try:
        return job_manager.revise(job_id, request.message, request.image).snapshot()
    except KeyError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except (ValueError, FileNotFoundError) as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@app.get("/api/jobs/{job_id}/attachments/{attachment_id}")
def project_revision_image(job_id: str, attachment_id: str) -> FileResponse:
    try:
        path, media_type = job_manager.revision_image(job_id, attachment_id)
        return FileResponse(path, media_type=media_type, headers={"Cache-Control": "no-store"})
    except KeyError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except (ValueError, FileNotFoundError) as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


@app.get("/api/jobs/{job_id}/project-files")
def project_export_files(job_id: str) -> dict[str, object]:
    try:
        return job_manager.project_export_manifest(job_id)
    except KeyError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except (ValueError, OSError) as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@app.get("/api/jobs/{job_id}/project-file")
def project_export_file(job_id: str, path: str, snapshot: str | None = None) -> FileResponse:
    try:
        return FileResponse(job_manager.project_export_file(job_id, path, snapshot))
    except KeyError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except (ValueError, OSError) as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@app.delete("/api/jobs/{job_id}/project-files/{snapshot}", status_code=204)
def release_project_export(job_id: str, snapshot: str) -> None:
    try:
        job_manager.release_project_export(job_id, snapshot)
    except KeyError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except (ValueError, OSError) as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@app.post("/api/jobs/{job_id}/confirm", status_code=202)
def confirm_job(job_id: str) -> dict[str, object]:
    """Continue the full or asset-free workflow using exactly the shown Features."""

    _require_unity_license()
    try:
        return job_manager.confirm(job_id).snapshot()
    except KeyError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@app.post("/api/jobs/{job_id}/reject", status_code=202)
def reject_job(job_id: str, request: FeatureRejectRequest) -> dict[str, object]:
    """Rerun Condition-to-Feature analysis with one user revision instruction."""

    try:
        return job_manager.reject(job_id, request.feedback).snapshot()
    except KeyError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@app.post("/api/jobs/{job_id}/cancel", status_code=202)
def cancel_job(job_id: str) -> dict[str, object]:
    """Stop feature analysis or game generation and its child process tree."""

    try:
        return job_manager.cancel(job_id).snapshot()
    except KeyError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@app.post("/api/jobs/{job_id}/open-unity")
def open_job_unity_project(job_id: str) -> dict[str, str]:
    """Open a completed or failed job's generated project in Unity Editor."""

    try:
        result = job_manager.open_unity_editor(job_id)
    except KeyError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except FileNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except RuntimeError as error:
        raise HTTPException(status_code=500, detail=str(error)) from error
    return result


@app.post("/api/jobs/{job_id}/open-project-folder")
def open_job_project_folder(job_id: str) -> dict[str, str]:
    """Open the generated Unity project folder on the host."""

    try:
        result = job_manager.open_project_folder(job_id)
    except KeyError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except FileNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except (OSError, RuntimeError) as error:
        raise HTTPException(status_code=500, detail=str(error)) from error
    return result


@app.post("/api/jobs/{job_id}/build-webgl", status_code=202)
def build_job_webgl_preview(job_id: str) -> dict[str, object]:
    """Retry a completed job's WebGL Preview build."""

    _require_unity_license()
    try:
        return job_manager.build_webgl(job_id).snapshot()
    except KeyError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@app.get("/preview/{project_id}", include_in_schema=False)
def redirect_preview(project_id: str) -> RedirectResponse:
    """Normalize Preview URLs so Unity's relative asset paths resolve correctly."""

    return RedirectResponse(url=f"/preview/{project_id}/", status_code=307)


@app.get("/api/preview/{project_id}/files")
def preview_files(project_id: str) -> dict[str, list[str]]:
    try:
        folder = resolve_webgl_preview_file(project_id).parent
    except (ValueError, FileNotFoundError) as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    return {
        "files": sorted(
            path.relative_to(folder).as_posix()
            for path in folder.rglob("*")
            if path.is_file() and path.resolve().is_relative_to(folder)
        )
    }


@app.get("/preview/{project_id}/", include_in_schema=False)
def preview_index(project_id: str) -> FileResponse:
    """Serve the generated WebGL player shell."""

    return _preview_response(project_id, "index.html")


@app.get("/preview/{project_id}/{asset_path:path}", include_in_schema=False)
def preview_asset(project_id: str, asset_path: str) -> FileResponse:
    """Serve only files contained in the project's published WebGL directory."""

    return _preview_response(project_id, asset_path)


def _preview_response(project_id: str, asset_path: str) -> FileResponse:
    try:
        path = resolve_webgl_preview_file(project_id, asset_path)
    except (ValueError, FileNotFoundError) as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    media_types = {
        ".wasm": "application/wasm",
        ".js": "text/javascript",
        ".data": "application/octet-stream",
        ".json": "application/json",
    }
    headers = {"Cache-Control": "no-store" if path.name == "index.html" else "public, max-age=3600"}
    return FileResponse(path, media_type=media_types.get(path.suffix.lower()), headers=headers)


def _require_unity_license() -> None:
    if os.environ.get("MAINFLOW_REQUIRE_UNITY_LICENSE", "").strip().lower() not in {
        "1",
        "true",
        "yes",
        "on",
    }:
        return
    state = unity_auth_manager.snapshot()
    if state.get("license_active"):
        return
    raise HTTPException(
        status_code=409,
        detail=(
            "Unity Editor 라이선스가 활성화되지 않았습니다. "
            "설정의 Unity 준비 카드에서 로그인한 뒤 라이선스를 활성화하세요."
        ),
    )
