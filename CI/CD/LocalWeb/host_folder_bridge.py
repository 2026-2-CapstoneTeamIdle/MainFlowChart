"""Open and synchronize Unity project folders on the Windows host for Docker LocalWeb."""

from __future__ import annotations

import filecmp
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

WORKSPACE_ROOT = Path(__file__).resolve().parents[3] / "workspace"
ALLOWED_ORIGINS = {"http://127.0.0.1:8000", "http://localhost:8000"}
MAX_REQUEST_BYTES = 4096
BRIDGE_PORT = 8769
HOST_IMPORT_ROOT = Path.home() / ".mainflow" / "imported_sources"
SYNC_LOCK = threading.RLock()
PREVIEW_SUPPORT_PATHS = {
    Path("Assets/GameTemplate/Editor/WebGLPreviewBuilder.cs"),
    Path("Assets/GameTemplate/Editor/WebGLPreviewBuilder.cs.meta"),
    Path("Assets/GameTemplate/Generated/WebGLPreview"),
    Path("Assets/WebGLTemplates/TeamIdlePreview"),
    Path("Assets/WebGLTemplates/TeamIdlePreview.meta"),
}


def _project_files(project: Path) -> set[str]:
    return {
        file.relative_to(project).as_posix()
        for name in ("Assets", "Packages", "ProjectSettings")
        for file in (project / name).rglob("*")
        if file.is_file()
    }


def _project_hashes(project: Path) -> dict[str, str]:
    hashes = {}
    for relative in _project_files(project):
        digest = hashlib.sha256()
        with (project / relative).open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        hashes[relative] = digest.hexdigest()
    return hashes


def _import_marker(project_id: str, workspace_root: Path) -> Path:
    return workspace_root / ".localweb" / "imported_sources" / f"{project_id}.json"


def _private_marker(project_id: str, workspace_root: Path) -> Path:
    if not re.fullmatch(r"\d{8}_\d{2,}", project_id):
        raise ValueError("잘못된 프로젝트 ID입니다.")
    if workspace_root == WORKSPACE_ROOT:
        workspace_key = hashlib.sha256(str(workspace_root.resolve()).encode("utf-8")).hexdigest()[
            :16
        ]
        root = HOST_IMPORT_ROOT / workspace_key
    else:
        root = workspace_root.parent / ".mainflow-imported-sources"
    return root / f"{project_id}.json"


def _read_mapping(project_id: str, workspace_root: Path) -> dict | None:
    marker = _private_marker(project_id, workspace_root)
    if marker.is_file():
        return json.loads(marker.read_text(encoding="utf-8"))
    if _import_marker(project_id, workspace_root).is_file():
        raise ValueError("기존 프로젝트 연결 정보는 보안상 다시 불러와야 합니다.")
    return None


def _write_mapping(project_id: str, workspace_root: Path, mapping: dict) -> None:
    marker = _private_marker(project_id, workspace_root)
    marker.parent.mkdir(parents=True, exist_ok=True)
    temporary = marker.with_suffix(".tmp")
    temporary.write_text(json.dumps(mapping, ensure_ascii=False), encoding="utf-8")
    temporary.replace(marker)


def _pending_publish(project_id: str, workspace_root: Path) -> Path:
    return workspace_root / ".localweb" / "imported_sources" / f"{project_id}.publish.json"


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class _SourceConflictError(FileExistsError):
    """The destination changed or became locked before this write began."""


@contextmanager
def _exclusive_existing_file(path: Path):
    """Deny concurrent Windows Editor access while checking and replacing a file."""
    if os.name != "nt":
        with path.open("r+b") as stream:
            yield stream
        return
    import ctypes
    import msvcrt

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
    ]
    kernel32.CreateFileW.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_int
    handle = kernel32.CreateFileW(str(path), 0x80000000 | 0x40000000, 0, None, 3, 0x80, None)
    if handle == ctypes.c_void_p(-1).value:
        raise _SourceConflictError(
            f"원본 파일이 Editor에서 사용 중입니다. 저장 후 다시 시도하세요: {path.name}"
        )
    try:
        descriptor = msvcrt.open_osfhandle(handle, os.O_RDWR | os.O_BINARY)
    except BaseException:
        kernel32.CloseHandle(ctypes.c_void_p(handle))
        raise
    with os.fdopen(descriptor, "r+b") as stream:
        yield stream


def _publish_file(working: Path, destination: Path, baseline_hash: str | None) -> bool:
    destination.parent.mkdir(parents=True, exist_ok=True)
    desired = working.read_bytes()
    expected = hashlib.sha256(desired).hexdigest()
    if not destination.exists():
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=".mainflow-publish-", dir=destination.parent
        )
        temporary = Path(temporary_name)
        try:
            with os.fdopen(descriptor, "wb") as output:
                output.write(desired)
                output.flush()
                os.fsync(output.fileno())
            if os.name == "nt":
                # Windows rename refuses to replace a file created by the Editor meanwhile.
                temporary.rename(destination)
            else:
                # POSIX rename replaces existing files, so link with exclusive creation.
                os.link(temporary, destination)
            return True
        except FileExistsError as error:
            raise FileExistsError(
                f"원본 파일이 반영 도중 생성되었습니다: {destination.name}"
            ) from error
        finally:
            temporary.unlink(missing_ok=True)
    with _exclusive_existing_file(destination) as output:
        previous = output.read()
        current = hashlib.sha256(previous).hexdigest()
        if current == expected:
            return False
        if current != baseline_hash:
            raise _SourceConflictError(
                f"원본 Unity 프로젝트가 반영 도중 수정되었습니다: {destination.name}"
            )
        try:
            output.seek(0)
            output.write(desired)
            output.truncate()
        except OSError:
            output.seek(0)
            output.write(previous)
            output.truncate()
            raise
    return True


def _check_publish_conflicts(source: Path, copy: Path, marker: dict) -> set[str]:
    baseline = marker.get("source_hashes")
    if not isinstance(baseline, dict):
        raise ValueError("원본 파일 기준 정보가 없습니다. 프로젝트를 다시 불러온 뒤 수정해 주세요.")
    current = _project_hashes(source)
    working = _project_hashes(copy)
    preserve_source = set()
    for relative in sorted(set(baseline) | set(current)):
        if current.get(relative) == baseline.get(relative):
            continue
        if working.get(relative) == current.get(relative):
            continue
        if working.get(relative) == baseline.get(relative):
            preserve_source.add(relative)
            continue
        raise FileExistsError(
            f"원본 Unity 프로젝트가 수정되어 자동 반영을 중단했습니다: {relative}"
        )
    return preserve_source


def _publish_imported_changes(
    project_id: str, source: Path, copy: Path, workspace_root: Path, marker: dict
) -> None:
    """Publish Unity files with a same-volume rollback journal for ordinary failures."""
    preserve_source = _check_publish_conflicts(source, copy, marker)
    baseline = marker["source_hashes"]
    working_files = _project_files(copy)
    removals = sorted(set(marker.get("files", [])) - working_files - preserve_source)
    writes = []
    for relative in sorted(working_files - preserve_source):
        path = Path(relative)
        if any(
            (path == preview_path or preview_path in path.parents) and not (source / path).exists()
            for preview_path in PREVIEW_SUPPORT_PATHS
        ):
            continue
        writes.append(relative)

    journal_parent = source / ".mainflow" / "publish_transactions"
    journal_parent.mkdir(parents=True, exist_ok=True)
    journal = Path(tempfile.mkdtemp(prefix="revision-", dir=journal_parent))
    applied: list[tuple[str, str, str | None]] = []
    rollback_failed = False
    removed_backup_root = journal / "removed"
    archive = source / ".mainflow" / "removed_assets" / journal.name
    try:
        for relative in removals:
            path = Path(relative)
            if path.parts[0] not in {"Assets", "Packages", "ProjectSettings"} or ".." in path.parts:
                raise ValueError(f"잘못된 원본 파일 경로입니다: {relative}")
            original = source / path
            if not original.exists():
                continue
            if _hash_file(original) != baseline.get(relative):
                raise FileExistsError(f"원본 Unity 프로젝트가 반영 도중 수정되었습니다: {relative}")
            backup = journal / "removed" / path
            backup.parent.mkdir(parents=True, exist_ok=True)
            original.replace(backup)
            applied.append(("removed", relative, None))
            if _hash_file(backup) != baseline.get(relative):
                raise FileExistsError(f"원본 Unity 프로젝트가 반영 도중 수정되었습니다: {relative}")

        metadata = copy / ".mainflow"
        if metadata.is_dir():
            for file in sorted(metadata.rglob("*")):
                if not file.is_file():
                    continue
                path = file.relative_to(metadata)
                if path.parts[0] in {"publish_transactions", "removed_assets"}:
                    continue
                writes.append((source / ".mainflow" / path).relative_to(source).as_posix())

        for relative in writes:
            original = source / relative
            working = copy / relative
            previous_hash = _hash_file(original) if original.is_file() else None
            desired_hash = _hash_file(working)
            if previous_hash == desired_hash:
                continue
            if previous_hash is not None:
                backup = journal / "original" / relative
                backup.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(original, backup)
                # Record the backup before an in-place write can fail midway.
                applied.append(("updated", relative, desired_hash))
            expected_hash = (
                previous_hash if relative.startswith(".mainflow/") else baseline.get(relative)
            )
            try:
                wrote = _publish_file(working, original, expected_hash)
            except _SourceConflictError:
                # The file was never written, so its Editor change is not ours to undo.
                if previous_hash is not None:
                    applied.pop()
                raise
            if previous_hash is None:
                applied.append(("created", relative, desired_hash))
            elif not wrote:
                applied.pop()

        for relative in preserve_source:
            original = source / relative
            working = copy / relative
            if original.is_file():
                working.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(original, working)
            else:
                working.unlink(missing_ok=True)
        marker["files"] = sorted(_project_files(source))
        marker["source_hashes"] = _project_hashes(source)
        if removed_backup_root.is_dir():
            archive.parent.mkdir(parents=True, exist_ok=True)
            removed_backup_root.replace(archive)
            removed_backup_root = archive
        _write_mapping(project_id, workspace_root, marker)
    except Exception as error:
        rollback_errors = []
        for kind, relative, written_hash in reversed(applied):
            original = source / relative
            backup = (removed_backup_root if kind == "removed" else journal / "original") / relative
            try:
                if kind == "removed":
                    original.parent.mkdir(parents=True, exist_ok=True)
                    try:
                        os.link(backup, original)
                    except FileExistsError as restore_error:
                        raise FileExistsError(
                            f"원본 파일이 다시 생성되었습니다: {relative}"
                        ) from restore_error
                    except OSError:
                        with backup.open("rb") as saved, original.open("xb") as restored:
                            shutil.copyfileobj(saved, restored)
                elif kind == "updated":
                    if not original.is_file():
                        raise FileNotFoundError(f"원본 파일이 사라졌습니다: {relative}")
                    current_hash = _hash_file(original)
                    backup_hash = _hash_file(backup)
                    if current_hash != backup_hash:
                        if current_hash != written_hash:
                            raise FileExistsError(
                                f"원본 파일의 복구 여부를 자동 판별할 수 없습니다: {relative}"
                            )
                        _publish_file(backup, original, written_hash)
                elif kind == "created" and original.is_file():
                    if _hash_file(original) != written_hash:
                        raise FileExistsError(f"새 원본 파일이 다시 수정되었습니다: {relative}")
                    saved_new = journal / "created" / relative
                    saved_new.parent.mkdir(parents=True, exist_ok=True)
                    original.replace(saved_new)
                    if _hash_file(saved_new) != written_hash:
                        _publish_file(saved_new, original, None)
                        raise FileExistsError(f"새 원본 파일이 다시 수정되었습니다: {relative}")
            except OSError as rollback_error:
                rollback_errors.append(f"{relative}: {rollback_error}")
        if rollback_errors:
            rollback_failed = True
            recovery = str(journal)
            if removed_backup_root == archive:
                recovery += f"; 삭제 파일 보관 위치: {archive}"
            raise RuntimeError(
                f"원본 반영과 복구에 실패했습니다. 복구 파일: {recovery}. "
                + "; ".join(rollback_errors)
            ) from error
        if archive.is_dir():
            try:
                shutil.rmtree(archive)
            except OSError:
                # Extra copies can be left in the archive without corrupting the restored source.
                pass
        raise
    finally:
        if journal.is_dir() and journal.resolve().is_relative_to(journal_parent.resolve()):
            # Keep recovery copies when rollback could not complete.
            if not rollback_failed:
                try:
                    shutil.rmtree(journal)
                except OSError:
                    pass


def imported_source(project_id: str, workspace_root: Path = WORKSPACE_ROOT) -> Path | None:
    if not re.fullmatch(r"\d{8}_\d{2,}", project_id):
        raise ValueError("잘못된 프로젝트 ID입니다.")
    mapping = _read_mapping(project_id, workspace_root)
    if mapping is None:
        return None
    source = Path(mapping["source"]).resolve(strict=True)
    if not (source / "ProjectSettings" / "ProjectVersion.txt").is_file():
        raise FileNotFoundError("원본 Unity 프로젝트를 찾지 못했습니다.")
    return source


def source_has_changes(project_id: str, workspace_root: Path = WORKSPACE_ROOT) -> bool:
    source = imported_source(project_id, workspace_root)
    if source is None:
        return False
    copy = workspace_root / project_id / "game" / "unity_project"
    marker = _read_mapping(project_id, workspace_root)
    if "files" in marker and _project_files(source) != set(marker["files"]):
        return True
    for name in ("Assets", "Packages", "ProjectSettings"):
        origin = source / name
        target = copy / name
        if not origin.is_dir() or not target.is_dir():
            return True
        for file in origin.rglob("*"):
            if file.is_file():
                counterpart = target / file.relative_to(origin)
                if not counterpart.is_file() or not filecmp.cmp(file, counterpart, shallow=False):
                    return True
    return False


def sync_imported_project(
    project_id: str, direction: str, workspace_root: Path = WORKSPACE_ROOT
) -> Path | None:
    with SYNC_LOCK:
        return _sync_imported_project(project_id, direction, workspace_root)


def _sync_imported_project(project_id: str, direction: str, workspace_root: Path) -> Path | None:
    source = imported_source(project_id, workspace_root)
    if source is None:
        return None
    copy = workspace_root / project_id / "game" / "unity_project"
    if not (copy / "ProjectSettings" / "ProjectVersion.txt").is_file():
        raise FileNotFoundError("작업 공간의 Unity 프로젝트를 찾지 못했습니다.")
    if direction not in {"prepare", "publish", "metadata"}:
        raise ValueError("잘못된 동기화 방향입니다.")
    marker = _read_mapping(project_id, workspace_root)
    if direction == "publish":
        _publish_imported_changes(project_id, source, copy, workspace_root, marker)
        return source
    if direction == "prepare":
        origin, destination = source, copy
    else:
        origin, destination = copy, source
    directories = (
        (".mainflow",)
        if direction == "metadata"
        else ("Assets", "Packages", "ProjectSettings")
        if direction == "prepare"
        else ("Assets", "Packages", "ProjectSettings", ".mainflow")
    )
    if direction != "metadata":
        for relative in marker.get("files", []):
            path = Path(relative)
            if path.parts[0] not in {"Assets", "Packages", "ProjectSettings"} or ".." in path.parts:
                continue
            if not (origin / path).is_file():
                (destination / path).unlink(missing_ok=True)
    for name in directories:
        if (origin / name).is_dir():
            shutil.copytree(origin / name, destination / name, dirs_exist_ok=True)
    if direction != "metadata":
        marker["files"] = sorted(_project_files(source))
        marker["source_hashes"] = _project_hashes(source)
        _write_mapping(project_id, workspace_root, marker)
    return source


def publish_imported_revision(
    project_id: str, version: str, workspace_root: Path = WORKSPACE_ROOT
) -> Path | None:
    with SYNC_LOCK:
        marker = _read_mapping(project_id, workspace_root)
        if marker is None:
            return None
        if marker.get("cancelled_revision_version") == version:
            raise ValueError("취소된 수정 버전은 원본에 반영할 수 없습니다.")
        pending = _pending_publish(project_id, workspace_root)
        if marker.get("published_revision_version") != version:
            queued = json.loads(pending.read_text(encoding="utf-8")) if pending.is_file() else None
            if not isinstance(queued, dict) or queued.get("version") != version:
                raise ValueError("현재 대기 중인 수정 버전과 반영 요청이 다릅니다.")
            source = _sync_imported_project(project_id, "publish", workspace_root)
            marker = _read_mapping(project_id, workspace_root)
            marker["published_revision_version"] = version
            _write_mapping(project_id, workspace_root, marker)
        else:
            source = imported_source(project_id, workspace_root)
        if pending.is_file():
            queued = json.loads(pending.read_text(encoding="utf-8"))
            if isinstance(queued, dict) and queued.get("version") == version:
                pending.unlink()
                pending.with_suffix(".error.json").unlink(missing_ok=True)
        return source


def cancel_pending_publication(
    project_id: str, version: str, workspace_root: Path = WORKSPACE_ROOT
) -> None:
    """Discard a failed source publish without removing the validated workspace copy."""
    with SYNC_LOCK:
        marker = _read_mapping(project_id, workspace_root)
        pending = _pending_publish(project_id, workspace_root)
        if marker is None or not pending.is_file():
            raise ValueError("취소할 원본 반영 요청이 없습니다.")
        queued = json.loads(pending.read_text(encoding="utf-8"))
        if not isinstance(queued, dict) or queued.get("version") != version:
            raise ValueError("현재 대기 중인 수정 버전과 취소 요청이 다릅니다.")
        if not pending.with_suffix(".error.json").is_file():
            raise ValueError("원본 반영 실패가 확인된 뒤에 취소할 수 있습니다.")
        marker["cancelled_revision_version"] = version
        _write_mapping(project_id, workspace_root, marker)
        pending.unlink()
        pending.with_suffix(".error.json").unlink(missing_ok=True)


def publication_status(
    project_id: str, version: str, workspace_root: Path = WORKSPACE_ROOT
) -> dict[str, str]:
    with SYNC_LOCK:
        marker = _read_mapping(project_id, workspace_root)
        if marker is None:
            return {"status": "failed", "error": "호스트의 원본 프로젝트 연결 정보가 없습니다."}
        if marker.get("published_revision_version") == version:
            return {"status": "synced"}
        if marker.get("cancelled_revision_version") == version:
            return {"status": "cancelled"}
        pending = _pending_publish(project_id, workspace_root)
        if pending.is_file():
            request = json.loads(pending.read_text(encoding="utf-8"))
            if not isinstance(request, dict) or request.get("version") != version:
                return {
                    "status": "failed",
                    "error": "다른 수정 버전의 원본 반영 요청이 대기 중입니다.",
                }
            failure = pending.with_suffix(".error.json")
            if failure.is_file():
                try:
                    detail = json.loads(failure.read_text(encoding="utf-8"))
                    return {
                        "status": "failed",
                        "error": str(detail.get("error", "원본 반영에 실패했습니다.")),
                    }
                except (OSError, ValueError, AttributeError):
                    return {"status": "failed", "error": "원본 반영에 실패했습니다."}
            return {"status": "pending"}
        return {
            "status": "failed",
            "error": "호스트에서 원본 반영 완료 기록을 확인하지 못했습니다.",
        }


def flush_pending_publish(project_id: str, workspace_root: Path = WORKSPACE_ROOT) -> None:
    pending = _pending_publish(project_id, workspace_root)
    if not pending.is_file():
        return
    request = json.loads(pending.read_text(encoding="utf-8"))
    if not isinstance(request, dict):
        raise ValueError("원본 프로젝트 반영 요청이 올바르지 않습니다.")
    version = request.get("version")
    if not isinstance(version, str) or not version:
        raise ValueError("원본 프로젝트 반영 요청이 올바르지 않습니다.")
    marker = _read_mapping(project_id, workspace_root)
    if marker is not None and marker.get("cancelled_revision_version") == version:
        pending.unlink()
        pending.with_suffix(".error.json").unlink(missing_ok=True)
        return
    publish_imported_revision(project_id, version, workspace_root)


def process_pending_publications(workspace_root: Path = WORKSPACE_ROOT) -> None:
    for pending in (workspace_root / ".localweb" / "imported_sources").glob("*.publish.json"):
        project_id = pending.name.removesuffix(".publish.json")
        try:
            flush_pending_publish(project_id, workspace_root)
        except Exception as error:
            try:
                pending.with_suffix(".error.json").write_text(
                    json.dumps({"error": str(error)}, ensure_ascii=False), encoding="utf-8"
                )
            except OSError:
                continue


def _watch_pending_publications() -> None:
    while True:
        try:
            process_pending_publications()
        except Exception:
            # One malformed request must not stop all future publications.
            pass
        time.sleep(15)


def import_project_folder(selected: Path, workspace_root: Path = WORKSPACE_ROOT) -> str:
    """Copy a selected Unity source project into the workspace visible to Docker."""
    selected = selected.resolve(strict=True)
    if (selected / "game" / "unity_project" / "ProjectSettings" / "ProjectVersion.txt").is_file():
        project = selected / "game" / "unity_project"
    elif (selected / "unity_project" / "ProjectSettings" / "ProjectVersion.txt").is_file():
        project = selected / "unity_project"
    else:
        project = selected
    if not (project / "ProjectSettings" / "ProjectVersion.txt").is_file() or not all(
        (project / name).is_dir() for name in ("Assets", "Packages")
    ):
        raise ValueError(
            "Assets, Packages, ProjectSettings가 있는 Unity 프로젝트 폴더를 선택하세요."
        )
    workspace = workspace_root.resolve(strict=True)
    if project.is_relative_to(workspace):
        relative = project.relative_to(workspace)
        if (
            len(relative.parts) == 3
            and relative.parts[1:] == ("game", "unity_project")
            and re.fullmatch(r"\d{8}_\d{2,}", relative.parts[0])
        ):
            return relative.parts[0]
    private_root = _private_marker("20000101_00", workspace).parent
    for marker in private_root.glob("*.json"):
        existing_id = marker.stem
        if not re.fullmatch(r"\d{8}_\d{2,}", existing_id):
            continue
        try:
            existing_source = Path(json.loads(marker.read_text(encoding="utf-8"))["source"])
        except (OSError, ValueError, KeyError):
            continue
        existing_copy = workspace / existing_id / "game" / "unity_project"
        if (
            existing_source.resolve() == project
            and (existing_copy / "ProjectSettings" / "ProjectVersion.txt").is_file()
        ):
            return existing_id
    for number in range(100, 10000):
        project_id = f"{time.strftime('%Y%m%d')}_{number}"
        target = workspace / project_id / "game" / "unity_project"
        if not target.parent.parent.exists():
            break
    else:
        raise RuntimeError("프로젝트 저장 공간을 준비할 수 없습니다.")
    target.mkdir(parents=True)
    try:
        for name in ("Assets", "Packages", "ProjectSettings"):
            source = project / name
            if source.is_dir():
                shutil.copytree(source, target / name)
        metadata = project / ".mainflow"
        if metadata.is_dir():
            shutil.copytree(metadata, target / ".mainflow")
        preview = project.parent / "webgl"
        if project.name == "unity_project" and (preview / "index.html").is_file():
            shutil.copytree(preview, target.parent / "webgl")
    except Exception:
        shutil.rmtree(target.parent.parent)
        raise
    mapping = workspace / ".localweb" / "imported_sources"
    mapping.mkdir(parents=True, exist_ok=True)
    _write_mapping(
        project_id,
        workspace,
        {
            "source": str(project),
            "files": sorted(_project_files(project)),
            "source_hashes": _project_hashes(project),
        },
    )
    (mapping / f"{project_id}.json").write_text('{"imported": true}', encoding="utf-8")
    return project_id


def choose_project_folder() -> Path | None:
    import tkinter as tk
    from tkinter import filedialog

    window = tk.Tk()
    window.withdraw()
    window.attributes("-topmost", True)
    try:
        chosen = filedialog.askdirectory(parent=window, title="불러올 Unity 프로젝트 폴더 선택")
        return Path(chosen) if chosen else None
    finally:
        window.destroy()


def resolve_project_folder(raw_path: str, workspace_root: Path = WORKSPACE_ROOT) -> Path:
    project = Path(raw_path).resolve(strict=True)
    workspace = workspace_root.resolve(strict=True)
    if not project.is_dir() or not project.is_relative_to(workspace):
        raise ValueError("프로젝트 경로가 Workspace 밖을 가리킵니다.")
    if not (project / "ProjectSettings" / "ProjectVersion.txt").is_file():
        raise ValueError("Unity 프로젝트 폴더를 찾지 못했습니다.")
    return project


def launch_unity_editor(
    project: Path, *, editor_root: Path = Path("C:/Program Files/Unity/Hub/Editor")
) -> Path:
    version_file = project / "ProjectSettings" / "ProjectVersion.txt"
    match = re.search(
        r"(?m)^m_EditorVersion:\s*([0-9A-Za-z.f]+)\s*$", version_file.read_text(encoding="utf-8")
    )
    if match is None:
        raise ValueError("Unity 프로젝트 버전을 확인할 수 없습니다.")
    version = match.group(1)
    configured = os.environ.get("UNITY_EDITOR_PATH", "").strip()
    editor = Path(configured) if configured else editor_root / version / "Editor" / "Unity.exe"
    if not editor.is_file():
        raise FileNotFoundError(
            f"Unity {version} Editor가 설치되지 않았습니다. Unity Hub에서 설치해 주세요."
        )
    process_options = {
        "cwd": project,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if os.name == "nt":
        process_options["creationflags"] = (
            subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
        )
    else:
        process_options["start_new_session"] = True
    command = [str(editor), "-projectPath", str(project)]
    if os.name == "nt":
        command.extend(["-buildTarget", "win64"])
    subprocess.Popen(command, **process_options)
    return project


class FolderBridgeHandler(BaseHTTPRequestHandler):
    def _respond(self, status: int, payload: dict[str, str], origin: str = "") -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if origin in ALLOWED_ORIGINS:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Access-Control-Allow-Methods", "POST, OPTIONS")
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self) -> None:
        origin = self.headers.get("Origin", "")
        self._respond(200 if origin in ALLOWED_ORIGINS else 403, {}, origin)

    def do_GET(self) -> None:
        if self.path != "/health":
            self._respond(404, {"error": "Not found"})
            return
        self._respond(
            200,
            {
                "service": "mainflow-folder-bridge",
                "workspace": str(WORKSPACE_ROOT.resolve()),
                "version": "6",
            },
        )

    def do_POST(self) -> None:
        origin = self.headers.get("Origin", "")
        if origin not in ALLOWED_ORIGINS or self.path not in {
            "/open-project-folder",
            "/open-unity-editor",
            "/choose-project-folder",
            "/sync-project",
            "/publication-status",
            "/cancel-publication",
        }:
            self._respond(403, {"error": "허용되지 않은 요청입니다."}, origin)
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if size <= 0 or size > MAX_REQUEST_BYTES:
                raise ValueError("요청 크기가 올바르지 않습니다.")
            payload = json.loads(self.rfile.read(size))
            if self.path == "/publication-status":
                project_id = payload.get("project_id") if isinstance(payload, dict) else None
                version = payload.get("version") if isinstance(payload, dict) else None
                if not isinstance(project_id, str) or not isinstance(version, str):
                    raise ValueError("원본 반영 상태 요청이 올바르지 않습니다.")
                self._respond(200, publication_status(project_id, version), origin)
                return
            if self.path == "/cancel-publication":
                project_id = payload.get("project_id") if isinstance(payload, dict) else None
                version = payload.get("version") if isinstance(payload, dict) else None
                if not isinstance(project_id, str) or not isinstance(version, str):
                    raise ValueError("원본 반영 취소 요청이 올바르지 않습니다.")
                cancel_pending_publication(project_id, version)
                self._respond(200, {"status": "cancelled"}, origin)
                return
            if self.path == "/sync-project":
                project_id = payload.get("project_id") if isinstance(payload, dict) else None
                direction = payload.get("direction") if isinstance(payload, dict) else None
                if not isinstance(project_id, str) or not isinstance(direction, str):
                    raise ValueError("프로젝트 동기화 정보가 없습니다.")
                with SYNC_LOCK:
                    if direction == "prepare":
                        flush_pending_publish(project_id)
                    changed = source_has_changes(project_id) if direction == "prepare" else False
                    version = payload.get("version") if isinstance(payload, dict) else None
                    if direction == "publish":
                        if not isinstance(version, str) or not version:
                            raise ValueError("원본 반영에는 수정 버전이 필요합니다.")
                        source = publish_imported_revision(project_id, version)
                    else:
                        source = sync_imported_project(project_id, direction)
                self._respond(
                    200,
                    {"status": "synced" if source else "not_imported", "changed": changed},
                    origin,
                )
                return
            if self.path == "/choose-project-folder":
                chosen = choose_project_folder()
                if chosen is None:
                    self._respond(200, {"status": "cancelled"}, origin)
                    return
                project_id = import_project_folder(chosen)
                self._respond(
                    200,
                    {
                        "status": "imported",
                        "project_id": project_id,
                        "imported_copy": imported_source(project_id) is not None,
                        "pending_publish": _pending_publish(project_id, WORKSPACE_ROOT).is_file(),
                        "cancelled_revision_version": (
                            (_read_mapping(project_id, WORKSPACE_ROOT) or {}).get(
                                "cancelled_revision_version"
                            )
                        ),
                    },
                    origin,
                )
                return
            raw_path = payload.get("project_root") if isinstance(payload, dict) else None
            if not isinstance(raw_path, str):
                raise ValueError("프로젝트 경로가 없습니다.")
            project = resolve_project_folder(raw_path)
            relative = project.relative_to(WORKSPACE_ROOT.resolve())
            if len(relative.parts) == 3 and relative.parts[1:] == ("game", "unity_project"):
                source = imported_source(relative.parts[0])
                if source is not None:
                    project = source
            if self.path == "/open-unity-editor":
                launch_unity_editor(project)
            else:
                os.startfile(project)  # type: ignore[attr-defined]
        except (OSError, ValueError, json.JSONDecodeError) as error:
            self._respond(400, {"error": str(error)}, origin)
            return
        self._respond(200, {"status": "opened"}, origin)


def main() -> None:
    if os.name != "nt":
        raise SystemExit("Windows에서만 파일 탐색기 브리지를 실행할 수 있습니다.")
    server = ThreadingHTTPServer(("127.0.0.1", BRIDGE_PORT), FolderBridgeHandler)
    threading.Thread(target=_watch_pending_publications, daemon=True).start()
    server.serve_forever()


if __name__ == "__main__":
    main()
